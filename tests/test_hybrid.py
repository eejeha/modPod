import csv
import importlib.util
import json
from pathlib import Path
import tempfile
import sys
import unittest

SERVER = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(SERVER))
spec = importlib.util.spec_from_file_location("hybrid", SERVER / "modpod-hybrid.py")
hybrid = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hybrid)


def details(n, title, path=""):
    return {"Playlist": "Example", "Volgorde": str(n), "Titel": title, "Artiest": "Artist",
            "Album": "Album", "Status": "OK" if path else "Geen betrouwbare match",
            "Bibliotheek-pad": path}


def experiment(n, title, path="", reason="ISRC"):
    return {"Playlist": "Example 🌅", "Volgorde": str(n), "Titel": title, "Artiest": "Artist",
            "Album": "Album", "MB-pad": path, "MB-status": "OK" if path else "Review",
            "MB-reden": reason, "Override-key": str(n), "v0.1-pad": ""}


def write(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


class HybridTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "library"
        self.root.mkdir()
        self.live = self.base / "Sync"
        self.live.mkdir()
        self.exp = self.base / "MatchV2"
        self.exp.mkdir()
        self.cache = {}
        for name in ("old.flac", "new.flac", "id.flac", "metadata.flac"):
            path = self.root / name
            path.write_bytes(b"synthetic audio")
            st = path.stat()
            self.cache[name] = {"sig": [st.st_size, st.st_mtime_ns]}
        self.live_path = self.live / "modpod-voortgang-details.csv"
        self.comp_path = self.exp / "modpod-v2-mb-comparison.csv"
        self.live_rows = [details(1,"Old","old.flac"), details(2,"Identifier"),
                          details(3,"Metadata"), details(4,"Missing")]
        self.exp_rows = [experiment(1,"Old","new.flac"), experiment(2,"Identifier","id.flac"),
                         experiment(3,"Metadata","metadata.flac","Titel + volledige artiestcredits + speelduur"),
                         experiment(4,"Missing")]
        write(self.live_path,self.live_rows)
        write(self.comp_path,self.exp_rows)
        (self.exp / "modpod-v2-cache.json").write_text(json.dumps({"schema":1,"root":str(self.root),"entries":self.cache}))

    def tearDown(self):
        self.temp.cleanup()

    def run_script(self, *args):
        hybrid.run(["--live",str(self.live_path),"--comparison",str(self.comp_path),
                    "--library",str(self.root),"--expected-playlists","1",*args])

    def staged(self):
        with (self.exp/"Hybrid"/"modpod-hybrid-details.csv").open(encoding="utf-8-sig",newline="") as f:
            return list(csv.DictReader(f))

    def test_only_add_and_preserve_name_and_path(self):
        original = self.live_path.read_bytes()
        self.run_script()
        staged = self.staged()
        self.assertEqual(staged[0], self.live_rows[0])
        self.assertEqual(staged[1]["Bibliotheek-pad"],"id.flac")
        self.assertEqual(staged[2],self.live_rows[2])
        self.assertEqual(staged[3],self.live_rows[3])
        self.assertEqual(self.live_path.read_bytes(),original)
        self.run_script("--include-metadata-matches")
        self.assertEqual(self.staged()[2]["Bibliotheek-pad"],"metadata.flac")

    def test_reject_incomplete_or_different_snapshots(self):
        self.run_script()
        previous = (self.exp/"Hybrid"/"modpod-hybrid-details.csv").read_bytes()
        self.exp_rows[1]["Titel"] = "Wrong title"
        write(self.comp_path,self.exp_rows)
        with self.assertRaises(SystemExit):
            self.run_script()
        self.assertEqual((self.exp/"Hybrid"/"modpod-hybrid-details.csv").read_bytes(),previous)

    def test_stale_new_file_is_never_added(self):
        (self.root/"id.flac").write_bytes(b"changed")
        self.run_script()
        self.assertEqual(self.staged()[1],self.live_rows[1])

    def test_path_escape_and_missing_old_abort(self):
        self.exp_rows[1]["MB-pad"] = "../outside.flac"
        write(self.comp_path,self.exp_rows)
        with self.assertRaises(SystemExit):
            self.run_script()
        write(self.comp_path,[experiment(1,"Old","new.flac"),experiment(2,"Identifier","id.flac"),
                              experiment(3,"Metadata","metadata.flac"),experiment(4,"Missing")])
        (self.root/"old.flac").unlink()
        with self.assertRaises(SystemExit):
            self.run_script()


if __name__ == "__main__":
    unittest.main()
