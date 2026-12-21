# Architecture

## Data flow

```text
Local music sources -> Incoming -> Beets -> Library/Singles
Lidarr-managed albums ------------------> Library/Albums
                                      |
                                      +---> Navidrome
                                      +---> cover worker (JPG sidecars)
                                      |
Spotify CSV exports ------------------> coverage matcher
                                      |
                              CSV reports + metadata cache
                                      |
                                read-only SMB shares
                                      |
                              Mac playlist sync
                                      |
                          Rockbox /Music and /Playlists
```

Example Windows layout (adapt locally):

```text
D:\Music\
  Incoming\
  Library\Singles\
  Library\Albums\
  Configs\
  Playlists\
  Data\
  Sync\
```

- Beets imports completed single files only. Copy rather than move, write tags on import, and skip low-confidence or duplicate tracks. The current live worker uses a scheduled task, not a confirmed native download hook.
- Lidarr owns its album folders; keep downloads separate from the final album root. Do not have Beets relocate Lidarr-managed files.
- Navidrome indexes the final library. It is not the matching engine.
- The cover worker scans the final library and writes per-track JPEGs, reads embedded art, and can request Cover Art Archive artwork using release identifiers. Lyrics are copied when a corresponding local sidecar exists; no lyric fetching is implemented here.
- The coverage matcher reads ffprobe tags and file durations; the cache uses size and modification time to invalidate entries. It reports playlist rows rather than unique tracks. Reports use relative paths within the music library.
- The audit uses the current cache to identify possible local candidates. It never approves or changes a match.
- A scheduled report task can run every ten minutes with overlapping executions disabled; publish the report directory through a read-only SMB share. Supply the actual paths and expected playlist count.
- On macOS, mount the read-only library share and Rockbox player separately. Copy the completed detail report locally. Sync only matched playlist tracks and relevant covers/lyrics; use the script's preview and explicit apply.
- No whole-library rsync is necessary. A repeat sync only copies new/changed files. Pruning is opt-in and only applies to audio on the player; manually added audio can be removed by prune, so review the preview.
- Keep secrets, live service configs, scheduled-task credentials and private network details out of Git. Back up the live deployment before replacing any script.

The original deployment-specific architecture document remains private and is not included in this repository. This document describes the current intended workflow rather than reproducing local credentials and infrastructure details.
