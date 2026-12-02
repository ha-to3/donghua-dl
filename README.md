# donghua-dl

donghua-dl finds new English-subbed Chinese anime (donghua) episodes on several fan sites and on YouTube.
It downloads the 1080p ones to a folder on your computer.
It never overwrites a file, and it never imports anything on its own.

Sources: animexin, animekhor, lmanime, animekill, donghuastream and YouTube.

There are two ways to run it:

- **Standalone (recommended).** A download from the Releases page. No Docker, no VPN, no extra services.
- **Docker mode (advanced).** Downloads run inside a Docker container, optionally behind a VPN and FlareSolverr. See "Advanced: Docker mode" below.

## Status

- This is a personal project.
- It is tested on Windows.
- Linux builds are produced by the release workflow, but they are not tested.
- Sites change their pages.
  When a site changes, its source can stop working until it is fixed.

## Disclaimer

You are responsible for complying with the terms of the sites you use and with the law where you live.
The tool only automates what a browser does, with a polite delay and a request budget.
Use it only for content you are allowed to download.

## Quick start (standalone)

The standalone build uses your normal internet connection.
It has no VPN and no leak check, so the sites see your IP address.
You are responsible for your connection and for following the terms of the sites you use.

1. Go to the Releases page: https://github.com/ha-to3/donghua-dl/releases
2. Download the archive for your system:
   - Windows: `donghua-dl-<version>-windows-x64.zip`
   - Linux: `donghua-dl-<version>-linux-x64.tar.gz`
3. Check the SHA-256 of the archive against the `.sha256` file next to it.
   - Windows (PowerShell): `Get-FileHash .\donghua-dl-<version>-windows-x64.zip -Algorithm SHA256`
   - Linux: `sha256sum -c donghua-dl-<version>-linux-x64.tar.gz.sha256`
4. Unzip (Windows) or extract (Linux) the archive into a folder you choose.
   The archive holds one folder with `donghua-dl.exe` and `donghua-dl-cli.exe` (Windows), or `donghua-dl` and `donghua-dl-cli` (Linux), plus `LICENSE` and `README.md`.
5. Start the app: double-click `donghua-dl.exe` on Windows, or run `./donghua-dl` on Linux.
   The Windows build is not code-signed, so SmartScreen may show a warning.
   If you trust the download, click "More info", then "Run anyway".
6. The first-run wizard opens.
   It has three steps:
   1. **Download folder.** Where finished episodes are saved.
      The default is `Videos/donghua-dl` in your user folder.
   2. **Your first show.** Press "Find show...", type the title, pick the series and season, then press "Use this show".
   3. **Tools.** Press "Get tools". This downloads the helper programs (see below).
   You can press "Skip" to close the wizard and do these steps later.
7. Press "Scan".
   The app checks the sites and lists the episodes it found.
8. Tick the episodes you want, then press "Download N".
   Nothing is downloaded until you press it.

### Helper tools

"Get tools" downloads these programs into the tools folder:

- yt-dlp (the video downloader), with its ejs helper package
- ffmpeg and ffprobe (video checks and subtitle handling)
- deno (used by yt-dlp for some sites)

Each download is checked against the publisher's SHA-256 list.
If the check fails, the file is thrown away and nothing is installed.
When a site stops working, update yt-dlp: press "Update tools" in the window, or run `donghua-dl-cli --update-tools`.

### Where things live

| What | Windows | Linux |
|---|---|---|
| Settings (`settings.ini`), `.env`, show list (`shows_discovered.ini`), window settings, cache (history, probe cache, work folder) | `%APPDATA%\donghua-dl` | `$XDG_CONFIG_HOME/donghua-dl`, or `~/.config/donghua-dl` if that is not set |
| Helper tools (yt-dlp, ffmpeg, ffprobe, deno) | `%LOCALAPPDATA%\donghua-dl\bin` | `bin` folder inside the settings folder above |
| Downloaded episodes | The download folder you chose (default `Videos/donghua-dl`) | Same |

