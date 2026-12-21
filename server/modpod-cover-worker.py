#!/usr/bin/env python3
"""Windows music library artwork worker for Rockbox.

Creates a baseline JPEG next to each track (same basename, .jpg extension).
Does not change any audio files or overwrite existing artwork.
Optionally downloads front art from Cover Art Archive using existing release IDs.
"""
import argparse
import csv
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

AUDIO = {".flac", ".mp3", ".opus", ".ogg", ".oga", ".m4a", ".aac", ".wav",
         ".aiff", ".aif", ".ape", ".wv", ".alac", ".wma", ".mpc"}
IMAGE = {".jpg", ".jpeg", ".bmp"}
MAX_DOWNLOAD = 8 * 1024 * 1024
RETRY_MISSING = 24 * 3600
RETRY_ERROR = 15 * 60

def normalized_key(s):
    return "".join(c for c in s.casefold() if c.isalnum())

def binary(value):
    resolved = shutil.which(value)
    if not resolved:
        candidate = Path(value)
        if candidate.is_file():
            resolved = str(candidate.resolve())
    if not resolved:
        raise SystemExit(f"Programma niet gevonden: {value}. Geef het volledige pad op.")
    return resolved

def probe(ffprobe, path):
    p = subprocess.run([ffprobe, "-v", "error", "-show_entries",
        "format_tags:stream=index,codec_type,width,height:stream_tags:stream_disposition=attached_pic",
        "-of", "json", str(path)], capture_output=True, encoding="utf-8",
        errors="replace", timeout=30)
    if p.returncode:
        raise RuntimeError(p.stderr.strip()[:500] or "ffprobe mislukt")
    obj = json.loads(p.stdout)
    tags = {}
    for stream in obj.get("streams", []):
        if stream.get("codec_type") == "audio":
            tags.update({normalized_key(k): str(v) for k,v in stream.get("tags", {}).items()})
    tags.update({normalized_key(k): str(v) for k,v in obj.get("format", {}).get("tags", {}).items()})
    pic = next((s for s in obj.get("streams", []) if s.get("codec_type") == "video"
                and s.get("disposition", {}).get("attached_pic") == 1), None)
    return pic, tags

def make_jpeg(ffmpeg, input_path, output_path, size, stream_index=None):
    cmd = [ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(input_path)]
    if stream_index is not None:
        cmd += ["-map", f"0:{stream_index}"]
    else:
        cmd += ["-map", "0:v:0"]
    cmd += ["-an", "-sn", "-dn", "-frames:v", "1",
            "-vf", f"scale={size}:{size}:force_original_aspect_ratio=decrease",
            "-c:v", "mjpeg", "-pix_fmt", "yuvj420p", "-q:v", "3",
            "-f", "image2", "-update", "1", str(output_path)]
    p = subprocess.run(cmd, capture_output=True, encoding="utf-8",
                       errors="replace", timeout=45)
    if p.returncode or not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError(p.stderr.strip()[:500] or "Geen JPG gegenereerd")

def gen_cover(ffmpeg, source, target, size, stream_index=None, audio=None, sig=None):
    # Write a temporary JPEG on the same volume; never publish partial files.
    fd, filename = tempfile.mkstemp(prefix=".modpod-cover-", suffix=".tmp.jpg", dir=target.parent)
    os.close(fd)
    tmp = Path(filename)
    try:
        make_jpeg(ffmpeg, source, tmp, size, stream_index)
        if audio is not None and signature(audio) != sig:
            raise RuntimeError("Audiobestand gewijzigd tijdens het lezen")
        if target.exists():
            return False
        # Windows rename will not overwrite an existing destination.
        tmp.rename(target)
        return True
    finally:
        if tmp.exists():
            tmp.unlink()

def signature(path):
    stat = path.stat()
    return [stat.st_size, stat.st_mtime_ns]

def mbids(tags):
    # Exact IDs only; do not infer a release from an artist/title search.
    for kind, keys in (("release", ("musicbrainzalbumid", "musicbrainzreleaseid")),
                       ("release-group", ("musicbrainzreleasegroupid",))):
        for key in keys:
            try:
                ident = str(uuid.UUID(tags.get(key, "").strip()))
                yield kind, ident
                break
            except (ValueError, AttributeError):
                continue

