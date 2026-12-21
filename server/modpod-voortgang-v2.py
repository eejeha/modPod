#!/usr/bin/env python3
"""Experimental read-only comparison of recording-aware matching with v0.1."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import csv
import importlib.util
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unicodedata

from modpod_match_v2 import Index, Track, identifiers
from modpod_mb_resolver import Resolver, resolve_pending

spec = importlib.util.spec_from_file_location("modpod_baseline", Path(__file__).with_name("modpod-voortgang.py"))
legacy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(legacy)

try:
    import mutagen
except ImportError:
    mutagen = None

CACHE_SCHEMA = 1


def load_playlists(directory):
    playlists = {}
    seen = set()
    for path in sorted(directory.glob("*.csv"), key=lambda p: p.name.casefold()):
        if path.name.startswith(".") or path.name.casefold().startswith("modpod-"):
            continue
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", path.stem.replace("_", " ")).strip(" .")
        name = "Liked" if legacy.norm(name) == "likedsongs" else name
        key = unicodedata.normalize("NFC", name).casefold()
        if not name or key in seen:
            raise ValueError(f"Ongeldige of dubbele playlistnaam: {path.name}")
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            fields = set(reader.fieldnames or [])
            duration_key = next((k for k in ("Track Duration (ms)", "Duration (ms)") if k in fields), None)
            if not {"Track Name", "Artist Name(s)", "Album Name"} <= fields or not duration_key:
                print(f"Geen Spotify-export: {path.name}")
                continue
            tracks = []
            for n, row in enumerate(reader, 2):
                title, artist, album = ((row[k] or "").strip() for k in ("Track Name", "Artist Name(s)", "Album Name"))
                try:
                    duration = float(row[duration_key] or 0) / 1000
                except (TypeError, ValueError):
                    duration = -1
                if not title or not artist or not math.isfinite(duration) or duration < 0:
                    raise ValueError(f"Ongeldige regel {n} in {path.name}; geen nieuwe rapporten geschreven")
                tracks.append(Track.from_tags(title, artist, album, duration, row))
            if not tracks:
                raise ValueError(f"Lege Spotify-export: {path.name}")
        seen.add(key)
        playlists[name] = tracks
        print(f"CSV geladen: {name} ({len(tracks)})")
    return playlists


def extra_ids(path):
    if mutagen is None:
        return ((), (), ())
    try:
        audio = mutagen.File(path)
        tags = audio.tags if audio is not None else None
        values = {}
        for key, value in (tags or {}).items():
            if key == "UFID:http://musicbrainz.org":
                values[key] = value.data.decode("ascii", "ignore")
            elif key.startswith("TXXX:"):
                values[key[5:]] = value.text
            elif hasattr(value, "text"):
                values[key] = value.text
            else:
                vals = value if isinstance(value, (tuple, list)) else [value]
                values[key] = [v.decode("utf-8", "ignore") if isinstance(v, bytes) else str(v) for v in vals]
        return identifiers(values)
    except Exception:
        # ffprobe remains the primary reader; report the number of failed reads.
        return None


def probe(ffprobe, path):
    cmd = [ffprobe, "-v", "error", "-show_entries",
           "format=duration:format_tags:stream=codec_type,duration:stream_tags", "-of", "json", str(path)]
    try:
        result = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=25)
        if result.returncode:
            return None, False
        obj = json.loads(result.stdout)
        fmt = obj.get("format", {})
        stream = next((s for s in obj.get("streams", []) if s.get("codec_type") == "audio"), {})
        if not stream:
            return None, False
        # Same text-tag precedence as v0.1. Collect identifier tags from both.
        stream_tags = {k.casefold(): str(v) for k, v in stream.get("tags", {}).items()}
        format_tags = {k.casefold(): str(v) for k, v in fmt.get("tags", {}).items()}
        tags = {**stream_tags, **format_tags}
        try:
            duration = float(fmt.get("duration", stream.get("duration", 0)))
            if not math.isfinite(duration) or duration < 0:
                duration = 0.0
        except (ValueError, TypeError):
            duration = 0.0
        extra = extra_ids(path)
        groups = [identifiers(stream_tags), identifiers(format_tags), extra or ((), (), ())]
        ids = tuple(tuple(sorted(set().union(*values))) for values in zip(*groups))
        return Track(tags.get("title", ""), tags.get("artist", "") or tags.get("album_artist", "")
                     or tags.get("albumartist", ""), tags.get("album", ""), duration, *ids), extra is None
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return None, False


def cache_track(raw):
    if not isinstance(raw, dict):
        raise ValueError("Cache entry")
    fields = [raw[k] for k in ("title", "artist", "album", "duration")]
    if not all(isinstance(v, str) for v in fields[:3]) or not isinstance(fields[3], (float, int)) or not math.isfinite(fields[3]) or fields[3] < 0:
        raise ValueError("Cache metadata")
    ids = []
    for key in ("isrc", "mbid", "spotify"):
        value = raw[key]
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError("Cache IDs")
        ids.append(tuple(value))
    return Track(*fields, *ids)


def scan(root, report, ffprobe, workers, refresh):
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in legacy.AUDIO
                   and not any(part.startswith(".") for part in p.relative_to(root).parts)
                   and "\n" not in p.name and "\r" not in p.name and p.resolve().is_relative_to(root))
    if not files:
        raise ValueError("Geen audiobestanden gevonden")
    cache_path = report / "modpod-v2-cache.json"
    mode = "ffprobe+" + str(mutagen.version_string) if mutagen else "ffprobe"
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8")) if not refresh else {}
        entries = cache.get("entries", {}) if isinstance(cache, dict) and cache.get("schema") == CACHE_SCHEMA and cache.get("root") == str(root) and cache.get("reader") == mode else {}
        if not isinstance(entries, dict):
            entries = {}
    except (OSError, ValueError):
        entries = {}

    def inspect(path):
        try:
            stat = path.stat()
            sig = [stat.st_size, stat.st_mtime_ns]
        except OSError:
            return path, None, None, False, False
        rel = path.relative_to(root).as_posix()
        try:
            entry = entries[rel]
            if entry["sig"] == sig and not entry.get("extra_failed"):
                return path, sig, cache_track(entry["track"]), True, False
        except (ValueError, KeyError, TypeError):
            pass
        track, failed = probe(ffprobe, path)
        # If files are actively changing, don't cache or match a partial read.
        try:
            after = path.stat()
            if [after.st_size, after.st_mtime_ns] != sig:
                return path, None, None, False, False
        except OSError:
            return path, None, None, False, False
        return path, sig, track, False, failed

    library, current = {}, {}
    hits = errors = failed = 0
    print(f"{len(files)} bestanden; metadata-lezer: {mode}", flush=True)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, (path, sig, track, cached, extra_failed) in enumerate(pool.map(inspect, files), 1):
            hits += int(cached)
            failed += int(extra_failed)
            if track is None:
                errors += 1
            else:
                library[path] = track
                current[path.relative_to(root).as_posix()] = {"sig": sig, "track": asdict(track), "extra_failed": extra_failed}
            if i % 200 == 0 or i == len(files):
                print(f"  {i}/{len(files)} (cache: {hits})", flush=True)
    if not library:
        raise ValueError("Geen leesbare audiobestanden")
    legacy.atomic_write(cache_path, json.dumps({"schema": CACHE_SCHEMA, "reader": mode, "root": str(root), "entries": current}, ensure_ascii=False))
    print(f"Niet leesbaar of gewijzigd tijdens scan: {errors}; extra tag-lezer mislukt: {failed}.")
    if mutagen is None:
        print("Mutagen niet aanwezig: sommige identificatiecodes (zoals MP3 UFID) kunnen ontbreken.")
    return library


def inventory(tracks):
    counts = Counter()
    for t in tracks:
        counts["totaal"] += 1
        counts["titel+artiest"] += bool(t.title and t.artist)
        counts["ISRC"] += bool(t.isrc)
        counts["MB Recording ID"] += bool(t.mbid)
        counts["Spotify-ID"] += bool(t.spotify)
        counts["zonder ID"] += not (t.isrc or t.mbid or t.spotify)
    return counts


def write_csv(report, name, headers, rows):
    path = report / name
    tmp = path.with_suffix(".tmp")
    try:
        with tmp.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            writer.writerows(rows)
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink()


def load_overrides(path, root):
    if not path:
        return {}
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("Overrides moeten een JSON-object zijn")
    result = {}
    for key, value in raw.items():
        if not isinstance(value, str) or not value:
            raise ValueError("Ongeldige override")
        rel = Path(value.replace("\\", "/"))
        if rel.is_absolute() or ":" in value or ".." in rel.parts or not (root / rel).resolve().is_relative_to(root):
            raise ValueError(f"Override buiten bibliotheek: {key}")
        result[key] = root / rel
    return result


def compare(playlists, library, root, overrides):
    old_index = defaultdict(list)
    for path, track in library.items():
        if track.title and track.artist:
            for key in legacy.title_keys(track.title):
                old_index[key].append((path, track.legacy()))
    index = Index(library)
    changes, rows, summary, details = Counter(), [], [], []
    def rel(path):
        return path.relative_to(root).as_posix() if path is not None else ""
    for name, tracks in playlists.items():
        counts = Counter()
        for n, track in enumerate(tracks, 1):
            old, _ = legacy.choose(track.legacy(), old_index)
            new = index.choose(track, baseline=old, override=overrides.get(track.override_key()))
            change = ("retained" if old == new.path else "changed") if old and new.path else (
                "lost" if old else "gained" if new.path else "unmatched")
            counts["v1"] += bool(old)
            counts["v2"] += bool(new.path)
            counts[new.status] += 1
            changes[change] += 1
            rows.append([name, n, track.title, track.artist, track.album, rel(old), new.status,
                         rel(new.path), rel(new.candidate), " | ".join(rel(p) for p in new.alternatives),
                         new.reason, track.override_key(), change])
            details.append([name, n, track.title, track.artist, track.album,
                            "OK" if new.path else "Geen betrouwbare match", rel(new.path)])
        summary.append([name, len(tracks), counts["v1"], counts["v2"], counts["Review"], counts["Missing"],
                        counts["v2"]-counts["v1"], f'{100*counts["v2"]/len(tracks):.2f}'])
        print(f"{name}: {counts['v1']} -> {counts['v2']}/{len(tracks)} | review {counts['Review']}", flush=True)
    return changes, summary, rows, details


def run(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--library", type=Path, default=Path(r"D:\Music\Library"))
    ap.add_argument("--csv-dir", type=Path, default=Path(r"D:\Music\Playlists"))
    ap.add_argument("--report-dir", type=Path, default=Path(r"D:\Music\Data\MatchV2"))
    ap.add_argument("--ffprobe")
    ap.add_argument("--workers", type=int, default=4, choices=range(1, 9))
    ap.add_argument("--expected-playlists", type=int, default=15)
    ap.add_argument("--inventory-only", action="store_true")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--overrides", type=Path)
    ap.add_argument("--mb-resolve", action="store_true", help="optionele ISRC-lookup; aparte rapporten")
    ap.add_argument("--mb-limit", type=int, default=50, help="maximaal nieuwe aanvragen (0 = alleen cache)")
    ap.add_argument("--mb-contact", help="contact-e-mailadres of openbare HTTPS-URL voor MusicBrainz")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    root, source, report = args.library.resolve(), args.csv_dir.resolve(), args.report_dir.resolve()
    try:
        if not root.is_dir() or not source.is_dir():
            raise ValueError("Bibliotheek of CSV-map ontbreekt")
        if report.is_relative_to(root) or report.is_relative_to(source):
            raise ValueError("Gebruik een afzonderlijke experimentele rapportmap")
        if args.expected_playlists < 1:
            raise ValueError("Verwacht aantal playlists moet positief zijn")
        playlists = load_playlists(source)
        if len(playlists) != args.expected_playlists:
            raise ValueError(f"{len(playlists)} playlists gevonden; verwacht {args.expected_playlists}")
        ffprobe = args.ffprobe or shutil.which("ffprobe")
        if not ffprobe:
            raise ValueError("ffprobe ontbreekt; gebruik --ffprobe")
        overrides = load_overrides(args.overrides, root)
        report.mkdir(parents=True, exist_ok=True)
        resolver = Resolver(report / "modpod-mb-isrc-cache.json", args.mb_limit, args.mb_contact) if args.mb_resolve else None
        library = scan(root, report, ffprobe, args.workers, args.refresh)
        counts = inventory(library.values())
        csv_counts = inventory(t for tracks in playlists.values() for t in tracks)
        print("\nID-inventaris: bibliotheek | playlistregels")
        for key in counts:
            print(f"{key:20} {counts[key]:6} | {csv_counts[key]:6}")
        write_csv(report, "modpod-v2-inventory.csv", ["Identificatie", "Bibliotheek", "Playlistregels"],
                  [[key, counts[key], csv_counts[key]] for key in counts])
        if args.inventory_only:
            return
        if not counts["titel+artiest"]:
            raise ValueError("Geen bruikbare titel/artiest-tags")
        changes, summary, rows, details = compare(playlists, library, root, overrides)
        totals = [sum(row[i] for row in summary) for i in range(1, 7)]
        summary.append(["TOTAAL", *totals, f"{100*totals[2]/totals[0]:.2f}"])
        write_csv(report, "modpod-v2-summary.csv",
                  ["Playlist", "Totaal", "v0.1", "v0.2", "Review", "Missing", "Verschil", "Percentage"], summary)
        write_csv(report, "modpod-v2-comparison.csv",
                  ["Playlist", "Volgorde", "Titel", "Artiest", "Album", "v0.1-pad", "v0.2-status",
                   "v0.2-pad", "Kandidaat", "Alternatieven", "Reden", "Override-key", "Wijziging"], rows)
        write_csv(report, "modpod-v2-details.csv",
                  ["Playlist", "Volgorde", "Titel", "Artiest", "Album", "Status", "Bibliotheek-pad"], details)
        print(f"\nTotaal: {totals[1]}/{totals[0]} -> {totals[2]}/{totals[0]} ({summary[-1][-1]}%)")
        print(" | ".join(f"{key}: {changes[key]}" for key in ("retained", "gained", "changed", "lost", "unmatched")))
        if resolver:
            mb_rows, mb_details, mb_summary, lookup_counts = resolve_pending(playlists, rows, Index(library), root, resolver)
            mb_columns = ["Playlist", "Volgorde", "Titel", "Artiest", "Album", "v0.1-pad", "v0.2-status",
                          "v0.2-pad", "Kandidaat", "Alternatieven", "Reden", "Override-key", "Wijziging",
                          "ISRC", "MB-lookup", "MB-recording-ID", "MB-pad", "MB-status", "MB-reden", "MB-wijziging"]
            write_csv(report, "modpod-v2-mb-comparison.csv", mb_columns, mb_rows)
            write_csv(report, "modpod-v2-mb-details.csv",
                      ["Playlist", "Volgorde", "Titel", "Artiest", "Album", "Status", "Bibliotheek-pad"], mb_details)
            keys = ["total", "v1", "offline", "bridge", "Review", "Missing", "recovered", "new"]
            total = Counter()
            for counts in mb_summary.values():
                total.update(counts)
            mb_summary_rows = list(mb_summary.items()) + [("TOTAAL (playlistregels)", total)]
            write_csv(report, "modpod-v2-mb-summary.csv",
                      ["Playlist", "Totaal", "v0.1", "v0.2 offline", "v0.2 + MB", "Review", "Missing", "Hersteld", "Nieuw"],
                      [[name, *(counts[k] for k in keys)] for name, counts in mb_summary_rows])
            print(f"\nMusicBrainz: {resolver.requests} nieuwe aanvragen; " +
                  " | ".join(f"{key}: {value}" for key, value in sorted(lookup_counts.items())))
            print(f"Offline -> MB: {total['offline']} -> {total['bridge']}/{total['total']} "
                  f"({100*total['bridge']/total['total']:.2f}%) | hersteld: {total['recovered']} | nieuw: {total['new']}")
            if resolver.blocked:
                print(f"Online lookups gestopt: {resolver.blocked}. Bestaande cache blijft bruikbaar; probeer later.")
        print(f"Rapporten: {report}\nEXPERIMENTEEL: geen live rapporten, muziektags of iPod gewijzigd.")
    except (ValueError, OSError, csv.Error, UnicodeError) as exc:
        sys.exit(f"STOP: {exc}")


if __name__ == "__main__":
    run()
