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
  matching or network requests by default. An optional ISRC-to-MusicBrainz
  phase can recover unresolved rows from a unique recording ID; fingerprinting
  remains deferred.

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
reports, caches or local overrides. No online identifier lookups are performed unless expressly enabled.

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

## Optional MusicBrainz pilot

After evaluating the offline run, perform a small batch by explicitly opting in:

```powershell
$contact = Read-Host "MusicBrainz contact (email or public HTTPS URL)"
python server/modpod-voortgang-v2.py --mb-resolve --mb-limit 50 --mb-contact "$contact"
```

Only ISRC codes and the supplied application contact (in the user-agent) are
sent to the official MusicBrainz API. No paths, playlist names, account keys,
track text or files are transmitted. The contact is not saved by modPod.
See [API identification and limits](https://musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting)
and the [ISRC lookup documentation](https://musicbrainz.org/doc/MusicBrainz_API#isrc).

- Priority: lost ID-conflict rows, other lost rows, review candidates, then missing.
  Multiple playlist appearances share a lookup. Existing offline matches are
  kept; explicit missing manual overrides are not bypassed.
- One request every two seconds at most. Do not start simultaneous resolver
  runs or overlap with a bulk Beets/MusicBrainz import. The default budget is
  50 new requests (limit 0–500). Stops immediately on rate limits or other
  non-404 errors; no automatic retries.
- Only a uniquely returned recording ID that also exists in the local library
  can authorize a recovery, subject to the same metadata/version checks.
  Multiple results, absent IDs and metadata conflicts remain unresolved.
  A unique remote ID that exactly matches the local recording ID, with matching
  normalized title and full artist credits and no explicit version conflict,
  permits a duration difference of up to eight seconds (ordinary direct-ID
  matches remain at five seconds). This accommodates differing lead-in/out
  lengths and does not prove waveform identity.
- `modpod-mb-isrc-cache.json` stores results only, including not-found and ambiguous
  results. Unique responses expire after 180 days; other results after 14 days.
  A subsequent run resumes using valid cached results. `--mb-limit 0` runs the
  optional phase offline against that cache, with no contact required.
- Separate `modpod-v2-mb-summary.csv`, `modpod-v2-mb-comparison.csv` and
  `modpod-v2-mb-details.csv` distinguish recovery of v0.1 matches from genuinely
  new matches. The ordinary v0.2 report is generated first, independently.
  Neither report is ready for production sync until reviewed.

## Actionable worklists

After the optional bridge phase (including cache-only runs), run:

```powershell
python server/modpod-worklist.py --report "D:\Music\Data\MatchV2\modpod-v2-mb-comparison.csv"
```

Set `--expected-playlists` to the number of source playlists if different from 15.
This reads an existing comparison, does not scan files or contact any service,
and writes two CSVs next to it:

- `modpod-controlelijst.csv`: prioritize lost and changed matches, mixed results,
  new matches and local review candidates. It includes old/new/candidate paths
  and reasons to inspect. Identical accepted paths are omitted unless the group
  also needs review.
- `modpod-ontbreekt-uniek.csv`: tracks with no recognizable local candidate,
  deduplicated across playlists by ISRC plus normalized whole title and artist
  credit, otherwise by source key. Explicit alternate versions remain separate.
  If another row for the same source key has a known local candidate, it goes
  to review instead. This is a conservative worklist, not proof of absence,
  not a downloader input, and not a production sync report.

Counts of playlist rows and unique groups are deliberately reported separately.
Group categories use priority, so a group can include different row statuses.
Review all changes to previously matched paths and newly accepted matches before
using a new matcher for live sync. Never put these worklists in the playlist
export directory or commit them to Git.

## Verification

Run `python -m unittest discover -s tests -v`. The tests cover the original
regression suite, conflicting identifiers, version protection, collaboration
credits, title normalization, ambiguous candidates, overrides and a read-only
FFmpeg integration test (skipped if the binaries are absent), cached ID recovery, lookup prioritization, and mocked API responses, rate limits and error stops. The real library
still needs to be evaluated; synthetic tests cannot measure matching accuracy
on arbitrary recordings.
