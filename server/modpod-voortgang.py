#!/usr/bin/env python3
"""Meet modPod-playlistdekking direct in de serverbibliotheek.

De bestaande matchingregels; alle playlistgegevens komen uit lokale CSV-exports.
Leest tags met ffprobe (geen wijzigingen aan muziek en playlists); schrijft
alleen een samenvattings-CSV, detail-CSV en metadata-cache in de rapportmap.
"""
import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path

AUDIO = {".flac", ".mp3", ".opus", ".ogg", ".oga", ".m4a", ".aac", ".wav", ".aiff", ".aif", ".ape", ".wv", ".alac", ".wma", ".mpc"}
LOSSLESS = {".flac", ".wav", ".aiff", ".aif", ".ape", ".wv", ".alac"}

def norm(value):
    value = unicodedata.normalize("NFKD", str(value or "").casefold())
    value = value.translate(str.maketrans({"ø": "o", "ł": "l", "đ": "d", "æ": "ae", "œ": "oe"}))
    value = "".join(c for c in value if not unicodedata.combining(c))
    return "".join(c for c in value if c.isalnum())

def title_keys(title):
    # Never strip remix, live, edit or version names.
    full = norm(title)
    short = re.sub(r"\s*(?:[-–—]\s*original mix|\(original mix\)|\[original mix\])\s*$", "", title, flags=re.I)
    return {full, norm(short)} - {""}

def artist_key(artist):
    return norm(re.sub(r"\b(?:feat\.?|featuring|ft\.?)\s+", "", artist, flags=re.I))

def primary_artist(artist):
    return artist_key(re.split(r"\s*(?:,|;|\bfeat\.?\s+|\bfeaturing\s+|\bft\.?\s+)\s*", artist, maxsplit=1, flags=re.I)[0])

def probe(ffprobe, path):
    cmd = [ffprobe, "-v", "error", "-show_entries",
           "format=duration:format_tags:stream=codec_type,duration:stream_tags", "-of", "json", str(path)]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=25,
                           encoding="utf-8", errors="replace")
        if p.returncode:
            return None
        obj = json.loads(p.stdout)
        fmt = obj.get("format", {})
        stream = next((s for s in obj.get("streams", []) if s.get("codec_type") == "audio"), {})
        tags = {k.casefold(): str(v) for k,v in stream.get("tags", {}).items()}
        tags.update({k.casefold(): str(v) for k,v in fmt.get("tags", {}).items()})
        title = tags.get("title", "")
        artist = tags.get("artist", "") or tags.get("album_artist", "") or tags.get("albumartist", "")
        album = tags.get("album", "")
        try:
            duration = float(fmt.get("duration", stream.get("duration", 0)))
        except (ValueError, TypeError):
            duration = 0.0
        if not title or not artist:
            return None
        return [title, artist, album, duration]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None

def atomic_write(path, data):
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(data, encoding="utf-8")
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink()

def choose(track, index):
    title, artist, album, seconds = track
    exact_title = norm(title)
    exact_artist = artist_key(artist)
    primary = primary_artist(artist)
    candidates = {}
    for key in title_keys(title):
        for path, meta in index.get(key, []):
            lt, la, lal, ld = meta
            delta = abs(ld-seconds) if ld > 0 and seconds > 0 else None
            # A large timing difference is often another edit or recording.
            if delta is not None and delta > 8:
                continue
            album_ok = bool(album and lal and norm(album)==norm(lal))
            same_artist = exact_artist == artist_key(la)
            same_primary = bool(primary and primary == primary_artist(la))
            same_title = exact_title == norm(lt)
            if not same_artist:
                # Artist-credit differences require album and timing corroboration.
                if not (same_primary and album_ok and delta is not None and delta <= 4):
                    continue
            if not same_title and not (same_artist and delta is not None and delta <= 4):
                continue
            if delta is None and not (same_title and same_artist and album_ok):
                continue
            rank = (int(same_title), int(same_artist), int(album_ok),
                    int(delta is not None and delta <= 3), int(path.suffix.lower() in LOSSLESS),
                    -(delta if delta is not None else 999))
            candidates[path] = rank
    if not candidates:
        return None, "Geen betrouwbare match"
    ordered = sorted(candidates, key=lambda p: (candidates[p], str(p)), reverse=True)
    # If convincing matches are effectively tied, equivalent copies are OK;
    # if their artist/album priority differs, the rank already resolves it.
    return ordered[0], "OK"

