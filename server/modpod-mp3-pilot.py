"""Read-only report selection. Optional spotDL pilot outside Beets."""
import argparse
import csv
import json
import os
import tempfile
import re
import shlex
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


def plan(root, extended=False):
    reports = root / "Data/MatchV2/Scheduled"
    missing = defaultdict(int)
    labels = {}
    for r in rows(reports / "Quality/modpod-aanvullen-mp3.csv"):
        n = int(r["Zonder vervanger"])
        if n > 0:
            k = meta(r["Artiest"], r["Titel"], r["Album"])
            missing[k] += n
            labels[k] = r["Artiest"], r["Titel"]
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
    if extended:
        excluded = {meta(a, t, "")[:2] for a, t in PILOT}
        candidates = [(k, *labels[k]) for k in sorted(missing, key=lambda x: -missing[x])
                      if k[:2] not in excluded]
    else:
        candidates = []
        for artist, title in PILOT:
            keys = [k for k in missing if k[:2] == meta(artist, title, "")[:2]]
            if len(keys) == 1:
                candidates.append((keys[0], artist, title))
    for k, artist, title in candidates:
        if len(ids[k]) != 1:
            continue
        uri, = ids[k]
        times = durations[uri, k]
        if not re.fullmatch(r"spotify:track:[A-Za-z0-9]{22}", uri) or len(times) != 1 or min(times) <= 0 or uri in seen:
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


def publish_copy(tmp, dest):
    """Expose the fully checked copy without replacing an existing song."""
    if os.name == "nt":
        # Windows rename fails if dest already exists. Only move the staged
        # copy, never the pilot original. Do not use replace() here.
        os.rename(tmp, dest)
    else:
        # POSIX rename can overwrite an existing destination.
        os.link(tmp, dest)


def handoff(root):
    """Offer only the nine successful, still missing pilot tracks."""
    folder = root / "Data/MP3-Pilot"
    inbox = root / "Incoming"
    if not inbox.is_dir() or inbox.resolve() != inbox or not shutil.which("ffprobe") or not shutil.which("ffmpeg"):
        raise SystemExit("Controleer Incoming, ffprobe en ffmpeg.")
    approved = {
        "7IdhBU2ogp3UHZN78U4rdk", "7tkPw0P56OY7TunYp1PXnQ", "62riJ0xoU85dZWPM9XvrhA",
        "4tNCSo5ZDCDWjUnlggKqnU", "7mNUn9H7uz4SmjYmIvB3Ln", "7KxcWHug9EZmXYRcE1y51T",
        "0Z4JxIUypHechAh4pfFObG", "00RHrZB3i6B6PwX30ouZBK", "24044eBNrflBB1W8jQrGOs",
    }
    checked = {r["Spotify-ID"] for r in rows(folder / "controle.csv")
               if r["Controle"].startswith("Beluisteren (")}
    sent = 0
    for artist, title, track, duration, count in plan(root):
        if track not in approved & checked:
            continue
        file = folder / track / "pilot.mp3"
        receipt = file.with_name("aangeboden.txt")
        dest = inbox / f"modPod-{track}.mp3"
        if receipt.exists() or dest.exists():
            print(f"Al aangeboden: {title}")
            continue
        try:
            if not file.is_file() or file.resolve() != file:
                raise ValueError("pilotbestand ontbreekt of is een koppeling")
            with tempfile.TemporaryDirectory(dir=folder) as temp:
                tmp = Path(temp) / "audio.part"
                shutil.copyfile(file, tmp)
                info = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "a:0",
                    "-show_entries", "stream=codec_name:format=duration:format_tags=title,artist",
                    "-of", "json", str(tmp)], timeout=30))
                tags = {k.lower(): v for k, v in info["format"]["tags"].items()}
                def compact(value):
                    return "".join(c for c in norm(value) if c.isalnum())
                if (not info["streams"] or info["streams"][0]["codec_name"] != "mp3"
                        or not abs(float(info["format"]["duration"]) - duration) <= 2
                        or compact(tags["title"]) != compact(title)
                        or not compact(tags["artist"]).startswith(compact(artist.split(";")[0]))):
                    raise ValueError(f"codec, duur of tags wijken af: {tags}")
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(tmp),
                                "-map", "0:a:0", "-f", "null", "-"], check=True, timeout=120)
                # Atomic no-overwrite publication on the same volume. Never link the pilot original.
                with receipt.open("x", encoding="utf-8") as out:
                    out.write(f"{artist} - {title}\n{dest}\n")
                try:
                    publish_copy(tmp, dest)
                except OSError:
                    receipt.unlink()
                    raise
                sent += 1
                print(f"Aangeboden: {artist} - {title}")
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            print(f"Controle nodig: {title} ({error})")
    print(f"{sent} nieuw aangeboden aan Beets. Import nog niet bevestigd.")


