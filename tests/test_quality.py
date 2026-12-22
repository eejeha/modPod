"""Synthetic quality promotion: never confuse format with recording identity."""
import csv
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
sys.path.insert(0, str(SERVER))
spec = importlib.util.spec_from_file_location("quality", SERVER / "modpod-quality.py")
quality = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quality)


class QualityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.lib = self.base / "library"
        self.lib.mkdir()
        self.cache = {}
        self.id = "12345678-1234-1234-1234-123456789abc"
        self.other_id = "12345678-1234-1234-1234-123456789abd"
        self.codes = {}
        self.add("song.mp3", "Song (Original Radio Edit)", codec="mp3")
        self.add("wrong.flac", "Song (Extended Mix)", duration=302)
        self.add("conflict.flac", "Song (Original Radio Edit)", mbid=self.other_id)
        self.add("fake.flac", "Song (Original Radio Edit)", codec="mp3")
        self.add("long.flac", "Song (Original Radio Edit)", duration=350)
        self.rows = [self.row(1, "Song (Original Radio Edit)", "song.mp3"),
                     self.row(2, "Song (Long Mix)", "song.mp3", "UPGRADE"),
                     self.row(3, "Missing", "", "Geen betrouwbare match")]

    def tearDown(self):
        self.temp.cleanup()

    def add(self, path, title, *, codec="flac", mbid=None, duration=300, isrc="USABC2600001", artist="Artist A"):
        f = self.lib / path
        f.write_bytes(title.encode())
        st = f.stat()
        self.cache[path] = {"sig": [st.st_size, st.st_mtime_ns], "track": {
            "title": title, "artist": artist, "album": "Album", "duration": duration,
            "mbid": [mbid or self.id], "isrc": [isrc], "spotify": []}}
        self.codes[f] = codec

    def row(self, n, title, path, status="OK"):
        return {"Playlist": "Example", "Volgorde": str(n), "Titel": title, "Artiest": "Artist A", "Album": "Album",
                "Status": status, "Bibliotheek-pad": path, "Vervangende titel": "Song (Original Radio Edit)" if status == "UPGRADE" else "",
                "Vervangende artiest": "Artist A" if status == "UPGRADE" else "", "Upgrade-reden": "Temporary" if status == "UPGRADE" else ""}

    def stage(self):
        return quality.stage(self.rows, self.lib, self.cache, lambda file: self.codes.get(file, ""))

    def test_mp3_exact_retained_until_safe_flac_arrives(self):
        rows, _, counts = self.stage()
        self.assertEqual(rows[0]["Status"], "OK")
        self.assertEqual(rows[0]["Kwaliteitsstatus"], "UPGRADE_QUALITY")
        self.assertEqual(rows[0]["Bibliotheek-pad"], "song.mp3")
        self.assertEqual(counts["vervangen"], 0)
        self.add("correct.flac", "Song (Original Radio Edit)", duration=300.5)
        rows, _, counts = self.stage()
        self.assertEqual(rows[0]["Bibliotheek-pad"], "correct.flac")
        self.assertEqual(rows[0]["Oorspronkelijk audiopad"], "song.mp3")
        self.assertEqual(rows[0]["Kwaliteitsstatus"], "LOSSLESS_FORMAT")
        self.assertEqual(rows[1]["Bibliotheek-pad"], "song.mp3")
        self.assertEqual(rows[1]["Kwaliteitsstatus"], "VERSION_FIRST")
        self.assertEqual(counts["vervangen"], 1)
        self.assertTrue((self.lib / "song.mp3").exists())

    def test_stale_signature_and_different_wanted_version_never_promoted(self):
        self.add("correct.flac", "Song (Original Radio Edit)")
        (self.lib / "correct.flac").write_bytes(b"changed")
        self.assertEqual(self.stage()[0][0]["Bibliotheek-pad"], "song.mp3")
        self.add("correct.flac", "Song (Original Radio Edit)")
        self.rows[0]["Titel"] = "Song (Different Mix)"
        self.assertEqual(self.stage()[0][0]["Bibliotheek-pad"], "song.mp3")

    def test_spotify_tags_only_not_identity(self):
        self.add("correct.flac", "Song (Original Radio Edit)")
        for p in ("song.mp3", "correct.flac"):
            self.cache[p]["track"].update(isrc=[], mbid=[], spotify=["identical-request-tag"])
        self.assertEqual(self.stage()[0][0]["Bibliotheek-pad"], "song.mp3")

    def test_codec_checks_and_queue(self):
        self.assertEqual(quality.classify(Path("x.m4a"), lambda p: "alac"), ("LOSSLESS_FORMAT", "alac"))
        self.assertEqual(quality.classify(Path("x.m4a"), lambda p: "aac"), ("UPGRADE_QUALITY", "aac"))
        self.assertEqual(quality.classify(Path("x.wv"), lambda p: "wavpack"), ("UNKNOWN", "wavpack"))
        worklist = quality.wanted_worklist(self.stage()[0])
        self.assertEqual([x[1] for x in worklist], ["Missing", "Song (Long Mix)"])
        self.assertEqual(worklist[0][4:6], [1, 0])
        self.assertEqual(worklist[1][4:6], [0, 1])

    def write(self, path, rows):
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)

    def test_report_rejects_reuse_and_incomplete_rows(self):
        report = self.base / "details.csv"
        self.write(report, self.rows)
        self.assertEqual(len(quality.read_report(report, 1)[1]), 3)
        self.write(report, self.rows[1:])
        with self.assertRaises(ValueError):
            quality.read_report(report, 1)
        self.write(report, self.stage()[0])
        with self.assertRaises(ValueError):
            quality.read_report(report, 1)

    def test_cli_writes_isolated_reports(self):
        report = self.base / "details.csv"
        cache = self.base / "cache.json"
        out = self.base / "Quality"
        self.write(report, self.rows)
        contents = report.read_bytes()
        cache.write_text(json.dumps({"schema": 1, "root": str(self.lib), "entries": self.cache}))
        with patch.object(quality, "codec_probe", side_effect=lambda _, file: self.codes.get(file, "")):
            quality.run(["--report", str(report), "--cache", str(cache), "--library", str(self.lib),
                         "--report-dir", str(out), "--expected-playlists", "1", "--ffprobe", "synthetic"])
        self.assertEqual(report.read_bytes(), contents)
        with (out / "modpod-quality-details.csv").open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(rows[0]["Kwaliteitsstatus"], "UPGRADE_QUALITY")
        self.assertTrue((out / "modpod-aanvullen-mp3.csv").is_file())
        self.assertTrue((out / "modpod-quality-worklist.csv").is_file())

    @unittest.skipIf(sys.platform == "darwin", "Mac requires mounted volumes")
    def test_ipod_quality_playlist_and_replacement(self):
        ipod = self.base / "ipod"
        (ipod / ".rockbox").mkdir(parents=True)
        (ipod / "Music").mkdir()
        report = self.base / "quality.csv"
        self.write(report, self.stage()[0])
        cmd = [sys.executable, str(ROOT / "macos" / "modpod-playlist-sync.py"), "--report", str(report),
               "--source", str(self.lib), "--ipod", str(ipod), "--expected-playlists", "1", "--include-upgrades"]
        preview = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
        self.assertIn("1 UPGRADE_QUALITY (1 unieke audiopaden)", preview)
        subprocess.run(cmd + ["--apply"], check=True, capture_output=True)
        q = ipod / "Playlists" / "modPod - Upgrade quality if available.m3u8"
        v = ipod / "Playlists" / "modPod - Upgrade if available.m3u8"
        self.assertEqual(q.read_text(), "#EXTM3U\n/Music/song.mp3\n")
        self.assertEqual(v.read_text(), "#EXTM3U\n/Music/song.mp3\n")
        self.add("correct.flac", "Song (Original Radio Edit)")
        self.write(report, self.stage()[0])
        subprocess.run(cmd + ["--apply"], check=True, capture_output=True)
        self.assertEqual(q.read_text(), "#EXTM3U\n")
        self.assertEqual(v.read_text(), "#EXTM3U\n/Music/song.mp3\n")
        self.assertEqual((ipod / "Playlists" / "Spotify - Example.m3u8").read_text(),
                         "#EXTM3U\n/Music/correct.flac\n/Music/song.mp3\n")
        self.assertTrue((ipod / "Music" / "song.mp3").exists())
        self.assertTrue((ipod / "Music" / "correct.flac").exists())


if __name__ == "__main__":
    unittest.main()
