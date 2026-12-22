# Quality upgrades (experimental)

The desired recording/version takes priority over encoding format. A correct MP3,
AAC or other lossy file remains `OK` for playlist coverage. `Kwaliteitsstatus` is a
separate field: `UPGRADE_QUALITY`, `LOSSLESS_FORMAT`, `UNKNOWN` or `VERSION_FIRST`.
A version substitute (`UPGRADE`) must first be replaced by the desired recording,
even if that desired recording is initially lossy.

## Windows

Import audio you are entitled to store via the existing Beets intake. Do not copy
into the library directly, transcode lossy audio to FLAC, or treat a downloader's
copied Spotify tags as independent recording proof. Refresh the production scan,
v0.2/MB comparison, hybrid preview, audit and version upgrade preview after intake;
all must describe the same current playlist/library snapshot.

```powershell
py -3.12 server/modpod-upgrade.py
py -3.12 server/modpod-quality.py
```

The second command reads `D:\Music\Data\MatchV2\Upgrade\modpod-upgrade-details.csv`
and `modpod-v2-cache.json`. `--report` can alternatively point at a fresh pure hybrid
preview. It writes these isolated outputs in `D:\Music\Data\MatchV2\Quality`:

- `modpod-quality-details.csv`: playable rows with separate quality metadata;
- `modpod-quality-worklist.csv`: correct lossy recordings to improve, and any proposed
  FLAC replacements with their old paths and reasons;
- `modpod-aanvullen-mp3.csv`: wanted recordings still missing or using a temporary
  version, grouped by exact artist/title/album metadata; priority by unfilled rows
  and total appearances. This is a worklist for lawful acquisition, not an automatic
  downloader, and never strips remix/edit information.

A quality replacement requires a fresh file signature, a shared unique MusicBrainz
recording ID or ISRC without known conflicts, compatible full/base title, explicit
version and credits, and duration difference of at most two seconds. The candidate
must be a FLAC path with FLAC codec verified by ffprobe. Missing proof means the
current file stays in place. The code never deletes an existing MP3 or transcodes
anything. A lossless codec/extension does **not** prove original lossless provenance.
Current known-format files are classified by extension; ambiguous formats such as
M4A are checked with ffprobe. The independent identifier evidence is still metadata,
not acoustic fingerprinting. Preserve any necessary rollback copies before changing
the separate Beets import/duplicate policy. If Beets has removed an old source path,
refresh the trusted report first.

## Mac

Copy the quality details CSV to a separate file on the report share, then locally
on the Mac. Use the same `--include-upgrades` flag and no `--prune`. Preview before
applying. The new sync version writes two distinct auxiliary playlists:

- `modPod - Upgrade if available.m3u8`: temporary version substitutions;
- `modPod - Upgrade quality if available.m3u8`: reliable versions still in lossy format.

The local `modpod-upgrade-quality.csv` lists every pending quality upgrade. Quality
counts do not reduce the reliable playlist coverage. After the report pipeline is
regenerated and applied, a verified FLAC can replace a lossy copy in playlist
references automatically. The old audio remains until separately cleaned up.
No scheduled production pipeline or automatic downloads are enabled by this feature.
