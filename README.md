# donghua-dl

donghua-dl finds new English-subbed Chinese anime (donghua) episodes on several fan sites and on YouTube.
It downloads the 1080p ones to a staging folder.
The files are named the way Sonarr expects, so you can review them before importing.
It never imports on its own.
The only write to Sonarr is one `DownloadedEpisodesScan` command, sent when you press "Import staged now" in the GUI and confirm.

Sources: animexin, animekhor, lmanime, animekill, donghuastream and YouTube.
There are two front ends: a command line (`run.py`) and a PyQt6 GUI (`run_gui.py`).
The sites are read by the parsers in `donghua/sources/`, and all downloads run inside a Docker container.

## Disclaimer

You are responsible for complying with the terms of the sites you use and with the law where you live.
The tool only automates what a browser does, with a polite delay and a request budget.
Use it only for content you are allowed to download.

## Requirements

- Python 3.10 or newer.
- Docker (Docker Desktop on Windows and macOS, Docker Engine with the compose plugin on Linux).
- PyQt6 for the GUI (`pip install -r requirements.txt`).
- Optional: Sonarr (episode titles and "already in Sonarr" checks).
- Optional: a TMDB read token (the "Find show" dialog then shows posters, seasons and episode names).
- Optional: a WireGuard `.conf` of a VPN provider supported by Gluetun, only for `vpn = gluetun` (the bundled compose file is written for AirVPN).

## Quick start

1. Copy `settings.example.ini` to `settings.ini`.
2. Copy `.env.example` to `.env`.
3. Run `python setup_env.py`.
   It asks once how the downloader should connect (see "VPN modes") and writes the answer into `settings.ini`.
   It then fills `.env` with only the values that choice needs.
   It never prints keys.
4. Put your Sonarr URL and API key into `.env` (or later in the GUI settings dialog, the cogwheel).
5. Add a show: open `settings.ini` and enable the example `[source:...]` block, or use "Find show" in the GUI.
6. Run `python run.py --dry-run --source <section>` to see the plan, or start the GUI with `python run_gui.py`.

Without a Sonarr key, or when Sonarr is unreachable, the run prints the full plan with the title `TBA` and downloads nothing.
Add `--offline-titles` to stage with the placeholder title `TBA` anyway.

## VPN modes

Set `vpn` in the `[network]` section of `settings.ini`.
`setup_env.py` asks for it once when the key is missing.
A `settings.ini` without `vpn` behaves like `gluetun`.

### vpn = gluetun

The app starts a Gluetun container (WireGuard, firewall kill switch) and runs the downloader inside its network.
Before anything is fetched, a leak guard compares the public IP of your machine with the one seen inside the container and aborts when they are equal.
`.env` needs the `WIREGUARD_*` values, which `setup_env.py` reads from your `.conf`.
`SERVER_COUNTRIES`, `SERVER_REGIONS`, `SERVER_CITIES` and `SERVER_NAMES` select the server and are read only in this mode.

### vpn = external

You already run a VPN container.
Set `vpn_container` to its name, and the downloader joins that container's network.
The same leak guard runs.
The app starts and stops nothing for the VPN itself.

### vpn = none

Direct connection, no VPN and no leak guard.
Your IP is visible to the sites.
The GUI shows a permanent banner for this, and the command line prints the same warning once per run.

## FlareSolverr modes

Some sites put a Cloudflare challenge page in front of their pages.
FlareSolverr is a browser-in-a-container that can solve it.
Set `flaresolverr` in `[network]`:

- `off`: nothing is started. When a challenge page shows up, that source stops with "enable flaresolverr to use this site". Other sources continue.
- `auto` (default when the key is missing): currently the sidecar is started together with the stack, the same as `always`. It is called only after a challenge page was seen. Starting it lazily is not implemented yet.
- `always`: the sidecar is started with the stack. Today this behaves like `auto`.
- `http://host:port`: use an instance you already run. Nothing is started. The URL is used as written, so include the `/v1` path if your instance needs it.

With `vpn = gluetun` the sidecar runs inside the Gluetun network, so its traffic also leaves through the VPN.
With `vpn = external` it joins the network of your VPN container (`vpn_container`), so its traffic also leaves through that VPN, and it publishes no port.
Only with `vpn = none` does it get its own network, published on `127.0.0.1:8191` only.

