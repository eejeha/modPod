import csv
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SERVER = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(SERVER))
from modpod_match_v2 import Track, Index, Prepared, assess, identifiers, parse_title
spec = importlib.util.spec_from_file_location("progress_v2", SERVER / "modpod-voortgang-v2.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)

MB1 = "12345678-1234-1234-1234-123456789abc"
MB2 = "12345678-1234-1234-1234-123456789abd"
ISRC1 = "NLA1B2300001"
ISRC2 = "NLA1B2300002"

def t(title="Night Walk", artist="Example Artist", album="Example Album", duration=200, **ids):
    return Track(title, artist, album, duration, **ids)

class MatchingTests(unittest.TestCase):
    def pair(self, wanted, local, baseline=False):
        p = Path("track.flac")
        return Index({p: local}).choose(wanted, baseline=p if baseline else None)

    def test_identifiers(self):
        self.assertEqual(identifiers({"ISRC": "NL-A1B-23-00001", "MusicBrainz Track Id": MB1,
                                      "MusicBrainz Album Id": MB2, "Track URI": "spotify:track:0123456789ABCDEFGHIJKL"}),
                         ((ISRC1,), (MB1,), ("0123456789ABCDEFGHIJKL",)))
        self.assertEqual(identifiers({"MusicBrainz Release Group Id": MB1}), ((), (), ()))

    def test_id_match(self):
        match = self.pair(t(isrc=(ISRC1,)), t(isrc=(ISRC1,)))
        self.assertEqual((match.status, match.reason), ("OK", "ISRC"))

    def test_id_conflicting_metadata(self):
        self.assertEqual(self.pair(t(isrc=(ISRC1,)), t(title="Other", isrc=(ISRC1,))).status, "Review")
        self.assertEqual(self.pair(t(mbid=(MB1,), isrc=(ISRC1,)), t(mbid=(MB2,), isrc=(ISRC1,)), True).status, "Review")
        self.assertEqual(self.pair(t(isrc=(ISRC1,)), t(isrc=(ISRC2,)), True).status, "Review")

    def test_versions(self):
        for suffix in ("DJ X Remix", "Radio Edit", "Extended Mix", "Live", "Acoustic", "Instrumental", "Mono Version"):
            with self.subTest(suffix=suffix):
                match = self.pair(t(isrc=(ISRC1,)), t(title=f"Night Walk ({suffix})", isrc=(ISRC1,)), True)
                self.assertEqual(match.status, "Review")
        self.assertEqual(parse_title("Live Forever").variant, ())
        self.assertEqual(self.pair(t(title="Night Walk (1999 Remaster)"), t(title="Night Walk (2020 Remaster)")).status, "Review")
        self.assertEqual(self.pair(t(title="Night Walk (Original Mix)"), t()).status, "OK")
        self.assertEqual(self.pair(t(title="Night Walk - DJ X Remix"), t(title="Night Walk (DJ Y Remix)")).status, "Review")

    def test_credit_and_titles(self):
        self.assertEqual(self.pair(t(artist="Example Artist; Guest Artist"), t(artist="Guest Artist feat. Example Artist")).status, "OK")
        self.assertEqual(self.pair(t(artist="Example Artist; Guest Artist"), t(artist="Example Artist", album="Another Album")).status, "Review")
        self.assertEqual(self.pair(t(artist="Example Artist; Guest Artist"), t(artist="Example Artist")).status, "OK")
        self.assertEqual(self.pair(t(title="Night Walk Pt. 2"), t(title="Night Walk Part 2")).status, "OK")
        self.assertNotEqual(self.pair(t(), t(title="Night Walks")).status, "OK")

    def test_duration(self):
        self.assertEqual(self.pair(t(), t(duration=230), True).status, "Review")
        self.assertEqual(self.pair(t(), t(duration=205)).status, "Review")

    def test_ambiguity(self):
        paths = {Path("first.flac"): t(mbid=(MB1,)), Path("second.mp3"): t(mbid=(MB2,))}
        self.assertEqual(Index(paths).choose(t()).status, "Review")
        self.assertEqual(Index(paths).choose(t(mbid=(MB1,))).path, Path("first.flac"))
        copies = {Path("first.flac"): t(), Path("second.mp3"): t()}
        self.assertEqual(Index(copies).choose(t()).path, Path("first.flac"))
        conflict = {Path("first.flac"): t(isrc=(ISRC1,)), Path("second.mp3"): t(isrc=(ISRC2,))}
        self.assertEqual(Index(conflict).choose(t()).status, "Review")

    def test_override(self):
        p = Path("local.flac")
        idx = Index({p: t(title="Alternate")})
        self.assertEqual(idx.choose(t(), override=p).path, p)
        self.assertEqual(idx.choose(t(), override=Path("missing.flac")).status, "Review")
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            f = root / "overrides.json"
            f.write_text(json.dumps({"key": "../outside.flac"}))
            with self.assertRaises(ValueError):
                cli.load_overrides(f, root)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg needed")
    def test_cli_readonly_and_cache(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            library, csvdir, report = [root / p for p in ("library", "csv", "reports")]
            library.mkdir()
            csvdir.mkdir()
            audio = library / "test.flac"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc", "-t", "1",
                            "-metadata", "title=Night Walk", "-metadata", "artist=Example Artist",
                            "-metadata", "album=Example Album", "-metadata", "ISRC="+ISRC1,
                            "-metadata", "MUSICBRAINZ_TRACKID="+MB1, str(audio)], check=True)
            data = audio.read_bytes()
            with (csvdir / "Synthetic.csv").open("w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["Track Name", "Artist Name(s)", "Album Name", "Duration (ms)", "ISRC"])
                w.writerow(["Night Walk", "Example Artist", "Example Album", "1000", ISRC1])
                w.writerow(["Night Walk", "Example Artist", "Example Album", "1000", ISRC1])
            cmd = [sys.executable, str(SERVER / "modpod-voortgang-v2.py"), "--library", str(library),
                   "--csv-dir", str(csvdir), "--report-dir", str(report), "--expected-playlists", "1"]
            subprocess.run(cmd, check=True, capture_output=True)
            cache = json.loads((report/"modpod-v2-cache.json").read_text())
            self.assertEqual(cache["entries"]["test.flac"]["track"]["mbid"], [MB1])
            output = subprocess.run(cmd, check=True, capture_output=True, text=True)
            self.assertIn("cache: 1", output.stdout)
            self.assertIn("2/2 -> 2/2", output.stdout)
            self.assertEqual(audio.read_bytes(), data)
            self.assertFalse((report/"modpod-voortgang-details.csv").exists())
            saved = (report/"modpod-v2-comparison.csv").read_bytes()
            failure = subprocess.run(cmd[:-1]+["2"], capture_output=True)
            self.assertNotEqual(failure.returncode, 0)
            self.assertEqual((report/"modpod-v2-comparison.csv").read_bytes(), saved)
            # Different ISRC, same cached (locally tagged) recording: recover without a network call.
            import time
            with (csvdir / "Synthetic.csv").open("w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["Track Name", "Artist Name(s)", "Album Name", "Duration (ms)", "ISRC"])
                w.writerow(["Night Walk", "Example Artist", "Example Album", "1000", ISRC1])
                w.writerow(["Night Walk", "Example Artist", "Example Album", "1000", ISRC2])
            (report/"modpod-mb-isrc-cache.json").write_text(json.dumps({
                "schema": 1, "entries": {ISRC2: {"checked": time.time(), "ids": [MB1]}}
            }))
            output = subprocess.run(cmd+["--mb-resolve", "--mb-limit", "0"], check=True, capture_output=True, text=True)
            self.assertIn("Offline -> MB: 1 -> 2/2", output.stdout)
            self.assertEqual(audio.read_bytes(), data)
            with (report/"modpod-v2-mb-comparison.csv").open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(rows[1]["MB-lookup"], "matched")
            self.assertEqual(rows[1]["v0.2-status"], "Review")
            self.assertEqual(rows[1]["MB-status"], "OK")

if __name__ == "__main__":
    unittest.main()
