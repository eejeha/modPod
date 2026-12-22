"""Local Premium queue. Never modifies the CLI manifests or Sockseek intake."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata

spec = importlib.util.spec_from_file_location("pilot", Path(__file__).with_name("modpod-mp3-pilot.py"))
pilot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pilot)
ID = re.compile("[a-zA-Z0-9]{22}")
PREMIUM = "Premium · 50"
KEY = "Spotify-ID"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def compact(value):
    return "".join(c for c in unicodedata.normalize("NFC", value.casefold()) if c.isalnum())


def validate(file, row):
    duration = float(row["Duur"])
    status = pilot.measure_aac(file, duration)
    if not status.startswith("Beluisteren"):
        raise ValueError(status)
    metadata = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
        "format_tags=artist,title", "-of", "json", str(file)], timeout=30)
    tags = {k.lower(): v for k, v in json.loads(metadata)["format"]["tags"].items()}
    lead = compact(re.split("[,;]", row["Artiest"])[0])
    if (not lead or not compact(tags["artist"]).startswith(lead)
            or not compact(row["Titel"]) or compact(tags["title"]) != compact(row["Titel"])):
        raise ValueError("Controleer artiest en titel in de tags")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(file),
                    "-map", "0:a:0", "-f", "null", "-"], timeout=180, check=True, stderr=subprocess.DEVNULL)


def verify(cmd, library, file, checksum):
    paths = subprocess.check_output(cmd + ["ls", "-p"], timeout=90, env={**os.environ, "PYTHONUTF8": "1"})
    for line in paths.decode("utf-8-sig").splitlines():
        p = Path(line)
        if (p.is_absolute() and p.suffix.lower() == ".m4a" and p.resolve().is_relative_to(library.resolve())
                and p.is_file() and p.stat().st_size == file.stat().st_size and digest(p) == checksum):
            return str(p)
    return ""


def import_copy(root, file, row, checksum):
    beet = Path(os.environ["LOCALAPPDATA"]) / "Programs/Python/Python312/Scripts/beet.exe"
    config = root / "Configs/beets-auto.yaml"
    if not beet.is_file() or not config.is_file():
        raise ValueError("Beets of beets-auto.yaml ontbreekt")
    cmd = [str(beet), "-c", str(config)]
    library = root / "Library"
    found = verify(cmd, library, file, checksum)
    if found:
        return found
    with tempfile.TemporaryDirectory(dir=file.parent) as temp:
        copy = Path(temp) / "pilot.m4a"
        shutil.copyfile(file, copy)
        if digest(copy) != checksum:
            raise ValueError("Bestand gewijzigd sinds goedkeuring")
        validate(copy, row)
        subprocess.run(cmd + ["import", "-s", "-A", "-W", "-q", "-c", "-M", str(copy)],
                       check=True, timeout=180, capture_output=True)
    found = verify(cmd, library, file, checksum)
    if not found:
        raise ValueError("Beets heeft geen identieke bibliotheekkopie bevestigd. Controleer duplicaten.")
    return found


def trigger():
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
        "$ErrorActionPreference='Stop'; $t=Get-ScheduledTask -TaskName 'modPod-Voortgang'; "
        "if ($t.State -eq 'Running') {exit 2}; Start-ScheduledTask -InputObject $t"],
        timeout=30, check=True, capture_output=True)


class Queue:
    def __init__(self, root, snapshot):
        self.root, self.snapshot = root.resolve(), snapshot
        self.folder = self.root / "Data/M4A-Pilot-50"
        self.path = self.folder / "dashboard.json"
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.state = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.job = dict(busy=False, text="", done=0, total=0)

    def save(self, track, **updates):
        with self.lock:
            self.state.setdefault(track, {}).update(updates)
            self.folder.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", dir=self.folder, encoding="utf-8", delete=False) as out:
                json.dump(self.state, out, ensure_ascii=False)
            os.replace(out.name, self.path)

    def file(self, track, kind="aac"):
        if not ID.fullmatch(track):
            raise ValueError("Ongeldig nummer")
        p = (self.folder / track / "pilot.m4a" if kind == "aac" else
             self.root / "Data/MP3-Pilot" / track / "pilot.mp3")
        if p.resolve() != p:
            raise ValueError("Onverwachte mapkoppeling")
        return p

    def decorate(self, data):
        with self.lock:
            batches = data["batches"]
            item = next((b for b in batches if b["name"] == PREMIUM), None)
            if not item:
                item = dict(name=PREMIUM, rows=[], stamp="")
                batches.insert(0, item)
            index = {r[KEY]: r for r in item["rows"]}
            for track, info in self.state.items():
                if "row" in info:
                    index[track] = info["row"].copy()
            item["rows"] = list(index.values())
            if self.path.exists():
                item["stamp"] = time.strftime("%d-%m-%Y %H:%M:%S", time.localtime(self.path.stat().st_mtime))
            for batch in batches:
                for r in batch["rows"]:
                    t = r[KEY]
                    if not ID.fullmatch(t):
                        continue
                    kind = "mp3" if batch["name"].startswith("MP3") else "aac"
                    try:
                        if self.file(t, kind).is_file():
                            r["audio"] = kind
                    except (ValueError, OSError):
                        pass
                    if batch is item:
                        info = self.state.get(t, {})
                        r.update(decision=info.get("decision", ""), issue=info.get("issue", ""),
                                 verified=info.get("verified", ""))
            data["job"] = self.job.copy()

    def rows(self):
        data = self.snapshot(self.root, self)
        return {r[KEY]: r for b in data["batches"] if b["name"] == PREMIUM for r in b["rows"]}

    def action(self, action, ids):
        if not isinstance(ids, list) or len(ids) > 50 or any(not isinstance(t, str) or not ID.fullmatch(t) for t in ids):
            raise ValueError("Ongeldige selectie")
        with self.lock:
            if action == "pause":
                self.stop.set()
                return
            if self.job["busy"]:
                raise ValueError("Er loopt al een opdracht")
            rows = self.rows()
            if any(t not in rows for t in ids) or len(set(ids)) != len(ids):
                raise ValueError("Selectie gewijzigd. Vernieuw het overzicht.")
            if action in ("approve", "reject", "reset"):
                if len(ids) != 1:
                    raise ValueError("Kies één nummer")
                t, = ids
                r = rows[t]
                if r.get("verified"):
                    raise ValueError("Reeds geïmporteerd")
                checksum = ""
                if action == "approve":
                    if (not r.get("audio") or not r["Controle"].startswith("Beluisteren")
                            or not r.get("total") or r["exact"]):
                        raise ValueError("Geen ongekoppeld nummer binnen de kwaliteitsgrenzen")
                    checksum = digest(self.file(t))
                self.save(t, decision={"approve":"approved","reject":"rejected","reset":""}[action],
                          checksum=checksum, issue="")
                return
            if action not in ("resume", "retry", "import", "report"):
                raise ValueError("Onbekende actie")
            if action == "import" and (not ids or any(rows[t].get("decision") != "approved" for t in ids)):
                raise ValueError("Kies goedgekeurde nummers")
            self.stop.clear()
            self.job = dict(busy=True, text="Voorbereiden…", done=0, total=0)
            threading.Thread(target=self.worker, args=(action, ids, rows), daemon=False).start()

    def worker(self, action, ids, rows):
        try:
            message = self.run(action, ids, rows)
        except (SystemExit, Exception) as e:
            message = str(e) if isinstance(e, (SystemExit, ValueError, FileNotFoundError)) else f"Opdracht mislukt ({type(e).__name__})"
        with self.lock:
            self.job.update(busy=False, text=message)

    def run(self, action, ids, rows):
        if action == "report":
            try:
                trigger()
            except subprocess.CalledProcessError as e:
                if e.returncode == 2:
                    return "Rapporttaak loopt al. Controleer straks de rapporttijd."
                raise
            return "Rapporttaak gestart. Het dashboard ververst automatisch."
        importing = action == "import"
        choices = {x[2]: x for x in pilot.plan(self.root, extended=True)}
        if importing:
            work = ids
        else:
            exe = self.root / "Tools/spotdl/Scripts/spotdl.exe"
            if not exe.is_file() or not shutil.which("ffprobe"):
                raise ValueError("spotDL of ffprobe ontbreekt")
            profile = pilot.modpod_profile()
            if action == "resume":
                original = self.root / "Data/MP3-Pilot-50"
                original.mkdir(exist_ok=True, parents=True)
                work = [x[2] for x in pilot.next_batch(self.root, original, True) if x[2] not in rows]
            else:
                work = [t for t in (ids or list(rows)) if t in choices and not rows[t].get("audio")]
            work = [t for t in work if t in choices and not rows.get(t, {}).get("decision")]
        if not work:
            return "Geen nieuwe kandidaten. Gebruik Opnieuw voor eerdere downloadfouten."
        start = time.monotonic()
        success = 0
        self.job["total"] = len(work)
        for i, t in enumerate(work):
            if self.stop.is_set():
                break
            self.job["text"] = ("Importeren · " if importing else "Downloaden · ") + (rows[t]["Titel"] if importing else choices[t][1])
            file = self.file(t)
            if importing:
                r = rows[t]
                try:
                    if t not in choices or not r.get("total") or r.get("exact"):
                        raise ValueError("Controleer het actuele playlistrapport")
                    artist, title, _, seconds, _ = choices[t]
                    if (compact(artist), compact(title), seconds) != (compact(r["Artiest"]), compact(r["Titel"]), float(r["Duur"])):
                        raise ValueError("Metadata gewijzigd. Controleer de selectie.")
                    checksum = self.state[t]["checksum"]
                    if not checksum or digest(file) != checksum:
                        raise ValueError("Opnieuw beoordelen. Bestand gewijzigd.")
                    found = import_copy(self.root, file, r, checksum)
                    self.save(t, verified=found, decision="imported", issue="")
                    success += 1
                except (KeyError, ValueError, OSError, subprocess.SubprocessError) as e:
                    self.save(t, issue=str(e) if isinstance(e, ValueError) else f"Import niet bevestigd ({type(e).__name__})")
            else:
                artist, title, _, seconds, n = choices[t]
                try:
                    status = pilot.fetch_aac(self.folder, t, seconds, exe, profile)
                except (OSError, KeyError, ValueError, subprocess.SubprocessError) as e:
                    status = "Downloadfout · " + type(e).__name__
                self.save(t, row={"Artiest":artist, "Titel":title, KEY:t, "Duur":str(seconds),
                                  "Regels":str(n), "Controle":status})
                success += int(status.startswith("Beluisteren"))
            elapsed = time.monotonic() - start
            self.job.update(done=i+1, eta=round(elapsed*(len(work)-i-1)/(i+1)), speed=round((i+1)*60/max(.1,elapsed),1))
            if not importing and status.startswith("Lage bitrate"):
                return "Gepauzeerd onder 220 kbit/s. Controleer Premium."
        result = ("Gepauzeerd · " if self.stop.is_set() else "") + f"{success} van {self.job['done']} " + ("imports bevestigd" if importing else "klaar voor beoordeling")
        if importing and success:
            try:
                trigger()
                result += " · Rapporttaak gestart"
            except (OSError, subprocess.SubprocessError):
                result += " · Start de rapporttaak later opnieuw"
        return result