def next_batch(root, folder, download):
    choices = {item[2]: item for item in plan(root, extended=True)}
    manifest = folder / "selectie.json"
    if manifest.exists():
        tracks = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(tracks, list) or len(tracks) > 50 or len(set(tracks)) != len(tracks):
            raise SystemExit("Ongeldige selectie")
    else:
        tracks = [t for t in choices if not (root / "Data/MP3-Pilot" / t).exists()][:50]
        if download and tracks:
            folder.mkdir(parents=True, exist_ok=True)
            with manifest.open("x", encoding="utf-8") as f:
                json.dump(tracks, f)
    return [choices[t] for t in tracks if t in choices]


def measure_aac(file, duration):
    info = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name,bit_rate,duration", "-of", "json", str(file)], timeout=30)
    streams = json.loads(info)["streams"]
    if not streams or streams[0].get("codec_name") != "aac":
        return "Geen AAC"
    audio = streams[0]
    rate = int(audio["bit_rate"]) / 1000
    delta = float(audio["duration"]) - duration
    # Screening threshold, not proof of Premium or original source quality.
    label = "Lage bitrate" if rate < 220 else ("Beluisteren" if abs(delta) <= 2 else "Duur wijkt af")
    return f"{label} | AAC {rate:.1f} kbit/s | {delta:+.1f} s"


def modpod_profile():
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise SystemExit("APPDATA ontbreekt. Start als de Windows-gebruiker van modPod.")
    root = Path(appdata) / "Mozilla/Firefox/Profiles"
    profiles = [p for p in root.glob("*.modPod") if (p / "cookies.sqlite").is_file()]
    if len(profiles) != 1:
        raise SystemExit("Geen uniek Firefox-profiel *.modPod. Controleer about:profiles.")
    return profiles[0]


def fetch_aac(folder, track, duration, exe, profile):
    target = folder / track
    target.mkdir(exist_ok=True)
    file = target / "pilot.m4a"
    if file.exists():
        return measure_aac(file, duration)
    with tempfile.TemporaryDirectory(dir=target) as tmp:
        cmd = [str(exe), "download", "https://open.spotify.com/track/" + track,
               "--format", "m4a", "--bitrate", "disable",
               "--yt-dlp-args=" + shlex.join(["--cookies-from-browser", "firefox:" + profile.as_posix()]),
               "--output", "pilot.{output-ext}", "--overwrite", "skip"]
        subprocess.run(cmd, cwd=tmp, check=True, timeout=360)
        candidate = Path(tmp) / "pilot.m4a"
        if not candidate.is_file():
            return "Geen M4A"
        status = measure_aac(candidate, duration)
        if status.startswith(("Beluisteren", "Duur wijkt af")):
            publish_copy(candidate, file)
        return status


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--beets", action="store_true", help="bied de negen pilotbestanden aan via Incoming")
    parser.add_argument("--next50", action="store_true", help="aparte proef met maximaal vijftig nieuwe nummers")
    parser.add_argument("--test-one", action="store_true", help="test één M4A uit de vaste selectie van 50")
    args = parser.parse_args()
    if args.test_one:
        args.next50 = args.download = True
    if args.beets and (args.download or args.next50):
        parser.error("Gebruik --beets afzonderlijk.")
    root = Path(r"D:\Music")
    if args.beets:
        return handoff(root)
    folder = root / ("Data/MP3-Pilot-50" if args.next50 else "Data/MP3-Pilot")
    exe = root / "Tools/spotdl/Scripts/spotdl.exe"
    batch = next_batch(root, folder, args.download) if args.next50 else list(plan(root))
    profile = None
    if args.next50:
        folder = root / "Data/M4A-Pilot-50"
        if args.test_one:
            batch = batch[:1]
        if args.download:
            profile = modpod_profile()
            print("AAC-proef via Firefox-profiel modPod")
    print(f"{len(batch)}/{50 if args.next50 else 10} kandidaten, {sum(x[-1] for x in batch)} ontbrekende playlistregels")
    for artist, title, track, duration, count in batch:
        print(f"{count}x {artist} - {title} ({duration:.1f} s) {track}")
    if not args.download or not batch:
        return
    if not exe.is_file() or not all(shutil.which(x) for x in ("ffprobe", "ffmpeg")):
        raise SystemExit("Controleer spotDL, ffmpeg en ffprobe.")
    folder.mkdir(parents=True, exist_ok=True)
    report = folder / ("test.csv" if args.test_one else "controle.csv")
    with report.open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["Artiest", "Titel", "Spotify-ID", "Duur", "Regels", "Controle"])
        for i, item in enumerate(batch, 1):
            artist, title, track, duration, count = item
            print(f"[{i}/{len(batch)}] {artist} - {title}", flush=True)
            try:
                if args.next50:
                    status = fetch_aac(folder, track, duration, exe, profile)
                else:
                    status = fetch(folder, track, duration, exe)
            except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
                status = f"Fout: {error}"
            writer.writerow([*item, status])
            out.flush()
            print(status, flush=True)
            if args.next50 and (status.startswith("Lage bitrate") or
                                (i == 1 and not status.startswith("Beluisteren"))):
                print("Batch gepauzeerd. Controleer het resultaat voor je verdergaat.")
                break
    print(f"Controle: {report} | niets geïmporteerd")


if __name__ == "__main__":
    main()
