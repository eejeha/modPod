import csv
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

SERVER = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(SERVER))
spec = importlib.util.spec_from_file_location("worklist", SERVER / "modpod-worklist.py")
worklist = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worklist)


def row(key, *, old="", new="", status="Missing", candidate="", code="", title="Example",
        artist="Example Artist", playlist="Test", order=1, lookup="not-queried"):
    return {"Playlist": playlist, "Volgorde": str(order), "Titel": title, "Artiest": artist,
            "Album": "Example Album", "v0.1-pad": old, "v0.2-pad": new, "Kandidaat": candidate,
            "Alternatieven": "", "Reden": "Example", "Override-key": key, "ISRC": code,
            "MB-lookup": lookup, "MB-recording-ID": "", "MB-pad": new,
            "MB-status": status, "MB-reden": "Example"}


class WorklistTests(unittest.TestCase):
    def test_classification(self):
        rows = [row("key1", old="orig.flac", status="Review"),
                row("key2", old="orig.flac", new="new.flac", status="OK"),
                row("key3", new="res.flac", status="OK"),
                row("key4", old="orig.flac", new="orig.flac", status="OK"),
                row("key5", candidate="possible.flac", status="Review"),
                row("key6")]
        review, missing, counts, groups = worklist.make_worklists(rows)
        self.assertEqual([r[0] for r in review], ["lost", "changed", "gained", "review"])
        self.assertEqual(len(missing), 1)
        self.assertEqual(counts["retained"], 1)
        self.assertEqual(sum(groups.values()), 6)

    def test_isrc_dedup_without_mixing_versions(self):
        code = "NLA1B2300001"
        rows = [row("a", code=code), row("b", code=code, playlist="Other"),
                row("c", code=code, title="Example (Remix)")]
        _, missing, _, _ = worklist.make_worklists(rows)
        self.assertEqual(len(missing), 2)
        self.assertEqual(missing[0][6], 2)

    def test_never_missing_if_same_source_has_local_candidate(self):
        code = "NLA1B2300001"
        rows = [row("a", code=code), row("a", old="old.flac", new="old.flac", status="OK")]
        review, missing, _, _ = worklist.make_worklists(rows)
        self.assertEqual(len(missing), 0)
        self.assertEqual(review[0][0], "mixed")

    def test_incomplete_report_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "comparison.csv"
            data = [row("a"), row("b", order=2)]
            with path.open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=data[0].keys())
                w.writeheader()
                w.writerows(data)
            with self.assertRaises(ValueError):
                worklist.read_rows(path, 2)
            self.assertEqual(len(worklist.read_rows(path, 1)), 2)
            data[1]["MB-status"] = "OK"
            with path.open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=data[0].keys())
                w.writeheader()
                w.writerows(data)
            with self.assertRaises(ValueError):
                worklist.read_rows(path, 1)


if __name__ == "__main__":
    unittest.main()
