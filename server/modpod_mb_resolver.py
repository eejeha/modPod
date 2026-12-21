"""Opt-in MusicBrainz ISRC bridge. Cache only recording IDs, never playlist data."""
from __future__ import annotations

from collections import Counter
import json
import math
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from modpod_match_v2 import UUID

SCHEMA = 1
ENDPOINT = "https://musicbrainz.org/ws/2/isrc/"
INTERVAL = 2.0
TTL_UNIQUE = 180 * 86400
TTL_OTHER = 14 * 86400


def validate_contact(contact):
    if not contact or not isinstance(contact, str) or not re.fullmatch(r"[!-~]{3,254}", contact):
        raise ValueError("Geef met --mb-contact een geldig contact-e-mailadres of openbare https-URL op")
    if not (re.fullmatch(r"[^@()\s]+@[^@()\s]+\.[^@()\s]+", contact)
            or re.fullmatch(r"https://[^/()\s]+(?:/[^()\s]*)?", contact)):
        raise ValueError("MusicBrainz-contact moet een e-mailadres of https-URL zijn")
    return contact


def valid_isrc(code):
    return isinstance(code, str) and bool(re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}\d{7}", code))


def valid_mbid(value):
    return isinstance(value, str) and bool(UUID.fullmatch(value))


def parse_recordings(data):
    """Reject malformed/partial API responses, not as false 'not found'."""
    if not isinstance(data, dict) or not isinstance(data.get("recordings"), list):
        raise ValueError("MusicBrainz gaf geen geldige recording-lijst")
    values = data["recordings"]
    if not all(isinstance(item, dict) and valid_mbid(item.get("id")) for item in values):
        raise ValueError("MusicBrainz gaf ongeldige recording-ID's")
    count = data.get("recording-count", len(values))
    if not isinstance(count, int) or count != len(values) or data.get("recording-offset", 0) != 0:
        raise ValueError("MusicBrainz-resultaat is onvolledig")
    return tuple(sorted({item["id"].lower() for item in values}))


def status(ids):
    return "unique" if len(ids) == 1 else "multiple" if ids else "not-found"


class Resolver:
    """Sequential requests, at most one every two seconds; stop on API failure."""

    def __init__(self, path, limit=0, contact=None, *, opener=urlopen,
                 wall=time.time, clock=time.monotonic, sleep=time.sleep):
        if not isinstance(limit, int) or not 0 <= limit <= 500:
            raise ValueError("MusicBrainz-limiet moet tussen 0 en 500 liggen")
        self.path = Path(path)
        self.limit = limit
        self.contact = validate_contact(contact) if limit else None
        self.opener, self.wall, self.clock, self.sleep = opener, wall, clock, sleep
        self.requests = 0
        self.last = None
        self.blocked = None
        self.entries = {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("schema") == SCHEMA and isinstance(raw.get("entries"), dict):
                self.entries = raw["entries"]
        except (OSError, ValueError):
            pass

    def cached(self, code):
        entry = self.entries.get(code)
        if not isinstance(entry, dict):
            return None
        stamp, ids = entry.get("checked"), entry.get("ids")
        if not isinstance(stamp, (int, float)) or not math.isfinite(stamp) or not isinstance(ids, list):
            return None
        if not all(valid_mbid(i) for i in ids):
            return None
        ids = tuple(sorted(set(i.lower() for i in ids)))
        age = self.wall() - stamp
        if 0 <= age < (TTL_UNIQUE if len(ids) == 1 else TTL_OTHER):
            return ids
        return None

    def save(self, code, ids):
        self.entries[code] = {"checked": self.wall(), "ids": list(ids)}
        # Unique tmp name prevents partial cache writes; run only one resolver at a time.
        import tempfile
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             prefix=self.path.name + ".", suffix=".tmp", delete=False) as f:
                tmp = Path(f.name)
                json.dump({"schema": SCHEMA, "entries": self.entries}, f)
            tmp.replace(self.path)
        finally:
            if tmp and tmp.exists():
                tmp.unlink()

    def lookup(self, code):
        if not valid_isrc(code):
            return "invalid", ()
        cached = self.cached(code)
        if cached is not None:
            return status(cached), cached
        if self.blocked:
            return "stopped", ()
        if self.requests >= self.limit:
            return "not-queried", ()
        if self.last is not None:
            self.sleep(max(0, INTERVAL - (self.clock() - self.last)))
        self.last = self.clock()
        self.requests += 1
        request = Request(ENDPOINT + code + "?fmt=json",
                          headers={"User-Agent": f"modPod/0.2 ( {self.contact} )",
                                   "Accept": "application/json"})
        try:
            with self.opener(request, timeout=20) as response:
                # Reject implausibly large responses instead of loading unbounded data.
                body = response.read(2_000_001)
                if len(body) > 2_000_000:
                    raise ValueError("MusicBrainz-resultaat te groot")
                ids = parse_recordings(json.loads(body))
        except HTTPError as exc:
            if exc.code == 404:
                ids = ()
            else:
                self.blocked = f"HTTP {exc.code}"
                return "error", ()
        except (URLError, OSError, ValueError, UnicodeError) as exc:
            # Do not log request headers, contact details or retry in a tight loop.
            self.blocked = type(exc).__name__
            return "error", ()
        self.save(code, ids)
        return status(ids), ids


