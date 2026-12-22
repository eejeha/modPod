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
        self.q = actions.Queue(root, gui.snapshot)
        self.file = self.q.file(T)
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(b"0123456789")
        meta = ["LikeD", "1", "Track", "EJ", "Album"]
        write(root/"Sync/modpod-quality-details.csv", gui.FIELDS, meta+["Geen betrouwbare match", "", ""])
        write(root/"Data/MatchV2/Scheduled/modpod-v2-mb-comparison.csv",
              gui.FIELDS[:5]+["Override-key"], meta+["spotify:track:"+T])
        write(self.q.folder/"controle.csv", gui.BATCH, [*TRACK,"Beluisteren | AAC 256.0 kbit/s | +0.0 s"])
        self.planner = patch.object(actions.pilot, "plan", return_value=[TRACK])
        self.planner.start()
        self.addCleanup(self.planner.stop)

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
