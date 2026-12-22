import csv
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


@unittest.skipIf(sys.platform == "darwin", "Requires synthetic volumes")
class ReplacementTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.ipod = base / "pod"
        self.src = base / "source"
        self.src.mkdir()
        (self.ipod / ".rockbox").mkdir(parents=True)
        music = self.ipod / "Music"
        music.mkdir()
        self.old = music / "old song.opus"
        self.new = music / "new.flac"
        self.other = music / "other.mp3"
        self.apple = music / "._other.mp3"
        for path in (self.old, self.other, self.apple, self.src / self.old.name):
            path.write_bytes(b"old")
        (self.src / self.new.name).write_bytes(b"fLaC-test")
        report = base / "details.csv"
        with report.open("w", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(["Playlist", "Volgorde", "Status", "Bibliotheek-pad", "Kwaliteitsstatus",
                             "Kwaliteitsreden", "Oorspronkelijk audiopad", "Kwaliteitscodec"])
            for index in (1, 2):
                writer.writerow(["Test", index, "OK", self.new.name, "LOSSLESS_FORMAT",
                                 "FLAC-codec + gedeelde MusicBrainz Recording ID + versie + speelduur binnen 2 s",
                                 self.old.name, "flac (ffprobe)"])
        self.cmd = [sys.executable, str(Path(__file__).resolve().parents[1] / "macos/modpod-playlist-sync.py"),
                    "--source", str(self.src), "--report", str(report), "--ipod", str(self.ipod),
                    "--include-upgrades", "--expected-playlists", "1"]

    def sync(self, *args):
        return subprocess.run(self.cmd + list(args), capture_output=True, text=True, check=True).stdout

    def test_preview_apply_repeat(self):
        self.assertIn("Mogelijk op te ruimen: 1", self.sync())
        self.assertTrue(self.old.exists())
        self.assertFalse(self.new.exists())
        self.sync("--apply", "--keep-replaced")
        self.assertTrue(self.old.exists())
        self.assertIn("Verwijderd: 1", self.sync("--apply"))
        self.assertFalse(self.old.exists())
        self.assertEqual(self.new.read_bytes(), b"fLaC-test")
        self.assertEqual((self.src / self.old.name).read_bytes(), b"old")
        self.assertTrue(self.other.exists() and self.apple.exists())
        self.assertIn("Oude versies buiten selectie: 0", self.sync("--apply"))
        self.assertEqual((self.ipod.parent / "modpod-extra-audio.txt").read_text(), "other.mp3\n")

    def test_manual_playlist(self):
        (self.ipod / "custom.M3U").write_text("Music/OLD%20song.opus")
        self.assertIn("nog in playlist", self.sync("--apply"))
        self.assertTrue(self.old.exists())

    def test_unreadable_playlist(self):
        (self.ipod / "manual.m3u8").write_bytes(b"\xff")
        self.assertIn("overgeslagen", self.sync("--apply"))
        self.assertTrue(self.old.exists())

    def test_corrupt_same_size(self):
        self.new.write_bytes(b"fLaC-fail")
        stamp = (self.src / self.new.name).stat().st_mtime
        os.utime(self.new, (stamp, stamp))
        self.assertIn("FLAC-verificatie mislukt", self.sync("--apply"))
        self.assertTrue(self.old.exists())

    def test_failed_transfer(self):
        self.new.mkdir()
        with self.assertRaises(subprocess.CalledProcessError):
            self.sync("--apply")
        self.assertTrue(self.old.exists())

    def test_local_edit(self):
        self.old.write_bytes(b"edited")
        self.assertIn("wijkt af", self.sync("--apply"))
        self.assertTrue(self.old.exists())
