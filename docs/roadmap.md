# Roadmap

## v0.1 — baseline
- Preserve the existing conservative matcher and script interfaces.
- Extract playlist inputs from source code; require complete external CSVs.
- Add regression tests and a reproducible repository layout.
- Reconcile local deployed Lidarr, Beets, and scheduler scripts with Git before deployment.

## v0.2 — matching engine
1. Measure local ISRC, MusicBrainz recording ID, and other identifier coverage.
2. Extend the metadata cache with a schema version and identifiers; keep the existing sync report contract.
3. Prefer strong recording identifiers, cross-check duration and relevant version markers. Local IDs first, followed by opt-in cached, rate-limited MusicBrainz resolution after the identifier inventory; retain the offline run independently.
4. Improve Unicode normalization, collaboration credits, featured artists, and equivalent title formats. Fuzzy matching is a candidate generator, not sufficient proof by itself.
5. Protect remix, radio edit, extended, dub, live, acoustic, instrumental and other materially different versions. Treat mastering differences separately.
6. Keep high-confidence, review-needed, and missing results distinct. Support a local, untracked override mapping.
7. Test against the current audit privately before replacing production reports. Compare changes to the current measured baseline (47.9% of playlist rows); keep existing confirmed matches and inspect newly proposed matches. The old audit candidate count is not a ceiling on recall.

References for research (no external implementation imported):
- https://github.com/vtietz/playlist-sync-matcher
- https://github.com/betsha1830/navispot
- https://musicbrainz.org/doc/Style/Recording
- https://musicbrainz.org/doc/MusicBrainz_API
- https://rapidfuzz.github.io/RapidFuzz/

The experimental implementation of local matching is documented in [Matching v0.2](matching-v2.md). Production promotion is gated on real-library review.

## Later
- v0.3: optional Navidrome playlist generation from confirmed paths.
- v0.4: local coverage dashboard.
- v1.0: tested, reproducible deployment; configuration separated from code.