def resolve_pending(playlists, rows, index, root, resolver):
    """Keep offline matches fixed. Resolve only unresolved rows, lost IDs first."""
    pending = {}
    expanded = ((name, n, track) for name, tracks in playlists.items()
                for n, track in enumerate(tracks, 1))
    records = list(zip(expanded, rows, strict=True))
    for pos, ((name, n, track), row) in enumerate(records):
        if row[6] == "OK" or len(track.isrc) != 1 or track.mbid or row[10] == "Handmatige verwijzing ontbreekt":
            continue
        code = track.isrc[0]
        if not valid_isrc(code):
            continue
        priority = (0 if row[12] == "lost" and row[10] == "Identificatiecodes spreken elkaar tegen"
                    else 1 if row[12] == "lost" else 2 if row[6] == "Review" else 3)
        pending[code] = min(pending.get(code, (99, pos)), (priority, pos))
    ordered = sorted(pending, key=lambda code: (pending[code], code))
    print(f"MusicBrainz: {len(ordered)} unieke ISRC's voor onopgeloste regels; maximaal {resolver.limit} nieuwe aanvragen.", flush=True)
    results = {}
    for code in ordered:
        before = resolver.requests
        results[code] = resolver.lookup(code)
        if resolver.requests != before and (resolver.requests % 10 == 0 or resolver.blocked):
            print(f"  aanvragen: {resolver.requests}/{resolver.limit}" +
                  (f" — gestopt: {resolver.blocked}" if resolver.blocked else ""), flush=True)
    lookup_counts = Counter(result[0] for result in results.values())
    resolved_rows, details, summary = [], [], {}
    for ((name, n, track), row) in records:
        final_path, final_status, final_reason = row[7], row[6], row[10]
        code = track.isrc[0] if len(track.isrc) == 1 else ""
        lookup_status, ids = ("already-matched", ()) if final_status == "OK" else results.get(code, ("not-eligible", ()))
        if not final_path and lookup_status == "unique" and not track.mbid and row[10] != "Handmatige verwijzing ontbreekt":
            # Use only an independently unique result and an actual local matching recording ID.
            prospective = index.choose(track, baseline=root / row[5] if row[5] else None, resolved=ids)
            if prospective.path and index.items[prospective.path].track.mbid == ids:
                final_path = prospective.path.relative_to(root).as_posix()
                final_status, final_reason = prospective.status, prospective.reason
                lookup_status = "matched"
            elif not index.keys.get(("mbid", ids[0])):
                lookup_status = "not-in-library"
            else:
                lookup_status = "review"
        outcome = "resolved" if final_path and not row[7] else "unchanged"
        resolved_rows.append([*row, code, lookup_status, " | ".join(ids),
                              final_path, final_status, final_reason, outcome])
        details.append([name, n, track.title, track.artist, track.album,
                        "OK" if final_path else "Geen betrouwbare match", final_path])
        counts = summary.setdefault(name, Counter())
        counts["total"] += 1
        counts["v1"] += bool(row[5])
        counts["offline"] += bool(row[7])
        counts["bridge"] += bool(final_path)
        counts[final_status] += 1
        counts["recovered"] += bool(final_path and not row[7] and row[5])
        counts["new"] += bool(final_path and not row[7] and not row[5])
    return resolved_rows, details, summary, lookup_counts
