"""Persistent production download queue. Preserves legacy pilot audio and decisions."""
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
PREMIUM = "Wachtrij"
WAITING = "Wacht op download"
MAX_SELECTION = 5000
KEY = "Spotify-ID"


def download_catalog(root, matched):
    """Eligible Spotify IDs in the published snapshot, with duration from exports."""
    candidates = {}
    for uri, refs in matched.items():
        match = re.fullmatch(r"spotify:track:([a-zA-Z0-9]{22})", uri)
        if not match or any(r["Status"] == "OK" for r in refs):
            continue
        keys = {pilot.meta(r["Artiest"], r["Titel"], r["Album"]) for r in refs}
        if len(keys) != 1:
            continue
        key, = keys
        if not all(key):
            continue
        first = refs[0]
        candidates[uri] = (key, first, refs)
    durations = {}
    for path in (root / "Playlists").glob("*.csv"):
        if path.name.startswith(".") or path.name.casefold().startswith("modpod-"):
            continue
        for row in pilot.rows(path):
            uri = row.get("Track URI")
            if uri not in candidates:
                continue
            key, _, _ = candidates[uri]
            actual = pilot.meta(row["Artist Name(s)"], row["Track Name"], row["Album Name"])
            if key != actual:
                # Any inconsistent export metadata for this ID disqualifies it.
                durations.setdefault(uri, set()).add(None)
                continue
            value = row.get("Track Duration (ms)") or row.get("Duration (ms)")
            try:
                duration = int(value)
                if duration <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                duration = None
            durations.setdefault(uri, set()).add(duration)
    result = {}
    for uri, (key, first, refs) in candidates.items():
        times = durations.get(uri, set())
        if len(times) != 1 or None in times:
            continue
        track = uri.rsplit(":", 1)[1]
        result[track] = {KEY: track, "Artiest": first["Artiest"], "Titel": first["Titel"],
                         "Album": first["Album"], "Duur": str(next(iter(times)) / 1000),
                         "Regels": str(len(refs)), "Controle": WAITING,
                         "missing": sum(r["Status"] == "Geen betrouwbare match" for r in refs),
                         "temporary": sum(r["Status"] == "UPGRADE" for r in refs),
                         "playlists": sorted({r["Playlist"] for r in refs})}
    return result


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
    if (not lead or compact(re.split("[,;]", tags["artist"])[0]) != lead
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
        validate(file, row)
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
        self.legacy_folder = self.root / "Data/M4A-Pilot-50"
        self.folder = self.root / "Data/Downloads"
        self.path = self.folder / "queue.json"
        self.lock = threading.RLock()
        self.stop = threading.Event()
        previous = self.legacy_folder / "dashboard.json"
        source = self.path if self.path.exists() else previous
        self.state = json.loads(source.read_text(encoding="utf-8")) if source.exists() else {}
        if not isinstance(self.state, dict) or any(
                not ID.fullmatch(track) or not isinstance(info, dict)
                for track, info in self.state.items()):
            raise ValueError("Ongeldig opgeslagen wachtrijbestand")
        self.job = dict(busy=False, text="", done=0, total=0)
        if not self.path.exists():
            history = {}
            fields = ("Artiest", "Titel", KEY, "Duur", "Regels", "Controle")
            for name in ("test.csv", "controle.csv"):
                path = self.legacy_folder / name
                if not path.is_file():
                    continue
                for row in pilot.rows(path):
                    track = row.get(KEY) or ""
                    if ID.fullmatch(track) and all(row.get(k) for k in fields):
                        history[track] = {k: row[k] for k in fields}
            for track, row in history.items():
                self.state.setdefault(track, {}).setdefault("row", row)
            if self.state:
                self.save_many({})


    def save_many(self, updates):
        with self.lock:
            state = {track: dict(info) for track, info in self.state.items()}
            for track, info in updates.items():
                state.setdefault(track, {}).update(info)
            self.folder.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", dir=self.folder, encoding="utf-8", delete=False) as out:
                json.dump(state, out, ensure_ascii=False)
                temp = Path(out.name)
            try:
                os.replace(temp, self.path)
            finally:
                temp.unlink(missing_ok=True)
            self.state = state

    def save(self, track, **updates):
        self.save_many({track: updates})

    def file(self, track, kind="aac"):
        if not ID.fullmatch(track):
            raise ValueError("Ongeldig nummer")
        if kind == "aac":
            p = self.folder / track / "pilot.m4a"
            legacy = self.legacy_folder / track / "pilot.m4a"
            if not p.exists() and legacy.is_file():
                p = legacy
        elif kind == "mp3":
            p = self.root / "Data/MP3-Pilot" / track / "pilot.mp3"
        else:
            raise ValueError("Ongeldig audioformaat")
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

    def current(self):
        data = self.snapshot(self.root, self)
        rows = {r[KEY]: r for b in data["batches"] if b["name"] == PREMIUM for r in b["rows"]}
        return rows, data.get("choices", {})

    def rows(self):
        return self.current()[0]

    def action(self, action, ids):
        if (not isinstance(ids, list) or len(ids) > MAX_SELECTION
                or any(not isinstance(t, str) or not ID.fullmatch(t) for t in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("Ongeldige selectie")
        with self.lock:
            if action == "pause":
                self.stop.set()
                return
            if self.job["busy"]:
                raise ValueError("Er loopt al een opdracht")
            rows, choices = self.current()
            if action in ("enqueue", "enqueue_auto"):
                if not ids or any(t not in choices for t in ids):
                    raise ValueError("Selectie niet meer beschikbaar. Vernieuw het playlistrapport.")
                updates = {t: {"row": choices[t].copy(), "decision": "", "issue": ""}
                           for t in ids if t not in rows}
                if updates:
                    self.save_many(updates)
                self.job.update(text=f"{len(updates)} nummers toegevoegd · {len(ids)-len(updates)} stonden al in de wachtrij",
                                done=0, total=0)
                if action == "enqueue_auto" and updates:
                    self.start_worker("auto", list(updates), {})
                return
            if any(t not in rows for t in ids):
                raise ValueError("Selectie gewijzigd. Vernieuw het overzicht.")
            if action in ("approve", "reject", "reset"):
                if not ids:
                    raise ValueError("Selecteer nummers")
                updates = {}
                for t in ids:
                    r = rows[t]
                    if r.get("verified"):
                        raise ValueError("Selectie bevat een reeds geïmporteerd nummer")
                    checksum = ""
                    if action == "approve":
                        if (t not in choices or not r.get("audio") or not r["Controle"].startswith("Beluisteren")
                                or not r.get("total") or r["exact"] or r.get("decision") == "rejected"):
                            raise ValueError("Selectie bevat een nummer dat nog niet kan worden goedgekeurd")
                        checksum = digest(self.file(t))
                    updates[t] = dict(decision={"approve":"approved","reject":"rejected","reset":""}[action],
                                      checksum=checksum, issue="")
                self.save_many(updates)
                return
            if action not in ("resume", "retry", "import", "report", "auto", "auto_retry"):
                raise ValueError("Onbekende actie")
            if action == "import" and (not ids or any(t not in choices or rows[t].get("decision") != "approved" for t in ids)):
                raise ValueError("Kies goedgekeurde, nog ontbrekende nummers")
            self.start_worker(action, ids, rows)

    def start_worker(self, action, ids, rows):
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
        if action in ("auto", "auto_retry"):
            return self.run_auto(ids, retry=action == "auto_retry")
        if action == "report":
            try:
                trigger()
            except subprocess.CalledProcessError as e:
                if e.returncode == 2:
                    return "Rapporttaak loopt al. Controleer straks de rapporttijd."
                raise
            return "Rapporttaak gestart. Het dashboard ververst automatisch."
        importing = action == "import"
        current_rows, choices = self.current()
        rows = current_rows
        if importing:
            work = ids
        else:
            exe = self.root / "Tools/spotdl/Scripts/spotdl.exe"
            if not exe.is_file() or not shutil.which("ffprobe"):
                raise ValueError("spotDL of ffprobe ontbreekt")
            profile = pilot.modpod_profile()
            work = [t for t in (ids or list(rows)) if t in choices and t in rows
                    and not rows[t].get("decision") and not rows[t].get("verified")
                    and (rows[t]["Controle"] == WAITING if action == "resume" else
                         rows[t]["Controle"] != WAITING and not rows[t].get("audio"))]
        if not work:
            return "Geen passende nummers in deze selectie. Voeg nummers toe of kies een andere status."
        start = time.monotonic()
        success = 0
        self.job["total"] = len(work)
        for i, t in enumerate(work):
            if self.stop.is_set():
                break
            self.job["text"] = ("Importeren · " if importing else "Downloaden · ") + (rows[t]["Titel"] if importing else choices[t]["Titel"])
            file = self.file(t)
            if importing:
                r = rows[t]
                try:
                    if t not in choices or not r.get("total") or r.get("exact"):
                        raise ValueError("Controleer het actuele playlistrapport")
                    artist, title, seconds = choices[t]["Artiest"], choices[t]["Titel"], float(choices[t]["Duur"])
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
                choice = choices[t]
                seconds = float(choice["Duur"])
                try:
                    status = pilot.measure_aac(file, seconds) if file.is_file() else pilot.fetch_aac(self.folder, t, seconds, exe, profile)
                except (OSError, KeyError, ValueError, subprocess.SubprocessError) as e:
                    status = "Downloadfout · " + type(e).__name__
                self.save(t, row={**choice, "Controle":status})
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


    def run_auto(self, ids, retry=False):
        """Download and import screened tracks; isolate individual exceptions."""
        rows, choices = self.current()
        work = []
        for t in ids or list(rows):
            r = rows.get(t, {})
            if t not in choices or not r or r.get("verified") or r.get("decision") == "rejected":
                continue
            if retry:
                if r.get("issue") or (r["Controle"] != WAITING and not r.get("audio")):
                    work.append(t)
            elif not r.get("issue") and (r["Controle"] == WAITING or
                    r["Controle"].startswith("Beluisteren") or r.get("decision") == "approved"):
                work.append(t)
        if not work:
            return "Geen automatisch te verwerken nummers in deze selectie."
        self.job["total"] = len(work)
        start = time.monotonic()
        imported = exceptions = skipped = 0
        exe = self.root / "Tools/spotdl/Scripts/spotdl.exe"
        profile = None
        try:
            if not shutil.which("ffprobe") or not shutil.which("ffmpeg"):
                raise ValueError("ffprobe of ffmpeg ontbreekt")
            if any(not self.file(t).is_file() for t in work):
                if not exe.is_file():
                    raise ValueError("spotDL ontbreekt")
                profile = pilot.modpod_profile()
            for i, t in enumerate(work):
                if self.stop.is_set():
                    break
                r = rows[t]
                choice = choices[t]
                phase = "Controle"
                try:
                    self.job["text"] = "Controleren · " + choice["Titel"]
                    file = self.file(t)
                    if r.get("decision") == "approved" and (not file.is_file() or
                            digest(file) != self.state[t].get("checksum")):
                        raise ValueError("Bestand gewijzigd sinds goedkeuring")
                    if not file.is_file():
                        phase = "Download"
                        self.job["text"] = "Downloaden · " + choice["Titel"]
                        status = pilot.fetch_aac(self.folder, t, float(choice["Duur"]), exe, profile)
                        file = self.file(t)
                    else:
                        status = pilot.measure_aac(file, float(choice["Duur"]))
                    self.save(t, row={**choice, "Controle": status}, issue="")
                    if not status.startswith("Beluisteren") or not file.is_file():
                        raise ValueError(status)
                    phase = "Controle"
                    # Re-read published data after download. A new reliable match
                    # or changed export must never be overridden.
                    current_rows, current_choices = self.current()
                    current = current_choices.get(t)
                    if current is None:
                        if current_rows.get(t, {}).get("exact"):
                            self.save(t, issue="", decision="")
                            skipped += 1
                            continue
                        raise ValueError("Actueel playlistrapport niet beschikbaar voor dit nummer")
                    if (pilot.meta(current["Artiest"], current["Titel"], current["Album"]), float(current["Duur"])) != (
                            pilot.meta(choice["Artiest"], choice["Titel"], choice["Album"]), float(choice["Duur"])):
                        raise ValueError("Metadata gewijzigd. Controleer de selectie.")
                    checksum = digest(file)
                    if r.get("decision") == "approved" and checksum != self.state[t].get("checksum"):
                        raise ValueError("Bestand gewijzigd sinds goedkeuring")
                    phase = "Import"
                    self.job["text"] = "Importeren · " + choice["Titel"]
                    # import_copy validates codec, bitrate, duration, tags and
                    # full decoding on the copy, then verifies identical bytes in Beets.
                    found = import_copy(self.root, file, current, checksum)
                    self.save(t, verified=found, decision="imported", checksum=checksum, issue="")
                    imported += 1
                except (KeyError, ValueError, OSError, subprocess.SubprocessError) as e:
                    self.save(t, issue=phase + " · " + (str(e) if isinstance(e, ValueError) else type(e).__name__))
                    exceptions += 1
                finally:
                    elapsed = time.monotonic() - start
                    self.job.update(done=i+1, eta=round(elapsed*(len(work)-i-1)/(i+1)),
                                    speed=round((i+1)*60/max(.1,elapsed),1))
        finally:
            # Even a pause or unexpected error must publish completed imports.
            if imported:
                try:
                    trigger()
                    report = " · Rapporttaak gestart"
                except (OSError, subprocess.SubprocessError):
                    report = " · Rapport volgt via geplande taak"
            else:
                report = ""
        return (("Gepauzeerd · " if self.stop.is_set() else "") +
                f"{imported} imports bevestigd · {exceptions} uitzonderingen · {skipped} al gekoppeld" + report)