## Compose files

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

## Staging, Sonarr and import

Downloads land in the staging folder:

`<staging>/{Series Title}/Season {season:00}/{Series Title} - S{season:00}E{episode:00} - {Episode Title} WEBDL-1080p.mkv`

An English subtitle track, when the video has one, is saved next to it as `<same name>.en.srt`.
The staging folder is `staging_dir` in `settings.ini`, or `DONGHUA_STAGING_DIR` in `.env` (the `.env` value wins), or `./staging`.
Sonarr is read with GET requests only (series and episode titles, which episodes already have a file).
Review the staging folder, then import by hand in Sonarr (Wanted, Manual Import), or use "Import staged now" in the GUI.
That button needs an import folder as your PC sees it and as Sonarr sees it, set in the settings dialog.
Downloads go to a temporary folder first and are never moved over an existing file.

## Command line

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
It names one `[source:<name>]` section, or a source kind, or a comma list of both.
Without it the run exits with code 2 and lists the available sections.
`@-68` after a URL is the episode offset of that page.

## settings.ini

`settings.ini` holds settings only: sections, `key = value` lines, and at most one short end-of-line comment per key.
`settings.example.ini` lists every key with its default and a one-line comment.
The sections are `[general]`, `[quality]`, `[subtitles]`, `[mirrors]`, `[network]` and one `[source:<label>]` section per show.
Paths may use forward slashes.
A key that is missing everywhere uses its built-in default.
An invalid number or true/false value stops the load with an error that names the section and key.
An invalid `vpn`, `vpn_container` or `flaresolverr` value is logged and the default is used.

An end-of-line comment starts with `;` and needs a space before it.
A value that contains a space followed by `;` is cut at that point, so a URL with ` ;` in it must be written without the space.
A `;` inside a value without a space before it, as in many URLs, is kept.

Settings the app writes itself: `subs_preference` (toolbar "Subs" menu) and `max_parallel_downloads` (spin box "At once"), one line each, nothing else in the file.
`app_settings.json` (settings dialog) overrides the matching paths, and `.env` overrides `staging_dir` and `sonarr_url`.

### Adding a show

Copy the example `[source:...]` block from `settings.example.ini` and set:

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

## Sources

Per episode, the sources of a section are tried in the order of its `source = ...` list.
The first one with a passing English mirror wins.
History and dedupe are shared by series, season and episode, so an episode staged from one source is never fetched from another.

- Page fetches run inside the container, with a browser user agent, at least 1.5 seconds apart, at most `request_budget` requests per source per run, and never to a URL containing "blackhole".
- A bare HTTP 403, 503 or 429 stops that source for the run.
- Posts that map outside the section's season are ignored.
- Batch posts ("Episodes 63 to 72"), trailers, recaps and previews are skipped.
- animexin and animekhor label every mirror with its subtitle language. Only English-labeled mirrors are used, unless `accept_ambiguous_sub_label = true`.
- Mirror hosts: ok.ru, dailymotion and rumble are read natively by yt-dlp. Hosts that need a browser are never loaded.

## Quality and subtitles

`min_1080_rule = width_or_height` accepts a video as 1080p when its width is at least 1900 or its height at least 1060 (cropped ultrawide encodes).
`strict_height` requires a height of exactly 1080.
After every download ffprobe checks the file again, and a file that fails is deleted and reported as `no-1080p`.

A real soft English track is saved as `.en.srt` and recorded as `soft-en`.
Otherwise the episode is recorded as `hardsub-unverified`, and a contact image of subtitle crops is written to `cache/subcheck/` so you can look at it yourself.

## YouTube bot wall

VPN addresses sometimes get "Sign in to confirm you're not a bot".
Probes retry with a back-off.
If it persists, export a `cookies.txt` from a browser you are signed in with, point `cookies_file` at it, and keep the file out of git.

## Tests

    python -m unittest discover -s tests
    QT_QPA_PLATFORM=offscreen python -m pytest tests/qt -q

The tests use saved page fixtures only, no network.

## License

MIT, see `LICENSE`.
