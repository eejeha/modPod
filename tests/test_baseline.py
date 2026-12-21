"""Synthetic regressions; no private music, services, credentials or hardware."""
import csv
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MATCHER = ROOT / "server" / "modpod-voortgang.py"
SYNC = ROOT / "macos" / "modpod-playlist-sync.py"


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


matcher = load(MATCHER)
sync = load(SYNC)


def make_csv(path, header, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.writer(fp)
        writer.writerow(header)
        writer.writerows(rows)


class MatcherTests(unittest.TestCase):
    def choose(self, wanted, items):
        index = defaultdict(list)
        for path, meta in items:
            for title in matcher.title_keys(meta[0]):
                index[title].append((Path(path), meta))
        return matcher.choose(wanted, index)[0]

    def test_exact_credit_and_unicode(self):
        track = ["Morning Light", "Björk-like Example", "Album", 240]
        path = self.choose(track, [("track.flac", ["Morning Light", "Bjork-like Example", "Album", 241])])
        self.assertEqual(path, Path("track.flac"))

    def test_exact_title_different_remix_rejected(self):
        self.assertIsNone(self.choose(["Morning Light (Studio Remix)", "Artist A", "Album", 240],
                                     [("track.flac", ["Morning Light (Other Remix)", "Artist A", "Album", 240])]))

    def test_wrong_duration_rejected(self):
        self.assertIsNone(self.choose(["Morning Light", "Artist A", "Album", 240],
                                     [("track.flac", ["Morning Light", "Artist A", "Album", 180])]))

    def test_original_mix_variant_accepted(self):
        self.assertEqual(self.choose(["Morning Light - Original Mix", "Artist A", "Album", 240],
                                     [("track.flac", ["Morning Light", "Artist A", "Album", 240])]),
                         Path("track.flac"))

    def test_credit_difference_requires_album(self):
        track = ["Morning Light", "Artist A;Artist B", "Album", 240]
        self.assertIsNone(self.choose(track, [("track.flac", ["Morning Light", "Artist A", "Other Album", 240])]))
        self.assertEqual(self.choose(track, [("track.flac", ["Morning Light", "Artist A", "Album", 240])]),
                         Path("track.flac"))

    def test_csv_external_only_and_emoji(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.assertEqual(matcher.load_playlists(directory), {})
            make_csv(directory / "Example_☀.csv",
                     ["Track Name", "Artist Name(s)", "Album Name", "Duration (ms)"],
                     [["Morning Light", "Artist A", "Album", "240000"]])
            self.assertEqual(matcher.load_playlists(directory),
                             {"Example ☀": [["Morning Light", "Artist A", "Album", 240.0]]})

    def test_report_and_audit_with_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            library, csv_dir, reports = (base / x for x in ("library", "csv", "reports"))
            for folder in (library, csv_dir, reports):
                folder.mkdir()
            audio = library / "sample.flac"
            audio.write_bytes(b"synthetic only")
            stat = audio.stat()
            cache = reports / "modpod-voortgang-cache.json"
            cache.write_text(json.dumps({str(audio): [[stat.st_size, stat.st_mtime_ns],
                                                       ["Morning Light", "Artist A", "Album", 240.0]]}))
            make_csv(csv_dir / "Example.csv",
                     ["Track Name", "Artist Name(s)", "Album Name", "Track Duration (ms)"],
                     [["Morning Light", "Artist A", "Album", "240000"],
                      ["Another Song", "Artist B", "Other Album", "300000"]])
            command = [sys.executable, str(MATCHER), "--library", str(library), "--csv-dir", str(csv_dir),
                       "--report-dir", str(reports), "--expected-playlists", "1", "--ffprobe", "not-used-with-cache"]
            subprocess.run(command, check=True, capture_output=True)
            detail = reports / "modpod-voortgang-details.csv"
            with detail.open(encoding="utf-8-sig") as file:
                rows = list(csv.DictReader(file))
            self.assertEqual([r["Status"] for r in rows], ["OK", "Geen betrouwbare match"])
            self.assertEqual(rows[0]["Bibliotheek-pad"], "sample.flac")
            audit = reports / "audit.csv"
            subprocess.run([sys.executable, str(ROOT / "server" / "modpod-match-audit.py"), "--cache", str(cache),
                            "--csv-dir", str(csv_dir), "--output", str(audit), "--expected-playlists", "1"],
                           check=True, capture_output=True)
            with audit.open(encoding="utf-8-sig") as file:
                self.assertEqual(len(list(csv.DictReader(file))), 1)
            previous = detail.read_bytes()
            result = subprocess.run(command[:-4] + ["--expected-playlists", "2", "--ffprobe", "not-used-with-cache"],
                                    capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(detail.read_bytes(), previous)


class SyncTests(unittest.TestCase):
    def test_paths_reject_traversal(self):
        for path in ["../bad.flac", "/bad.flac", "C:\\bad.flac", "a/../bad.flac", "sample.jpg"]:
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    sync.safe_rel(path)
        self.assertEqual(sync.safe_rel("Albums\\artist\\track.flac"), Path("Albums/artist/track.flac"))

    @unittest.skipIf(sys.platform == "darwin", "Mac requires real mounted volumes")
    def test_sync_coverage_counts_rows_not_unique_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            library, ipod = base / "library", base / "player"
            library.mkdir()
            (ipod / ".rockbox").mkdir(parents=True)
            (ipod / "Music").mkdir()
            (library / "sample.flac").write_bytes(b"selected audio")
            report = base / "details.csv"
            make_csv(report, ["Playlist", "Volgorde", "Titel", "Artiest", "Album", "Status", "Bibliotheek-pad"],
                     [["Example", 1, "Song", "Artist", "Album", "OK", "sample.flac"],
                      ["Example", 2, "Song", "Artist", "Album", "OK", "sample.flac"],
                      ["Example", 3, "Missing", "Artist", "Album", "Geen betrouwbare match", ""],
                      ["Second", 1, "Song", "Artist", "Album", "OK", "sample.flac"],
                      ["Empty", 1, "Other", "Artist", "Album", "Geen betrouwbare match", ""]])
            cmd = [sys.executable, str(SYNC), "--report", str(report), "--source", str(library), "--ipod", str(ipod),
                   "--expected-playlists", "3"]
            missing = base / "modpod-ontbrekende-tracks.csv"
            preview = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
            self.assertIn("TOTAAL (playlistregels): 3/5 (60.0%)", preview)
            self.assertFalse(missing.exists())
            out = subprocess.run(cmd + ["--apply"], check=True, capture_output=True, text=True).stdout
            self.assertIn("Example: 2/3 (66.7%)", out)
            self.assertIn("Second: 1/1 (100.0%)", out)
            self.assertIn("Empty: 0/1 (0.0%)", out)
            self.assertIn("TOTAAL (playlistregels): 3/5 (60.0%) | 2 zonder betrouwbare match", out)
            self.assertIn("Unieke audiobestanden op iPod voor deze playlists: 1", out)
            self.assertIn("Gekopieerd/geactualiseerd: 1 audio, 0 cover/lyrics-bestanden.", out)
            self.assertEqual((ipod / "Playlists" / "Spotify - Empty.m3u8").read_text(), "#EXTM3U\n")
            with missing.open(encoding="utf-8", newline="") as fp:
                rows = list(csv.DictReader(fp))
            self.assertEqual([(r["Playlist"], r["Titel"]) for r in rows], [("Example", "Missing"), ("Empty", "Other")])
            again = subprocess.run(cmd + ["--apply"], check=True, capture_output=True, text=True).stdout
            self.assertIn("Gekopieerd/geactualiseerd: 0 audio, 0 cover/lyrics-bestanden.", again)
            self.assertIn("TOTAAL (playlistregels): 3/5 (60.0%)", again)

    @unittest.skipIf(sys.platform == "darwin", "Mac requires real mounted volumes")
    def test_sync_preview_and_optional_prune(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            library, ipod = base / "library", base / "player"
            library.mkdir()
            ipod.mkdir()
            (ipod / ".rockbox").mkdir()
            (ipod / "Music").mkdir()
            (library / "sample.flac").write_bytes(b"selected audio")
            (library / "sample.jpg").write_bytes(b"synthetic art")
            (library / "other.flac").write_bytes(b"not selected")
            extra = ipod / "Music" / "extra.flac"
            extra.write_bytes(b"extra audio")
            report = base / "details.csv"
            make_csv(report, ["Playlist", "Volgorde", "Status", "Bibliotheek-pad"],
                     [["Example", 1, "OK", "sample.flac"], ["Example", 2, "OK", "sample.flac"]])
            cmd = [sys.executable, str(SYNC), "--report", str(report), "--source", str(library), "--ipod", str(ipod),
                   "--expected-playlists", "1"]
            subprocess.run(cmd, check=True, capture_output=True)
            self.assertFalse((ipod / "Music" / "sample.flac").exists())
            subprocess.run(cmd + ["--apply"], check=True, capture_output=True)
            self.assertEqual((ipod / "Music" / "sample.flac").read_bytes(), b"selected audio")
            self.assertTrue((ipod / "Music" / "sample.jpg").exists())
            self.assertFalse((ipod / "Music" / "other.flac").exists())
            self.assertTrue(extra.exists())
            self.assertEqual((ipod / "Playlists" / "Spotify - Example.m3u8").read_text(),
                             "#EXTM3U\n/Music/sample.flac\n/Music/sample.flac\n")
            subprocess.run(cmd + ["--apply", "--prune"], check=True, capture_output=True)
            self.assertFalse(extra.exists())
            self.assertTrue((library / "other.flac").exists())


if __name__ == "__main__":
    unittest.main()
