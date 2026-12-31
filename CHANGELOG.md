# Changelog

## Unreleased

- Added movies, episodes and catch-up, passed straight from the provider to the player with skipping. Each takes a tuner and has one connection to the provider, never two. See [integrations](docs/INTEGRATIONS.md#xtream-players).
- Added an Xtream login for players, for an Xtream or an M3U source, on both ports.
- Everyone who watches the same lineup channel shares one tuner and one provider connection. HDHomeRun and Direct are unchanged.
- Added terminal pages for live (`L`), VOD (`V`) and catch-up (`C`).
- The playlist has the names of Xtream groups, catch-up tags and movies that play as movies. Commas and single quotes in M3U attributes are read.
- The Janitor leaves the FFmpeg processes of another running XCstream alone.
- Large guides get 300 seconds instead of 30. A remote guide is downloaded once an hour while the check interval is at its default.
- Empty `XC_` variables count as not set. More settings have a variable.
- Direct accepts UTF-8 names. The RAM buffer never uses a `/tmp` that is on disk.

## XCstream v0.10.0-beta

- Reduced CPU work in the MPEG-TS timing observer while preserving the existing recovery decisions. See [paired measurements](docs/QUALIFICATION.md).
- Separated Xtream Codes authentication from catalog quality. Usable entries survive malformed neighbours; repeated identical advisories are suppressed. An offline configured source can recover on a scheduled refresh.
- Improved matched Slate preparation after startup recovery. The first successful READY can show Recovered, while later recoveries remain separate events.
- Improved multilingual display, idle tuner cleanup and guide correction reporting.
- Added optional [native lineup backups](docs/FAILOVER.md), per-backup connection limits and failover labels on successful acquisition or recovery.
- Kept health supervision active during asynchronous retries for unknown codecs. Matched Slate creation now reports elapsed time instead of announcing pending work.
- Changed HTTP(S) inputs with a `.m3u8` path to let the HLS reader handle playlist endings. Continuous MPEG-TS retains EOF reconnects.
- Opened the application source under GPL-3.0-only. See the [operator guide](docs/USER_GUIDE.md) and [contribution policy](CONTRIBUTING.md).
- Added a stable source launcher, a portable source verification gate and contributor documentation. The earlier source launcher remains available for compatibility.

See [previous binary releases](https://github.com/Xboxilla/XCstream/releases) for version-specific notes.
