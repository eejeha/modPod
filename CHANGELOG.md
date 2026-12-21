# Changelog

## v0.2 experimental — not deployed

- Add local recording-identifier inventory and isolated versioned metadata cache.
- Compare stable v0.1 against conservative recording-aware matching, with separate review and missing states.
- Add optional local Mutagen/RapidFuzz support, explicit manual overrides and detailed change reports.
- Add opt-in, rate-limited ISRC-to-MusicBrainz bridge with a persistent cache, unique-ID and local version checks, and separate comparison reports. Prioritize lost ID conflicts; preserve already accepted v0.2 matches.
- Permit up to eight seconds difference only for uniquely MusicBrainz-confirmed recordings with full title/credit agreement and no version conflict; retain the ordinary five-second ID threshold.
- Derive an offline deduplicated review and apparently-missing worklist from experimental bridge reports; keep review separate from missing and retain the original reports.
- Stage an additive-only hybrid report using the actual live snapshot, preserving all old paths and playlist names, checking current signatures, and separating ID-based additions from optional metadata-only additions.
- Add regression/integration tests including mocked network behavior. Nothing is deployed or published to production sync.

## v0.1 baseline — 2026-12-21

- Import available saved versions of five Python tools into the repository.
- Keep the original matching logic for regression comparisons.
- Remove embedded personal playlists and require external exports.
- Add configurable expected playlist count and stop on incomplete input; require the explicit player path in the Mac sync.
- Add sanitized architecture, example Beets configuration, privacy exclusions and synthetic tests.
- This is a source snapshot, not an installed update or a formal Git tag. Live Beets worker and current deployed Lidarr changes are not yet captured.
