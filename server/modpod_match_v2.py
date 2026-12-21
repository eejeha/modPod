"""Conservative recording-aware matching. Pure metadata comparisons, no I/O."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from math import isfinite
from pathlib import Path
import hashlib
import json
import re
import unicodedata

try:
    from rapidfuzz.fuzz import ratio as _rapid_ratio
except ImportError:
    _rapid_ratio = None

LOSSLESS = {".flac", ".wav", ".aiff", ".aif", ".ape", ".wv", ".alac"}
UUID = re.compile(r"(?<![\da-f])[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}(?![\da-f])", re.I)
ISRC = re.compile(r"(?<![A-Z0-9])[A-Z]{2}[- ]?[A-Z0-9]{3}[- ]?\d{2}[- ]?\d{5}(?![A-Z0-9])", re.I)
SPOTIFY = re.compile(r"(?:spotify:track:|(?:https?://)?open\.spotify\.com/track/)([A-Za-z0-9]{22})(?![A-Za-z0-9])")
RAW_SPOTIFY = re.compile(r"^[A-Za-z0-9]{22}$")


def words(value):
    s = unicodedata.normalize("NFKD", str(value or "").casefold())
    s = s.translate(str.maketrans({"ø": "o", "ł": "l", "đ": "d", "æ": "ae", "œ": "oe", "ı": "i"}))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s


def compact(value):
    return "".join(c for c in words(value) if c.isalnum())


def title_norm(value):
    s = words(value)
    s = re.sub(r"\bpt\.(?=\s|\d|$)|\bpt(?=\s+\d|\s+[ivx]+\b)", "part", s)
    s = re.sub(r"\b(\d+)\s*(?:inch(?:es)?|[\"″])", r"\1inch", s)
    s = s.replace("&", " and ")
    return compact(s)


def split_ids(values, kind):
    result = set()
    for raw in values:
        for value in raw if isinstance(raw, (list, tuple, set)) else [raw]:
            text = str(value or "").strip()
            if kind == "isrc":
                result.update(re.sub(r"[- ]", "", m.group()).upper() for m in ISRC.finditer(text))
            elif kind == "mbid":
                result.update(m.group().lower() for m in UUID.finditer(text))
            elif kind == "spotify":
                result.update(m.group(1) for m in SPOTIFY.finditer(text))
                if RAW_SPOTIFY.fullmatch(text):
                    result.add(text)
    return tuple(sorted(result))


def identifiers(tags):
    """Only trusted tag names. Release IDs are never recording IDs."""
    by_key = defaultdict(list)
    for k, v in tags.items():
        by_key[compact(k)].append(v)
    def take(names, kind):
        return split_ids((value for name in names for value in by_key.get(name, [])), kind)
    return (
        take(("isrc", "tsrc", "internationalstandardrecordingcode", "comappleitunesisrc"), "isrc"),
        take(("musicbrainztrackid", "musicbrainzrecordingid", "ufidhttpmusicbrainzorg",
              "comappleitunesmusicbrainztrackid", "comappleitunesmusicbrainzrecordingid"), "mbid"),
        take(("spotifytrackid", "spotifytrackuri", "spotifytrackurl", "spotifyid", "spotifyuri",
              "spotifyurl", "trackuri"), "spotify"),
    )


@dataclass(frozen=True)
class Track:
    title: str
    artist: str
    album: str
    duration: float
    isrc: tuple[str, ...] = ()
    mbid: tuple[str, ...] = ()
    spotify: tuple[str, ...] = ()

    @classmethod
    def from_tags(cls, title, artist, album, duration, tags):
        return cls(title, artist, album, duration, *identifiers(tags))

    def legacy(self):
        return [self.title, self.artist, self.album, self.duration]

    def override_key(self):
        if len(self.spotify) == 1:
            return "spotify:track:" + self.spotify[0]
        if len(self.isrc) == 1:
            return "isrc:" + self.isrc[0]
        raw = json.dumps(self.legacy(), ensure_ascii=False, separators=(",", ":"))
        return "metadata:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


# Only inspect explicit suffixes: 'Live Forever' is not a live version.
FEAT = re.compile(r"\s*(?:\(|\[|\s+-\s+)\s*(?:feat\.?|featuring|ft\.?)\s+([^\]\)]+)[\]\)]?\s*$", re.I)
VARIANT = re.compile(
    r"\b(?:remix|rework|revision|mix|dub|edit|version|live|acoustic|instrumental|demo|"
    r"extended|radio|mono|stereo|sped\s+up|slowed(?:\s+down)?|nightcore|karaoke|"
    r"remaster(?:ed|ing)?|re-record(?:ed|ing)?|clean|explicit|unplugged)\b", re.I)
SUFFIX = re.compile(r"(?:\s+[-–—]\s+|\s*[\[(])([^\]\)]+)[\]\)]?\s*$")
MASTER = re.compile(r"\bremaster(?:ed|ing)?\b", re.I)
OTHER_VARIANT = re.compile(r"\b(?:remix|rework|revision|mix|dub|edit|live|acoustic|instrumental|demo|"
                           r"extended|radio|mono|stereo|sped\s+up|slowed|nightcore|karaoke|"
                           r"re-record|clean|explicit|unplugged)\b", re.I)


@dataclass(frozen=True)
class Title:
    full: str
    base: str
    variant: tuple[str, ...]
    master: tuple[str, ...]
    feature: str


def parse_title(value):
    s = value.strip()
    feature = ""
    if (m := FEAT.search(s)):
        feature = m.group(1).strip()
        s = s[:m.start()].strip()
    variants, masters = [], []
    while (m := SUFFIX.search(s)):
        suffix = m.group(1).strip()
        if not VARIANT.search(suffix):
            break
        if title_norm(suffix) == "originalmix":
            pass
        elif MASTER.search(suffix) and not OTHER_VARIANT.search(MASTER.sub("", suffix)):
            masters.insert(0, title_norm(suffix))
        else:
            variants.insert(0, title_norm(suffix))
        s = s[:m.start()].strip()
    return Title(title_norm(value), title_norm(s), tuple(variants), tuple(masters), feature)


def credit_parts(artist, feature=""):
    def aliases(s):
        s = words(s).strip()
        # Leading article is an alias, not a basis for a fuzzy title match.
        return compact(re.sub(r"^the\s+", "", s))
    combined = re.split(r"\s*(?:[,;]|\b(?:feat\.?|featuring|ft\.?)\s+|\s+[&x×]\s+|\s+and\s+)\s*",
                        artist + ("; " + feature if feature else ""), flags=re.I)
    return frozenset(a for part in combined if (a := aliases(part)) and len(a) >= 3)


def credit_full(artist):
    s = re.sub(r"\b(?:feat\.?|featuring|ft\.?)\s+|\s+(?:and|x)\s+|[&;,]", " ", words(artist))
    return compact(s)


def similarity(a, b):
    if not a or not b:
        return 0.0
    return (_rapid_ratio(a, b) / 100) if _rapid_ratio else SequenceMatcher(None, a, b, autojunk=False).ratio()


@dataclass(frozen=True)
class Prepared:
    track: Track
    title: Title
    credits: frozenset[str]
    artist: str
    album: str

    @classmethod
    def build(cls, track):
        title = parse_title(track.title)
        return cls(track, title, credit_parts(track.artist, title.feature), credit_full(track.artist), compact(track.album))


@dataclass(frozen=True)
class Evidence:
    tier: int  # 4 strong IDs, 3 baseline, 2 conservative new match, 1 review, 0 reject
    reason: str
    delta: float | None
    score: float
    album: bool = False


def assess(wanted, local, *, baseline=False, resolved=()):
    """Fuzzy scores retrieve suggestions, never authorize matches by themselves."""
    a, b = wanted.track, local.track
    x, y = wanted.title, local.title
    seconds = abs(a.duration - b.duration) if a.duration > 0 and b.duration > 0 else None
    same_album = bool(wanted.album and wanted.album == local.album)
    same_artist = bool(wanted.artist and wanted.artist == local.artist)
    # Equal split credits support reordered collaborations; shared name alone is weak.
    same_credits = bool(wanted.credits and wanted.credits == local.credits)
    subset = bool(wanted.credits & local.credits) and (
        wanted.credits <= local.credits or local.credits <= wanted.credits)
    credit_overlap = bool(wanted.credits & local.credits)
    same_title = bool(x.base and x.base == y.base)
    same_variant = x.variant == y.variant
    master_conflict = bool(x.master and y.master and x.master != y.master)
    sim = similarity(x.base, y.base)
    direct_spotify = bool(set(a.spotify) & set(b.spotify))
    direct_isrc = bool(set(a.isrc) & set(b.isrc))
    direct_mbid = bool(set(a.mbid) & set(b.mbid))
    bridge = bool(set(resolved) & set(b.mbid))
    ident = direct_spotify or direct_isrc or direct_mbid or bridge
    conflicting_mbid = bool(a.mbid and b.mbid and not direct_mbid) or bool(
        resolved and b.mbid and not bridge)
    conflicting_isrc = bool(a.isrc and b.isrc and not direct_isrc)
    conflicting_spotify = bool(a.spotify and b.spotify and not direct_spotify)
    reason_id = ("Spotify-ID" if direct_spotify else "ISRC" if direct_isrc else
                 "MusicBrainz Recording ID" if direct_mbid else "ISRC -> MusicBrainz")
    def e(tier, reason):
        return Evidence(tier, reason, seconds, sim, same_album)
    # Never substitute conflicting versions, even with similar titles/identifiers.
    if not same_variant or master_conflict:
        return e(1 if ident or (same_title and (same_artist or credit_overlap)) or baseline else 0,
                 "Afwijkende remix/edit/live/master")
    if conflicting_mbid or (conflicting_isrc and not (direct_mbid or bridge)) or (
        conflicting_spotify and not (direct_mbid or direct_isrc or bridge)):
        return e(1 if ident or same_title or baseline else 0, "Identificatiecodes spreken elkaar tegen")
    if seconds is not None and seconds > 8:
        return e(1 if ident or same_title and (same_artist or credit_overlap) else 0,
                 "Speelduur sterk afwijkend")
    if ident:
        # A unique remote ISRC lookup corroborates the local recording tag.
        # Only relax timing with matching title and full artist credits AND
        # after all explicit version/identifier conflict checks above.
        if (len(resolved) == 1 and tuple(resolved) == b.mbid and same_title
                and (same_artist or same_credits) and seconds is not None
                and 5 < seconds <= 8):
            return e(4, "ISRC -> MusicBrainz bevestigd; speelduur binnen 8 s")
        # Metadata must still corroborate the ID; don't trust a broken tag.
        if same_title and (same_artist or same_credits or credit_overlap or same_album) and (
            seconds is not None and seconds <= 5 or seconds is None and same_album and same_artist):
            return e(4, reason_id)
        return e(1, reason_id + " met afwijkende/onvolledige metadata")
    if baseline:
        return e(3, "Bestaande betrouwbare match")
    if same_title and seconds is not None and seconds <= 2:
        if same_artist or same_credits:
            return e(2, "Titel + volledige artiestcredits + speelduur")
        if subset and same_album:
            return e(2, "Titel + overlappende credits + album + speelduur")
        if subset and x.variant and seconds <= 1:
            # The full remix label matches exactly, not just the base title.
            return e(2, "Dezelfde expliciete versie + artiestcredits + speelduur")
    if same_title and (same_artist or credit_overlap or same_album):
        return e(1, "Vergelijkbare titel; extra bevestiging nodig")
    if sim >= .88 and (same_artist or credit_overlap or same_album) and (
        seconds is not None and seconds <= 8):
        return e(1, "Fuzzy titel; handmatig controleren")
    return e(0, "Geen betrouwbare kandidaat")


@dataclass(frozen=True)
class Match:
    path: Path | None
    status: str
    reason: str
    candidate: Path | None = None
    alternatives: tuple[Path, ...] = ()


class Index:
    def __init__(self, library):
        self.items = {path: Prepared.build(track) for path, track in library.items()}
        self.keys = defaultdict(set)
        for path, p in self.items.items():
            for kind, values in (("title", [p.title.base, p.title.full]), ("credit", p.credits),
                                 ("artist", [p.artist]), ("album", [p.album]),
                                 ("isrc", p.track.isrc), ("mbid", p.track.mbid),
                                 ("spotify", p.track.spotify)):
                for value in values:
                    if value:
                        self.keys[kind, value].add(path)

    def choose(self, track, *, baseline=None, resolved=(), override=None):
        a = Prepared.build(track)
        if override is not None:
            if override in self.items:
                return Match(override, "OK", "Handmatige bevestiging", override)
            return Match(None, "Review", "Handmatige verwijzing ontbreekt")
        paths = {baseline} if baseline in self.items else set()
        for kind, values in (("title", [a.title.base, a.title.full]), ("credit", a.credits),
                             ("artist", [a.artist]), ("album", [a.album]), ("isrc", track.isrc),
                             ("mbid", (*track.mbid, *resolved)), ("spotify", track.spotify)):
            for value in values:
                if value:
                    paths.update(self.keys.get((kind, value), ()))
        ranked = []
        for path in paths:
            p = self.items[path]
            evidence = assess(a, p, baseline=path == baseline, resolved=resolved)
            if evidence.tier:
                ranked.append((path, evidence))
        ranked.sort(key=lambda pair: (pair[1].tier, pair[1].album,
                                      pair[0] == baseline,
                                      pair[0].suffix.lower() in LOSSLESS,
                                      -(pair[1].delta if pair[1].delta is not None else 999),
                                      pair[1].score, str(pair[0])), reverse=True)
        if not ranked:
            return Match(None, "Missing", "Geen betrouwbare kandidaat")
        path, ev = ranked[0]
        alternatives = tuple(p for p, _ in ranked[1:4])
        if ev.tier < 2:
            return Match(None, "Review", ev.reason, path, alternatives)
        # Multiple credible candidates may be different recordings. Don't use
        # format/size as proof that versions are equivalent.
        best = self.items[path]
        for other, oe in ranked[1:]:
            if oe.tier < 2:
                continue
            # Keep the old selection unless stronger ID evidence identifies a
            # different candidate; weaker metadata cannot overturn it.
            if ev.tier > oe.tier:
                continue
            op = self.items[other]
            ba, oa = best.track, op.track
            shared_id = bool(set(ba.mbid)&set(oa.mbid) or set(ba.isrc)&set(oa.isrc)
                             or set(ba.spotify)&set(oa.spotify))
            distinct_ids = bool(ba.mbid and oa.mbid and not set(ba.mbid)&set(oa.mbid)) or (
                not set(ba.mbid)&set(oa.mbid) and bool(ba.isrc and oa.isrc and not set(ba.isrc)&set(oa.isrc)))
            same_copy_metadata = (best.title.base == op.title.base and best.title.variant == op.title.variant
                                  and best.artist == op.artist and best.album == op.album
                                  and ba.duration > 0 and oa.duration > 0
                                  and abs(ba.duration-oa.duration) <= 1.5)
            if distinct_ids or not (shared_id or same_copy_metadata):
                # If only one matches the requested album, that corroboration
                # is useful but do not infer waveform equivalence from it.
                return Match(None, "Review", "Meerdere geloofwaardige opnames", path, alternatives)
        return Match(path, "OK", ev.reason, path, alternatives)
