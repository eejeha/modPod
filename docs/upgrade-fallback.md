# Temporary alternate recordings (experimental)

`modpod-upgrade.py` stages an additive report from a **fresh** hybrid details report,
the matching audit for the same playlist exports, and the v0.2 metadata cache.
It preserves every trusted hybrid path and checks cache/file signatures before using
a candidate. An alternate must have an identical normalized base title and consistent
artist credits (same or subset). Different versions, mixes, edits and timing differences
are intentional temporary replacements, never reliable/confirmed matches. Fuzzy titles
and incompatible credits remain in the proposal report for review. The highest-ranked
candidate from the existing audit is used; other candidates are not silently promoted.
No network calls, downloads, tag changes, source file moves or production report writes.

## Windows (Python 3.10+; use the same interpreter as the v0.2 scan)

Refresh the existing production coverage report, v0.2/MB comparison, hybrid preview
and audit from the same playlist/library snapshot. Do not feed upgrade details back
as a trusted input. Use the reviewed hybrid preview, retaining all accepted paths.
For the standard Windows layout:

```powershell
py -3.12 server/modpod-upgrade.py
```

Defaults: `D:\Music\Data\MatchV2\Hybrid\modpod-hybrid-details.csv`,
`D:\Music\Data\modpod-match-audit-nieuw.csv`,
`D:\Music\Data\MatchV2\modpod-v2-cache.json`, library `D:\Music\Library`.
Use `--hybrid`, `--audit`, `--cache`, `--library`, `--report-dir` to adapt.
The output is in `D:\Music\Data\MatchV2\Upgrade`:

- `modpod-upgrade-details.csv`: original `OK` / `Geen betrouwbare match`, plus explicit
  `UPGRADE` rows containing requested and substitute metadata. Each row remains in its
  original playlist position.
- `modpod-upgrade-proposals.csv`: all considered alternative candidates and their decisions,
  including those that need checking or have stale file metadata.

Copy the details CSV to a separate file on the report share only after reviewing the
preview. Never overwrite the production details report with it.

## Mac

Copy the upgrade CSV locally and use the explicit opt-in flag; provide the mounted player
path. First preview without `--apply`:

```bash
python3 macos/modpod-playlist-sync.py --report ~/Documents/modpod-upgrade-details.csv --ipod /Volumes/modPod --include-upgrades
```

After verifying counts, add `--apply`. Experimental fallback sync disallows `--prune`.
Coverage distinguishes reliable matches, UPGRADE, still unfilled and total playable rows.
The normal playlists retain Spotify order. `modPod - Upgrade if available.m3u8` lists
unique substitute audio paths; local `modpod-upgrade-if-available.csv` lists every wanted
track and actual temporary replacement. `modpod-ontbrekende-tracks.csv` still includes
UPGRADE because the requested version has not yet been reliably matched. No audio tags
are modified. The generated playlist and CSV are cleared when no longer needed.

## Upgrades and regular operation

Always regenerate the trusted hybrid details and audit after importing music, then stage
again and sync the fresh upgrade report. If the desired recording now has a trusted
match, it automatically wins and the row no longer appears in the upgrade list. The old
substitute audio is not deleted. A stale report cannot discover new recordings itself.
This experimental pipeline is not automatically scheduled or published to production.
