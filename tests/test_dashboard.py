import csv
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import urlopen, Request
from urllib.error import HTTPError

SERVER = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(SERVER))
import modpod_actions as actions
spec = importlib.util.spec_from_file_location("gui", SERVER / "modpod-gui.py")
gui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gui)
T = "A" * 22
TRACK = ("EJ", "Track", T, 100, 1)


def write(path, fields, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as out:
        w = csv.writer(out)
        w.writerow(fields)
        w.writerow(row)


class DashboardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name).resolve()
        legacy = root / "Data/M4A-Pilot-50"
        file = legacy / T / "pilot.m4a"
        file.parent.mkdir(parents=True)
        file.write_bytes(b"0123456789")
        meta = ["LikeD", "1", "Track", "EJ", "Album"]
        write(root/"Sync/modpod-quality-details.csv", gui.FIELDS, meta+["Geen betrouwbare match", "", ""])
        write(root/"Data/MatchV2/Scheduled/modpod-v2-mb-comparison.csv",
              gui.FIELDS[:5]+["Override-key"], meta+["spotify:track:"+T])
        write(legacy/"controle.csv", gui.BATCH, [*TRACK,"Beluisteren | AAC 256.0 kbit/s | +0.0 s"])
        write(root/"Playlists/liked.csv", ["Track URI", "Artist Name(s)", "Track Name", "Album Name", "Track Duration (ms)"],
              ["spotify:track:"+T, "EJ", "Track", "Album", 100000])
        self.q = actions.Queue(root, gui.snapshot)
        self.file = self.q.file(T)

    def test_decisions(self):
        q = self.q
        q.action("approve", [T])
        self.assertEqual(actions.Queue(self.root, gui.snapshot).rows()[T]["decision"], "approved")
        with patch.object(actions, "import_copy") as copy:
            self.file.write_bytes(b"changed")
            q.run("import", [T], q.rows())
            copy.assert_not_called()
            self.assertIn("gewijzigd",q.rows()[T]["issue"])
        q.action("reject",[T])
        self.assertTrue(self.file.exists())
        with self.assertRaises(ValueError):
            q.action("import",[T])
        q.action("reset",[T])
        q.save(T,row={**q.rows()[T],"Controle":"Duur wijkt af"})
        with self.assertRaises(ValueError):
            q.action("approve",[T])

    def test_beets_skipped_and_verified(self):
        q = self.q
        q.action("approve",[T])
        for rel in ("Programs/Python/Python312/Scripts/beet.exe","Configs/beets-auto.yaml"):
            p=self.root/rel
            p.parent.mkdir(parents=True,exist_ok=True)
            p.touch()
        dest=self.root/"Library/Singles/EJ/Track.m4a"
        dest.parent.mkdir(parents=True)
        paths=str(dest).encode()+b"\n"
        with patch.dict(os.environ, LOCALAPPDATA=str(self.root)), patch.object(actions,"validate"), \
                patch.object(actions.subprocess,"check_output",return_value=paths), \
                patch.object(actions.subprocess,"run") as beet,patch.object(actions,"trigger") as trigger:
            q.run("import",[T],q.rows())
            self.assertFalse(q.rows()[T]["verified"])
            trigger.assert_not_called()
            self.assertIn("geen identieke",q.rows()[T]["issue"])
            beet.side_effect=lambda cmd,**kw: shutil.copyfile(cmd[-1],dest)
            q.run("import",[T],q.rows())
            self.assertEqual(q.rows()[T]["verified"],str(dest))
            trigger.assert_called_once()
            self.assertEqual(dest.read_bytes(),self.file.read_bytes())

    def test_retry_and_rate(self):
        q=self.q
        self.file.unlink()
        exe=self.root/"Tools/spotdl/Scripts/spotdl.exe"
        exe.parent.mkdir(parents=True)
        exe.touch()
        with patch.object(actions.pilot,"modpod_profile"),patch.object(actions.shutil,"which",return_value=True), \
                patch.object(actions.pilot,"fetch_aac", return_value="Lage bitrate") as fetch:
            self.assertIn("220",q.run("retry",[],q.rows()))
            fetch.assert_called_once()
            self.assertEqual(q.rows()[T]["Controle"],"Lage bitrate")
            q.action("reject",[T])
            q.run("retry",[],q.rows())
            fetch.assert_called_once()

    def more_tracks(self, n=65):
        ids = [str(i).zfill(22) for i in range(n)]
        all_rows = [
            (["Liked", "1", "Track", "EJ", "Album"], T, "Geen betrouwbare match"),
            (["Mix", "1", "Track", "EJ", "Album"], T, "UPGRADE"),
        ]
        for i, t in enumerate(ids, 2):
            all_rows.append((["Liked", str(i), "Track "+str(i), "EJ", "Album"], t,
                             "UPGRADE" if i % 2 else "Geen betrouwbare match"))
        for rel, fields, row_fn in [
            ("Sync/modpod-quality-details.csv", gui.FIELDS, lambda m,t,status: m+[status, "", ""]),
            ("Data/MatchV2/Scheduled/modpod-v2-mb-comparison.csv",gui.FIELDS[:5]+["Override-key"],lambda m,t,status: m+["spotify:track:"+t]),
            ("Playlists/liked.csv", ["Track URI", "Artist Name(s)", "Track Name", "Album Name", "Track Duration (ms)"],lambda m,t,status:["spotify:track:"+t,m[3],m[2],m[4],100000]),
        ]:
            with (self.root/rel).open("w",encoding="utf-8-sig",newline="") as f:
                w=csv.writer(f)
                w.writerow(fields)
                for m,t,status in all_rows:
                    w.writerow(row_fn(m,t,status))
        return ids

    def test_no_pilot_limit_and_persistence(self):
        q = self.q
        ids = self.more_tracks()
        rows, choices = q.current()
        self.assertEqual(len(choices),66)
        self.assertEqual(choices[T]["missing"],1)
        self.assertEqual(choices[T]["temporary"],1)
        self.assertEqual(set(choices[T]["playlists"]),{"Liked","Mix"})
        q.action("enqueue",ids+[T])
        self.assertEqual(len(q.rows()),66)
        self.assertEqual(q.rows()[T]["Controle"],"Beluisteren | AAC 256.0 kbit/s | +0.0 s")
        self.assertTrue(all(q.rows()[t]["Controle"]==actions.WAITING for t in ids))
        self.assertEqual(actions.Queue(self.root, gui.snapshot).rows().keys(),q.rows().keys())
        # Repeated adds never replace existing results or decisions.
        q.action("reject",[T])
        q.action("enqueue",[T])
        self.assertEqual(q.rows()[T]["decision"],"rejected")
        self.assertEqual(q.file(T),self.file)
        self.assertTrue(q.file(T).is_file())
        self.assertFalse((q.folder/T/"pilot.m4a").exists())

    def test_migration_of_approval(self):
        q = self.q
        q.path.unlink()
        (q.legacy_folder/"dashboard.json").write_text(json.dumps({T:{"decision":"approved","checksum":actions.digest(self.file)}}))
        migrated = actions.Queue(self.root, gui.snapshot)
        self.assertEqual(migrated.rows()[T]["decision"],"approved")
        # No longer dependent on the old CSV or the old decision file.
        (q.legacy_folder/"controle.csv").unlink()
        (q.legacy_folder/"dashboard.json").unlink()
        restored = actions.Queue(self.root, gui.snapshot)
        self.assertEqual(restored.rows()[T]["decision"],"approved")
        self.assertEqual(restored.file(T),self.file)

    def test_resume_explicit_selection_and_pause(self):
        q = self.q
        ids = self.more_tracks(3)
        q.action("enqueue",ids)
        exe=self.root/"Tools/spotdl/Scripts/spotdl.exe"
        exe.parent.mkdir(parents=True)
        exe.touch()
        def downloaded(*args):
            q.stop.set()
            return "Beluisteren | AAC 256.0 kbit/s"
        with patch.object(actions.pilot,"modpod_profile"),patch.object(actions.shutil,"which",return_value=True), \
                patch.object(actions.pilot,"fetch_aac",side_effect=downloaded) as fetch:
            q.run("resume",ids[:2],q.rows())
            fetch.assert_called_once()
            self.assertEqual(fetch.call_args.args[1],ids[0])
            self.assertEqual(q.rows()[ids[1]]["Controle"],actions.WAITING)
            self.assertEqual(q.rows()[ids[2]]["Controle"],actions.WAITING)
            self.assertTrue(q.rows()[T]["Controle"].startswith("Beluisteren"))

    def test_fail_closed_on_stale_snapshot_and_reliable_id(self):
        q = self.q
        ids = self.more_tracks(2)
        path=self.root/"Sync/modpod-quality-details.csv"
        text=path.read_text(encoding="utf-8-sig")
        path.write_text(text.replace("Mix,1,Track,EJ,Album,UPGRADE","Mix,1,Track,EJ,Album,OK"),encoding="utf-8-sig")
        self.assertNotIn(T,q.current()[1])
        with self.assertRaises(ValueError):
            q.action("enqueue",[T])
        path.write_text(text.replace("Mix,1,Track,EJ,Album","Mix,1,Other,EJ,Album"),encoding="utf-8-sig")
        self.assertFalse(q.current()[1])
        with self.assertRaises(ValueError):
            q.action("enqueue",[ids[0]])

    def test_bulk_decisions_are_all_or_nothing(self):
        q=self.q
        ids=self.more_tracks(1)
        q.action("enqueue",ids)
        with self.assertRaises(ValueError):
            q.action("approve",[T,*ids])
        self.assertFalse(q.rows()[T]["decision"])
        q.action("reject",[T,*ids])
        self.assertTrue(all(q.rows()[t]["decision"]=="rejected" for t in [T,*ids]))
        self.assertTrue(self.file.is_file())
        q.action("reset",[T,*ids])
        self.assertTrue(all(not q.rows()[t]["decision"] for t in [T,*ids]))

    def test_auto_import_and_continue_after_exception(self):
        q = self.q
        ids = self.more_tracks(3)
        q.action("enqueue", ids)
        exe = self.root / "Tools/spotdl/Scripts/spotdl.exe"
        exe.parent.mkdir(parents=True)
        exe.touch()
        q.action("reject", [ids[2]])
        def fetch(folder, track, *args):
            if track == ids[0]:
                return "Lage bitrate | AAC 128.0 kbit/s"
            audio = q.file(track)
            audio.parent.mkdir(parents=True)
            audio.write_bytes(b"fresh audio")
            return "Beluisteren | AAC 256.0 kbit/s | +0.0 s"
        def copy(root, file, row, checksum):
            self.assertEqual(actions.digest(file), checksum)
            return str(root / "Library" / (row["Spotify-ID"]+".m4a"))
        with patch.object(actions.shutil,"which",return_value=True), \
                patch.object(actions.pilot,"modpod_profile"), \
                patch.object(actions.pilot,"measure_aac",return_value="Beluisteren | AAC 256.0 kbit/s | +0.0 s"), \
                patch.object(actions.pilot,"fetch_aac",side_effect=fetch) as download, \
                patch.object(actions,"import_copy",side_effect=copy) as import_, \
                patch.object(actions,"trigger") as trigger:
            result = q.run("auto", [ids[0], T, ids[1], ids[2]], q.rows())
            self.assertIn("2 imports bevestigd",result)
            self.assertIn("1 uitzonderingen",result)
            self.assertEqual(download.call_count,2)
            self.assertEqual(import_.call_count,2)
            trigger.assert_called_once()
            self.assertIn("Lage bitrate",q.rows()[ids[0]]["issue"])
            self.assertEqual(q.rows()[ids[2]]["decision"],"rejected")
            self.assertEqual(q.rows()[T]["decision"],"imported")
            self.assertEqual(q.rows()[ids[1]]["decision"],"imported")
            q.run("auto", [], q.rows())
            self.assertEqual(download.call_count,2)
            self.assertEqual(import_.call_count,2)

    def test_automatic_enqueue_is_explicit_and_scoped(self):
        q = self.q
        ids = self.more_tracks(2)
        with patch.object(q,"start_worker") as start:
            q.action("enqueue_auto",ids)
            start.assert_called_once_with("auto",ids,{})
            self.assertEqual(q.rows()[ids[0]]["Controle"],actions.WAITING)
            q.action("enqueue_auto",ids)
            self.assertEqual(start.call_count,1)

    def test_auto_respects_changed_approval(self):
        q = self.q
        q.action("approve",[T])
        self.file.write_bytes(b"changed")
        with patch.object(actions.shutil,"which",return_value=True), \
                patch.object(actions,"import_copy") as import_, patch.object(actions,"trigger") as trigger:
            q.run("auto",[T],q.rows())
            import_.assert_not_called()
            trigger.assert_not_called()
            self.assertIn("gewijzigd",q.rows()[T]["issue"])

    def test_auto_skips_new_reliable_match(self):
        q = self.q
        path = self.root/"Sync/modpod-quality-details.csv"
        def measured(*args):
            path.write_text(path.read_text(encoding="utf-8-sig").replace("Geen betrouwbare match","OK"),encoding="utf-8-sig")
            return "Beluisteren | AAC 256.0 kbit/s"
        with patch.object(actions.shutil,"which",return_value=True), \
                patch.object(actions.pilot,"measure_aac",side_effect=measured), \
                patch.object(actions,"import_copy") as import_:
            self.assertIn("1 al gekoppeld",q.run("auto",[T],q.rows()))
            import_.assert_not_called()

    def test_http(self):
        server=gui.ThreadingHTTPServer(("127.0.0.1",0),gui.Handler)
        server.root=self.root
        server.queue=self.q
        server.token="testing"
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url=f"http://127.0.0.1:{server.server_port}"
        self.assertIn("testing",urlopen(url).read().decode())
        req=Request(url+"/audio/aac/"+T,headers={"Range":"bytes=2-5"})
        with urlopen(req) as f:
            self.assertEqual(f.status,206)
            self.assertEqual(f.read(),b"2345")
        req=Request(url+"/action",data=json.dumps(dict(action="approve",ids=[T])).encode(),
                    headers={"Content-Type":"application/json","Origin":url})
        with self.assertRaises(HTTPError) as err:
            urlopen(req)
        self.assertEqual(err.exception.code,403)
        req.add_header("X-ModPod","testing")
        self.assertEqual(urlopen(req).status,204)
        self.assertEqual(json.load(urlopen(url+"/data"))["batches"][0]["rows"][0]["decision"],"approved")
        with self.assertRaises(ValueError):
            self.q.file("../secrets")
