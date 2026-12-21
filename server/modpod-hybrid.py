#!/usr/bin/env python3
"""Stage an additive-only hybrid details report from live and experimental snapshots.

Reads audio file signatures; writes only isolated experimental reports.
Never publishes to the production share or modifies music.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path, PurePosixPath
import sys
import unicodedata

from modpod_match_v2 import compact

DETAILS = ["Playlist", "Volgorde", "Titel", "Artiest", "Album", "Status", "Bibliotheek-pad"]
EXPERIMENT = {"Playlist", "Volgorde", "Titel", "Artiest", "Album", "MB-pad", "MB-status",
              "MB-reden", "Override-key", "v0.1-pad"}
ID_REASONS = {"ISRC", "Spotify-ID", "MusicBrainz Recording ID", "ISRC -> MusicBrainz",
              "ISRC -> MusicBrainz bevestigd; speelduur binnen 8 s", "Handmatige bevestiging"}
METADATA_REASONS = {"Titel + volledige artiestcredits + speelduur",
                    "Titel + overlappende credits + album + speelduur",
                    "Dezelfde expliciete versie + artiestcredits + speelduur"}
AUDIO = {".flac", ".mp3", ".opus", ".ogg", ".oga", ".m4a", ".aac", ".wav", ".aiff",
         ".aif", ".ape", ".wv", ".alac", ".wma", ".mpc"}


def playlist_key(name):
    key = compact(name)
    if key in {"liked", "likedsongs"}:
        return "liked"
    return key or unicodedata.normalize("NFC", name).replace("\ufe0f", "").strip().casefold()


def metadata(row):
    return tuple(unicodedata.normalize("NFC", row[k]).strip().casefold()
                 for k in ("Titel", "Artiest", "Album"))


def read_snapshot(path, required, status_column, path_column, expected, accepted):
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not required <= set(reader.fieldnames or []):
            raise ValueError(f"Ongeldig rapportformaat: {path.name}")
        rows = list(reader)
    names, positions, indexed = {}, defaultdict(set), {}
    for row in rows:
        try:
            n = int(row["Volgorde"])
        except (ValueError, TypeError):
            raise ValueError(f"Ongeldige volgorde in {path.name}") from None
        name = row["Playlist"]
        key = playlist_key(name) if name else ""
        if (not key or not 1 <= n or not row["Titel"] or not row["Artiest"]
                or (key, n) in indexed or key in names and names[key] != name):
            raise ValueError(f"Dubbele of onvolledige playlistregel in {path.name}")
        status, value = row[status_column], row[path_column]
        if status not in accepted or bool(value) != (status == "OK"):
            raise ValueError(f"Ongeldige status/pad combinatie in {path.name}")
        names[key] = name
        indexed[key, n] = row
        positions[key].add(n)
    if len(names) != expected or expected < 1:
        raise ValueError(f"{path.name}: {len(names)} playlists i.p.v. {expected}")
    for key, values in positions.items():
        if values != set(range(1, len(values) + 1)):
            raise ValueError(f"Onvolledige volgorde in {path.name}: {names[key]}")
    return indexed


def safe_rel(raw, root):
    if not raw or any(c in raw for c in ("\r", "\n", ":", "\x00")):
        raise ValueError("Ongeldig bibliotheekpad")
    cleaned = raw.replace("\\", "/")
    rel = PurePosixPath(cleaned)
    if rel.is_absolute() or any(p in {"", ".", ".."} for p in cleaned.split("/")) or rel.suffix.lower() not in AUDIO:
        raise ValueError(f"Onveilig of ongeldig bibliotheekpad: {raw}")
    file = root.joinpath(*rel.parts)
    if not file.resolve().is_relative_to(root):
        raise ValueError(f"Pad buiten bibliotheek: {raw}")
    return rel.as_posix(), file


def stage(live, experimental, cache, root, include_metadata):
    if live.keys() != experimental.keys():
        raise ValueError("Live rapport en experimenteel rapport hebben verschillende playlistregels. Maak beide opnieuw.")
    for key, row in live.items():
        if metadata(row) != metadata(experimental[key]):
            raise ValueError(f"Playlistmetadata wijkt af: {row['Playlist']} #{row['Volgorde']}. Maak beide rapporten met dezelfde CSV-exports.")
    stats = Counter()
    details, proposals = [], []
    selected_files = set()
    for key, row in live.items():
        result = {k: row[k] for k in DETAILS}
        proposed = experimental[key]
        old, new = row["Bibliotheek-pad"], proposed["MB-pad"]
        if old:
            rel, file = safe_rel(old, root)
            if not file.is_file():
                raise ValueError(f"Bestaand productiebestand ontbreekt: {old}; vernieuw het live rapport")
            selected_files.add(rel)
            stats["behouden"] += 1
            if not new or old.replace("\\", "/").casefold() != new.replace("\\", "/").casefold():
                stats["beschermd"] += 1
        elif new:
            stats["voorgesteld"] += 1
            rel, file = safe_rel(new, root)
            reason = proposed["MB-reden"]
            kind = "identifier" if reason in ID_REASONS else "metadata" if reason in METADATA_REASONS else "review"
            use = kind == "identifier" or kind == "metadata" and include_metadata
            # Validate candidate against the metadata scan snapshot.
            try:
                entry = cache.get(rel, {})
                stat = file.stat()
                fresh = file.is_file() and entry.get("sig") == [stat.st_size, stat.st_mtime_ns]
            except OSError:
                fresh = False
            if not fresh:
                use = False
                decision = "Verouderd/ontbreekt; opnieuw scannen"
                stats["verouderd"] += 1
            elif use:
                decision = "Opgenomen in proefrapport"
                stats["toegevoegd"] += 1
                stats["toegevoegd-" + kind] += 1
                result["Status"], result["Bibliotheek-pad"] = "OK", rel
                selected_files.add(rel)
            else:
                decision = "Nog controleren"
                stats["uitgesteld"] += 1
            proposals.append([row[k] for k in ("Playlist", "Volgorde", "Titel", "Artiest", "Album")]
                             + [proposed["Override-key"], rel, kind, reason, decision])
        details.append(result)
    stats["unieke bestanden"] = len(selected_files)
    return details, proposals, stats


def write_csv(path, headers, rows):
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


def run(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--live", type=Path, default=Path(r"D:\Music\Sync\modpod-voortgang-details.csv"))
    ap.add_argument("--comparison", type=Path, default=Path(r"D:\Music\Data\MatchV2\modpod-v2-mb-comparison.csv"))
    ap.add_argument("--library", type=Path, default=Path(r"D:\Music\Library"))
    ap.add_argument("--expected-playlists", type=int, default=15)
    ap.add_argument("--include-metadata-matches", action="store_true",
                    help="include conservative metadata-only gains in experiment; review before sync")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    try:
        root = args.library.resolve()
        if not root.is_dir():
            raise ValueError("Bibliotheek ontbreekt")
        live_path, comparison_path = args.live.resolve(), args.comparison.resolve()
        output = comparison_path.parent / "Hybrid"
        if output.resolve().is_relative_to(root) or output.resolve().is_relative_to(live_path.parent):
            raise ValueError("Gebruik een aparte experimentele rapportmap buiten de productieshare")
        live = read_snapshot(live_path, set(DETAILS), "Status", "Bibliotheek-pad",
                             args.expected_playlists, {"OK", "Geen betrouwbare match"})
        comparison = read_snapshot(comparison_path, EXPERIMENT, "MB-status", "MB-pad",
                                   args.expected_playlists, {"OK", "Review", "Missing"})
        cache = json.loads((comparison_path.parent / "modpod-v2-cache.json").read_text(encoding="utf-8"))
        if not isinstance(cache, dict) or cache.get("schema") != 1 or not isinstance(cache.get("entries"), dict) or not cache.get("root") or Path(cache["root"]).resolve() != root:
            raise ValueError("Metadata-cache ontbreekt, is ongeldig of hoort bij een andere bibliotheek")
        details, proposals, stats = stage(live, comparison, cache["entries"], root, args.include_metadata_matches)
        output.mkdir(parents=True, exist_ok=True)
        detail_path = output / "modpod-hybrid-details.csv"
        proposal_path = output / "modpod-hybrid-proposals.csv"
        write_csv(detail_path, DETAILS, ([row[k] for k in DETAILS] for row in details))
        write_csv(proposal_path, ["Playlist", "Volgorde", "Titel", "Artiest", "Album", "Override-key",
                                 "Bibliotheek-pad", "Bewijs", "Reden", "Besluit"], proposals)
        count = len(details)
        kept, added = stats["behouden"], stats["toegevoegd"]
        print(f"Live behouden: {kept}/{count}")
        print(f"Beschermde oude koppelingen (experimenteel afwijkend/ontbrekend): {stats['beschermd']}")
        print(f"Nieuwe voorstellen: {stats['voorgesteld']}; toegevoegd aan proefrapport: {added}")
        print(f"  ID/handmatig: {stats['toegevoegd-identifier']}; metadata: {stats['toegevoegd-metadata']}")
        print(f"  Nog te controleren: {stats['uitgesteld']}; verouderde bestanden: {stats['verouderd']}")
        print(f"Hybride: {kept} -> {kept+added}/{count} ({100*(kept+added)/count:.2f}%)")
        print(f"Unieke audiopaden: {stats['unieke bestanden']}")
        print(f"Rapport: {detail_path}\nVoorstellen: {proposal_path}")
        print("ALLEEN PROEFSTAGING: geen productierapport, muziek, playlists, automatische taken of iPod gewijzigd.")
    except (OSError, ValueError, UnicodeError, csv.Error, TypeError) as exc:
        sys.exit(f"STOP: {exc}")


if __name__ == "__main__":
    run()
