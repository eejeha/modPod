import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.error import HTTPError

SERVER = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(SERVER))

from modpod_match_v2 import Index, Track
from modpod_mb_resolver import Resolver, resolve_pending, parse_recordings

MB1 = "12345678-1234-1234-1234-123456789abc"
MB2 = "12345678-1234-1234-1234-123456789abd"
ISRC1 = "NLA1B2300001"
ISRC2 = "NLA1B2300002"
ISRC3 = "NLA1B2300003"


class ResolverTests(unittest.TestCase):
    def test_api_parse(self):
        self.assertEqual(parse_recordings({"recordings": [{"id": MB1}]}), (MB1,))
        self.assertEqual(parse_recordings({"recordings": [{"id": MB1}, {"id": MB2}]}), (MB1, MB2))
        with self.assertRaises(ValueError):
            parse_recordings({"recordings": [{"id": MB1}], "recording-count": 2})
        with self.assertRaises(ValueError):
            parse_recordings({"recordings": [{"id": "bad"}]})
        with self.assertRaises(ValueError):
            parse_recordings({"error": "failure"})

    def test_rate_limit_budget_cache_restart(self):
        with tempfile.TemporaryDirectory() as d:
            calls = []
            now = [0.0]
            def opener(req, timeout):
                calls.append((now[0], req.full_url, req.get_header("User-agent")))
                return io.BytesIO(json.dumps({"recordings": [{"id": MB1}]}).encode())
            def sleep(seconds):
                now[0] += seconds
            path = Path(d) / "cache.json"
            r = Resolver(path, 2, "maintainer@example.org", opener=opener,
                         wall=lambda: 1_000+now[0], clock=lambda: now[0], sleep=sleep)
            self.assertEqual(r.lookup(ISRC1), ("unique", (MB1,)))
            self.assertEqual(r.lookup(ISRC1), ("unique", (MB1,)))
            self.assertEqual(r.lookup(ISRC2), ("unique", (MB1,)))
            self.assertEqual(r.lookup(ISRC3), ("not-queried", ()))
            self.assertEqual(r.requests, 2)
            self.assertGreaterEqual(calls[1][0]-calls[0][0], 2)
            self.assertIn(ISRC1, calls[0][1])
            self.assertIn("modPod/0.2", calls[0][2])
            self.assertNotIn("maintainer@example.org", path.read_text())
            offline = Resolver(path, 0, opener=lambda *a, **k: self.fail("unexpected network"),
                               wall=lambda: 1003)
            self.assertEqual(offline.lookup(ISRC1), ("unique", (MB1,)))
            self.assertEqual(offline.lookup(ISRC3), ("not-queried", ()))

    def test_api_failure_stops_and_does_not_cache(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "cache.json"
            for code in (429, 503, 401):
                def fail(req, timeout):
                    raise HTTPError(req.full_url, code, "test", {}, None)
                r = Resolver(path, 10, "maintainer@example.org", opener=fail)
                self.assertEqual(r.lookup(ISRC1), ("error", ()))
                self.assertEqual(r.lookup(ISRC2), ("stopped", ()))
                self.assertEqual(r.requests, 1)
                self.assertFalse(path.exists())

    def test_negative_and_ambiguous_cache(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "cache.json"
            def no_result(req, timeout):
                raise HTTPError(req.full_url, 404, "test", {}, None)
            r = Resolver(path, 1, "maintainer@example.org", opener=no_result, wall=lambda: 1000)
            self.assertEqual(r.lookup(ISRC1), ("not-found", ()))
            def multiple(req, timeout):
                return io.BytesIO(json.dumps({"recordings": [{"id": MB1}, {"id": MB2}]}).encode())
            r = Resolver(path, 1, "maintainer@example.org", opener=multiple, wall=lambda: 1001)
            self.assertEqual(r.lookup(ISRC2), ("multiple", (MB1, MB2)))
            offline = Resolver(path, 0, wall=lambda: 1002)
            self.assertEqual(offline.lookup(ISRC1), ("not-found", ()))
            self.assertEqual(offline.lookup(ISRC2), ("multiple", (MB1, MB2)))
            expired = Resolver(path, 0, wall=lambda: 1001+15*86400)
            self.assertEqual(expired.lookup(ISRC1), ("not-queried", ()))

    def test_contact_and_code_validation(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "cache.json"
            with self.assertRaises(ValueError):
                Resolver(path, 1)
            r = Resolver(path, 0)
            self.assertEqual(r.lookup("../bad"), ("invalid", ()))

    def test_bridge_conflict_and_version_protection(self):
        wanted = Track("Example Song", "Example Artist", "Example Album", 120, (ISRC1,))
        matching = Track("Example Song", "Example Artist", "Example Album", 120, (ISRC2,), (MB1,))
        wrong = Track("Example Song", "Example Artist", "Example Album", 120, (ISRC1,), (MB2,))
        good, bad = Path("good.flac"), Path("bad.flac")
        index = Index({good: matching, bad: wrong})
        self.assertEqual(index.choose(wanted, baseline=good).path, bad)
        self.assertEqual(index.choose(wanted, baseline=good, resolved=(MB1,)).path, good)
        self.assertEqual(Index({good: matching}).choose(wanted, baseline=good).status, "Review")
        self.assertEqual(Index({good: matching}).choose(wanted, baseline=good, resolved=(MB1,)).path, good)
        remix = Track("Example Song (Remix)", "Example Artist", "Example Album", 120, (ISRC2,), (MB1,))
        self.assertEqual(Index({good: remix}).choose(wanted, resolved=(MB1,)).status, "Review")

    def test_bridge_relaxes_duration_only_with_unique_id_and_full_credits(self):
        file = Path("example.flac")
        wanted = Track("Example Song", "Example Artist", "Example Album", 120, (ISRC1,))
        for local_isrc in (ISRC1, ISRC2):
            for delta in (5.13, 5.34, 5.6, 8.0):
                with self.subTest(local_isrc=local_isrc, delta=delta):
                    local = Track("Example Song", "Example Artist", "Example Album", 120 + delta, (local_isrc,), (MB1,))
                    idx = Index({file: local})
                    self.assertEqual(idx.choose(wanted).status, "Review")
                    result = idx.choose(wanted, resolved=(MB1,))
                    self.assertEqual(result.status, "OK")
                    self.assertIn("8 s", result.reason)
        for local in (
            Track("Example Song", "Example Artist", "Example Album", 128.1, (ISRC1,), (MB1,)),
            Track("Example Song (Remix)", "Example Artist", "Example Album", 125.6, (ISRC1,), (MB1,)),
            Track("Example Song", "Another Artist", "Example Album", 125.6, (ISRC1,), (MB1,)),
            Track("Example Song", "Example Artist", "Example Album", 125.6, (ISRC1,), (MB2,)),
            Track("Example Song", "Example Artist", "Example Album", 125.6, (ISRC1,), (MB1, MB2)),
        ):
            with self.subTest(local=local):
                self.assertNotEqual(Index({file: local}).choose(wanted, resolved=(MB1,)).status, "OK")

    def test_bridge_phase_prioritizes_lost_and_preserves_accepted(self):
        root = Path("/library")
        file = root / "good.flac"
        good = Track("Example Song", "Example Artist", "Example Album", 120, (ISRC2,), (MB1,))
        lost = Track("Example Song", "Example Artist", "Example Album", 120, (ISRC1,))
        missing = Track("Something Else", "Example Artist", "Other Album", 120, (ISRC3,))
        playlists = {"Example": [missing, lost, good, lost]}
        def row(n, track, status, old="", new="", reason="", change="unmatched"):
            return ["Example", n, track.title, track.artist, track.album, old, status,
                    new, "", "", reason, track.override_key(), change]
        rows = [row(1, missing, "Missing"), row(2, lost, "Review", "good.flac", reason="Identificatiecodes spreken elkaar tegen", change="lost"),
                row(3, good, "OK", "good.flac", "good.flac", change="retained"),
                row(4, lost, "Review", "good.flac", reason="Identificatiecodes spreken elkaar tegen", change="lost")]
        calls = []
        def opener(req, timeout):
            calls.append(req.full_url)
            return io.BytesIO(json.dumps({"recordings": [{"id": MB1}]}).encode())
        with tempfile.TemporaryDirectory() as d:
            r = Resolver(Path(d)/"cache.json", 1, "maintainer@example.org", opener=opener)
            results, details, summary, counts = resolve_pending(playlists, rows, Index({file: good}), root, r)
            self.assertIn(ISRC1, calls[0])
            self.assertEqual(len(calls), 1)
            self.assertEqual(summary["Example"]["offline"], 1)
            self.assertEqual(summary["Example"]["bridge"], 3)
            self.assertEqual(summary["Example"]["recovered"], 2)
            self.assertEqual(details[2][-1], "good.flac")
            self.assertEqual(counts["not-queried"], 1)
            self.assertEqual(results[1][-1], "resolved")


if __name__ == "__main__":
    unittest.main()
