#!/usr/bin/env python3
"""Stage temporary alternate recordings; trusted hybrid matches always win.
No downloads, tag changes, production report writes or file moves.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import importlib.util
import json
from math import isfinite
from pathlib import Path
import sys
import unicodedata

from modpod_match_v2 import Prepared, Track

spec = importlib.util.spec_from_file_location("modpod_hybrid", Path(__file__).with_name("modpod-hybrid.py"))
hybrid = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hybrid)
DETAILS = hybrid.DETAILS
EXTRA = ["Gewenste duur (s)", "Vervangende titel", "Vervangende artiest", "Vervangend album",
         "Vervangende duur (s)", "Verschil duur (s)", "Aantal kandidaten", "Upgrade-reden"]
AUDIT = {"Playlist", "Volgorde", "Gezochte titel", "Gezochte artiest", "Gezocht album", "Spotify duur (s)",
         "Kandidaat bestand", "Kandidaat titel", "Kandidaat artiest", "Kandidaat album", "Kandidaat duur (s)",
         "Reden/kandidaat", "Aantal kandidaten"}


def norm(value):
    return unicodedata.normalize("NFC", value).strip().casefold()


def duration(value):
    result = float(value)
    if not isfinite(result) or result < 0:
        raise ValueError("Ongeldige speelduur")
    return result


def audit_key(row):
    n = int(row["Volgorde"])
    name = hybrid.playlist_key(row["Playlist"])
    if not name or n < 1:
        raise ValueError("Ongeldige auditregel")
    return name, n


def read_audit(path, trusted):
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not AUDIT <= set(reader.fieldnames or []):
            raise ValueError("Gebruik het volledige modpod-match-audit.csv rapport")
        rows = {}
        for row in reader:
            k = audit_key(row)
            if k in rows or k not in trusted:
                raise ValueError("Audit en hybride rapport horen niet bij dezelfde playlistregels")
            base = trusted[k]
            wanted = tuple(norm(row[title]) for title in ("Gezochte titel", "Gezochte artiest", "Gezocht album"))
            if wanted != hybrid.metadata(base):
                raise ValueError(f"Auditmetadata wijkt af: {base['Playlist']} #{base['Volgorde']}")
            count = int(row["Aantal kandidaten"])
            if count < 0 or bool(row["Kandidaat bestand"]) != bool(count):
                raise ValueError("Audit bevat tegenstrijdige kandidaatinfo")
            duration(row["Spotify duur (s)"])
            rows[k] = row
    unresolved = {k for k, row in trusted.items() if row["Status"] != "OK"}
    if not unresolved <= rows.keys():
        raise ValueError("Audit mist nog niet betrouwbaar gematchte playlistregels; maak hem opnieuw")
    return rows


def eligible(wanted, actual):
    """No fuzzy matches: exact normalized base title and consistent credit sets.
    Different editions, timing, edits and remixes may be temporary substitutes.
    """
    a, b = Prepared.build(wanted), Prepared.build(actual)
    if not a.title.base or a.title.base != b.title.base:
        return False, "Basistitel wijkt af; handmatig controleren"
    same_credit = bool(a.artist and a.artist == b.artist)
    subset = bool(a.credits & b.credits) and (a.credits <= b.credits or b.credits <= a.credits)
    if not (same_credit or subset):
        return False, "Artiestcredits onvoldoende consistent; handmatig controleren"
    if not (wanted.duration > 0 and actual.duration > 0):
        return False, "Speelduur ontbreekt; handmatig controleren"
    return True, "Zelfde basistitel en consistente artiestcredits; tijdelijke uitvoering"


def candidate(row, root, cache):
    raw = Path(row["Kandidaat bestand"])
    if not raw.is_absolute() or ".." in raw.parts:
        raise ValueError("Auditkandidaat heeft geen veilig absoluut pad")
    try:
        rel = raw.resolve().relative_to(root).as_posix()
    except ValueError:
        raise ValueError("Auditkandidaat ligt buiten muziekbibliotheek") from None
    rel, file = hybrid.safe_rel(rel, root)
    entry = cache.get(rel, {})
    try:
        stat = file.stat()
        current = file.is_file() and entry.get("sig") == [stat.st_size, stat.st_mtime_ns]
        if not current:
            return rel, None, "Bestand ontbreekt of is gewijzigd; opnieuw scannen"
        meta = entry["track"]
        actual = Track(meta["title"], meta["artist"], meta["album"], duration(meta["duration"]))
        audit_meta = tuple(norm(row[k]) for k in ("Kandidaat titel", "Kandidaat artiest", "Kandidaat album"))
        if tuple(norm(v) for v in (actual.title, actual.artist, actual.album)) != audit_meta or abs(actual.duration - duration(row["Kandidaat duur (s)"])) > .11:
            return rel, None, "Kandidaatmetadata wijkt af; vernieuw audit"
    except (OSError, KeyError, TypeError, ValueError):
        return rel, None, "Cache of kandidaat ontbreekt; opnieuw scannen"
    return rel, actual, ""


def stage(trusted, audit, cache, root):
    details, proposals, counts = [], [], Counter()
    for k, row in trusted.items():
        result = {field: row[field] for field in DETAILS}
        result.update(dict.fromkeys(EXTRA, ""))
        if row["Status"] == "OK":
            # Never replace an accepted recording with a fallback.
            _, file = hybrid.safe_rel(row["Bibliotheek-pad"], root)
            if not file.is_file():
                raise ValueError(f"Betrouwbaar bestand ontbreekt: {row['Bibliotheek-pad']}")
            counts["OK"] += 1
        else:
            source = audit[k]
            wanted = Track(row["Titel"], row["Artiest"], row["Album"], duration(source["Spotify duur (s)"]))
            if not source["Kandidaat bestand"]:
                counts["geen kandidaat"] += 1
            else:
                rel, actual, problem = candidate(source, root, cache)
                allowed, why = eligible(wanted, actual) if actual else (False, problem)
                proof = {"Gewenste duur (s)": round(wanted.duration, 1),
                         "Vervangende titel": source["Kandidaat titel"],
                         "Vervangende artiest": source["Kandidaat artiest"],
                         "Vervangend album": source["Kandidaat album"],
                         "Vervangende duur (s)": source["Kandidaat duur (s)"],
                         "Verschil duur (s)": round(abs(wanted.duration - duration(source["Kandidaat duur (s)"])), 1),
                         "Aantal kandidaten": source["Aantal kandidaten"],
                         "Upgrade-reden": f"{why} | {source['Reden/kandidaat']}"}
                proposal = {**result, **proof, "Bibliotheek-pad": rel,
                            "Besluit": "UPGRADE" if allowed else "Controle nodig"}
                proposals.append(proposal)
                if allowed:
                    result.update(proof, Status="UPGRADE", **{"Bibliotheek-pad": rel})
                    counts["UPGRADE"] += 1
                else:
                    counts["controle"] += 1
        details.append(result)
    return details, proposals, counts


def run(argv=None):
    base = Path(r"D:\Music\Data\MatchV2")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--hybrid", type=Path, default=base / "Hybrid" / "modpod-hybrid-details.csv")
    ap.add_argument("--audit", type=Path, default=Path(r"D:\Music\Data\modpod-match-audit-nieuw.csv"))
    ap.add_argument("--cache", type=Path, default=base / "modpod-v2-cache.json")
    ap.add_argument("--library", type=Path, default=Path(r"D:\Music\Library"))
    ap.add_argument("--report-dir", type=Path, default=base / "Upgrade")
    ap.add_argument("--expected-playlists", type=int, default=15)
    args = ap.parse_args(argv)
    try:
        root, out = args.library.resolve(), args.report_dir.resolve()
        if not root.is_dir() or out.is_relative_to(root) or out == args.hybrid.resolve().parent:
            raise ValueError("Gebruik een aparte rapportmap buiten de bibliotheek en hybride rapportmap")
        inputs = {args.hybrid.resolve(), args.audit.resolve(), args.cache.resolve()}
        outputs = {out / "modpod-upgrade-details.csv", out / "modpod-upgrade-proposals.csv"}
        if any(p.resolve() in inputs or p.resolve().is_relative_to(root) for p in outputs):
            raise ValueError("Uitvoer mag geen invoer of bibliotheekbestand vervangen")
        trusted = hybrid.read_snapshot(args.hybrid, set(DETAILS), "Status", "Bibliotheek-pad",
                                       args.expected_playlists, {"OK", "Geen betrouwbare match"})
        audit = read_audit(args.audit, trusted)
        data = json.loads(args.cache.read_text(encoding="utf-8"))
        if data.get("schema") != 1 or not isinstance(data.get("entries"), dict) or Path(data["root"]).resolve() != root:
            raise ValueError("Metadata-cache hoort niet bij deze bibliotheek")
        details, proposals, stats = stage(trusted, audit, data["entries"], root)
        out.mkdir(parents=True, exist_ok=True)
        fields = DETAILS + EXTRA
        hybrid.write_csv(out / "modpod-upgrade-details.csv", fields, ([r[k] for k in fields] for r in details))
        hybrid.write_csv(out / "modpod-upgrade-proposals.csv", fields + ["Besluit"],
                         ([r[k] for k in fields + ["Besluit"]] for r in proposals))
        n, ok, alt = len(details), stats["OK"], stats["UPGRADE"]
        print(f"Betrouwbaar behouden: {ok}/{n} ({100*ok/n:.2f}%)")
        print(f"Tijdelijke UPGRADE-koppelingen: {alt}; controle nodig: {stats['controle']}; geen kandidaat: {stats['geen kandidaat']}")
        print(f"Speelbaar: {ok+alt}/{n} ({100*(ok+alt)/n:.2f}%) | zonder vervanger: {n-ok-alt}")
        print(f"Rapporten: {out}")
        print("ALLEEN PROEFSTAGING: geen productierapport, tags, muziek of iPod gewijzigd.")
    except (OSError, ValueError, TypeError, KeyError, csv.Error, AttributeError) as exc:
        sys.exit(f"STOP: {exc}")


if __name__ == "__main__":
    run()
