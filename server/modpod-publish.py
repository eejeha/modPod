"""Run after the legacy task. Preview by default, publish one validated CSV with --publish."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime

SERVER = Path(__file__).resolve().parent


def digest(path):
    return hashlib.sha256(path.read_bytes()).digest()


def replace(source, target):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
        temp = Path(f.name)
    try:
        shutil.copyfile(source, temp)
        if digest(temp) != digest(source):
            raise ValueError("Kopiecontrole mislukt")
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def run(args):
    home = args.home.resolve()
    live, lib, playlists = home/"Sync", home/"Library", home/"Playlists"
    base = home/"Data"/"MatchV2"
    work = base/"Scheduled"
    work.mkdir(parents=True, exist_ok=True)
    if work.resolve().is_relative_to(lib.resolve()) or live.resolve().is_relative_to(lib.resolve()):
        raise ValueError("Ongeldige rapportmap")
    details = live/"modpod-voortgang-details.csv"
    cache = live/"modpod-voortgang-cache.json"
    legacy = home/"Configs"/"modpod-voortgang.py"
    target = live/"modpod-quality-details.csv"
    if not Path(args.ffprobe).is_file():
        raise ValueError("ffprobe ontbreekt")
    lock = (work/"publish.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        def snapshot():
            return {p: digest(p) for p in (details, cache, legacy, *playlists.glob("*.csv"))}
        before = snapshot()
        if args.publish and any(time.time()-p.stat().st_mtime > 1800 for p in (details, cache)):
            raise ValueError("Voortgangsrapport of cache ouder dan 30 minuten. Start de volledige taak opnieuw.")
        for name in ("modpod-v2-cache.json", "modpod-mb-isrc-cache.json"):
            if (base/name).is_file() and (name.startswith("modpod-mb") or not (work/name).exists()):
                replace(base/name, work/name)
        audit = work/"audit.csv"
        comparison = work/"modpod-v2-mb-comparison.csv"
        hybrid = work/"Hybrid"/"modpod-hybrid-details.csv"
        upgrade = work/"Upgrade"/"modpod-upgrade-details.csv"
        result = work/"Quality"/target.name
        jobs = [
            ("modpod-match-audit.py", audit, "--matcher", legacy, "--cache", cache, "--csv-dir", playlists, "--output", audit),
            ("modpod-voortgang-v2.py", comparison, "--library", lib, "--csv-dir", playlists, "--report-dir", work,
             "--mb-resolve", "--mb-limit", "0", "--ffprobe", args.ffprobe),
            ("modpod-hybrid.py", hybrid, "--live", details, "--comparison", comparison, "--library", lib, "--include-metadata-matches"),
            ("modpod-upgrade.py", upgrade, "--hybrid", hybrid, "--audit", audit, "--cache", work/"modpod-v2-cache.json",
             "--library", lib, "--report-dir", upgrade.parent),
            ("modpod-quality.py", result, "--report", upgrade, "--cache", work/"modpod-v2-cache.json",
             "--library", lib, "--report-dir", result.parent, "--ffprobe", args.ffprobe)]
        with (work/"latest.log").open("w", encoding="utf-8") as log:
            print(datetime.now().isoformat(), file=log)
            for script, output, *params in jobs:
                print(script, flush=True)
                output.unlink(missing_ok=True)
                print(script, file=log, flush=True)
                proc = subprocess.run([sys.executable, "-X", "utf8", SERVER/script, *params,
                                       "--expected-playlists", str(args.expected)], cwd=SERVER,
                                      stdout=log, stderr=subprocess.STDOUT)
                if proc.returncode or not output.is_file():
                    raise ValueError(f"{script} mislukt. Zie {log.name}")
        original, final = read(details), read(result)
        if not original or len(original) != len(final):
            raise ValueError("Aantal regels wijkt af")
        entries = json.loads((work/"modpod-v2-cache.json").read_text(encoding="utf-8"))["entries"]
        for a,b in zip(original, final, strict=True):
            if any(a[k]!=b[k] for k in ("Playlist","Volgorde","Titel","Artiest","Album")) or (a["Status"]=="OK" and b["Status"]!="OK"):
                raise ValueError("Playlist of betrouwbare match verloren")
            if b["Bibliotheek-pad"]:
                rel = b["Bibliotheek-pad"].replace(chr(92), "/")
                path = (lib/rel).resolve()
                if not path.is_relative_to(lib.resolve()) or not path.is_file():
                    raise ValueError("Ongeldig geselecteerd pad")
                st = path.stat()
                if entries[rel]["sig"] != [st.st_size, st.st_mtime_ns]:
                    raise ValueError("Geselecteerde audio gewijzigd tijdens scan")
        if snapshot()!=before:
            raise ValueError("Invoer gewijzigd tijdens verwerking")
        good = sum(r["Status"]=="OK" for r in final)
        alt = sum(r["Status"]=="UPGRADE" for r in final)
        if not good:
            raise ValueError("Geen betrouwbare matches")
        message = f"{good} betrouwbaar + {alt} tijdelijk = {good+alt}/{len(final)} speelbaar"
        if args.publish:
            if target.exists():
                replace(target, work/"previous-quality.csv")
            replace(result, target)
            message += " | gepubliceerd"
        else:
            message += " | proefrun, share ongewijzigd"
        print(message)
        with (work/"latest.log").open("a",encoding="utf-8") as log:
            print(message,file=log)
    finally:
        lock.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home",type=Path,default=Path(r"D:\Music"))
    parser.add_argument("--ffprobe",required=True)
    parser.add_argument("--expected",type=int,default=15)
    parser.add_argument("--publish",action="store_true")
    args=parser.parse_args()
    try:
        run(args)
    except Exception as exc:
        folder=args.home/"Data"/"MatchV2"/"Scheduled"
        if folder.is_dir():
            with (folder/"errors.log").open("a",encoding="utf-8") as log:
                print(datetime.now().isoformat(),exc,file=log)
        sys.exit(f"STOP: {exc}")
