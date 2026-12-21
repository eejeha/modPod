# Recording-aware matching (experimental)

The v0.1 matcher stays unchanged. v0.2 scans the same library snapshot and
compares both algorithms against the same complete set of CSV exports. It
does not write audio tags, move files, start downloads or publish production
sync reports.

## Run on a test checkout

Python 3.10+ and ffprobe are required. Mutagen is optional but recommended for
identifier inventory (especially MP3 MusicBrainz UFID tags). RapidFuzz is
optional; it speeds up fuzzy review suggestions. Both are local libraries.

```powershell
python -m pip install mutagen rapidfuzz
python server/modpod-voortgang-v2.py --library "D:\Music\Library" --csv-dir "D:\Music\Playlists" --report-dir "D:\Music\Data\MatchV2" --expected-playlists 15
```

Use the same Python executable that runs your other modPod scripts. For an
inventory-only first pass, append `--inventory-only`. `--refresh` discards the
experimental cache and reads tags again. The first run probes every file;
subsequent runs reuse unchanged entries. Changing the tag reader (e.g. installing
Mutagen) invalidates the cache.

## Rules

- Strong identifiers: ISRC, MusicBrainz **recording** ID (including
  MUSICBRAINZ_TRACKID) and original Spotify track ID. Release and release-group
  IDs do not identify a recording. Identifier matches still require supporting
  metadata.
- Preserve explicit remix, edit, live, acoustic, mono, instrumental and other
  version labels. Conflicting explicit mastering labels also require review.
  Metadata that omits an edition label cannot guarantee the same performance.
- Keep an old match unless conflicting evidence requires review or a stronger
  identifier match wins. New metadata-only matches need an exact normalized
  base title, compatible version labels and duration within two seconds, with
  full credits or corroborating album/credits. Explicit identical remix labels
  with subset credits use a stricter one-second cutoff.
- Multiple equally strong but potentially different recordings go to review.
  Lossless preference and duration serve as tie-breakers for plausible copies,
  not proof of acoustic identity.
- Fuzzy title comparison suggests review candidates only. No global fuzzy
  matching or network requests by default. Remote ISRC-to-MusicBrainz lookup
  and fingerprinting are deliberately deferred to a separate tested phase.

## Reports

| File | Meaning |
|---|---|
| `modpod-v2-cache.json` | Independent, versioned cache of text metadata and IDs |
| `modpod-v2-inventory.csv` | Counts of usable identifier fields in audio and CSV |
| `modpod-v2-summary.csv` | v0.1 vs v0.2 per playlist, review and missing counts |
| `modpod-v2-comparison.csv` | Every row, old/new path, reason, candidates and change category |
| `modpod-v2-details.csv` | Experimental match paths using the existing detail column schema |

Review `gained`, `changed` and `lost` rows before adopting a new report.
`retained` means the same relative file path; it is not proof of recording
identity. Some apparently missing items may already exist under different
metadata. The report counts playlist rows, not unique recordings.

Do **not** substitute the experimental details file in the existing scheduled
sync job or use it to prune a player before reviewing results. Keep the report
directory separate from the music and playlist inputs, and do not commit
reports, caches or local overrides. No online identifier lookups are performed.

### Local overrides

After manually listening and identifying the correct recording, create a local
JSON object outside the repo. Use the exact `Override-key` from the comparison
and a relative library path. For example (synthetic data):

```json
{
  "spotify:track:0123456789ABCDEFGHIJKL": "Singles/Example Artist/Night Walk.flac"
}
```

Pass `--overrides path/to/overrides.local.json`. This is an explicit manual
decision, not an additional automatic rule; it bypasses normal matching
checks for that key. Missing files go to review. Paths outside the library are
rejected. Only use if you have verified the recording.

## Verification

Run `python -m unittest discover -s tests -v`. The tests cover the original
regression suite, conflicting identifiers, version protection, collaboration
credits, title normalization, ambiguous candidates, overrides and a read-only
FFmpeg integration test (skipped if the binaries are absent). The real library
still needs to be evaluated; synthetic tests cannot measure matching accuracy
on arbitrary recordings.
