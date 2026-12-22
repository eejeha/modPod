#!/usr/bin/env python3
"""Stage lossless-format improvements and a prioritized wanted-recording list.
No downloads, transcodes, retagging, deletes or production writes.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import importlib.util
import json
from math import isfinite
from pathlib import Path
import shutil
import subprocess
import sys
import unicodedata

from modpod_match_v2 import Prepared, Track
from modpod_mb_resolver import valid_isrc, valid_mbid

spec = importlib.util.spec_from_file_location("modpod_hybrid", Path(__file__).with_name("modpod-hybrid.py"))
hybrid = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hybrid)
FIELDS = ["Kwaliteitsstatus", "Kwaliteitsreden", "Oorspronkelijk audiopad", "Kwaliteitscodec"]
KNOWN_LOSSY = {".mp3": "mp3", ".opus": "opus", ".aac": "aac", ".mpc": "musepack"}
KNOWN_LOSSLESS = {".flac", ".wav", ".aiff", ".aif", ".alac", ".ape"}


def norm(value):
    return unicodedata.normalize("NFC", value).strip().casefold()


def read_report(path, expected):
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields = list(reader.fieldnames or [])
        if not set(hybrid.DETAILS) <= set(fields) or len(set(fields)) != len(fields) or set(FIELDS) & set(fields):
            raise ValueError("Gebruik het verse hybride of UPGRADE-versierapport, niet een eerder kwaliteitsrapport")
        rows = list(reader)
    names, positions = {}, defaultdict(set)
    for r in rows:
        n = int(r["Volgorde"])
        name = r["Playlist"]
        k = hybrid.playlist_key(name)
        if not k or not r["Titel"] or not r["Artiest"] or n <= 0 or n in positions[k] or k in names and names[k] != name:
            raise ValueError("Dubbele of onvolledige playlistregel")
        if r["Status"] not in {"OK", "UPGRADE", "Geen betrouwbare match"} or bool(r["Bibliotheek-pad"]) != (r["Status"] != "Geen betrouwbare match"):
            raise ValueError("Ongeldige status/pad combinatie")
        if r["Status"] == "UPGRADE" and not all(r.get(f) for f in ("Vervangende titel", "Vervangende artiest", "Upgrade-reden")):
            raise ValueError("UPGRADE-regel mist versiemetadata")
        names[k] = name
        positions[k].add(n)
    if len(names) != expected or expected < 1 or any(v != set(range(1, len(v) + 1)) for v in positions.values()):
        raise ValueError(f"Onvolledig rapport ({len(names)} playlists i.p.v. {expected})")
    return fields, rows


def cache_track(entry):
    t = entry["track"]
    title, artist, album = (t[k] for k in ("title", "artist", "album"))
    if not all(isinstance(s, str) for s in (title, artist, album)) or not title or not artist:
        raise ValueError("Cachemetadata ontbreekt")
    d = float(t["duration"])
    if not isfinite(d) or d <= 0:
        raise ValueError("Ongeldige speelduur")
    ids = []
    for k in ("isrc", "mbid", "spotify"):
        values = t.get(k, [])
        if not isinstance(values, (tuple, list)) or not all(isinstance(v, str) and v for v in values):
            raise ValueError("Ongeldige cache-ID")
        if k == "isrc" and not all(valid_isrc(v) for v in values) or k == "mbid" and not all(valid_mbid(v) for v in values):
            raise ValueError("Ongeldig opname-ID in cache")
        ids.append(tuple(sorted(set(values))))
    return Track(title, artist, album, d, *ids)


def fresh_track(root, raw, cache):
    rel, file = hybrid.safe_rel(raw, root)
    try:
        entry = cache[rel]
        st = file.stat()
        if not file.is_file() or entry.get("sig") != [st.st_size, st.st_mtime_ns]:
            return None
        return cache_track(entry)
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return None


def credits_match(a, b):
    return bool(a.artist and a.artist == b.artist or a.credits & b.credits and
                (a.credits <= b.credits or b.credits <= a.credits))


def versions_match(a, b):
    x, y = a.title, b.title
    return bool(x.base and x.base == y.base and x.variant == y.variant and
                not (x.master and y.master and x.master != y.master) and credits_match(a, b))


def shared_recording(old, new):
    # Spotify tags on a sourced file can simply repeat the requested metadata.
    # Require unique ISRC or recording MBID and reject conflicting known IDs.
    for a, b in ((old.mbid, new.mbid), (old.isrc, new.isrc)):
        if a and b and not set(a) & set(b):
            return ""
    if len(old.mbid) == len(new.mbid) == 1 and old.mbid == new.mbid:
        return "MusicBrainz Recording ID"
    if len(old.isrc) == len(new.isrc) == 1 and old.isrc == new.isrc:
        return "ISRC"
    return ""


def codec_probe(ffprobe, path):
    if not ffprobe:
        return ""
    try:
        result = subprocess.run([ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries",
                                 "stream=codec_name", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=25)
        codes = result.stdout.strip().splitlines()
        return codes[0].strip().lower() if result.returncode == 0 and len(codes) == 1 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def classify(path, probe):
    ext = path.suffix.casefold()
    if ext in KNOWN_LOSSY:
        return "UPGRADE_QUALITY", KNOWN_LOSSY[ext] + " (extensie)"
    if ext in KNOWN_LOSSLESS:
        return "LOSSLESS_FORMAT", ext[1:] + " (extensie)"
    codec = probe(path)
    if codec in {"mp3", "opus", "aac", "vorbis", "mp2", "wmav1", "wmav2", "musepack7", "musepack8"}:
        return "UPGRADE_QUALITY", codec
    if codec in {"flac", "alac", "ape", "wmalossless"} or codec.startswith("pcm_"):
        return "LOSSLESS_FORMAT", codec
    return "UNKNOWN", codec or "onbekend"


def flac_index(cache):
    index = defaultdict(set)
    for path, entry in cache.items():
        if Path(path).suffix.casefold() != ".flac":
            continue
        try:
            t = cache_track(entry)
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        for k, values in (("mb", t.mbid), ("isrc", t.isrc)):
            if len(values) == 1:
                index[k, values[0]].add(path)
    return index


def replacement(row, old, root, cache, index, probe):
    if old is None:
        return None, "Bestand of metadata-cache verouderd; opnieuw scannen"
    wanted = Track(row["Titel"], row["Artiest"], row["Album"], old.duration)
    a, w = Prepared.build(old), Prepared.build(wanted)
    if not versions_match(a, w):
        return None, "Huidige versie onvoldoende bevestigd; eerst versie controleren"
    paths = set()
    for k, values in (("mb", old.mbid), ("isrc", old.isrc)):
        if len(values) == 1:
            paths.update(index.get((k, values[0]), ()))
    ranked = []
    for raw in paths:
        candidate = fresh_track(root, raw, cache)
        if candidate is None:
            continue
        proof = shared_recording(old, candidate)
        b = Prepared.build(candidate)
        delta = abs(old.duration - candidate.duration)
        if not proof or delta > 2 or not versions_match(a, b) or not versions_match(w, b):
            continue
        rel, file = hybrid.safe_rel(raw, root)
        ranked.append((proof == "MusicBrainz Recording ID", bool(a.album and a.album == b.album), -delta, rel, proof, file))
    for _, _, _, rel, proof, file in sorted(ranked, reverse=True):
        # Never treat a renamed MP3 as FLAC. Codec checks cannot establish
        # whether a source was previously transcoded from a lossy file.
        if probe(file) == "flac":
            # Probe reads may race with an importer; verify the signature again.
            if fresh_track(root, rel, cache) is not None:
                return rel, f"FLAC-codec + gedeelde {proof} + versie + speelduur binnen 2 s"
    return None, "Nog geen geverifieerde FLAC van dezelfde versie"


def stage(rows, root, cache, probe):
    result, quality, stats = [], [], Counter()
    index = flac_index(cache)
    formats, replacements = {}, {}
    for row in rows:
        r = {**row, **dict.fromkeys(FIELDS, "")}
        status = row["Status"]
        stats[status] += 1
        if status != "Geen betrouwbare match":
            rel, file = hybrid.safe_rel(row["Bibliotheek-pad"], root)
            if not file.is_file():
                raise ValueError(f"Geselecteerd audiobestand ontbreekt: {rel}")
            if status == "UPGRADE":
                r["Kwaliteitsstatus"] = "VERSION_FIRST"
                r["Kwaliteitsreden"] = "Eerst de gewenste versie, ook als die lossy is"
            else:
                if rel not in formats:
                    formats[rel] = classify(file, probe)
                q, codec = formats[rel]
                r["Kwaliteitsstatus"], r["Kwaliteitscodec"] = q, codec
                if q == "UPGRADE_QUALITY":
                    # Desired metadata can differ across playlists using one file.
                    k = (rel, row["Titel"], row["Artiest"], row["Album"])
                    if k not in replacements:
                        replacements[k] = replacement(row, fresh_track(root, rel, cache), root, cache, index, probe)
                    new, reason = replacements[k]
                    r["Kwaliteitsreden"] = reason
                    if new and fresh_track(root, rel, cache) is None:
                        new = None
                        r["Kwaliteitsreden"] = "Huidig bestand gewijzigd; opnieuw scannen"
                    if new:
                        r.update({"Bibliotheek-pad": new, "Kwaliteitsstatus": "LOSSLESS_FORMAT",
                                  "Kwaliteitscodec": "flac (ffprobe)", "Oorspronkelijk audiopad": rel})
                        stats["vervangen"] += 1
                    quality.append(r)
                elif q == "LOSSLESS_FORMAT":
                    r["Kwaliteitsreden"] = "Lossless-formaat; oorspronkelijke bronkwaliteit niet bewezen"
                else:
                    r["Kwaliteitsreden"] = "Codec/kwaliteit nog controleren"
                stats[r["Kwaliteitsstatus"]] += 1
        result.append(r)
    return result, quality, stats


def wanted_worklist(rows):
    groups = defaultdict(list)
    for r in rows:
        if r["Status"] != "OK":
            # Exact metadata grouping only; do not strip a remix or album name.
            groups[tuple(norm(r[k]) for k in ("Artiest", "Titel", "Album"))].append(r)
    result = []
    for g in groups.values():
        first = g[0]
        missing = sum(r["Status"] == "Geen betrouwbare match" for r in g)
        result.append([first["Artiest"], first["Titel"], first["Album"], len(g), missing, len(g) - missing,
                       " | ".join(sorted({r["Playlist"] for r in g}, key=str.casefold))])
    return sorted(result, key=lambda a: (-a[4], -a[3], a[0].casefold(), a[1].casefold()))


def run(argv=None):
    base = Path(r"D:\Music\Data\MatchV2")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--report", type=Path, default=base / "Upgrade" / "modpod-upgrade-details.csv")
    ap.add_argument("--cache", type=Path, default=base / "modpod-v2-cache.json")
    ap.add_argument("--library", type=Path, default=Path(r"D:\Music\Library"))
    ap.add_argument("--report-dir", type=Path, default=base / "Quality")
    ap.add_argument("--expected-playlists", type=int, default=15)
    ap.add_argument("--ffprobe")
    args = ap.parse_args(argv)
    try:
        root, out = args.library.resolve(), args.report_dir.resolve()
        if not root.is_dir() or out.is_relative_to(root) or out == args.report.resolve().parent:
            raise ValueError("Gebruik een aparte rapportmap buiten de bibliotheek en het invoerrapport")
        outputs = [out / name for name in ("modpod-quality-details.csv", "modpod-quality-worklist.csv", "modpod-aanvullen-mp3.csv")]
        if any(p.resolve() in {args.report.resolve(), args.cache.resolve()} or p.resolve().is_relative_to(root) for p in outputs):
            raise ValueError("Uitvoer mag geen bronbestand vervangen")
        fields, rows = read_report(args.report, args.expected_playlists)
        data = json.loads(args.cache.read_text(encoding="utf-8"))
        if data.get("schema") != 1 or not isinstance(data.get("entries"), dict) or Path(data["root"]).resolve() != root:
            raise ValueError("Cache hoort niet bij deze bibliotheek")
        ffprobe = args.ffprobe or shutil.which("ffprobe")
        memo = {}
        def probe(file):
            if file not in memo:
                memo[file] = codec_probe(ffprobe, file)
            return memo[file]
        result, quality, stats = stage(rows, root, data["entries"], probe)
        worklist = wanted_worklist(result)
        out.mkdir(parents=True, exist_ok=True)
        headers = fields + FIELDS
        hybrid.write_csv(outputs[0], headers, ([r[k] for k in headers] for r in result))
        hybrid.write_csv(outputs[1], headers, ([r[k] for k in headers] for r in quality))
        hybrid.write_csv(outputs[2], ["Artiest", "Titel", "Album", "Playlistregels", "Zonder vervanger", "Tijdelijke versie", "Playlists"], worklist)
        print(f"Betrouwbare koppelingen: {stats['OK']}/{len(result)}; tijdelijke versies: {stats['UPGRADE']}")
        print(f"Lossless-formaat (betrouwbare versie): {stats['LOSSLESS_FORMAT']} regels")
        print(f"Kwaliteit te upgraden: {stats['UPGRADE_QUALITY']}; vervangen door geverifieerd FLAC-formaat: {stats['vervangen']}; onbekend: {stats['UNKNOWN']}")
        print(f"Gewenste versies om aan te vullen: {len(worklist)} unieke metadatagroepen")
        if not ffprobe:
            print("LET OP: ffprobe ontbreekt; geen FLAC-kandidaten gepromoveerd")
        print(f"Rapporten: {out}\nALLEEN PROEFSTAGING: geen downloads, tags, muziekbestanden, productie of iPod gewijzigd.")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, csv.Error) as exc:
        sys.exit(f"STOP: {exc}")


if __name__ == "__main__":
    run()