def load_playlists(csv_dir):
    """Read playlist exports from disk; never store personal playlist data in code."""
    playlists = {}
    builtin_names = {"likedsongs": "Liked"}
    required = {"Track Name", "Artist Name(s)", "Album Name"}
    if not csv_dir.exists():
        print(f"CSV-map ontbreekt: {csv_dir}")
        return playlists
    if not csv_dir.is_dir():
        sys.exit(f"CSV-pad is geen map: {csv_dir}")
    seen = set()
    for path in sorted(csv_dir.iterdir(), key=lambda p: p.name.casefold()):
        if not path.is_file() or path.suffix.casefold() != ".csv" or path.name.startswith("."):
            continue
        if path.name.casefold() == "modpod-playlist-report.csv":
            continue
        name = path.stem.replace("_", " ").strip()
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", name).strip(" .")
        if not name:
            print(f"LET OP: onbruikbare playlistnaam: {path.name}")
            continue
        # Preserve Unicode, including names consisting solely of emoji.
        name = builtin_names.get(norm(name), name)
        namekey = unicodedata.normalize("NFC", name).casefold()
        if namekey in seen:
            print(f"LET OP: dubbele playlistnaam, overgeslagen: {path.name}")
            continue
        try:
            with path.open(encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                fields = set(reader.fieldnames or [])
                duration_field = next((key for key in ("Track Duration (ms)", "Duration (ms)") if key in fields), None)
                if not required.issubset(fields) or duration_field is None:
                    raise ValueError("niet het verwachte Spotify CSV-formaat")
                tracks = []
                skipped = 0
                for i, row in enumerate(reader, 2):
                    title = (row["Track Name"] or "").strip()
                    artist = (row["Artist Name(s)"] or "").strip()
                    album = (row["Album Name"] or "").strip()
                    if not title or not artist:
                        skipped += 1
                        continue
                    try:
                        seconds = float(row[duration_field] or 0) / 1000
                    except ValueError:
                        skipped += 1
                        continue
                    if not 0 <= seconds < float("inf"):
                        skipped += 1
                        continue
                    tracks.append([title, artist, album, seconds])
            if not tracks:
                raise ValueError("geen geldige nummers")
        except (OSError, UnicodeError, csv.Error, ValueError) as exc:
            print(f"LET OP: {path.name} overgeslagen ({exc})")
            continue
        playlists[name] = tracks
        seen.add(namekey)
        print(f"CSV geladen: {name} ({len(tracks)} nummers)")
        if skipped:
            print(f"  LET OP: {skipped} onvolledige/ongeldige regels overgeslagen")
    return playlists

def run():
    from concurrent.futures import ThreadPoolExecutor
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--library", type=Path, default=Path(r"D:\Music\Library"))
    ap.add_argument("--csv-dir", type=Path, default=Path(r"D:\Music\Playlists"))
    ap.add_argument("--report-dir", type=Path, default=Path(r"D:\Music\Data"))
    ap.add_argument("--ffprobe", default=None, help="optioneel: volledig pad naar ffprobe.exe")
    ap.add_argument("--expected-playlists", type=int, default=15, help="verwacht aantal playlists; stel dit in voor je collectie")
    ap.add_argument("--workers", type=int, default=4, choices=range(1, 9))
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    root = args.library.resolve()
    if not root.is_dir():
        sys.exit(f"Bibliotheek ontbreekt: {root}")
    ffprobe = args.ffprobe or shutil.which("ffprobe")
    if not ffprobe:
        sys.exit("ffprobe niet in PATH. Geef --ffprobe 'C:\\pad\\ffprobe.exe' op.")
    args.report_dir.mkdir(parents=True, exist_ok=True)
    playlists = load_playlists(args.csv_dir)
    print(f"\n{len(playlists)} playlists geladen.", flush=True)
    if args.expected_playlists < 1 or len(playlists) != args.expected_playlists:
        sys.exit(f"STOP: {len(playlists)} playlists gevonden; verwacht {args.expected_playlists}. Bestaand rapport niet overschreven.")
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO
                   and not any(part.startswith(".") for part in p.relative_to(root).parts)
                   and "\n" not in p.name and "\r" not in p.name)
    if not files:
        sys.exit("Geen audiobestanden aangetroffen; bestaand rapport niet overschreven.")
    cache_path = args.report_dir / "modpod-voortgang-cache.json"
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
        if not isinstance(cache, dict):
            cache = {}
    except (OSError, ValueError):
        cache = {}
    current = {}
    index = defaultdict(list)
    unreadable = 0
    hits = 0

    def inspect(path):
        try:
            st = path.stat()
        except OSError:
            return path, None, None, False
        sig = [st.st_size, st.st_mtime_ns]
        entry = cache.get(str(path), [])
        cached = isinstance(entry, list) and len(entry) == 2 and entry[0] == sig
        meta = entry[1] if cached else probe(ffprobe, path)
        return path, sig, meta, cached

    print(f"\n{len(files)} audiobestanden controleren in {root}...", flush=True)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for i, (path, sig, meta, cached) in enumerate(pool.map(inspect, files), 1):
            if meta:
                current[str(path)] = [sig, meta]
                for tkey in title_keys(meta[0]):
                    index[tkey].append((path, meta))
                hits += int(cached)
            else:
                unreadable += 1
            if i % 200 == 0 or i == len(files):
                print(f"  {i}/{len(files)} (cache: {hits})", flush=True)
    try:
        atomic_write(cache_path, json.dumps(current, ensure_ascii=False))
    except OSError as exc:
        print(f"Cache niet opgeslagen: {exc}")
    if not index:
        sys.exit("Geen leesbare muziektags; bestaand rapport niet overschreven.")

    rows = []
    summary = []
    total_matches = total_tracks = 0
    print("\n" + "-" * 85)
    print(f"{'Playlist':40} {'Aanwezig':>10} {'Totaal':>8} {'Compleet':>10} {'Mist':>8}")
    print("-" * 85)
    for name, tracks in playlists.items():
        found = 0
        for n, track in enumerate(tracks, 1):
            path, status = choose(track, index)
            rel = str(path.relative_to(root)) if path is not None else ""
            found += int(path is not None)
            rows.append([name, n, track[0], track[1], track[2], status, rel])
        count = len(tracks)
        pct = 100 * found / count if count else 0
        summary.append([name, found, count, count-found, f"{pct:.2f}"])
        total_matches += found
        total_tracks += count
        print(f"{name[:40]:40} {found:10} {count:8} {pct:9.1f}% {count-found:8}", flush=True)
    pct = 100 * total_matches / total_tracks if total_tracks else 0
    print("-" * 85)
    print(f"{'TOTAAL (playlistregels)':40} {total_matches:10} {total_tracks:8} {pct:9.1f}% {total_tracks-total_matches:8}")

    def write_csv(filename, header, data):
        path = args.report_dir / filename
        tmp = path.with_suffix(".tmp")
        try:
            with tmp.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(header)
                writer.writerows(data)
            tmp.replace(path)
        finally:
            if tmp.exists():
                tmp.unlink()
        return path

    summary_path = write_csv("modpod-voortgang.csv", ["Playlist", "Aanwezig", "Totaal", "Mist", "Percentage"],
                             summary + [["TOTAAL (playlistregels)", total_matches, total_tracks,
                                         total_tracks-total_matches, f"{pct:.2f}"]])
    details_path = write_csv("modpod-voortgang-details.csv",
                             ["Playlist","Volgorde","Titel","Artiest","Album","Status","Bibliotheek-pad"], rows)
    print(f"\n{len(files)} bestanden; {unreadable} zonder leesbare tags. {hits} cache-hits.")
    print("Totaal telt playlistregels, dus nummers in meerdere playlists tellen daar meerdere keren mee.")
    print(f"Samenvatting: {summary_path}\nDetails: {details_path}")
    print("Klaar; geen muziekbestanden, tags of Rockbox-playlists gewijzigd.")

if __name__ == "__main__":
    run()