class Archive:
    def __init__(self, directory):
        self.directory = directory
        self.last = 0.0
        self.missing = set()

    def front(self, kind, ident):
        path = self.directory / f"{kind}-{ident}.image"
        if path.is_file() and path.stat().st_size:
            return path
        key = (kind, ident)
        if key in self.missing:
            return None
        self.directory.mkdir(parents=True, exist_ok=True)
        time.sleep(max(0, 1.2 - (time.monotonic() - self.last)))
        self.last = time.monotonic()
        url = f"https://coverartarchive.org/{kind}/{ident}/front-500"
        req = urllib.request.Request(url, headers={"User-Agent": "modpod-cover-worker/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                body = r.read(MAX_DOWNLOAD + 1)
                if not body or len(body) > MAX_DOWNLOAD:
                    raise RuntimeError("Onverwachte grootte van externe afbeelding")
                # Accept only common raster image signatures, not HTML or errors.
                if not (body.startswith(b"\xff\xd8") or body.startswith(b"\x89PNG\r\n\x1a\n")
                        or (body.startswith(b"RIFF") and body[8:12] == b"WEBP")):
                    raise RuntimeError("Cover Art Archive leverde geen ondersteunde afbeelding")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                self.missing.add(key)
                return None
            raise RuntimeError(f"Cover Art Archive HTTP {e.code}") from e
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_bytes(body)
            tmp.replace(path)
        finally:
            if tmp.exists():
                tmp.unlink()
        return path

def log_setup(path):
    logger = logging.getLogger("modpod-cover")
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S")
    for handler in (logging.StreamHandler(sys.stdout),
                    RotatingFileHandler(path, maxBytes=2_000_000, backupCount=2, encoding="utf-8")):
        handler.setFormatter(fmt)
        logger.addHandler(handler)
    return logger

def atomic_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)

def companion(path):
    # Rockbox accepts artwork with the same basename as the audio.
    for extension in (".jpg", ".jpeg", ".bmp"):
        art = path.with_suffix(extension)
        if art.is_file():
            return art
    return None

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, default=Path(r"D:\Music\Library"))
    parser.add_argument("--data-dir", type=Path, default=Path(r"D:\Music\Data"))
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--size", type=int, default=320)
    parser.add_argument("--limit", type=int, default=0, help="maximaal aantal nieuwe inspecties; 0 = alles")
    parser.add_argument("--fetch-missing", action="store_true", help="gebruik Cover Art Archive met bestaande release-ID's")
    parser.add_argument("--min-age", type=int, default=120, help="negeer recent gewijzigde audiobestanden (seconden)")
    args = parser.parse_args()
    if not args.library.is_dir():
        sys.exit(f"Bibliotheek ontbreekt: {args.library}")
    if not 64 <= args.size <= 1000:
        sys.exit("--size moet tussen 64 en 1000 liggen")
    if args.limit < 0 or args.min_age < 0:
        sys.exit("--limit en --min-age mogen niet negatief zijn")
    args.data_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg, ffprobe = binary(args.ffmpeg), binary(args.ffprobe)
    logger = log_setup(args.data_dir / "modpod-cover-worker.log")
    state_path = args.data_dir / "modpod-cover-state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            state = {}
    except (OSError, ValueError):
        state = {}
    archive = Archive(args.data_dir / "modpod-cover-cache")
    root = args.library.resolve()
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO
                   and not any(part.startswith(".") for part in p.relative_to(root).parts))
    report = []
    counts = {}
    inspected = 0
    now = time.time()
    logger.info("START: %d audiobestanden, externe fallback %s", len(files), args.fetch_missing)
    for audio in files:
        rel = audio.relative_to(root).as_posix()
        status = "Onbekend"
        detail = ""
        inspected_now = False
        try:
            existing = companion(audio)
            if existing:
                status, detail = "Bestaand", existing.name
                state.pop(rel, None)
            else:
                sig = signature(audio)
                if now - sig[1] / 1e9 < args.min_age:
                    status = "Recent gewijzigd"
                else:
                    cached = state.get(rel, {})
                    if (cached.get("sig") == sig and cached.get("fetch") == args.fetch_missing
                        and cached.get("retry", 0) > now):
                        status, detail = cached["status"], cached.get("detail", "")
                    elif args.limit and inspected >= args.limit:
                        status = "Niet getest (limiet)"
                    else:
                        inspected += 1
                        inspected_now = True
                        pic, tags = probe(ffprobe, audio)
                        target = audio.with_suffix(".jpg")
                        if pic is not None:
                            ok = gen_cover(ffmpeg, audio, target, args.size,
                                           pic["index"], audio, sig)
                            status = "Embedded -> JPG" if ok else "Bestaand"
                            detail = target.name
                        else:
                            ids = list(mbids(tags))
                            if args.fetch_missing:
                                for kind, ident in ids:
                                    image = archive.front(kind, ident)
                                    if image:
                                        ok = gen_cover(ffmpeg, image, target, args.size,
                                                       audio=audio, sig=sig)
                                        status = "CAA -> JPG" if ok else "Bestaand"
                                        detail = f"{kind} {ident}"
                                        break
                                else:
                                    status = "Ontbreekt"
                                    detail = "Geen CAA-frontcover" if ids else "Geen embedded cover of MusicBrainz-release-ID"
                            else:
                                status = "Ontbreekt"
                                detail = "Geen embedded cover"
                        if status == "Ontbreekt":
                            state[rel] = {"sig": sig, "fetch": args.fetch_missing,
                                          "retry": now + RETRY_MISSING, "status": status, "detail": detail}
                        else:
                            state.pop(rel, None)
        except (OSError, RuntimeError, subprocess.TimeoutExpired, ValueError, KeyError) as exc:
            status = "Fout"
            detail = str(exc)[:800]
            try:
                state[rel] = {"sig": signature(audio), "fetch": args.fetch_missing,
                              "retry": now + RETRY_ERROR, "status": status, "detail": detail}
            except OSError:
                pass
        counts[status] = counts.get(status, 0) + 1
        report.append([rel, status, detail])
        if inspected_now or status == "Fout":
            logger.info("%s | %s | %s", status, rel, detail)
    # Retain cached negative results only for items still in the library.
    names = {row[0] for row in report}
    atomic_json(state_path, {k:v for k,v in state.items() if k in names})
    report_path = args.data_dir / "modpod-cover-report.csv"
    tmp_report = report_path.with_suffix(".tmp")
    with tmp_report.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["Bestand", "Status", "Details"])
        writer.writerows(report)
    tmp_report.replace(report_path)
    for status, n in sorted(counts.items()):
        logger.info("%s: %d", status, n)
    logger.info("KLAAR: %d nieuwe inspecties; rapport %s", inspected, report_path)
    return 1 if counts.get("Fout", 0) else 0

if __name__ == "__main__":
    sys.exit(main())