The standalone build does not read files next to the program.
Everything it writes stays in the folders above.

## Command line (donghua-dl-cli)

`donghua-dl-cli` does the same job from a terminal.
Run `donghua-dl-cli --help` to see the full list.

    donghua-dl-cli --source my-show --dry-run
                    plan only, nothing is downloaded
    donghua-dl-cli --source my-show
                    plan, ask "Download N new episodes? [y/N]", then download
    donghua-dl-cli --source my-show --yes --only S03E01
                    no prompt, download only S03E01 (repeat --only for more)
    donghua-dl-cli --source my-show --subs soft-only
                    subtitle preference: any, prefer-soft, prefer-hard, soft-only, hard-only
    donghua-dl-cli --source my-show --fresh
                    ignore the probe cache for this run
    donghua-dl-cli --source lmanime --add-source lmanime=https://example-site/show/@-68
                    add a series page for this run only (settings.ini is not written)
    donghua-dl-cli --settings PATH
                    use another settings file
    donghua-dl-cli --update-tools
                    download or update yt-dlp, ffmpeg, ffprobe and deno, then exit

Notes:

- `--source` is required.
  It names a `[source:<name>]` section in `settings.ini`, or a source kind, or a comma list of both.
- `--offline-titles` is accepted and ignored.
  Episode titles are optional here, and files without a title are named `Show - S01E12`.
- `--subs soft-only` also deletes a download that has no English soft subtitle track.
- `@-68` after a URL is the episode offset of that page.

## Keeping yt-dlp current

Sites change often, so yt-dlp needs updates.
Press "Update tools" in the window, or run `donghua-dl-cli --update-tools`.

## Titles (optional)

Titles are optional.
Without them, files are named `Show - S01E12.mkv` (and `Show - S01E12.en.srt` for subtitles).

You can add titles in either of two ways:

- **TMDB.** Add a TMDB read token or API key to `.env` as `TMDB_READ_TOKEN` or `TMDB_API_KEY`.
  "Find show" then uses TMDB to list the series, its seasons and episode names.
  Without a key the app says: `TMDB key missing - add TMDB_API_KEY or TMDB_READ_TOKEN to .env. Using manual season.`
- **Sonarr (optional).** Open the settings dialog (the cogwheel), press "Use Sonarr ...", and enter the URL and API key.
  Or set `SONARR_URL` and `SONARR_API_KEY` in `.env`.
  Nothing Sonarr-related runs or shows until a Sonarr URL is set.

With a title, the file name is `Show - S01E12 - Title WEBDL-1080p.mkv`.
A title added later never causes a second download.

## Download rules

The app enforces these rules:

- **1080p only.** The default rule `min_1080_rule = width_or_height` accepts a video when its width is at least 1900 or its height at least 1060 (cropped ultrawide encodes).
  The `strict_height` rule requires a height of exactly 1080.
  After each download, ffprobe checks the file again.
  A file that fails is deleted and reported as `no-1080p`.
- **English subtitles.** A real English soft track is saved as `<name>.en.srt` and recorded as `soft-en`.
  Otherwise the episode is recorded as `hardsub-unverified`, and a contact image of subtitle crops is saved to the cache so you can check it yourself.
  Only mirrors labelled English are used, unless `accept_ambiguous_sub_label = true`.
- **Nothing is overwritten.** A download is written to a temporary name first.
  It is given its final name only if that name is free.
- **Plan first.** The command line prints the plan and asks before it downloads, unless you pass `--yes`.
- **Polite to the sites.** At least 1.5 seconds between page requests.
  At most `request_budget` requests per source per run (default 40).
  Batch posts, trailers, recaps and previews are skipped.

## Settings

Settings live in `settings.ini`.
The first run creates it with these defaults (a show is added separately, as a `[source:<name>]` section):

