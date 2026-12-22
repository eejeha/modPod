#!/usr/bin/env python3
"""Synchroniseer uitsluitend de in het serverrapport gevonden playlisttracks.
Standaard een proefrun; --apply kopieert en maakt Rockbox-playlists.
--apply --prune verwijdert daarna uitsluitend overtollige audiobestanden op de iPod.
Geen wijzigingen aan de serverbibliotheek.
"""
import argparse
import collections
import csv
import io
import os
import re
import shutil
import sys
import tempfile
import unicodedata
from pathlib import Path, PurePosixPath

BASE = Path.home() / "Documents" / "Configs" / "modPod"
AUDIO = {".flac", ".mp3", ".opus", ".ogg", ".oga", ".m4a", ".aac", ".wav",
         ".aiff", ".aif", ".ape", ".wv", ".alac", ".wma", ".mpc"}
SIDECARS = {".jpg", ".jpeg", ".png", ".lrc"}
FOLDER_ART = {"cover.jpg", "cover.jpeg", "cover.png", "folder.jpg", "folder.jpeg", "folder.png",
              "album.jpg", "album.jpeg", "album.png", "front.jpg", "front.png"}

def key(path):
    return unicodedata.normalize("NFC", str(path)).casefold()

def safe_rel(raw):
    s = raw.replace("\\", "/")
    p = PurePosixPath(s)
    if not s or p.is_absolute() or ":" in s or any(x in (".", "..") for x in s.split("/")) or "\n" in s or "\r" in s:
        raise ValueError(f"Ongeldig relatief pad: {raw!r}")
    if p.name.startswith("._") or p.suffix.lower() not in AUDIO:
        raise ValueError(f"Geen ondersteund audiobestand: {raw!r}")
    return Path(*p.parts)

def within(root, rel):
    p = root / rel
    if not p.resolve().is_relative_to(root):
        raise ValueError(f"Pad buiten toegestane map: {rel}")
    return p

def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".modpod-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

def unchanged(src, dst):
    if not dst.is_file():
        return False
    a, b = src.stat(), dst.stat()
    # FAT modification timestamps can have two-second resolution.
    return a.st_size == b.st_size and abs(a.st_mtime - b.st_mtime) <= 2.1

