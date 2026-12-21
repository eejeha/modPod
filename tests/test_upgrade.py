"""Synthetic fallback staging and Rockbox integration; no private data."""
import csv
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
sys.path.insert(0, str(SERVER))
spec = importlib.util.spec_from_file_location("upgrade", SERVER / "modpod-upgrade.py")
upgrade = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upgrade)


def write(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.lib = self.base / "library"
        self.lib.mkdir()
        self.report = self.base / "upgrade"
        self.hybrid = self.base / "hybrid.csv"
        self.audit = self.base / "audit.csv"
        self.cache = self.base / "cache.json"
        self.entries = {}
        for path, title, artist, duration in [("exact.flac", "Song (Long Mix)", "Artist A", 300),
                                              ("alt.flac", "Song (Radio Edit)", "Artist A", 180),
                                              ("wrong.flac", "Other Song", "Artist A", 180),
                                              ("wrong_artist.flac", "Song", "Artist B", 180)]:
            file = self.lib / path
            file.write_bytes(title.encode())
            st = file.stat()
            self.entries[path] = {"sig": [st.st_size, st.st_mtime_ns], "track": {
                "title": title, "artist": artist, "album": "Album", "duration": duration}}
        self.cache.write_text(json.dumps({"schema": 1, "root": str(self.lib), "entries": self.entries}))
        self.trusted = [self.row(1, "Song (Long Mix)", "exact.flac"), self.row(2, "Song (Long Mix)"),
                        self.row(3, "Song (Long Mix)"), self.row(4, "Song (Long Mix)"),
                        self.row(5, "Song (Long Mix)"), self.row(6, "Song (Long Mix)")]
        write(self.hybrid, self.trusted)
        self.audit_rows = [self.audit_row(2, "alt.flac"), self.audit_row(3, "wrong.flac"),
                           self.audit_row(4, "wrong_artist.flac"), self.audit_row(5, "alt.flac"),
                           self.audit_row(6, None)]
        write(self.audit, self.audit_rows)

    def tearDown(self):
        self.temp.cleanup()

    def row(self, n, title, path=""):
        return {"Playlist": "Example", "Volgorde": n, "Titel": title, "Artiest": "Artist A", "Album": "Album",
                "Status": "OK" if path else "Geen betrouwbare match", "Bibliotheek-pad": path}

    def audit_row(self, n, path):
        meta = self.entries[path]["track"] if path else {}
        return {"Playlist": "Example", "Volgorde": n, "Gezochte titel": "Song (Long Mix)",
                "Gezochte artiest": "Artist A", "Gezocht album": "Album", "Spotify duur (s)": 300,
                "Kandidaat bestand": str(self.lib / path) if path else "", "Kandidaat titel": meta.get("title", ""),
                "Kandidaat artiest": meta.get("artist", ""), "Kandidaat album": meta.get("album", ""),
                "Kandidaat duur (s)": meta.get("duration", ""), "Reden/kandidaat": "Titel/remix/versie afwijkend" if path else "Geen vergelijkbare kandidaat",
                "Aantal kandidaten": int(bool(path))}

    def stage(self):
        upgrade.run(["--library", str(self.lib), "--hybrid", str(self.hybrid), "--audit", str(self.audit),
                     "--cache", str(self.cache), "--report-dir", str(self.report), "--expected-playlists", "1"])
        return read(self.report / "modpod-upgrade-details.csv")

    def test_only_same_song_fallback_and_exact_wins(self):
        live_before = self.hybrid.read_bytes()
        rows = self.stage()
        self.assertEqual([r["Status"] for r in rows], ["OK", "UPGRADE", "Geen betrouwbare match", "Geen betrouwbare match", "UPGRADE", "Geen betrouwbare match"])
        self.assertEqual(rows[1]["Bibliotheek-pad"], "alt.flac")
        self.assertEqual(rows[1]["Titel"], "Song (Long Mix)")
        self.assertEqual(rows[1]["Vervangende titel"], "Song (Radio Edit)")
        self.assertEqual(self.hybrid.read_bytes(), live_before)
        self.trusted[1] = self.row(2, "Song (Long Mix)", "exact.flac")
        write(self.hybrid, self.trusted)
        again = self.stage()
        self.assertEqual(again[1]["Status"], "OK")
        self.assertEqual(again[1]["Bibliotheek-pad"], "exact.flac")
        self.assertFalse(again[1]["Upgrade-reden"])

    def test_reject_stale_and_mismatched_metadata(self):
        self.stage()
        (self.lib / "alt.flac").write_bytes(b"new audio")
        rows = self.stage()
        self.assertNotIn("UPGRADE", [r["Status"] for r in rows])
        before = (self.report / "modpod-upgrade-details.csv").read_bytes()
        self.audit_rows[0]["Gezochte titel"] = "Different"
        write(self.audit, self.audit_rows)
        with self.assertRaises(SystemExit):
            self.stage()
        self.assertEqual((self.report / "modpod-upgrade-details.csv").read_bytes(), before)

    def test_incomplete_audit_aborts(self):
        write(self.audit, self.audit_rows[:-1])
        with self.assertRaises(SystemExit):
            self.stage()
        self.assertFalse(self.report.exists())

    def test_path_escape_aborts(self):
        self.audit_rows[0]["Kandidaat bestand"] = str(self.base / "outside.flac")
        write(self.audit, self.audit_rows)
        with self.assertRaises(SystemExit):
            self.stage()
        self.assertFalse(self.report.exists())

    @unittest.skipIf(sys.platform == "darwin", "Mac requires mounted volumes")
    def test_ipod_upgrade_status_and_replacement(self):
        self.stage()
        ipod = self.base / "ipod"
        (ipod / ".rockbox").mkdir(parents=True)
        (ipod / "Music").mkdir()
        report = self.report / "modpod-upgrade-details.csv"
        cmd = [sys.executable, str(ROOT / "macos" / "modpod-playlist-sync.py"), "--report", str(report),
               "--source", str(self.lib), "--ipod", str(ipod), "--expected-playlists", "1"]
        self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
        self.assertNotEqual(subprocess.run(cmd + ["--include-upgrades", "--prune"], capture_output=True).returncode, 0)
        preview = subprocess.run(cmd + ["--include-upgrades"], check=True, capture_output=True, text=True).stdout
        self.assertIn("1/6 betrouwbaar (16.7%) | 2 UPGRADE | 3 zonder vervanger | 3/6 speelbaar (50.0%)", preview)
        aux = ipod / "Playlists" / "modPod - Upgrade if available.m3u8"
        self.assertFalse(aux.exists())
        subprocess.run(cmd + ["--include-upgrades", "--apply"], check=True, capture_output=True)
        self.assertEqual(aux.read_text(), "#EXTM3U\n/Music/alt.flac\n")
        self.assertEqual((ipod / "Playlists" / "Spotify - Example.m3u8").read_text(),
                         "#EXTM3U\n/Music/exact.flac\n/Music/alt.flac\n/Music/alt.flac\n")
        self.assertEqual(len(read(self.report / "modpod-upgrade-if-available.csv")), 2)
        self.assertEqual(len(read(self.report / "modpod-ontbrekende-tracks.csv")), 5)
        self.trusted[1] = self.row(2, "Song (Long Mix)", "exact.flac")
        self.trusted[4] = self.row(5, "Song (Long Mix)", "exact.flac")
        write(self.hybrid, self.trusted)
        self.stage()
        subprocess.run(cmd + ["--include-upgrades", "--apply"], check=True, capture_output=True)
        self.assertEqual(aux.read_text(), "#EXTM3U\n")
        self.assertEqual(len(read(self.report / "modpod-upgrade-if-available.csv")), 0)
        self.assertTrue((ipod / "Music" / "alt.flac").exists())  # no deletion
        self.assertEqual((ipod / "Playlists" / "Spotify - Example.m3u8").read_text(),
                         "#EXTM3U\n/Music/exact.flac\n/Music/exact.flac\n/Music/exact.flac\n")


if __name__ == "__main__":
    unittest.main()