| Section | Key | Default | Meaning |
|---|---|---|---|
| `[general]` | `staging_dir` | download folder | Where downloads are saved |
| `[quality]` | `height` | `1080` | Required video height |
| `[quality]` | `min_1080_rule` | `width_or_height` | Or `strict_height` |
| `[quality]` | `allow_lower_quality_fallback` | `false` | Accept lower quality when no 1080p exists |
| `[quality]` | `min_minutes` / `max_minutes` | `8` / `35` | Accepted episode length, in minutes |
| `[quality]` | `site_max_minutes` | `70` | Longest length accepted on the site |
| `[subtitles]` | `download_subtitles` | `true` | Save English soft subtitles |
| `[subtitles]` | `subs_preference` | `any` | Subtitle source preference |
| `[subtitles]` | `accept_ambiguous_sub_label` | `false` | Use mirrors without a clear English label |
| `[mirrors]` | `mirror_priority` | `ok.ru, dailymotion, rumble` | Mirror order, first is tried first |
| `[network]` | `request_delay` | `1.5` | Seconds between page requests |
| `[network]` | `request_budget` | `40` | Page requests per source per run |
| `[network]` | `max_parallel_sources` | `4` | Sources fetched at once |
| `[network]` | `max_parallel_downloads` | `2` | Downloads at once |
| `[network]` | `probe_cache_days` | `7` | Days a probe result is reused |

## Troubleshooting

- **`<site> needs Docker mode with FlareSolverr - see README`**
  The site shows a Cloudflare challenge page, and the standalone build cannot solve it.
  That source stops for the run.
  Other sources keep going.
  To use that site, run the setup described in "Advanced: Docker mode".
- **`Failed: <message>` in the wizard's Tools step, or `Get tools failed: <message> - press the button to try again.` in the window**
  A tool could not be downloaded.
  Check your internet connection, then press the button again.
- **`<tool>: checksum mismatch (expected ..., got ...) - the download was discarded, nothing was installed`**
  The downloaded file does not match the publisher's SHA-256 list.
  Press "Get tools" again later.
  If it keeps failing, the publisher may have changed the release.
- **`ERROR: yt-dlp could not be loaded (...)` or `ERROR: <tool> is missing - press Get tools / run donghua-dl-cli --update-tools`**
  Press "Get tools" in the window, or run `donghua-dl-cli --update-tools`.
- **YouTube: "Sign in to confirm you're not a bot"**
  The app retries with a back-off.
  If it persists, export a `cookies.txt` from a browser you are signed in with, set `cookies_file` in `settings.ini` to its path, and keep that file out of git.
- **A source stops with an HTTP 403, 503 or 429**
  The site is refusing requests for now.
  The source stops for the run.
  Try again later.

## Advanced: Docker mode

Docker mode runs the downloader inside a Docker container.
It can also run the downloader behind a VPN and a FlareSolverr container.
Use it only if you need one of those.
Most people should use the standalone build above.

### Requirements (Docker mode)

- Python 3.10 or newer, if you run the app from a source checkout.
- Docker (Docker Desktop on Windows and macOS, Docker Engine with the compose plugin on Linux).
- PyQt6 for the GUI (`pip install -r requirements.txt`), if you run from source.
- Optional: Sonarr (episode titles and "already in Sonarr" checks).
- Optional: a TMDB read token (the "Find show" dialog then shows posters, seasons and episode names).
- Optional: a WireGuard `.conf` from a VPN provider supported by Gluetun, only for `vpn = gluetun`.
  The bundled compose file is written for AirVPN.

### Quick start (Docker mode)

1. Copy `settings.example.ini` to `settings.ini`.
2. Copy `.env.example` to `.env`.
3. Run `python setup_env.py`.
   It asks once how the downloader should connect (see "VPN modes") and writes the answer into `settings.ini`.
   It then fills `.env` with only the values that choice needs.
   It never prints keys.