def transfer(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    before = src.stat()
    fd, tmp = tempfile.mkstemp(prefix=".modpod-", suffix=".part", dir=dst.parent)
    os.close(fd)
    try:
        with src.open("rb") as reader, open(tmp, "wb") as writer:
            shutil.copyfileobj(reader, writer, length=1024 * 1024)
        after = src.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise OSError(f"Bron veranderd tijdens kopieren: {src}")
        if os.stat(tmp).st_size != before.st_size:
            raise OSError(f"Onvolledig bestand: {dst}")
        os.utime(tmp, (before.st_atime, before.st_mtime))
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

def gib(n):
    return f"{n / 1024**3:.2f} GiB"

def coverage_summary(playlists, totals, upgrades=None):
    if upgrades is not None:
        def line(name, playable, count, fallback):
            good = playable - fallback
            pct = f"{100 * good / count:.1f}%" if count else "n.v.t."
            play_pct = f"{100 * playable / count:.1f}%" if count else "n.v.t."
            return (f"{name}: {good}/{count} betrouwbaar ({pct}) | {fallback} UPGRADE | "
                    f"{count - playable} zonder vervanger | {playable}/{count} speelbaar ({play_pct})")
        lines = [line(name, len(playlists[name]), totals[name], upgrades[name]) for name in playlists]
        return "\n".join(["", "MODPOD — PLAYLISTDEKKING", *lines, "",
                          line("TOTAAL (playlistregels)", sum(map(len, playlists.values())),
                               sum(totals.values()), sum(upgrades.values()))])
    found = sum(map(len, playlists.values()))
    total = sum(totals.values())
    def line(name, matched, count):
        percent = f"{100 * matched / count:.1f}%" if count else "n.v.t."
        return f"{name}: {matched}/{count} ({percent}) | {count - matched} zonder betrouwbare match"
    lines = [line(name, len(playlists[name]), totals[name]) for name in playlists]
    return "\n".join(["", "MODPOD — PLAYLISTDEKKING", *lines, "", line("TOTAAL (playlistregels)", found, total)])

UPGRADE_FIELDS = ["Playlist", "Volgorde", "Titel", "Artiest", "Album", "Status", "Bibliotheek-pad",
                  "Gewenste duur (s)", "Vervangende titel", "Vervangende artiest", "Vervangend album",
                  "Vervangende duur (s)", "Verschil duur (s)", "Aantal kandidaten", "Upgrade-reden"]


QUALITY_FIELDS = ["Kwaliteitsstatus", "Kwaliteitsreden", "Oorspronkelijk audiopad", "Kwaliteitscodec"]


def quality_summary(counts, paths, changed):
    return (f"Kwaliteit (betrouwbare versie): {counts['LOSSLESS_FORMAT']} lossless-formaat | "
            f"{counts['UPGRADE_QUALITY']} UPGRADE_QUALITY ({len(paths)} unieke audiopaden) | "
            f"{counts['UNKNOWN']} onbekend | {changed} FLAC-vervangingen in dit rapport")


def upgrade_csv(rows, fields=UPGRADE_FIELDS):
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def missing_csv(rows):
    buffer = io.StringIO(newline="")
    fields = ["Playlist", "Volgorde", "Titel", "Artiest", "Album", "Status"]
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()

def fingerprint(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def identical(source, target, flac=False):
    """Compare actual bytes, including files skipped by the timestamp check."""
    a, b = source.stat(), target.stat()
    if not a.st_size or a.st_size != b.st_size:
        return False
    with source.open("rb") as left, target.open("rb") as right:
        if flac and (left.read(4) != b"fLaC" or right.read(4) != b"fLaC"):
            return False
        while True:
            chunk = left.read(1024 * 1024)
            if chunk != right.read(1024 * 1024):
                return False
            if not chunk:
                break
    return fingerprint(a) == fingerprint(source.stat()) and fingerprint(b) == fingerprint(target.stat())


def playlist_references(ipod, generated):
    # Protect even ambiguous relative paths by matching the filename alone.
    from urllib.parse import unquote
    refs = set()

    def fail(error):
        raise error

    for folder, dirs, names in os.walk(ipod, onerror=fail):
        root = Path(folder)
        if root == ipod:
            dirs[:] = [d for d in dirs if d not in {".Spotlight-V100", ".Trashes", ".fseventsd", "System Volume Information"}]
        if any((root / d).is_symlink() for d in dirs):
            raise ValueError("symbolische map op iPod")
        for name in names:
            path = root / name
            if name.startswith("._") or path.suffix.lower() not in {".m3u", ".m3u8", ".pls"}:
                continue
            if path in generated:
                continue
            if path.is_symlink():
                raise ValueError(f"symbolische playlist: {path}")
            data = path.read_text(encoding="utf-8-sig")
            if "\0" in data:
                raise ValueError(f"onbekende playlistcodering: {path}")
            for line in data.splitlines():
                for raw in (line, unquote(line, errors="replace")):
                    if path.suffix.lower() == ".pls":
                        raw = raw.partition("=")[2]
                    refs.add(key(raw.replace("\\", "/").split("/")[-1].strip().strip('"')))
    return refs


def cleanup(ipod, src, dst, extras, replacements, generated, apply):
    candidates = [(rel, replacements[key(rel)]) for rel, _ in extras if key(rel) in replacements]
    print(f"Oude versies buiten selectie: {len(candidates)}")
    if not candidates:
        return
    try:
        refs = playlist_references(ipod, set() if apply else generated)
    except (OSError, ValueError) as error:
        print(f"Opruimen overgeslagen: playlistcontrole mislukt ({error}).")
        return
    count = size = 0
    for old, targets in candidates:
        try:
            if key(old.name.strip()) in refs:
                raise ValueError("nog in playlist")
            if len(targets) != 1 or None in targets:
                raise ValueError("geen eenduidige geverifieerde FLAC")
            new = next(iter(targets))
            original, local = within(src, old), within(dst, old)
            source, copied = within(src, new), within(dst, new)
            if local.resolve() != local or copied.resolve() != copied:
                raise ValueError("symbolisch pad")
            before = local.stat()
            if not identical(original, local):
                raise ValueError("oude kopie wijkt af van bron")
            if apply and not identical(source, copied, flac=True):
                raise ValueError("FLAC-verificatie mislukt")
            if apply:
                if local.resolve() != local or fingerprint(local.stat()) != fingerprint(before):
                    raise ValueError("bestand gewijzigd")
                local.unlink()
            count += 1
            size += before.st_size
            print(f"{'Opgeruimd' if apply else 'Na FLAC-controle'}: {old} -> {new}")
        except (OSError, ValueError) as error:
            print(f"Behouden: {old} ({error})")
    label = "Verwijderd" if apply else "Mogelijk op te ruimen"
    print(f"{label}: {count} bestanden ({size / 1024**2:.2f} MiB aan bestandsdata).")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--report", type=Path, default=BASE / "modpod-voortgang-details.csv")
    ap.add_argument("--source", type=Path, default=Path("/Volumes/Music"))
    ap.add_argument("--ipod", type=Path, required=True)
    ap.add_argument("--keep-replaced", action="store_true", help="bewaar ook vervangen audiobestanden")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--include-upgrades", action="store_true", help="neem expliciet tijdelijke UPGRADE-vervangers mee")
    ap.add_argument("--prune", action="store_true", help="toon/verwijder audio buiten de selectielijst; alleen bij --apply werkelijk verwijderen")
    ap.add_argument("--expected-playlists", type=int, default=15)
    args = ap.parse_args()
    if args.include_upgrades and args.prune:
        sys.exit("STOP: gebruik geen --prune bij experimentele UPGRADE-vervangers.")
    src = args.source.expanduser().resolve()
    ipod = args.ipod.expanduser().resolve()
    dst = ipod / "Music"
    report = args.report.expanduser()
    if not src.is_dir() or not (ipod / ".rockbox").is_dir():
        sys.exit("STOP: SMB-share of Rockbox-iPod ontbreekt.")
    if sys.platform == "darwin" and not (os.path.ismount(src) and os.path.ismount(ipod)):
        sys.exit("STOP: bron en iPod moeten afzonderlijke, gekoppelde volumes zijn.")
    if src == ipod or ipod.is_relative_to(src) or src.is_relative_to(ipod):
        sys.exit("STOP: bron en bestemming overlappen.")
    if not dst.is_dir() or dst.is_symlink() or not dst.resolve().is_relative_to(ipod):
        sys.exit("STOP: bestaande Music-map op iPod ontbreekt of is ongeldig.")
    dst = dst.resolve()
    if report.resolve().is_relative_to(src) or report.resolve().is_relative_to(ipod):
        sys.exit("STOP: kopieer het serverrapport eerst naar een lokale map op de Mac.")
    try:
        with report.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            required = {"Playlist", "Volgorde", "Status", "Bibliotheek-pad"}
            if not required.issubset(reader.fieldnames or []):
                raise ValueError("Verkeerd CSV-rapport; gebruik modpod-voortgang-details.csv.")
            playlists = collections.defaultdict(list)
            totals = collections.Counter()
            unmatched = []
            upgrades = collections.Counter()
            upgrade_rows = []
            upgrade_paths = set()
            upgrade_schema = "Upgrade-reden" in (reader.fieldnames or [])
            quality_schema = "Kwaliteitsstatus" in (reader.fieldnames or [])
            quality_counts = collections.Counter()
            quality_rows, quality_paths = [], set()
            quality_changed = 0
            replacements = collections.defaultdict(set)
            if quality_schema and (not args.include_upgrades or not set(QUALITY_FIELDS) <= set(reader.fieldnames or [])):
                raise ValueError("Gebruik --include-upgrades en een volledig kwaliteitsrapport.")
            positions = set()
            for row in reader:
                name = row["Playlist"]
                if not name or row["Status"] not in ("OK", "Geen betrouwbare match", "UPGRADE"):
                    raise ValueError("Ongeldige rapportregel.")
                playlists[name]  # ook playlists zonder matches meenemen
                totals[name] += 1
                position = int(row["Volgorde"])
                if position < 1 or (name, position) in positions:
                    raise ValueError("Dubbele of ongeldige playlistvolgorde.")
                positions.add((name, position))
                status = row["Status"]
                if status == "UPGRADE":
                    if not args.include_upgrades:
                        raise ValueError("Rapport bevat UPGRADE-vervangers; voeg bewust --include-upgrades toe.")
                    if not upgrade_schema or not all(row.get(field) for field in
                            ("Titel", "Artiest", "Vervangende titel", "Vervangende artiest", "Upgrade-reden")):
                        raise ValueError("Onvolledige UPGRADE-informatie.")
                    rel = safe_rel(row["Bibliotheek-pad"])
                    playlists[name].append((position, rel))
                    upgrades[name] += 1
                    upgrade_rows.append(row)
                    upgrade_paths.add(rel)
                elif status == "OK":
                    playlists[name].append((position, safe_rel(row["Bibliotheek-pad"])))
                elif row["Bibliotheek-pad"]:
                    raise ValueError("Niet-gematchte regel bevat een audiopad.")
                if quality_schema:
                    q = row["Kwaliteitsstatus"]
                    if status == "OK":
                        if q not in {"LOSSLESS_FORMAT", "UPGRADE_QUALITY", "UNKNOWN"}:
                            raise ValueError("Ongeldige kwaliteitsstatus voor betrouwbare match.")
                        quality_counts[q] += 1
                        if q == "UPGRADE_QUALITY":
                            quality_rows.append(row)
                            quality_paths.add(safe_rel(row["Bibliotheek-pad"]))
                        if row["Oorspronkelijk audiopad"]:
                            if q != "LOSSLESS_FORMAT":
                                raise ValueError("Ongeldige kwaliteitsvervanging.")
                            old = safe_rel(row["Oorspronkelijk audiopad"])
                            new = safe_rel(row["Bibliotheek-pad"])
                            verified = (old.suffix.lower() in {".mp3", ".opus", ".aac", ".ogg", ".m4a"}
                                        and new.suffix.lower() == ".flac"
                                        and row["Kwaliteitscodec"] == "flac (ffprobe)"
                                        and row["Kwaliteitsreden"] in {
                                            f"FLAC-codec + gedeelde {proof} + versie + speelduur binnen 2 s"
                                            for proof in ("MusicBrainz Recording ID", "ISRC")})
                            replacements[key(old)].add(new if verified else None)
                            quality_changed += 1
                    elif (status == "UPGRADE" and q != "VERSION_FIRST" or
                          status == "Geen betrouwbare match" and q):
                        raise ValueError("Versie moet vóór kwaliteit komen.")
                if status != "OK":
                    unmatched.append(row)
        if len(playlists) != args.expected_playlists:
            raise ValueError(f"{len(playlists)} playlists i.p.v. {args.expected_playlists}; maak eerst een volledig serverrapport.")
        selected = {p for rows in playlists.values() for _, p in rows}
        if not selected:
            raise ValueError("Geen matches; niets gewijzigd.")
        missing = [r for r in sorted(selected) if not within(src, r).is_file()]
        if missing:
            print("\n".join(str(p) for p in missing[:10]))
            raise ValueError(f"{len(missing)} bronbestanden ontbreken. Draai eerst een nieuw serverrapport.")
        # Verify output filenames before changing files.
        generated = {ipod / "Playlists" / f"modPod - Upgrade{suffix} if available.m3u8"
                     for suffix in ("", " quality")}
        playlist_names = {}
        for name in playlists:
            safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", name).strip(" .")
            if not safe:
                raise ValueError(f"Ongeldige playlistnaam: {name!r}")
            target = f"Spotify - {safe}.m3u8"
            if key(target) in playlist_names.values():
                raise ValueError(f"Dubbele playlistbestandsnaam: {target}")
            generated.add(ipod / "Playlists" / target)
            playlist_names[name] = key(target)
    except (OSError, ValueError, TypeError, csv.Error) as exc:
        sys.exit(f"STOP: {exc}")

    # Track artwork/lyrics and conventional album covers, not other tracks.
    parents = collections.defaultdict(set)
    for p in selected:
        parents[p.parent].add(key(p.stem))
    requested = set(selected)
    for parent, stems in parents.items():
        for item in within(src, parent).iterdir():
            if not item.name.startswith("._") and item.is_file() and item.suffix.lower() in SIDECARS:
                if key(item.stem) in stems or item.name.casefold() in FOLDER_ART:
                    requested.add(parent / item.name)
    files = sorted(requested)
    pending = []
    for rel in files:
        a, b = within(src, rel), within(dst, rel)
        if not unchanged(a, b):
            pending.append((rel, a.stat().st_size))
    selected_keys = {key(p.as_posix()) for p in selected}
    extras = []
    for p in dst.rglob("*"):
        if not p.name.startswith("._") and p.is_file() and not p.is_symlink() and p.suffix.lower() in AUDIO:
            rel = p.relative_to(dst)
            if key(rel.as_posix()) not in selected_keys:
                if not p.resolve().is_relative_to(dst):
                    sys.exit("STOP: onverwacht pad buiten Music.")
                extras.append((rel, p.stat().st_size))
    extras.sort()
    to_copy = sum(n for _, n in pending)
    free = shutil.disk_usage(ipod).free
    playable = sum(map(len, playlists.values()))
    if upgrade_schema or args.include_upgrades:
        print(f"{len(playlists)} playlists | {playable - sum(upgrades.values())}/{sum(totals.values())} betrouwbare playlistregels | {sum(upgrades.values())} UPGRADE | {playable} speelbaar")
    else:
        print(f"{len(playlists)} playlists | {playable}/{sum(totals.values())} gekoppelde playlistregels")
    print(f"{len(selected)} unieke geselecteerde audiobestanden; {len(requested)-len(selected)} cover/lyrics-bestanden.")
    print(f"Te kopieren/actualiseren: {len(pending)} bestanden ({gib(to_copy)}). Vrij: {gib(free)}.")
    print(f"Audio buiten de playlists op de iPod: {len(extras)} bestanden ({gib(sum(n for _,n in extras))}).")
    # Keep the prune list on the Mac, never on a shared server or iPod.
    preview = report.parent / "modpod-extra-audio.txt"
    atomic_write(preview, "\n".join(str(p) for p,n in extras) + "\n")
    print(f"Overzicht overtollige audio: {preview}")
    if replacements and not args.keep_replaced and not args.apply:
        cleanup(ipod, src, dst, extras, replacements, generated, False)
    if not args.apply:
        print(coverage_summary(playlists, totals, upgrades if upgrade_schema or args.include_upgrades else None))
        if quality_schema:
            print(quality_summary(quality_counts, quality_paths, quality_changed))
        print("PROEFRUN: geen bestanden op iPod of server gewijzigd.")
        if args.prune:
            print("Met --apply --prune worden deze overtollige audiobestanden na succesvolle sync verwijderd.")
        return
    if to_copy + 8*1024**2 > free:
        sys.exit("STOP: mogelijk onvoldoende vrije ruimte voor veilige sync. Eerst proefrun/ruimte controleren.")

    for i, (rel, _) in enumerate(pending, 1):
        transfer(within(src, rel), within(dst, rel))
        if i % 25 == 0 or i == len(pending):
            print(f"Kopieren: {i}/{len(pending)}", flush=True)
    for rel in selected:
        if not unchanged(within(src, rel), within(dst, rel)):
            sys.exit(f"STOP: verificatie mislukt voor {rel}; geen extra audio verwijderd.")
    # Write playlists directly, in original Spotify order. Repeated tracks in a
    # playlist stay repeated in that playlist; their file exists only once.
    for name, rows in playlists.items():
        safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", name).strip(" .")
        target = within(ipod, Path("Playlists") / f"Spotify - {safe}.m3u8")
        lines = ["#EXTM3U"] + ["/Music/" + p.as_posix() for _, p in sorted(rows)]
        atomic_write(target, "\n".join(lines)+"\n")
    # Generated auxiliary playlist (deduplicated by fallback audio path).
    # Clear it when a later successful exact-only report has no replacements.
    upgrade_target = within(ipod, Path("Playlists") / "modPod - Upgrade if available.m3u8")
    if upgrade_schema or args.include_upgrades or upgrade_target.exists():
        lines = ["#EXTM3U"] + ["/Music/" + p.as_posix() for p in sorted(upgrade_paths)]
        atomic_write(upgrade_target, "\n".join(lines) + "\n")
        print(f"Upgrade if available: {len(upgrade_rows)} playlistregels, {len(upgrade_paths)} unieke audiopaden.")
    quality_target = within(ipod, Path("Playlists") / "modPod - Upgrade quality if available.m3u8")
    if quality_schema or quality_target.exists():
        lines = ["#EXTM3U"] + ["/Music/" + p.as_posix() for p in sorted(quality_paths)]
        atomic_write(quality_target, "\n".join(lines) + "\n")
    if args.prune:
        for rel, _ in extras:
            p = within(dst, rel)
            if p.is_file() and not p.is_symlink() and key(rel.as_posix()) not in selected_keys:
                p.unlink()
        print(f"{len(extras)} overtollige audiobestanden op iPod verwijderd.")
        print("Niet-audiobestanden en handmatige playlists blijven staan; oude handmatige verwijzingen kunnen daardoor ontbreken.")
    elif replacements and not args.keep_replaced:
        cleanup(ipod, src, dst, extras, replacements, generated, True)
        print("Overige audio blijft staan.")
    else:
        print("Bestaande overige audio is niet verwijderd.")
    print(coverage_summary(playlists, totals, upgrades if upgrade_schema or args.include_upgrades else None))
    if quality_schema:
        print(quality_summary(quality_counts, quality_paths, quality_changed))
    print(f"Unieke audiobestanden op iPod voor deze playlists: {len(selected)}")
    copied_audio = sum(rel in selected for rel, _ in pending)
    print(f"Gekopieerd/geactualiseerd: {copied_audio} audio, {len(pending) - copied_audio} cover/lyrics-bestanden.")
    missing_report = report.parent / "modpod-ontbrekende-tracks.csv"
    if missing_report.resolve() == report.resolve():
        print("LET OP: geen ontbrekende-tracksrapport geschreven; bestandsnaam valt samen met bronrapport.")
    else:
        try:
            atomic_write(missing_report, missing_csv(unmatched))
            print(f"Overzicht zonder betrouwbare match: {missing_report}")
        except OSError as exc:
            print(f"LET OP: ontbrekende-tracksrapport niet geschreven: {exc}")
    upgrade_report = report.parent / "modpod-upgrade-if-available.csv"
    if upgrade_schema or args.include_upgrades or upgrade_report.exists():
        if upgrade_report.resolve() == report.resolve():
            print("LET OP: geen upgrade-CSV geschreven; naam valt samen met bronrapport.")
        else:
            try:
                atomic_write(upgrade_report, upgrade_csv(upgrade_rows))
                print(f"Upgrade-overzicht gewenste versus tijdelijke opname: {upgrade_report}")
            except OSError as exc:
                print(f"LET OP: upgrade-overzicht niet geschreven: {exc}")
    quality_report = report.parent / "modpod-upgrade-quality.csv"
    if quality_schema or quality_report.exists():
        if quality_report.resolve() == report.resolve():
            print("LET OP: geen kwaliteits-CSV geschreven; naam valt samen met bronrapport.")
        else:
            try:
                atomic_write(quality_report, upgrade_csv(quality_rows, UPGRADE_FIELDS + QUALITY_FIELDS))
                print(f"Kwaliteit-upgrade-overzicht: {quality_report}")
            except OSError as exc:
                print(f"LET OP: kwaliteit-upgrade-overzicht niet geschreven: {exc}")
    print(f"KLAAR. {len(playlists)} Spotify-playlists bijgewerkt. Bron ongewijzigd.")

if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        sys.exit(f"STOP: {exc}")
