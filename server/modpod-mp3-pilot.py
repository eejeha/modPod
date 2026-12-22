"""Read-only report selection. Optional spotDL pilot outside Beets."""
import argparse
import csv
import json
import re
import shutil
import subprocess
import unicodedata
from collections import defaultdict
from pathlib import Path

PILOT = [
    ("Pato Shoucair", "Soulstice"),
    ("Benwal", "Rush (I don't wanna wait)"),
    ("Marzo", "Embrace"),
    ("Pegassi", "No Type"),
    ("The xx;John Talabot;Pional", "Chained - John Talabot and Pional Blinded Remix"),
    ("Andfølk;REYA", "Aurora - Extended Mix"),
    ("Binary Finary", "1998 - Extended Mix"),
    ("Blanco White", "Colder Heavens - Acoustic Version"),
    ("Cerrone", "Supernature"),
    ("Eskape", "Lost Desert"),
]


def norm(s):
    return unicodedata.normalize("NFC", s).strip().casefold()


def meta(artist, title, album):
    return re.sub(r"\s*[,;]\s*", ";", norm(artist)), norm(title), norm(album)


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def plan(root):
    reports = root / "Data/MatchV2/Scheduled"
    missing = defaultdict(int)
    for r in rows(reports / "Quality/modpod-aanvullen-mp3.csv"):
        n = int(r["Zonder vervanger"])
        if n > 0:
            missing[meta(r["Artiest"], r["Titel"], r["Album"])] += n
    ids = defaultdict(set)
    for r in rows(reports / "modpod-v2-mb-comparison.csv"):
        k = meta(r["Artiest"], r["Titel"], r["Album"])
        ids[k].add(r["Override-key"])
    durations = defaultdict(set)
    for path in (root / "Playlists").glob("*.csv"):
        if path.name.startswith((".", "modpod-")):
            continue
        for r in rows(path):
            duration = r.get("Track Duration (ms)") or r.get("Duration (ms)")
            if duration and r.get("Track URI"):
                durations[r["Track URI"], meta(r["Artist Name(s)"], r["Track Name"], r["Album Name"])].add(int(duration))
    seen = set()
    for artist, title in PILOT:
        keys = [k for k in missing if k[:2] == meta(artist, title, "")[:2]]
        if len(keys) != 1 or len(ids[keys[0]]) != 1:
            print(f"Overgeslagen: {artist} - {title} (ontbreekt of meerduidig)")
            continue
        k = keys[0]
        uri, = ids[k]
        times = durations[uri, k]
        if not re.fullmatch(r"spotify:track:[A-Za-z0-9]{22}", uri) or len(times) != 1 or min(times) <= 0 or uri in seen:
            print(f"Overgeslagen: {title} (controleer ID of duur)")
            continue
        seen.add(uri)
        yield artist, title, uri.split(":")[-1], min(times)/1000, missing[k]


def fetch(folder, track, duration, exe):
    target = folder / track
    target.mkdir(exist_ok=True)
    file = target / "pilot.mp3"
    if not file.exists():
        cmd = [str(exe), "download", "https://open.spotify.com/track/" + track,
               "--format", "mp3", "--output", "pilot.{output-ext}", "--overwrite", "skip"]
        subprocess.run(cmd, cwd=target, check=True, timeout=360)
    if not file.is_file():
        return "Geen MP3"
    info = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name:format=duration", "-of", "json", str(file)], timeout=30)
    data = json.loads(info)
    if not data["streams"] or data["streams"][0]["codec_name"] != "mp3":
        return "Codec controleren"
    delta = float(data["format"]["duration"]) - duration
    return f"{'Beluisteren' if abs(delta) <= 2 else 'Duur wijkt af'} ({delta:+.1f} s)"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    root = Path(r"D:\Music")
    folder = root / "Data/MP3-Pilot"
    exe = root / "Tools/spotdl/Scripts/spotdl.exe"
    batch = list(plan(root))
    print(f"{len(batch)}/10 kandidaten, {sum(x[-1] for x in batch)} ontbrekende playlistregels")
    for artist, title, track, duration, count in batch:
        print(f"{count}x {artist} - {title} ({duration:.1f} s) {track}")
    if not args.download or not batch:
        return
    if not exe.is_file() or not all(shutil.which(x) for x in ("ffprobe", "ffmpeg")):
        raise SystemExit("Controleer spotDL, ffmpeg en ffprobe.")
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "controle.csv").open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["Artiest", "Titel", "Spotify-ID", "Duur", "Regels", "Controle"])
        for i, item in enumerate(batch, 1):
            artist, title, track, duration, count = item
            print(f"[{i}/{len(batch)}] {artist} - {title}", flush=True)
            try:
                status = fetch(folder, track, duration, exe)
            except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
                status = f"Fout: {error}"
            writer.writerow([*item, status])
            out.flush()
            print(status, flush=True)
    print(f"Controle: {folder / 'controle.csv'} | niets geïmporteerd")


if __name__ == "__main__":
    main()