4. Put your Sonarr URL and API key into `.env`, or enter them later in the GUI settings dialog (the cogwheel).
5. Add a show: enable the example `[source:...]` block in `settings.ini`, or use "Find show" in the GUI.
6. Run `python run.py --dry-run --source <section>` to see the plan, or start the GUI with `python run_gui.py`.

Without a Sonarr key, or when Sonarr is unreachable, the run prints the full plan with the title `TBA` and downloads nothing.
Add `--offline-titles` to stage with the placeholder title `TBA` anyway.

### VPN modes

Set `vpn` in the `[network]` section of `settings.ini`.
`setup_env.py` asks for it once when the key is missing.
A `settings.ini` without `vpn` behaves like `gluetun`.

- **`vpn = gluetun`.** The app starts a Gluetun container (WireGuard, firewall kill switch) and runs the downloader inside its network.
  Before anything is fetched, a leak guard compares your public IP with the one seen inside the container, and aborts when they are equal.
  `.env` needs the `WIREGUARD_*` values, which `setup_env.py` reads from your `.conf`.
  `SERVER_COUNTRIES`, `SERVER_REGIONS`, `SERVER_CITIES` and `SERVER_NAMES` select the server, and are read only in this mode.
- **`vpn = external`.** You already run a VPN container.
  Set `vpn_container` to its name, and the downloader joins that container's network.
  The same leak guard runs.
  The app starts and stops nothing for the VPN itself.
- **`vpn = none`.** Direct connection, no VPN and no leak guard.
  Your IP is visible to the sites.
  The GUI shows a permanent banner for this, and the command line prints a warning once per run.

### FlareSolverr modes

Some sites put a Cloudflare challenge page in front of their pages.
FlareSolverr is a browser-in-a-container that can solve it.
Set `flaresolverr` in `[network]`:

- `off`: nothing is started.
  When a challenge page shows up, that source stops with "enable flaresolverr to use this site".
  Other sources continue.
- `auto` (default when the key is missing): currently the sidecar is started together with the stack, the same as `always`.
  It is called only after a challenge page was seen.
  Starting it lazily is not implemented yet.
- `always`: the sidecar is started with the stack.
  Today this behaves like `auto`.
- `http://host:port`: use an instance you already run.
  Nothing is started.
  The URL is used as written, so include the `/v1` path if your instance needs it.

With `vpn = gluetun` the sidecar runs inside the Gluetun network, so its traffic also leaves through the VPN.
With `vpn = external` it joins the network of your VPN container (`vpn_container`), so its traffic also leaves through that VPN, and it publishes no port.
Only with `vpn = none` does it get its own network, published on `127.0.0.1:8191` only.

### Compose files

`docker-compose.yml` holds the downloader only.
The app adds files from `compose/` with `-f`, based on your settings:

| Setting | Extra files |
|---|---|
| `vpn = gluetun` | `compose/vpn.yml` |
| `vpn = gluetun` and a sidecar | `compose/vpn.yml`, `compose/vpn-flaresolverr.yml` |
| `vpn = external` | `compose/external.yml` |
| `vpn = external` and a sidecar | `compose/external.yml`, `compose/external-flaresolverr.yml` |
| `vpn = none` and a sidecar | `compose/flaresolverr.yml` |

The app stops and removes only the containers it started itself.
Containers that were already running are left alone.

### Staging, Sonarr and import (Docker mode)

Downloads land in the staging folder:

`<staging>/{Series Title}/Season {season:00}/{Series Title} - S{season:00}E{episode:00} - {Episode Title} WEBDL-1080p.mkv`

