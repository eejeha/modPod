#!/usr/bin/env python3
"""Read-only diagnostic of rejected modPod playlist matches. No downloads or tag edits."""
import argparse
import collections
import csv
import difflib
import importlib.util
import json
import math
import re
import sys
from pathlib import Path

def load_matcher(path):
    spec = importlib.util.spec_from_file_location("modpod_voortgang", path)
    if not spec or not spec.loader:
        raise ValueError(f"Matcher niet gevonden: {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cache", type=Path, default=Path(r"D:\Music\Sync\modpod-voortgang-cache.json"))
    ap.add_argument("--csv-dir", type=Path, default=Path(r"D:\Music\Playlists"))
    ap.add_argument("--output", type=Path, default=Path(r"D:\Music\Data\modpod-match-audit.csv"))
    ap.add_argument("--expected-playlists", type=int, default=15)
    ap.add_argument("--matcher", type=Path, default=Path(__file__).with_name("modpod-voortgang.py"))
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    matcher = load_matcher(args.matcher)
    norm, artist_key, primary, title_keys = matcher.norm, matcher.artist_key, matcher.primary_artist, matcher.title_keys
    playlists = matcher.load_playlists(args.csv_dir)
    if args.expected_playlists < 1 or len(playlists) != args.expected_playlists:
        sys.exit(f"STOP: {len(playlists)} playlists geladen; verwacht {args.expected_playlists}.")
    cache = json.loads(args.cache.read_text(encoding="utf-8"))
    index = collections.defaultdict(list)
    by_artist = collections.defaultdict(set)
    by_album = collections.defaultdict(set)
    entries = {}
    stale = 0

    def credits(s):
        return {artist_key(t) for t in re.split(r"\s*(?:[,;]|\bfeat\.?\s+|\bfeaturing\s+|\bft\.?\s+|\s+&\s+)\s*", s, flags=re.I) if artist_key(t)}

    for raw, entry in cache.items():
        path = Path(raw)
        try:
            sig, meta = entry
            st = path.stat()
            if [st.st_size, st.st_mtime_ns] != sig or not path.is_file():
                stale += 1
                continue
            t, a, album, duration = meta
            duration = float(duration)
            if not isinstance(t, str) or not isinstance(a, str) or not isinstance(album, str) or not math.isfinite(duration) or not t or not a:
                stale += 1
                continue
        except (OSError, ValueError, TypeError):
            stale += 1
            continue
        meta = (t, a, album, duration)
        entries[path] = meta
        for tk in title_keys(t):
            index[tk].append((path, meta))
        for ak in credits(a) | {artist_key(a), primary(a)}:
            if ak:
                by_artist[ak].add(path)
        if norm(album):
            by_album[norm(album)].add(path)

    if not entries:
        sys.exit("STOP: geen geldige metadata in cache. Vernieuw eerst modPod-Voortgang.")
    print(f"\n{len(entries)} bruikbare bestanden in cache; {stale} verlopen entries overgeslagen.")
    if stale:
        print("LET OP: vernieuw het serverrapport als veel cache-entries verlopen zijn.")
    rows = []
    summary = collections.Counter()
    checked = 0
    matched = 0
    memo = {}

    def base_title(title):
        # For diagnostics only: recognize a different mix/edit of the same song.
        marker = r"\b(?:mix|remix|edit|version|live|remaster(?:ed)?|demo|acoustic|radio|extended|instrumental|mono|stereo)\b"
        suffix = re.search(r"(?:\s+[-–—]\s+|\s*[\[(])([^\])]+)[\])]?$", title)
        if suffix and re.search(marker, suffix.group(1), re.I):
            return norm(title[:suffix.start()])
        return norm(title)

    def candidates(track):
        t, a, album, seconds = track
        nt, na, nl = norm(t), artist_key(a), norm(album)
        ca = credits(a)
        possible = {path for k in title_keys(t) for path, _ in index.get(k, [])}
        for ak in ca | {na, primary(a)}:
            if ak:
                possible.update(by_artist.get(ak, ()))
        if nl:
            possible.update(by_album.get(nl, ()))
        results = []
        for p in possible:
            lt, la, lal, ld = entries[p]
            exact_t = nt == norm(lt)
            exact_a = na == artist_key(la)
            album_ok = bool(nl and nl == norm(lal))
            similar_artist = exact_a or bool(ca & credits(la)) or bool(primary(a) and primary(a) == primary(la))
            delta = abs(ld-seconds) if ld > 0 and seconds > 0 else None
            close = delta is not None and delta <= 8
            title_similarity = 1.0 if exact_t else difflib.SequenceMatcher(None, nt, norm(lt)).ratio()

            if exact_t and exact_a:
                if delta is not None and delta > 8:
                    category = "Speelduur/andere uitvoering"
                    confidence = 4
                else:
                    category = "Onvolledige metadata"
                    confidence = 5
            elif exact_t and similar_artist:
                category = "Artiestcredit afwijkend" if close else "Artiestcredit/speelduur afwijkend"
                confidence = 5 if close and album_ok else 4 if close else 3
            elif exact_t and album_ok and close:
                category = "Artiestcredit afwijkend"
                confidence = 3
            elif similar_artist and ((title_similarity >= .80 and (close or album_ok))
                                     or (len(base_title(t)) >= 5 and base_title(t) == base_title(lt))):
                category = "Titel/remix/versie afwijkend"
                confidence = 3 if close and album_ok else 2
            else:
                continue
            rank = (confidence, int(exact_t), int(exact_a), int(album_ok), int(close),
                    title_similarity, -(delta if delta is not None else 99999))
            results.append((rank, category, p, ld, delta))
        results.sort(key=lambda x: (x[0], str(x[2])), reverse=True)
        return results

    for name, tracks in playlists.items():
        for number, track in enumerate(tracks, 1):
            checked += 1
            fingerprint = tuple(track)
            if fingerprint not in memo:
                match, _ = matcher.choose(track, index)
                memo[fingerprint] = True if match is not None else candidates(track)
            result = memo[fingerprint]
            if result is True:
                matched += 1
                continue
            category = result[0][1] if result else "Geen vergelijkbare kandidaat"
            summary[category] += 1
            t, a, album, seconds = track
            # One row per rejected playlist entry, candidate is advisory only.
            best = result[0] if result else None
            if best:
                _, _, p, ld, delta = best
                lt, la, lal, _ = entries[p]
                candidate_fields = [str(p), lt, la, lal, round(ld,1), round(delta,1) if delta is not None else ""]
                alternatives = " | ".join(str(x[2]) for x in result[1:3])
            else:
                candidate_fields = [""] * 6
                alternatives = ""
            rows.append([name, number, t, a, album, round(seconds,1), category, len(result)] + candidate_fields + [alternatives])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["Playlist","Volgorde","Gezochte titel","Gezochte artiest","Gezocht album","Spotify duur (s)",
                         "Reden/kandidaat","Aantal kandidaten","Kandidaat bestand","Kandidaat titel",
                         "Kandidaat artiest","Kandidaat album","Kandidaat duur (s)","Verschil duur (s)","Alternatieve kandidaten"])
        writer.writerows(rows)
    print(f"\n{matched}/{checked} betrouwbare matches ({100*matched/checked:.1f}%)." if checked else "\nGeen playlistregels.")
    print(f"{checked-matched} afgewezen playlistregels:")
    for category, count in summary.most_common():
        print(f"  {count:5}  {category}")
    unique = sum(1 for v in memo.values() if v is not True)
    possible = sum(count for category, count in summary.items() if category != "Geen vergelijkbare kandidaat")
    print(f"\n{unique} unieke combinaties titel/artiest/album/duur onder de afgewezen regels.")
    print(f"{possible} afgewezen regels met een mogelijke lokale kandidaat; dit zijn GEEN bevestigde matches.")
    print(f"Rapport: {args.output}")
    print("Alleen diagnose: originele matching, bestanden en playlists zijn niet aangepast.")

if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError) as exc:
        sys.exit(f"STOP: {exc}")
