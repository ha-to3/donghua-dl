# donghua-dl
This app finds new English-subbed donghua (Chinese anime) episodes on animexin, animekhor, lmanime, animekill, donghuastream and YouTube, and downloads the 1080p ones to a folder on your computer. 
- **Standalone (recommended):** a download from the Releases page. No Docker, no VPN.
- **Docker mode (advanced):** runs downloads in a container, optionally behind a VPN and FlareSolverr. See [Docker mode](#docker-mode-advanced).
**Status:** personal project, tested on Windows. Linux builds are produced but untested. When a site changes its pages, its source can break until fixed.
**Disclaimer:** you are responsible for following the sites' terms and your local law. The tool only automates what a browser does, with a polite delay and a request budget. Download only content you are allowed to.
## Quick start
1. Download `donghua-dl-<version>-windows-x64.zip` or `-linux-x64.tar.gz` from [Releases](https://github.com/ha-to3/donghua-dl/releases) and check it against the `.sha256` file next to it (`Get-FileHash <file> -Algorithm SHA256` on Windows, `sha256sum -c <file>.sha256` on Linux).
2. Extract it anywhere and start `donghua-dl.exe` (Windows) or `./donghua-dl` (Linux). The Windows build is not code-signed; if SmartScreen warns, click "More info", then "Run anyway".
3. The first-run wizard asks for a download folder (default `Videos/donghua-dl`) and the helper tools ("Get tools"). "Skip" leaves them for later. Then press "Find show..." in the main window, pick the series and sites, and press "Use this show".
4. The scan starts by itself when you choose a show ("Use this show" or a pick from "Recent"); "Rescan" scans again without the cache. Tick the episodes you want, then press **Download N**. Nothing downloads before that.
### Helper tools
"Get tools" installs yt-dlp (with its ejs package), ffmpeg, ffprobe and deno. Each file is checked against the publisher's SHA-256 list and discarded if it does not match. Sites change often, so update yt-dlp regularly: "Update tools" in the window, or `donghua-dl-cli --update-tools`.
### Where things live
| What | Windows | Linux |
|---|---|---|
| Settings, `.env`, show list, cache | `%APPDATA%\donghua-dl` | `$XDG_CONFIG_HOME/donghua-dl` (or `~/.config/donghua-dl`) |
| Helper tools | `%LOCALAPPDATA%\donghua-dl\bin` | `bin/` inside the settings folder |
| Episodes | your download folder | your download folder |

## Command line
`donghua-dl-cli` does the same from a terminal (`--help` for all options). `--source` is required: a `[source:<name>]` section, a source kind, or a comma list of both.
    donghua-dl-cli --source my-show --dry-run          plan only
    donghua-dl-cli --source my-show                    plan, ask, then download
    donghua-dl-cli --source my-show --yes --only S03E01   no prompt, only these episodes (repeatable)
    donghua-dl-cli --source my-show --subs soft-only   any | prefer-soft | prefer-hard | soft-only | hard-only
    donghua-dl-cli --source my-show --fresh            ignore the probe cache
    donghua-dl-cli --source lmanime --add-source lmanime=https://example-site/show/@-68
                                                       extra series page for this run (@-68 = episode offset)
    donghua-dl-cli --source my-show --allow-ambiguous-subs   also use MULTI SUB / All Sub mirrors, this run only
    donghua-dl-cli --settings PATH                     use another settings file
    donghua-dl-cli --update-tools                      install or update the helper tools
`soft-only` also deletes a download without an English soft subtitle track. `--offline-titles` is accepted and ignored.
## Titles (optional)
Without titles, files are named `Show - S01E12.mkv` (plus `Show - S01E12.en.srt`). With them: `Show - S01E12 - Title WEBDL-1080p.mkv`. A title added later never triggers a second download.
- **TMDB:** put `TMDB_READ_TOKEN` or `TMDB_API_KEY` in `.env`. "Find show" then lists series and episode names.
- **Sonarr:** settings dialog (cogwheel), "Use Sonarr ...", or `SONARR_URL` and `SONARR_API_KEY` in `.env`. Nothing Sonarr-related runs until a URL is set.
## Download rules
- **1080p only.** Default `min_1080_rule = width_or_height`: width at least 1900 or height at least 1060 (covers cropped ultrawide). `strict_height` needs exactly 1080. ffprobe re-checks every file; failures are deleted and reported as `no-1080p`.
- **English subtitles.** A real English soft track is saved as `<name>.en.srt` (`soft-en`). Otherwise the episode is marked `hardsub-unverified`, and a contact sheet of subtitle crops is saved to the cache for you to check. By default only mirrors labeled English are used.
  - **Ambiguous labels (opt-in).** Mirrors labeled "MULTI SUB", "All Sub" or with no language are not used unless you opt in.
  - **Ambiguous labels, GUI.** Such a mirror is listed as `unverified subs (...) - tick to download anyway` and is never ticked by default. Ticking it asks "Subtitles on this mirror are not labeled English ... Download anyway?". Yes ticks it and is remembered until you close the app; No leaves it unticked. A download taken this way is recorded in the history as an ambiguous-subs override.
  - **Ambiguous labels, command line.** `--allow-ambiguous-subs` lets that run use them, for that run only. `accept_ambiguous_sub_label = true` in `[subtitles]` does the same for every run until you change it.
  - **Other languages** (for example Indonesian) are never used, with either opt-in.
- **No overwrites.** Downloads go to a temporary name and get their final name only if it is free.
- **Polite.** At least 1.5 s between page requests and at most `request_budget` (40) requests per source per run. Batch posts, trailers, recaps and previews are skipped.
## Settings
`settings.ini` is created on first run. Shows are added as `[source:<name>]` sections.
| Key | Default | Meaning |
|---|---|---|
| `[general] staging_dir` | download folder | Where downloads go |
| `[quality] height` / `min_1080_rule` | `1080` / `width_or_height` | Resolution check |
| `[quality] allow_lower_quality_fallback` | `false` | Accept lower quality if no 1080p exists |
| `[quality] min_minutes` / `max_minutes` / `site_max_minutes` | `8` / `35` / `70` | Accepted episode length |
| `[subtitles] download_subtitles` / `subs_preference` | `true` / `any` | Subtitle handling |
| `[subtitles] accept_ambiguous_sub_label` | `false` | Also use mirrors labeled MULTI SUB, All Sub or with no language, in every run (same as `--allow-ambiguous-subs`). Other languages are never used |
| `[mirrors] mirror_priority` | `ok.ru, dailymotion, rumble` | Mirror order |
| `[network] request_delay` / `request_budget` | `1.5` / `40` | Page request pacing |
| `[network] max_parallel_sources` / `max_parallel_downloads` | `4` / `2` | Concurrency |
| `[network] probe_cache_days` | `7` | Days a probe result is reused |
## Troubleshooting
| Message | Fix |
|---|---|
| `<site> needs Docker mode with FlareSolverr` | The site shows a Cloudflare challenge the standalone build cannot solve. That source stops; others continue. Use Docker mode for it. |
| `Get tools failed` / `checksum mismatch` | Check your connection and press "Get tools" again. A repeated mismatch means the publisher changed the release; nothing was installed. |
| `yt-dlp could not be loaded` / `<tool> is missing` | Press "Get tools" or run `donghua-dl-cli --update-tools`. |
| YouTube "Sign in to confirm you're not a bot" | The app backs off and retries. If it persists, export a `cookies.txt` from a signed-in browser, set `cookies_file` to its path, and keep it out of git. |
| HTTP 403, 503 or 429 | The site is refusing requests. That source stops for the run; try later. |
## Docker mode (advanced)
Only needed for a VPN or FlareSolverr. Requires Docker (Desktop or Engine with compose), and Python 3.10+ with `pip install -r requirements.txt` when running from source. Optional: Sonarr, a TMDB token, and a WireGuard `.conf` for `vpn = gluetun` (the bundled compose file targets AirVPN).
1. Copy `settings.example.ini` to `settings.ini` and `.env.example` to `.env`.
2. Run `python setup_env.py`. It asks once for the VPN mode and fills `.env` with only the values that mode needs (it never prints keys).
3. Add Sonarr details to `.env` or the settings dialog, and add a show (example block in `settings.ini`, or "Find show").
4. `python run.py --dry-run --source <section>` to see the plan, or `python run_gui.py` for the GUI. `run.py` takes the same run options as `donghua-dl-cli` (not `--update-tools`), plus `--offline-titles` to stage with the title `TBA` when Sonarr is unavailable (without it, a missing Sonarr means plan only).
### VPN and FlareSolverr
Set in `[network]`:
- `vpn = gluetun` (default): starts a Gluetun WireGuard container with a kill switch; `.env` needs the `WIREGUARD_*` values, and `SERVER_*` keys pick the server.
- `vpn = external`: joins your own VPN container named in `vpn_container`; nothing VPN-related is started or stopped.
- `vpn = none`: direct connection, IP visible, with a permanent warning.
With either VPN mode, a leak guard compares your public IP with the container's before anything is fetched and aborts if they match.
`flaresolverr = off | auto | always | http://host:port`. `auto` (default) and `always` currently both start the sidecar with the stack; it is only called after a challenge page. A URL uses your own instance as written (include `/v1` if needed). The sidecar shares the VPN's network in both VPN modes; with `vpn = none` it is published on `127.0.0.1:8191` only.
The app adds the matching `compose/*.yml` files to `docker-compose.yml` and only stops containers it started itself.
### Staging and Sonarr import
Files land in `<staging>/{Series}/Season {NN}/{Series} - SxxEyy - {Title} WEBDL-1080p.mkv` (plus `.en.srt`). `staging_dir` comes from `DONGHUA_STAGING_DIR` in `.env`, then `settings.ini`, then `./staging`. Sonarr is only read, except for one `DownloadedEpisodesScan` command sent when you press "Import staged now" and confirm (needs the import folder as both your PC and Sonarr see it). Otherwise import by hand in Sonarr (Wanted, Manual Import).
### Adding a show by hand
    [source:my-show]
    source = animexin, animekhor
    animexin_url = https://example-site/<slug>/
    animekhor_url = https://example-site/<slug>/
    series = <exact Sonarr series title>
    default_season = <n>
Check the S/E column with `--dry-run`. `season_offset` / `episode_offset` shift the parsed numbers; `<kind>_episode_offset` overrides it for one source. Sources are tried in list order and the first passing English mirror wins; history is shared, so an episode is never fetched twice. Shows from "Find show" go to `shows_discovered.ini`; `settings.ini` wins. Full key list with comments: `settings.example.ini`. Comments start with ` ;` (space first).
### Season starts (absolute pages)
Some sites number a show over all its seasons (e.g. episode 31 = Season 2 episode 1). Sonarr or TMDB usually say where each season starts. Without them, Find show matches the post dates of the absolute page with the show's season pages (the ticked ones and the ones it found). A post pairs with a season post on the same day or one day apart, and each pair votes for a start. A start is suggested only when at least 3 pairs agree, at least 80% of the pairs agree, and no other start ties. A constant shift (for example +16) still gives one start. The suggestion appears as "Season 2 starts at episode 31 (matched 9 posts by date with <site> S2)" in editable rows; nothing is saved until you press "Use this show".
If the dates do not give one clear answer (too few matches, conflicting pages, or a start inside the previous season), the row says "Season 3 needs a season start" and nothing is guessed: type the start yourself. Find show reads one list page per site, so a very long series can miss older posts, which also gives "needs a season start".
Saved as `<site>_season_starts = 2:31, 3:70` (Season 1 always starts at 1; the episode offset is applied first). Typed starts win over Sonarr and TMDB. An unsaved suggestion is never applied at scan time. With nothing to go on (no API, no saved starts, no season page to match), the page is read as Season 1 with a warning: `season split unknown - set 'Season 2 starts at episode' in Find show`.
## License
MIT, see `LICENSE`.
