# modPod

Self-hosted music library management and Rockbox playlist synchronization.

modPod rebuilds playlists from Spotify CSV exports against a local music library, prepares cover art and synchronizes only the selected audio to a Rockbox player. Music files stay under your own control.

**Status:** v0.2 experimental comparison on a feature branch (not a production release). Existing v0.1 matching rules are preserved. This snapshot contains the available saved script versions, not a byte-for-byte export of the running server.

## Components

| Script | Purpose |
|---|---|
| `server/modpod-voortgang.py` | Stable v0.1: scan/cache audio metadata and produce playlist coverage and track paths |
| `server/modpod-voortgang-v2.py` | Experimental identifier inventory and v0.1/v0.2 comparison (isolated reports) |
| `server/modpod_match_v2.py` | Recording-aware matching engine |
| `server/modpod-worklist.py` | Derive a deduplicated local review worklist and an apparently missing track list from experimental results |
| `server/modpod-hybrid.py` | Stage an additive-only hybrid details report from live and experimental snapshots |
| `server/modpod-match-audit.py` | Diagnose rejected matches; candidates are not confirmed matches |
| `server/modpod-cover-worker.py` | Generate Rockbox-compatible JPEG artwork sidecars |
| `server/lidarr-csv-import.py` | Preview or register album references with Lidarr (no search initiated by this script) |
| `macos/modpod-playlist-sync.py` | Copy selected tracks and sidecars, and generate M3U8 playlists |
| `config/beets-auto.example.yaml` | Example Beets import settings |

See [Matching v0.2](docs/matching-v2.md) for a safe test run, [Architecture](docs/architecture.md), [Roadmap](docs/roadmap.md) and [Changelog](CHANGELOG.md).

## Quick start

Requirements: Python 3.10+ and FFmpeg/ffprobe on the Windows server; Python 3.10+ on the Mac. The current matcher is standard-library Python. Use only music you have the right to store and copy.

1. Put your Exportify-compatible Spotify CSV files in a **local, untracked** directory. All desired playlists must be present. The required columns are `Track Name`, `Artist Name(s)`, `Album Name`, and `Duration (ms)` or `Track Duration (ms)`.
2. Measure coverage. Example paths; edit them and set the expected playlist count to your own count:

   ```powershell
   python server/modpod-voortgang.py --library "D:\Music\Library" --csv-dir "D:\Music\Playlists" --report-dir "D:\Music\Sync" --expected-playlists 15
   ```

3. Inspect rejected tracks before treating them as missing:

   ```powershell
   python server/modpod-match-audit.py --cache "D:\Music\Sync\modpod-voortgang-cache.json" --csv-dir "D:\Music\Playlists" --expected-playlists 15
   ```

4. Mount the library and the player on the Mac. Copy `modpod-voortgang-details.csv` from the server's report share to a local Mac directory. Preview first:

   ```bash
   python3 macos/modpod-playlist-sync.py --report ~/Documents/modpod-voortgang-details.csv --source /Volumes/Music --ipod /Volumes/modPod --expected-playlists 15
   ```

   The actual player volume name must be supplied with `--ipod`. Append `--apply` only after verifying the preview. Append `--prune` together with `--apply` only if you explicitly want to delete audio outside the selected playlists from the player. The server library is not modified by the sync. Never use an incomplete report to prune a player.

5. Run the synthetic tests:

   ```bash
   python -m unittest discover -s tests -v
   ```

## Privacy and deployment

The repo intentionally includes no personal playlist exports, embedded track lists, reports, media, live configuration, credentials or private host details. The first commit removes previously embedded playlists. Names are derived from external CSV filenames (including Unicode). Rename export files locally to maintain preferred playlist names. An incorrect playlist count stops the server report and sync instead of replacing a complete report.

Keep server deployment and local changes separate from Git until verified. The saved Lidarr script is an earlier snapshot; its API error handling and server-side edits must be reconciled before replacing a live copy. The currently deployed Beets worker and scheduled task definitions still need to be captured. No live service or scheduled task is changed by this repository.

## License

The repository retains its existing GPL-3.0 license.
