"""donghua-dl container worker (runs inside Gluetun's network namespace, or the one of vpn_container).

Every subcommand first runs the leak guard: public IP seen here must differ from $REAL_IP.
With DONGHUA_VPN_MODE=none (settings.ini vpn = none) the guard is skipped with one log line.

  worker.py ip                          print the in-container public IP (exit 2 if unreachable)
  worker.py flat URL OUT.json           flat playlist dump  -> [{id,title,duration,index}]
  worker.py probe IDS.json OUT.json     per-video format probe -> {id: {upload_date,duration,max_height,has_1080,error}}
  worker.py series KIND URL OUT.json    animexin|animekhor|lmanime|animekill|donghuastream series page -> posts
  worker.py pages KIND IN.json OUT.json same sites: episode pages -> labeled mirrors (lmanime: + server sub-pages)
  worker.py site-search KIND TITLE OUT.json  Find show on a site without a usable HTML search (animekill)
  worker.py site-probe IN.json OUT.json mirror probe (rule from $MIN_1080_RULE: width_or_height | strict_height)
  worker.py download JOBS.json OUT.json download jobs, write results

Exit codes: 0 ok, 2 no connectivity, 3 no REAL_IP / unknown IP, 4 IP == real IP (leak), 1 other failure.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import shutil
import sys
import time
import urllib.request

IP_SERVICES = ("https://api.ipify.org", "https://ipv4.icanhazip.com", "https://v4.ident.me")


def lite() -> bool:
    """DONGHUA_LITE=1: the lite build runs this module as a plain local process (no container, no VPN)."""
    return os.environ.get("DONGHUA_LITE") == "1"


# Folders. The container uses /work, /staging, /subcheck (the defaults); the lite build points these at its own
# folders. Paths that run.py / the GUI engine write into job files and argv start with /work/ or /staging/ and are
# mapped here by map_path (with the defaults it returns its argument unchanged).
def work_dir() -> str:
    return os.environ.get("DONGHUA_WORK") or "/work"


def staging_dir() -> str:
    return os.environ.get("DONGHUA_STAGING") or "/staging"


def subcheck_dir() -> str:
    return os.environ.get("DONGHUA_SUBCHECK") or "/subcheck"


def map_path(p):
    """'/work/x.json' -> <DONGHUA_WORK>/x.json, '/staging/a/b' -> <DONGHUA_STAGING>/a/b; any other value unchanged."""
    if not isinstance(p, str):
        return p
    for prefix, base in (("/work", work_dir()), ("/staging", staging_dir())):
        if (p == prefix or p.startswith(prefix + "/")) and base != prefix:
            return base.rstrip("/\\") + p[len(prefix):]
    return p


COOKIES_SRC = os.environ.get("DONGHUA_COOKIES") or "/cookies.txt"
COOKIES = os.path.join(work_dir(), f"cookies-{os.getpid()}.txt") if lite() else "/tmp/cookies.txt"


def public_ip(timeout=10.0):
    errs = []
    for url in IP_SERVICES:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                return str(ipaddress.ip_address(r.read(64).decode("ascii", "replace").strip())), errs
        except Exception as exc:
            errs.append(f"{url}: {type(exc).__name__}")
    return None, errs


def vpn_mode() -> str:
    """DONGHUA_VPN_MODE (set by run.py / the GUI from settings.ini): gluetun | external | none.
    Missing or unknown = gluetun, i.e. strict."""
    v = os.environ.get("DONGHUA_VPN_MODE", "").strip().lower()
    return v if v in ("gluetun", "external", "none") else "gluetun"


def leak_guard() -> int:
    if lite():
        print("[vpn-check] SKIPPED: standalone build, direct connection", flush=True)
        return 0
    if vpn_mode() == "none":
        print("[vpn-check] SKIPPED: vpn = none, direct connection (no leak check).", flush=True)
        return 0
    real = os.environ.get("REAL_IP", "").strip()
    if not real:
        print("[vpn-check] ABORT: REAL_IP not provided.", flush=True)
        return 3
    ip, errs = public_ip()
    if not ip:
        print("[vpn-check] ABORT: no public IP reachable inside the VPN namespace: " + " | ".join(errs), flush=True)
        return 3
    print(f"[vpn-check] container IP: {ip}  |  host real IP: {real}", flush=True)
    if ip == real:
        print("[vpn-check] ABORT: container IP equals host real IP - NOT going through the VPN.", flush=True)
        return 4
    print("[vpn-check] OK: traffic leaves through the VPN.", flush=True)
    return 0


WORK_TMP = os.environ.get("DONGHUA_WORK_TMP") or map_path("/work/tmp")   # per-job download folders (tests point it elsewhere)


def ydl_opts(**extra):
    o = {"quiet": True, "no_warnings": True, "noprogress": True, "ignoreerrors": False,
         "extractor_args": {"youtube": {}}}
    deno = os.environ.get("DONGHUA_DENO", "").strip()
    if deno:                                   # lite build: the downloaded deno runs yt-dlp's JS challenges
        o["js_runtimes"] = {"deno": {"path": deno}}
    if os.path.isfile(COOKIES_SRC) and os.path.getsize(COOKIES_SRC) > 0:
        shutil.copyfile(COOKIES_SRC, COOKIES)  # yt-dlp rewrites the jar; keep the mount read-only
        o["cookiefile"] = COOKIES
    o.update(extra)
    return o


def move_no_replace(src, dst):
    """Move SRC to DST, refusing (FileExistsError) if DST exists. The refusal happens inside one OS call, so two
    writers racing for the same name cannot both win (a bare exists()-then-move check leaves a window).
    Same volume: os.link + unlink (atomic, DST is never half-written). Other volume / no hardlinks (bind mounts):
    the bytes are copied to '<DST>.<token>.part' next to DST and fsynced, then os.link makes it appear as DST in
    one step (refuses if DST exists) and the .part is removed. A hard kill mid-copy leaves only a '.part' file;
    nothing treats that as an episode (not a video/sidecar extension, importer.TEMP_EXT skips it).
    Filesystems without hardlinks: os.rename (Windows refuses an existing DST; POSIX has a tiny exists() window)."""
    try:
        os.link(src, dst)
    except FileExistsError:
        raise
    except OSError:
        if os.path.exists(dst):
            raise FileExistsError(f"already exists: {dst}")
        part = f"{dst}.{secrets.token_hex(4)}.part"
        try:
            with open(src, "rb") as fi, open(part, "xb") as fo:
                shutil.copyfileobj(fi, fo, 1024 * 1024)
                fo.flush()
                os.fsync(fo.fileno())
            try:
                os.link(part, dst)                  # raises FileExistsError instead of replacing
            except FileExistsError:
                raise
            except OSError:                         # no hardlinks here
                if os.path.exists(dst):
                    raise FileExistsError(f"already exists: {dst}")
                os.rename(part, dst)
                part = ""
        finally:
            if part:
                try:
                    os.unlink(part)
                except OSError:
                    pass
        os.unlink(src)
        return
    os.unlink(src)


def cmd_fetch(url, out, max_requests="40", cache="1"):
    """Polite cached GET of one page (recon/fixtures, GUI "Find show" search). Writes the HTML to OUT.
    cache="0": ask the site again (a search result must be fresh); the answer still lands in the cache."""
    from donghua.sources.fetch import Fetcher
    html = Fetcher(map_path("/work/htmlcache"), max_requests=int(max_requests)).get(url, use_cache=cache != "0")
    open(out, "w", encoding="utf-8").write(html)
    print(f"[fetch] {len(html)} bytes", flush=True)
    return 0


def cmd_flat(url, out):
    import yt_dlp
    with yt_dlp.YoutubeDL(ydl_opts(extract_flat=True)) as y:
        info = y.extract_info(url, download=False)
    items = [{"id": e["id"], "title": e.get("title") or "", "duration": e.get("duration"), "index": i}
             for i, e in enumerate(info.get("entries") or [], 1) if e and e.get("id")]
    json.dump(items, open(out, "w", encoding="utf-8"), ensure_ascii=False)
    print(f"[flat] {len(items)} entries", flush=True)
    return 0


def cmd_probe(ids_path, out):
    import yt_dlp
    ids = json.load(open(ids_path, encoding="utf-8"))
    res = {}
    with yt_dlp.YoutubeDL(ydl_opts()) as y:
        for n, vid in enumerate(ids, 1):
            try:
                for attempt in range(3):   # the bot wall is intermittent on VPN IPs: back off and retry
                    try:
                        info = y.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)
                        break
                    except Exception as exc:
                        if attempt == 2 or "not a bot" not in str(exc):
                            raise
                        time.sleep(10 * (attempt + 1))
                from donghua import quality
                sizes = quality.collect_sizes([f for f in info.get("formats", []) if f.get("vcodec") not in (None, "none")])
                res[vid] = {"upload_date": info.get("upload_date") or "", "duration": info.get("duration"),
                            "max_height": max((h for _, h in sizes), default=0),
                            "has_1080": any(quality.passes(w, h, rule()) for w, h in sizes), "error": ""}
            except Exception as exc:
                res[vid] = {"error": str(exc).replace("\n", " ")[:300]}
            print(f"[probe] {n}/{len(ids)} {vid}: {res[vid].get('max_height', res[vid].get('error'))}", flush=True)
            json.dump(res, open(out, "w", encoding="utf-8"))
            time.sleep(2)
    return 0


def rule():
    return os.environ.get("MIN_1080_RULE", "width_or_height")


def video_size(path):
    """-> (width, height) of the first video stream, or (None, None)."""
    import subprocess
    try:
        o = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                            "-of", "csv=p=0", path], capture_output=True, text=True, timeout=60).stdout.strip()
        w, h = o.splitlines()[0].strip(",").split(",")[:2]
        return int(w), int(h)
    except Exception:
        return None, None


def video_duration(path):
    import subprocess
    try:
        o = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                           capture_output=True, text=True, timeout=60).stdout.strip()
        return float(o.splitlines()[0])
    except Exception:
        return None


def make_subcheck(video, out_jpg, points=(0.25, 0.33, 0.42, 0.50, 0.58)):
    """Contact image for the subtitle-language check: one frame at each of `points` (fractions of the duration,
    all inside the 25-60% dialogue stretch), cropped to the bottom third and stacked vertically. -> True if written."""
    import subprocess
    dur = video_duration(video)
    if not dur:
        return False
    tmp = os.path.dirname(video)
    frames = []
    for i, p in enumerate(points):
        fr = os.path.join(tmp, f"_sc{i}.jpg")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{dur * p:.2f}", "-i", video, "-frames:v", "1",
                        "-vf", "crop=iw:ih/3:0:2*ih/3,scale=1280:-2", "-q:v", "3", fr],
                       capture_output=True, timeout=120)
        if os.path.isfile(fr):
            frames.append(fr)
    if not frames:
        return False
    os.makedirs(os.path.dirname(out_jpg), exist_ok=True)
    cmd = ["ffmpeg", "-v", "error", "-y"]
    for fr in frames:
        cmd += ["-i", fr]
    cmd += ["-filter_complex", f"vstack=inputs={len(frames)}"] if len(frames) > 1 else []
    cmd += ["-q:v", "3", out_jpg]
    subprocess.run(cmd, capture_output=True, timeout=120)
    return os.path.isfile(out_jpg)


def _site(kind):
    from donghua.sources import animekhor, animekill, animexin, donghuastream, lmanime
    return {"animekhor": animekhor, "animexin": animexin, "lmanime": lmanime, "animekill": animekill,
            "donghuastream": donghuastream}[kind]


def cmd_site_series(kind, url, out, max_requests="5", delay="1.5"):
    """site series page(s) -> {heading, posts:[{url,number,title,date}], requests}"""
    from dataclasses import asdict
    from donghua.sources.fetch import Fetcher, SourceBlocked
    mod = _site(kind)
    f = Fetcher(map_path("/work/htmlcache"), min_gap=float(delay), max_requests=int(max_requests), site=kind)
    posts, heading, seen, blocked = [], "", set(), ""
    try:
        while url and url not in seen and len(seen) < 5:   # follow rel=next pagination (none seen so far)
            seen.add(url)
            heading_, ps, url = mod.parse_series(f.get(url))
            heading = heading or heading_
            posts += [asdict(p) for p in ps]
    except SourceBlocked as exc:      # 403/503/429 or an unsolvable challenge: this source stops, the run goes on
        blocked = str(exc)[:300]
        print(f"[{kind}-series] SOURCE STOPPED for this run: {blocked}", flush=True)
    json.dump({"heading": heading, "posts": [] if blocked else posts, "requests": f.requests, "blocked": blocked},
              open(out, "w", encoding="utf-8"))
    print(f"[{kind}-series] '{heading}': {len(posts)} posts, {f.requests} request(s)", flush=True)
    return 0


def cmd_site_search(kind, title, out, max_requests="6", delay="1.5"):
    """Find show on a site whose search page is JS-only (animekill): mod.find(title, get) ->
    {hits:[{title,url,kind,status}], short_dramas:[...], requests, error}"""
    from dataclasses import asdict
    from donghua.sources.fetch import Fetcher, FetchError, SourceBlocked
    mod = _site(kind)
    f = Fetcher(map_path("/work/htmlcache"), min_gap=float(delay), max_requests=int(max_requests), site=kind)
    res = {"hits": [], "short_dramas": [], "requests": 0, "error": ""}
    try:
        r = mod.find(title, f.get)
        res.update(hits=[asdict(h) for h in r["hits"]], short_dramas=r["short_dramas"])
    except (SourceBlocked, FetchError) as exc:
        res["error"] = str(exc)[:300]
    res["requests"] = f.requests
    json.dump(res, open(out, "w", encoding="utf-8"))
    print(f"[{kind}-search] {len(res['hits'])} hit(s), {len(res['short_dramas'])} short drama(s) dropped, "
          f"{f.requests} request(s) {res['error']}", flush=True)
    return 0


def cmd_site_pages(kind, inp, out):
    """in: {urls, delay, max, ambiguous} -> {url: {title, mirrors:[{label,host,url,ytdlp_url,ident,lang,index}], error}}
    lmanime: the wanted server sub-pages (English; + ambiguous ones when `ambiguous`) count against the budget."""
    from dataclasses import asdict
    from donghua.sources.fetch import Fetcher, FetchError, SourceBlocked
    mod = _site(kind)
    spec = json.load(open(inp, encoding="utf-8"))
    f = Fetcher(map_path("/work/htmlcache"), min_gap=spec.get("delay", 1.5), max_requests=spec.get("max", 40), site=kind)
    res = {}
    for n, u in enumerate(spec["urls"], 1):
        try:
            if hasattr(mod, "expand_servers"):
                ep = mod.expand_servers(f.get(u), f.get, bool(spec.get("ambiguous")))
            else:
                ep = mod.parse_episode(f.get(u))
            res[u] = {"title": ep.title, "mirrors": [asdict(m) for m in ep.mirrors], "error": ""}
        except SourceBlocked as exc:      # stop this source: no more requests, the remaining pages are marked
            res[u] = {"title": "", "mirrors": [], "error": "source stopped: " + str(exc)[:250]}
            print(f"[{kind}-pages] SOURCE STOPPED for this run: {str(exc)[:200]}", flush=True)
            for rest in spec["urls"][n:]:
                res[rest] = {"title": "", "mirrors": [], "error": "source stopped earlier in this run"}
            json.dump(res, open(out, "w", encoding="utf-8"))
            return 0
        except FetchError as exc:
            res[u] = {"title": "", "mirrors": [], "error": str(exc)[:300]}
        print(f"[{kind}-pages] {n}/{len(spec['urls'])} {u.rsplit('/', 2)[-2][:60]}: "
              f"{[m['host'] + ':' + m.get('lang', '') for m in res[u]['mirrors']] or res[u]['error']}", flush=True)
        json.dump(res, open(out, "w", encoding="utf-8"))
    return 0


def cmd_site_probe(inp, out):
    """in: [{id, mirrors:[{key, host, ytdlp_url}]}] (usable mirrors, try order). The first mirror with a video stream
    passing the quality rule (width >= 1900 or height >= 1060 by default) wins.
    -> {id: {mirror, url, has_1080, max_height, duration, upload_date, subs_en, tried:{key: {sizes}|{error}}}}
    An item with "all": true (GUI alternatives) keeps probing after the winner; the winner fields stay those of the
    first passing mirror, and every tried entry also gets {pass, url, duration, subs_en}."""
    import yt_dlp
    from donghua import quality
    items = json.load(open(inp, encoding="utf-8"))
    res = {}
    rl = rule()
    # a Referer breaks dailymotion ("No video formats found"); ok.ru is happy with the referer of the site that
    # embeds it (item["referer"], the origin of the episode page: animexin.dev or animekhor.org)
    y_refs = {}
    y_plain = yt_dlp.YoutubeDL(ydl_opts())
    for n, it in enumerate(items, 1):
        r = {"mirror": "", "url": "", "has_1080": False, "max_height": None, "duration": None,
             "upload_date": "", "subs_en": False, "tried": {}}
        for m in it["mirrors"]:
            try:
                if m["host"] == "ok.ru":
                    ref = it.get("referer") or ""
                    if ref not in y_refs:
                        y_refs[ref] = yt_dlp.YoutubeDL(ydl_opts(http_headers={"Referer": ref} if ref else {}))
                    yd = y_refs[ref]
                else:
                    yd = y_plain
                info = yd.extract_info(m["ytdlp_url"], download=False)
                sizes = quality.collect_sizes(info.get("formats", []))
                if m["host"] == "dailymotion" and not any(quality.passes(w, h, rl) for w, h in sizes):
                    time.sleep(4)     # dailymotion sometimes answers with a truncated format list; ask once more
                    info = yd.extract_info(m["ytdlp_url"], download=False)
                    sizes = sorted(set(sizes) | set(quality.collect_sizes(info.get("formats", []))), key=lambda t: (t[1], t[0]))
                r["tried"][m["key"]] = {"sizes": sizes}
                ok = any(quality.passes(w, h, rl) for w, h in sizes)
                if it.get("all"):
                    r["tried"][m["key"]].update({"pass": ok, "url": m["ytdlp_url"], "duration": info.get("duration"),
                                                 "subs_en": quality.has_manual_english(info.get("subtitles")),
                                                 "upload_date": info.get("upload_date") or ""})   # v7.16: probe cache
                    if r["mirror"] or m.get("alt_only"):
                        time.sleep(2)
                        continue                     # winner fixed / ambiguous label (never a winner): only record this one
                top = max((h for _, h in sizes), default=0)
                if r["max_height"] is None or top > r["max_height"]:
                    r["max_height"], r["duration"] = top, info.get("duration")
                    r["upload_date"] = info.get("upload_date") or ""
                if ok:
                    r.update(mirror=m["key"], url=m["ytdlp_url"], has_1080=True, duration=info.get("duration"),
                             subs_en=quality.has_manual_english(info.get("subtitles")))
                    if not it.get("all"):
                        break
            except Exception as exc:
                r["tried"][m["key"]] = {"error": re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*[\w.-]+:\s*)?", "",
                                                        str(exc).replace("\n", " "))[:70]}
            time.sleep(2)
        res[it["id"]] = r
        print(f"[probe] {n}/{len(items)} {it['id'][:50]}: {r['tried']} -> {r['mirror'] or 'none'}", flush=True)
        json.dump(res, open(out, "w"))
    return 0


def dest_inside_staging(dest_dir) -> bool:
    """True when DEST_DIR (already map_path'd) resolves to the staging root or a folder below it.
    '..' and symlinks are resolved first, so neither can climb out."""
    if not isinstance(dest_dir, str) or not dest_dir:
        return False
    root = os.path.realpath(staging_dir())
    path = os.path.realpath(dest_dir)
    try:
        return os.path.commonpath([os.path.normcase(root), os.path.normcase(path)]) == os.path.normcase(root)
    except ValueError:                 # other drive
        return False


def cmd_download(jobs_path, out):
    """jobs: [{id, height, fallback, subs, dest_dir, base, url?, referer?, rule?, soft_only?}]; dest_dir is an absolute /staging path.
    A dest_dir that does not resolve to inside the staging root (absolute elsewhere, '..' escapes) refuses that job
    before anything is downloaded or written.
    After download: ffprobe must pass the quality rule (else file deleted, no1080), then the subtitle check
    (v7.19 soft_only: no English soft track -> file deleted, nosoftsubs)."""
    import yt_dlp
    from donghua import dlprogress, quality, subspref
    jobs = json.load(open(jobs_path, encoding="utf-8"))
    results = []
    for j in jobs:
        if not dest_inside_staging(map_path(j.get("dest_dir"))):
            r = {"id": j["id"], "ok": False, "path": "", "subs": "", "size": "", "subcheck": "",
                 "error": f"refused: dest_dir {str(j.get('dest_dir'))[:200]!r} is not inside the staging folder"}
            results.append(r)
            json.dump(results, open(out, "w"))
            print(f"[download] {j['id']}: FAIL {r['error']}", flush=True)
            continue
        tmp = os.path.join(WORK_TMP, "".join(c if c.isalnum() or c in "-_" else "_" for c in j["id"]))
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        h, rl = j["height"], j.get("rule") or rule()
        fmt = quality.format_selector(rl)
        if j.get("fallback"):
            fmt = f"bv*[height<={h}]+ba/b[height<={h}]"
        opts = ydl_opts(format=fmt, merge_output_format="mkv", outtmpl=f"{tmp}/video.%(ext)s",
                        noprogress=False, quiet=False, no_warnings=False, concurrent_fragment_downloads=4)
        tracker = dlprogress.Tracker(j["id"], lambda ln: print(ln, flush=True))   # v7.11: structured [dlprogress] lines
        opts["progress_hooks"] = [tracker.hook]
        if j.get("referer"):
            opts["http_headers"] = {"Referer": j["referer"]}
        if j.get("subs"):
            opts.update(writesubtitles=True, subtitleslangs=["en", "en-US", "en-GB"],
                        postprocessors=[{"key": "FFmpegSubtitlesConvertor", "format": "srt"}])
        r = {"id": j["id"], "ok": False, "error": "", "path": "", "subs": "", "size": "", "subcheck": ""}
        try:
            for attempt in range(4):       # dailymotion sometimes hands out a truncated format list: ask again
                try:
                    with yt_dlp.YoutubeDL(opts) as y:
                        y.download([j.get("url") or f"https://www.youtube.com/watch?v={j['id']}"])
                    break
                except Exception as exc:
                    if attempt == 3 or "Requested format is not available" not in str(exc):
                        raise
                    print(f"[download] format list incomplete, retry {attempt + 1}/3 in 8 s", flush=True)
                    time.sleep(8)
            tracker.post()                    # download over: ffprobe, subtitle check, atomic move follow
            vids = [f for f in os.listdir(tmp) if f.rsplit(".", 1)[-1].lower() in ("mkv", "mp4", "webm", "ts", "m4v")]
            if not vids:
                raise RuntimeError("no video file produced")
            vpath = os.path.join(tmp, vids[0])
            if not vpath.endswith(".mkv"):        # single-stream HLS (ok.ru, dailymotion) arrives as .mp4: remux, no re-encode
                import subprocess
                mkv = os.path.join(tmp, "remux.mkv")
                p = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", vpath, "-map", "0", "-c", "copy", mkv],
                                   capture_output=True, text=True, timeout=1800)
                if p.returncode != 0 or not os.path.isfile(mkv):
                    raise RuntimeError("remux to mkv failed: " + p.stderr.strip()[-200:])
                os.remove(vpath)
                vpath = mkv
            w, got = video_size(vpath)   # some hosts label 720p as 1080p
            r["size"] = f"{w}x{got}"
            if not j.get("fallback") and not quality.passes(w, got, rl):
                r["no1080"] = True
                raise RuntimeError(f"no-1080p: ffprobe says {w}x{got}, rule {rl} not met; file deleted")
            dest_dir = map_path(j["dest_dir"])
            os.makedirs(dest_dir, exist_ok=True)
            final = os.path.join(dest_dir, j["base"] + ".mkv")
            if os.path.exists(final):  # never overwrite a staged file
                raise FileExistsError(f"already exists: {final}")
            # subtitle language check: soft English track -> .en.srt, otherwise a contact image of burned-in text
            srt = next((f for f in os.listdir(tmp) if f.endswith(".srt")), "")
            if srt:
                r["subs"] = "soft-en"
            else:
                r["subs"] = "hardsub-unverified"
            # v7.19 Soft only: the probe verdict can be wrong - no English soft track means the file never reaches
            # staging (tmp is removed below), history records nothing (same pattern as the no-1080p rule)
            rej = subspref.download_rejection("soft-only" if j.get("soft_only") else "any", r["subs"])
            if rej:
                r["nosoftsubs"] = True
                raise RuntimeError(f"{rej}: final verdict {r['subs']} (Soft only); file deleted")
            if not srt:
                sc = f"{subcheck_dir()}/{j['base']}.subcheck.jpg"
                if make_subcheck(vpath, sc):
                    r["subcheck"] = sc
            move_no_replace(vpath, final)    # atomic: refuses if a racing writer created FINAL meanwhile
            r.update(ok=True, path=final)
            if srt:
                sub = os.path.join(dest_dir, j["base"] + ".en.srt")
                try:
                    move_no_replace(os.path.join(tmp, srt), sub)
                except FileExistsError:
                    pass                                  # never overwrite a staged subtitle either
        except Exception as exc:
            r["error"] = str(exc).replace("\n", " ")[:400]
        shutil.rmtree(tmp, ignore_errors=True)
        results.append(r)
        json.dump(results, open(out, "w"))
        print(f"[download] {j['id']}: {'OK ' + r['path'] + ' ' + r['size'] + ' subs=' + r['subs'] if r['ok'] else 'FAIL ' + r['error']}", flush=True)
    return 0


def main(argv):
    if not argv:
        print(__doc__)
        return 1
    if argv[0] == "ip":
        ip, errs = public_ip()
        if ip:
            print(ip)
            return 0
        print("NO CONNECTIVITY: " + " | ".join(errs), file=sys.stderr)
        return 2
    rc = leak_guard()
    if rc:
        return rc
    cmd, args = argv[0], [map_path(a) for a in argv[1:]]
    fn = {"series": cmd_site_series, "pages": cmd_site_pages, "site-probe": cmd_site_probe,
          "site-search": cmd_site_search,
          "fetch": cmd_fetch, "flat": cmd_flat, "probe": cmd_probe, "download": cmd_download}.get(cmd)
    if not fn:
        print(f"unknown command {cmd}")
        return 1
    return fn(*args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