An English subtitle track, when the video has one, is saved next to it as `<same name>.en.srt`.
The staging folder is `staging_dir` in `settings.ini`, or `DONGHUA_STAGING_DIR` in `.env` (the `.env` value wins), or `./staging`.
Sonarr is read with GET requests only (series and episode titles, which episodes already have a file).
Review the staging folder, then import by hand in Sonarr (Wanted, Manual Import), or press "Import staged now" in the GUI.
That button needs an import folder as your PC sees it and as Sonarr sees it, set in the settings dialog.
The only write to Sonarr is one `DownloadedEpisodesScan` command, sent when you press "Import staged now" and confirm.
Downloads go to a temporary folder first and are never moved over an existing file.

### Command line (Docker mode)

    python run.py --source NAME --dry-run      plan only, nothing is downloaded
    python run.py --source NAME                plan, prompt "Download N new episodes? [y/N]", download
    python run.py --source NAME --yes --only S03E01
                                               no prompt, only the listed episodes (repeatable)
    python run.py --source NAME --offline-titles
                                               stage with the placeholder title TBA when Sonarr is unavailable
    python run.py --source NAME --subs soft-only
                                               subtitle preference: any, prefer-soft, prefer-hard, soft-only, hard-only
    python run.py --source NAME --fresh        ignore the probe cache for this run
    python run.py --source NAME --add-source lmanime=https://example-site/show/@-68
                                               add a series page for this run only (settings.ini is not written)
    python run.py --settings PATH              use another settings file

`--source` is required.
Without it the run exits with code 2 and lists the available sections.

### settings.ini (Docker mode)

`settings.ini` holds settings only: sections, `key = value` lines, and at most one short end-of-line comment per key.
`settings.example.ini` lists every key with its default and a one-line comment.
The sections are `[general]`, `[quality]`, `[subtitles]`, `[mirrors]`, `[network]`, and one `[source:<label>]` section per show.
Paths may use forward slashes.
A key that is missing everywhere uses its built-in default.
An invalid number or true/false value stops the load with an error that names the section and key.
An invalid `vpn`, `vpn_container` or `flaresolverr` value is logged and the default is used.

An end-of-line comment starts with `;` and needs a space before it.
A value that contains a space followed by `;` is cut at that point, so a URL with ` ;` in it must be written without the space.

Settings the app writes itself: `subs_preference` (toolbar "Subs" menu) and `max_parallel_downloads` (spin box "At once"), one line each.
`app_settings.json` (settings dialog) overrides the matching paths, and `.env` overrides `staging_dir` and `sonarr_url`.

To add a show by hand, copy the example `[source:...]` block from `settings.example.ini` and set:

    [source:my-show]
    source = animexin, animekhor
    animexin_url = https://example-site/<slug>/
    animekhor_url = https://example-site/<slug>/
    series = <exact Sonarr series title>
    default_season = <n>

Then run `python run.py --dry-run --source my-show` and check the S/E column against Sonarr.
`season_offset` and `episode_offset` are added to the parsed numbers.
`<kind>_episode_offset` overrides the offset for one source (some sites number a show absolutely).
Shows picked with "Find show" are remembered in `shows_discovered.ini`, and `settings.ini` wins over that file.

### Sources and page fetches (Docker mode)

Per episode, the sources of a section are tried in the order of its `source = ...` list.
The first one with a passing English mirror wins.
History and dedupe are shared by series, season and episode, so an episode staged from one source is never fetched from another.

- Page fetches run inside the container, with a browser user agent, at least 1.5 seconds apart, at most `request_budget` requests per source per run.
- A bare HTTP 403, 503 or 429 stops that source for the run.
- Posts that map outside the section's season are ignored.
- Batch posts ("Episodes 63 to 72"), trailers, recaps and previews are skipped.
- Mirror hosts: ok.ru, dailymotion and rumble are read natively by yt-dlp.

### YouTube bot wall (Docker mode)

VPN addresses sometimes get "Sign in to confirm you're not a bot".
Probes retry with a back-off.
If it persists, export a `cookies.txt` from a browser you are signed in with, point `cookies_file` at it, and keep the file out of git.

## License

MIT, see `LICENSE`.
