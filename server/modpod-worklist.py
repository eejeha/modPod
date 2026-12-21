#!/usr/bin/env python3
"""Read experimental comparison reports; separate local review from apparent missing tracks.

No scanning, network requests, music changes or downloads.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from pathlib import Path
import sys
import unicodedata

from modpod_match_v2 import title_norm, credit_full
from modpod_mb_resolver import valid_isrc

REQUIRED = {"Playlist", "Volgorde", "Titel", "Artiest", "Album", "v0.1-pad",
            "v0.2-pad", "Kandidaat", "Alternatieven", "Reden", "Override-key",
            "ISRC", "MB-lookup", "MB-recording-ID", "MB-pad", "MB-status", "MB-reden"}
HEADERS = ["Categorie", "Titel", "Artiest", "Album(s)", "ISRC(s)", "Override-keys",
           "Playlistregels", "Playlists", "v0.1-paden", "Experimentele paden",
           "Kandidaten", "Alternatieven", "Redenen", "MB-lookup", "MB-recording-ID's",
           "Regelstatussen"]
PRIORITY = {"lost": 0, "changed": 1, "mixed": 2, "gained": 3, "review": 4,
            "missing": 5, "retained": 6}


def read_rows(path, expected):
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not REQUIRED <= set(reader.fieldnames or []):
            raise ValueError("Gebruik het volledige modpod-v2-mb-comparison.csv rapport")
        rows = list(reader)
    if not rows or expected < 1:
        raise ValueError("Leeg rapport of ongeldig verwacht aantal playlists")
    seen, lists = set(), set()
    for row in rows:
        try:
            n = int(row["Volgorde"])
        except (ValueError, TypeError):
            raise ValueError("Ongeldige playlistvolgorde") from None
        name = row["Playlist"]
        key = (unicodedata.normalize("NFC", name).casefold(), n) if name else ("", n)
        if (not name or n < 1 or key in seen or not row["Override-key"]
                or not row["Titel"] or not row["Artiest"]):
            raise ValueError("Onvolledige of dubbele playlistregel")
        seen.add(key)
        lists.add(key[0])
        if row["MB-status"] not in {"OK", "Review", "Missing"} or bool(row["MB-pad"]) != (row["MB-status"] == "OK"):
            raise ValueError("Status en pad zijn niet consistent")
    if len(lists) != expected:
        raise ValueError(f"{len(lists)} playlists gevonden; verwacht {expected}. Geen werkbestanden gewijzigd.")
    return rows


def row_state(row):
    old, new = row["v0.1-pad"], row["MB-pad"]
    if old and new:
        return "retained" if old == new else "changed"
    if old:
        return "lost"
    if new:
        return "gained"
    if row["MB-status"] == "Review" or row["Kandidaat"] or row["Alternatieven"] or row["MB-lookup"] == "review":
        return "review"
    return "missing"


def group_key(row):
    # Prefer a source ISRC only together with the whole title and artist credit.
    # Otherwise use the stable exact source key (often Spotify track ID).
    code = row["ISRC"]
    title, artist = title_norm(row["Titel"]), credit_full(row["Artiest"])
    if valid_isrc(code) and title and artist:
        return ("isrc+metadata", code, title, artist)
    return ("source", row["Override-key"])


def joined(items):
    return " | ".join(sorted(set(v for v in items if v), key=str.casefold))


def make_worklists(rows):
    groups = defaultdict(list)
    by_source = defaultdict(set)
    for row in rows:
        key = group_key(row)
        groups[key].append(row)
        by_source[row["Override-key"]].add(key)
    # A single Spotify track may have inconsistent exported identifiers.
    # Do not recommend it as missing if another occurrence has a local candidate.
    source_has_local = {source for source, keys in by_source.items()
                        if any(row_state(r) != "missing" for key in keys for r in groups[key])}
    counts = Counter(row_state(row) for row in rows)
    group_counts = Counter()
    review, missing = [], []
    for group in groups.values():
        states = Counter(row_state(row) for row in group)
        available = bool(states["retained"] or states["gained"] or states["changed"])
        unresolved = bool(states["lost"] or states["review"] or states["missing"])
        if states["lost"]:
            category = "lost"
        elif states["changed"]:
            category = "changed"
        elif available and unresolved:
            category = "mixed"
        elif states["gained"]:
            category = "gained"
        elif states["review"]:
            category = "review"
        elif states["missing"]:
            category = ("mixed" if any(r["Override-key"] in source_has_local for r in group) else "missing")
        else:
            category = "retained"
        group_counts[category] += 1
        if category == "retained":
            continue
        first = group[0]
        result = [category, first["Titel"], first["Artiest"], joined(r["Album"] for r in group),
                  joined(r["ISRC"] for r in group), joined(r["Override-key"] for r in group),
                  len(group), joined(r["Playlist"] for r in group),
                  joined(r["v0.1-pad"] for r in group), joined(r["MB-pad"] for r in group),
                  joined(r["Kandidaat"] for r in group), joined(r["Alternatieven"] for r in group),
                  joined(r["MB-reden"] or r["Reden"] for r in group), joined(r["MB-lookup"] for r in group),
                  joined(r["MB-recording-ID"] for r in group), joined(f"{k}: {v}" for k, v in states.items())]
        (missing if category == "missing" else review).append(result)
    sort = lambda r: (PRIORITY[r[0]], -r[6], r[2].casefold(), r[1].casefold())
    review.sort(key=sort)
    missing.sort(key=sort)
    return review, missing, counts, group_counts


def save(path, rows):
    tmp = path.with_suffix(".tmp")
    try:
        with tmp.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(HEADERS)
            writer.writerows(rows)
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink()


def run(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--report", type=Path, default=Path(r"D:\Music\Data\MatchV2\modpod-v2-mb-comparison.csv"))
    ap.add_argument("--expected-playlists", type=int, default=15)
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    try:
        rows = read_rows(args.report, args.expected_playlists)
        review, missing, counts, group_counts = make_worklists(rows)
        directory = args.report.parent
        review_path = directory / "modpod-controlelijst.csv"
        missing_path = directory / "modpod-ontbreekt-uniek.csv"
        if args.report.resolve() in {review_path.resolve(), missing_path.resolve()}:
            raise ValueError("Invoerpad mag geen uitvoerpad zijn")
        save(review_path, review)
        save(missing_path, missing)
        print(f"{'Categorie':15} {'Playlistregels':>14} {'Unieke groepen':>15}")
        for key in PRIORITY:
            print(f"{key:15} {counts[key]:14} {group_counts[key]:15}")
        print(f"\nControlelijst: {len(review)} groepen — {review_path}")
        print(f"Niet gevonden: {len(missing)} groepen — {missing_path}")
        print("Niet gevonden betekent: geen kandidaat volgens deze matcher; niet bewezen afwezig.")
        print("Groepen: ISRC + genormaliseerde titel/artiest, anders bron-ID; geen audio-identificatie.")
        print("Geen muziek, playlists, live rapporten of iPod gewijzigd.")
    except (OSError, ValueError, UnicodeError, csv.Error) as exc:
        sys.exit(f"STOP: {exc}")


if __name__ == "__main__":
    run()
