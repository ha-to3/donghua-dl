"""Pure GUI model code (no Qt, no Docker): plan items, filter rules, progress parser, summary builders.

Everything here is unit-tested without a display (tests/test_gui_model.py).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from donghua import subspref

SEP = " \u00b7 "                      # separator in the footer and the VPN strip
SOURCES = ("animexin", "animekhor", "lmanime", "animekill", "donghuastream", "youtube")   # checkbox order in the top row
SITE_KINDS = SOURCES[:-1]                   # the episode sites (series page -> posts -> mirrors); youtube is the rest

# planner statuses -> short text for the Status column (muted, row is not downloadable)
SKIP_LABELS = {
    "staged": "already staged",
    "owned": "already in Sonarr",          # v7.16: Sonarr already has a file, skipped before fetch/probe
    "dup-skipped": "skipped: duplicate",
    "compilation": "skipped: compilation",
    "extra": "skipped: extra",
    "no-1080p": "skipped: no 1080p",
    "non-english": "skipped: ambiguous subs",
    "no-info": "skipped: no info",
    "unmatched": "skipped: not in Sonarr",
}

# per-row run states set by the download queue
IDLE, QUEUED, RUNNING, STAGED, ERROR, NO1080, CANCELLED = (
    "idle", "queued", "running", "staged", "error", "no1080", "cancelled")
FINAL_STATES = (STAGED, ERROR, NO1080)


@dataclass
class PlanItem:
    row_id: int
    show: str
    season: int | None
    episode: int | None
    source: str                 # animexin | animekhor | lmanime | animekill | donghuastream | youtube
    mirror: str
    quality: str
    status: str                 # planner status (new, staged, compilation, ...)
    reason: str = ""            # planner reason string ("Why skipped?")
    post_url: str = ""
    checkable: bool = False     # only actionable rows can be ticked
    ticked: bool = False
    state: str = IDLE           # run state while / after downloading
    pct: float = 0.0
    detail: str = ""            # error text of a failed row
    alt: bool = False           # another found source/mirror of an episode whose default (try-order winner) is elsewhere
    title: str = ""             # episode title (Sonarr; "TBA" without Sonarr) for the episode tree
    subs: str = ""              # soft-en | hardsub-unverified (planner Entry.subs)
    tip: str = ""               # full probe text of a failing / locked mirror row (tooltip; `reason` is the short form)
    hidden: str = ""            # v7.19: Soft only / Hard only hid this mirror -> the episode's reason; "" = shown
    base_checkable: bool = False    # v7.19: `checkable` before the subs mode hid the row (restored when shown again)
    ambiguous: bool = False     # ambiguous-label mirror (status non-english): tickable by hand after a confirm, never by default
    mirror_label: str = ""      # the mirror's label on the page ("VidPlayer [MULTI SUB]"), for the confirm text

    @property
    def se(self) -> str:
        return se_text(self.season, self.episode)

    @property
    def key(self):
        """(series, season, episode): at most one ticked row per key (radio behaviour), one file per episode."""
        return ((self.show or "").casefold(), self.season, self.episode)


def se_text(season, episode) -> str:
    return f"S{season:02d}E{episode:02d}" if season is not None and episode is not None else "-"


def quality_text(has_1080: bool, max_height) -> str:
    if has_1080:
        return "1080p"
    return f"{max_height}p" if max_height else "-"


def is_actionable(status: str, can_stage: bool = True) -> bool:
    """A row can be downloaded only when the planner says `new` and titles are available (Sonarr up, or offline).
    v7.18: a `duration` row (a numbered site post outside the duration window) can be ticked by hand too."""
    return status in ("new", HELD) and can_stage


HELD = "duration"   # v7.18: planner.HELD - listed greyed and unticked; never picked by a default / bulk action


def is_held(item) -> bool:
    return item.status == HELD


def held_text(reason: str) -> str:
    """'too long: 35.3 min > 35' -> 'too long: 35.3 min > 35 - tick to include'."""
    return f"{reason or 'outside the duration window'} - tick to include"


def source_page_url(source: str, post_url: str, video_id: str) -> str:
    if post_url:
        return post_url
    return f"https://www.youtube.com/watch?v={video_id}" if source == "youtube" and video_id else ""


def make_item(row_id: int, row, can_stage: bool = True) -> PlanItem:
    """planner.Row -> PlanItem. Actionable rows are checkable; only the try-order winner starts ticked, passing
    alternatives (row.alt) start unticked. Everything else is listed, unticked and uncheckable, with its reason."""
    e = row.entry
    # an ambiguous-label mirror is tickable only with a real stream URL, a passing 1080p probe and a target path
    amb = (bool(getattr(row, "ambiguous", False)) and row.status == "non-english" and can_stage
           and bool(e.mirror_url and e.has_1080 and row.target))
    ok = is_actionable(row.status, can_stage) or amb
    alt = bool(getattr(row, "alt", False))
    reason = row.reason or ""
    if row.status == "new" and not can_stage:
        reason = "Sonarr is unavailable: plan only (titles would be TBA)"
    elif row.status == HELD and not can_stage:
        reason = f"{reason} - Sonarr is unavailable: plan only"
    elif row.status == "staged" and not reason:
        reason = "already in the history or in the staging folder"
    return PlanItem(
        row_id=row_id, show=row.series or "", season=row.season, episode=row.episode, source=e.source,
        mirror=getattr(e, "mirror_disp", "") or e.mirror or "-", quality=quality_text(e.has_1080, e.max_height), status=row.status,
        reason=reason, post_url=source_page_url(e.source, e.post_url, e.id), checkable=ok,
        ticked=ok and not alt and row.status != HELD and not amb, ambiguous=amb,
        mirror_label=getattr(e, "mirror_label", "") or "",
        alt=alt, title=getattr(row, "ep_title", "") or "", subs=(getattr(e, "subs", "") or "") if e.has_1080 or row.status in ("new", "staged", HELD) else "",
        tip=(getattr(e, "probe_error", "") or "") if alt and row.status not in ("new", HELD) else "")


def label_word(label: str) -> str:
    """'VidPlayer [MULTI SUB]' -> 'MULTI SUB' (the bracket text names the language), else the label itself."""
    mt = re.search(r"\[([^\]]+)\]", label or "")
    return (mt.group(1) if mt else label or "no language").strip()


def ambiguous_prompt(item) -> str:
    return (f"Subtitles on this mirror are not labeled English ({label_word(item.mirror_label)}). "
            "They may be another language or missing. Download anyway?")


class AmbiguousGate:
    """Session-wide confirm for ticking an ambiguous-label mirror. `ask(item) -> bool` is injectable (the GUI shows
    a Yes/No box; tests pass a lambda). A Yes is remembered for the rest of the session; a No is asked again."""

    def __init__(self, ask=None):
        self.ask, self.accepted = ask, False

    def allow(self, item) -> bool:
        if not self.accepted and self.ask is not None and self.ask(item):
            self.accepted = True
        return self.accepted


def set_tick(items, index: int, on: bool, gate=None) -> list:
    """Tick / untick items[index]. Ticking unticks every other row of the same (series, season, episode).
    An ambiguous-label mirror is ticked only when `gate` (AmbiguousGate) allows it; without a gate it stays unticked.
    -> indices whose tick changed ([] when the row is not checkable)."""
    it = items[index]
    if not it.checkable:
        return []
    if on and it.ambiguous and not it.ticked and (gate is None or not gate.allow(it)):
        return []
    changed = []
    if on and it.season is not None and it.episode is not None:
        for n, other in enumerate(items):
            if n != index and other.ticked and other.key == it.key:
                other.ticked = False
                changed.append(n)
    if it.ticked != on:
        it.ticked = on
        changed.append(index)
    return changed


def queue_ids(items) -> list:
    """Row ids for the download queue: ticked checkable rows, at most one per episode (first one wins)."""
    seen, ids = set(), []
    for it in items:
        if it.ticked and it.checkable:
            k = it.key if it.season is not None and it.episode is not None else ("#", it.row_id)
            if k not in seen:
                seen.add(k)
                ids.append(it.row_id)
    return ids


def status_text(item: PlanItem) -> str:
    """Text of the Status cell (the delegate paints a bar / pill over it for running / staged rows)."""
    if item.state == RUNNING:
        return f"{item.pct:.0f}%"
    if item.state == STAGED:
        return "staged"
    if item.state in (ERROR, NO1080):
        return truncate(item.detail or "error")
    if item.state == QUEUED:
        return "queued"
    if item.state == CANCELLED:
        return "cancelled"
    if item.ambiguous and item.checkable:
        return item.reason                           # "1080p (...) - unverified subs (MULTI SUB) - tick to download anyway"
    if item.status == "new":
        if item.alt:
            return "alternative" if item.checkable else "alternative (plan only)"
        return "new" if item.checkable else "new (plan only)"
    if item.status == HELD:
        return held_text(item.reason) if item.checkable else item.reason
    return SKIP_LABELS.get(item.status, item.status)


def status_tone(item: PlanItem) -> str:
    """muted | normal | progress | ok | error - the delegate maps the tone to a colour."""
    if item.state == RUNNING:
        return "progress"
    if item.state == STAGED:
        return "ok"
    if item.state in (ERROR, NO1080):
        return "error"
    if item.state in (QUEUED, CANCELLED):
        return "muted"
    if item.status == HELD:                           # v7.18: greyed until the user ticks it
        return "normal" if item.checkable and item.ticked else "muted"
    return "normal" if item.status == "new" and item.checkable else "muted"


def status_tooltip(item: PlanItem) -> str:
    if item.state in (ERROR, NO1080):
        return item.detail
    return item.reason if item.status != "new" or item.alt else ""


def _norm(text: str) -> str:
    return " ".join((text or "").split()).casefold()


def with_reason(label: str, reason: str, sep: str = " - ") -> str:
    """Label plus the reason, without saying the same thing twice, for every reason type:
    'skipped: ambiguous subs' + 'ambiguous subs' -> 'skipped: ambiguous subs';
    'skipped: no 1080p' + 'no 1080p - only 720p' -> 'skipped: no 1080p - only 720p';
    'skipped: no info' + 'ok.ru: error: ...' -> 'skipped: no info - ok.ru: error: ...'."""
    label, reason = (label or "").strip(), " ".join((reason or "").split())
    if not reason:
        return label
    if not label:
        return reason
    core = label.split(":", 1)[1].strip() if ":" in label else label
    nl, nr, nc = _norm(label), _norm(reason), _norm(core)
    if nr in nl or nr in (nc, _norm(label.replace(":", ""))):
        return label                                  # the reason only repeats the label
    if nl.startswith(nr) or nc.startswith(nr):
        return label
    for head in (label, core):                        # the reason starts with the label: append only the rest
        if nr.startswith(_norm(head)):
            rest = reason[len(head):].lstrip(" -:;,")
            return f"{label}{sep}{rest}" if rest else label
    return f"{label}{sep}{reason}"


def row_status_text(item: PlanItem) -> str:
    """Status / reason cell of a mirror row: a failing idle row shows its reason after the label (deduped)."""
    st = status_text(item)
    if not item.checkable and item.state == IDLE and item.reason:
        if item.tip and item.status in ("no-info", "no-1080p", "non-english"):
            return item.reason                  # a mirror row: its own short reason is the whole text
        return with_reason(st, item.reason)
    return st


def default_picks(items) -> int:
    """Default pick per episode = the FIRST USABLE row in try order (item order). Episodes whose try-order
    winner is unusable but that have a usable alternative get that alternative as the default (ticked,
    alt cleared); episodes that already have a default, or nothing usable, are left alone. -> episodes changed."""
    n_changed = 0
    for key, idxs in group_episodes(items):
        if key[0] == "#":
            continue
        ok = [n for n in idxs if items[n].checkable and not is_held(items[n]) and not items[n].ambiguous]
        if not ok or any(not items[n].alt for n in ok) or picked(items, idxs) is not None:
            continue
        it = items[ok[0]]
        it.alt, it.reason = False, "first usable source in try order (the earlier ones are unusable)"
        set_tick(items, ok[0], True)
        n_changed += 1
    return n_changed


def truncate(text: str, n: int = 60) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 3].rstrip() + "..."


def count_ticked(items) -> int:
    return sum(1 for i in items if i.ticked and i.checkable)


def count_staged(items) -> int:
    return sum(1 for i in items if i.status == "staged")


def download_label(n_ticked: int) -> str:
    return f"Download {n_ticked}"


def download_enabled(n_ticked: int, busy: bool) -> bool:
    return n_ticked > 0 and not busy


def footer_text(items) -> str:
    items = list(items)
    parts = [f"{len(items)} rows", f"{count_ticked(items)} ticked", f"{count_staged(items)} already staged"]
    n_alt = sum(1 for i in items if i.alt and i.checkable and not i.ambiguous)
    if n_alt:
        parts.append(f"{n_alt} alternative{'s' if n_alt != 1 else ''} to pick from")
    return SEP.join(parts)


def build_summary(items) -> dict:
    """Counts after a download queue: downloaded / skipped-duplicate / errors (+ no-1080p, not run)."""
    items = list(items)
    return {
        "downloaded": sum(1 for i in items if i.state == STAGED),
        "skipped-duplicate": sum(1 for i in items if i.status == "dup-skipped"),
        "no-1080p": sum(1 for i in items if i.state == NO1080),
        "errors": sum(1 for i in items if i.state == ERROR),
        "not run": sum(1 for i in items if i.state in (QUEUED, CANCELLED)),
    }


def summary_text(summary: dict) -> str:
    parts = [f"{summary.get('downloaded', 0)} downloaded", f"{summary.get('skipped-duplicate', 0)} skipped-duplicate",
             f"{summary.get('errors', 0)} errors"]
    if summary.get("no-1080p"):
        parts.append(f"{summary['no-1080p']} no-1080p")
    if summary.get("not run"):
        parts.append(f"{summary['not run']} not run (cancelled)")
    return SEP.join(parts)


# ---- yt-dlp progress lines (as printed by the worker's yt-dlp), e.g. "[download]  45.3% of ~ 123.45MiB at ..." ----
_PCT = re.compile(r"\[download\]\s+(\d{1,3}(?:\.\d+)?)%")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def parse_progress(line: str):
    """-> percent (0-100 float) from a yt-dlp progress line, or None for any other line."""
    m = _PCT.search(_ANSI.sub("", line or ""))
    if not m:
        return None
    pct = float(m.group(1))
    return pct if 0 <= pct <= 100 else None


def is_dlprogress(line: str) -> bool:
    """v7.11 structured `[dlprogress] {...}` worker line (kept out of the status line)."""
    return (line or "").lstrip().startswith("[dlprogress]")


def split_lines(buf: str):
    """yt-dlp rewrites its progress line with \\r: split on \\r and \\n. -> (complete lines, unfinished tail)."""
    parts = re.split(r"[\r\n]+", buf)
    return [p for p in parts[:-1] if p], parts[-1]


# ---- VPN strip ----
def parse_leak_line(line: str):
    """worker leak guard output -> True (OK) / False (ABORT) / None (not a verdict line)."""
    if "[vpn-check] OK" in line:
        return True
    if "[vpn-check] ABORT" in line:
        return False
    return None


def vpn_provider(compose_text: str) -> str:
    m = re.search(r"VPN_SERVICE_PROVIDER=([\w.-]+)", compose_text or "")
    return m.group(1) if m else "unknown"


def vpn_text(provider: str, connected: bool, leak_ok, mode: str = "gluetun") -> str:
    """leak_ok: True / False / None (not checked yet). mode "none" (v7.23, settings.ini vpn = none): no VPN, no leak guard."""
    if mode == "none":
        return SEP.join(("VPN: off", "direct connection", "no leak guard"))
    leak = "not checked" if leak_ok is None else "OK" if leak_ok else "FAIL"
    return SEP.join((f"VPN: {provider}", "connected" if connected else "disconnected", f"leak guard {leak}"))


# ---- source checkboxes ----
def default_sources(cfg_sources) -> tuple:
    """Kinds enabled by default = the kinds configured in settings.ini [source:*] sections (there is no
    `enabled_sources` key in settings.ini), in checkbox order."""
    have = {s.kind for s in cfg_sources}
    return tuple(k for k in SOURCES if k in have)


def source_tooltip(kind: str, configured, selection: str | None = "") -> str:
    """Tooltip of a source checkbox: '' when the selected show has this source. selection: label of the selected
    show, None = nothing selected, '' = legacy call (some show has it)."""
    if kind in configured:
        return ""
    if selection is None:
        return NO_SELECTION_TEXT
    key = "youtube_url (or youtube_search)" if kind == "youtube" else f"{kind}_url"
    who = f"{selection} has no {kind} source" if selection else f"No show uses {kind}"
    return (f"{who}. To enable: add {key} to its [source:...] section in settings.ini "
            f"(and add {kind} to its source = line if it has one), or use Find show.")


# ---- v7.10: the user selects ONE show+season; nothing else is scanned ----
NO_SELECTION_TEXT = "No show selected - use Find show"
# v7.15: with no show selected the source boxes are free (they feed Find show); ticks are remembered in gui_prefs.json
FREE_SOURCES_TIP = "Sources used by Find show. Scanning needs a show."
FREE_DEFAULT_TICKS = {"animexin": True, "animekhor": True, "lmanime": True, "animekill": True, "donghuastream": True,
                      "youtube": False}


def free_ticks_from_prefs(prefs) -> dict:
    """Remembered free ticks (prefs['free_sources']) over the defaults; junk entries are ignored."""
    got = prefs.get("free_sources") if isinstance(prefs, dict) else None
    out = dict(FREE_DEFAULT_TICKS)
    if isinstance(got, dict):
        out.update({k: v for k, v in got.items() if k in out and isinstance(v, bool)})
    return out


def show_label(series: str, season: int) -> str:
    return f"{series} - Season {int(season)}"


def source_label(src) -> str:
    """Recent list / selection label: 'Jade Dynasty - Season 3'; a per-page show (every season) is its name."""
    return src.series if getattr(src, "per_page", False) else show_label(src.series, src.season)


def recent_entries(cfg_sources, remembered_names) -> list:
    """The Recent list: every [source:*] section (settings.ini presets + remembered Find show picks), one entry
    per section: {section, label, kinds, remembered (forgettable)}. Listing is NOT scanning."""
    out, seen = [], set()
    for s in cfg_sources:
        if s.name in seen:
            continue
        seen.add(s.name)
        own = [x for x in cfg_sources if x.name == s.name]
        out.append({"section": s.name, "label": source_label(s),
                    "kinds": tuple(k for k in SOURCES if k in {x.kind for x in own}),
                    "remembered": f"source:{s.name}" in set(remembered_names)})
    return sorted(out, key=lambda e: e["label"].lower())


def section_sources(cfg_sources, section) -> list:
    """The Sources of the ONE selected section ([] when nothing is selected)."""
    return [s for s in cfg_sources if section and s.name == section]


def filter_sources(cfg_sources, enabled) -> list:
    """Per-run, in-memory override of the configured sources (settings.ini order = try order is kept)."""
    enabled = set(enabled)
    return [s for s in cfg_sources if s.kind in enabled]


# ---- episode tree (v7): a view over the flat items; every pick goes through set_tick (one pick per episode) ----
def ep_key(it: PlanItem):
    """Tree grouping key: (series, season, episode); rows without S/E stay on their own."""
    return it.key if it.season is not None and it.episode is not None else ("#", it.row_id)


def group_episodes(items) -> list:
    """-> [(key, [item index, ...])] in S/E order; within an episode the item order (= try order) is kept."""
    groups: dict = {}
    for n, it in enumerate(items):
        groups.setdefault(ep_key(it), []).append(n)

    def order(kv):
        it = items[kv[1][0]]
        return (it.show.casefold(), 99 if it.season is None else it.season, it.episode or 0, kv[1][0])
    return sorted(groups.items(), key=order)


def season_header(season, info, new: int, sonarr: bool = True) -> str:
    """Per-page show: 'Season 2  0 of 36 in Sonarr - 12 new' (info = (with file, episodes) from Sonarr, None
    without Sonarr: 'Season 2 - 12 new'); season 0 = 'Specials'; None = the posts without S/E.
    sonarr=False: info = (downloaded, episodes | None) from the app's own history: 'Season 2  5 of 36 downloaded -
    12 new' / 'Season 2  5 downloaded - 12 new' (never 'in Sonarr')."""
    if season is None:
        return "Other posts (no episode number)"
    name = "Specials" if season == 0 else f"Season {season}"
    if not sonarr:
        have, total = info or (0, None)
        return f"{name}  {have} of {total} downloaded - {new} new" if total else f"{name}  {have} downloaded - {new} new"
    return f"{name}  {info[0]} of {info[1]} in Sonarr - {new} new" if info else f"{name} - {new} new"


def season_sections(items, seasons, downloaded=None) -> list:
    """Per-page show: the episode groups under one header per season -> [(season, header, owned, [(key, idxs)])],
    seasons in order (posts without S/E last). seasons: {season: (with file, episodes)} from Sonarr. owned = every
    Sonarr episode of the season has a file and the scan found nothing new (the tree collapses and greys it).
    downloaded (Sonarr absent): {season: (downloaded or staged, episodes | None)} from the app's history - the
    headers count downloads instead, and a season is owned when every known episode is downloaded."""
    if downloaded is not None:
        seasons = downloaded
    by: dict = {}
    for key, idxs in group_episodes(items):
        by.setdefault(items[idxs[0]].season if items[idxs[0]].episode is not None else None, []).append((key, idxs))
    out = []
    for s in sorted(by, key=lambda x: (x is None, x or 0)):
        eps = by[s]
        new = sum(1 for _, idxs in eps if any(items[n].status == "new" for n in idxs))
        info = (seasons or {}).get(s) if s is not None else None
        owned = bool(info) and bool(info[1]) and info[1] > 0 and info[0] >= info[1] and not new
        out.append((s, season_header(s, info, new, sonarr=downloaded is None), owned, eps))
    return out


def source_groups(items, idxs) -> list:
    """-> [(source, [index, ...])] of one episode, sources in first-seen (try) order."""
    out: dict = {}
    for n in idxs:
        out.setdefault(items[n].source, []).append(n)
    return list(out.items())


def usable_text(items, idxs) -> str:
    return f"{sum(1 for n in idxs if items[n].checkable and not items[n].ambiguous)} of {len(idxs)} usable"


def picked(items, idxs):
    """-> the ticked item index of an episode, or None (skipped / nothing usable)."""
    return next((n for n in idxs if items[n].ticked and items[n].checkable), None)


def default_pick(items, idxs, held=False, mode="any"):
    """The try-order winner (checkable, not an alternative), else the first checkable alternative, else None.
    v7.18: duration-held rows are never a default; with held=True (the user ticks the episode itself) the first
    held row is the fallback when nothing else is usable.
    v7.19 prefer-soft / prefer-hard: when the usable rows hold BOTH kinds, the same rule runs on the preferred
    kind only (soft = soft-en; hardsub-unverified / unknown = hard). 'any' (default) is the v7.18 rule."""
    ok = [n for n in idxs if items[n].checkable and not is_held(items[n]) and not items[n].ambiguous]
    if not ok:
        return next((n for n in idxs if held and items[n].checkable and not items[n].ambiguous), None)
    if subspref.is_prefer(mode):
        want = [n for n in ok if subspref.prefers(mode, items[n].subs)]
        if want and len(want) < len(ok):
            ok = want
    return next((n for n in ok if not items[n].alt), ok[0])


def held_only(items, idxs) -> bool:
    """v7.18: the episode's only tickable rows are duration-held ones (it shows greyed, 'tick to include')."""
    return default_pick(items, idxs) is None and default_pick(items, idxs, held=True) is not None


def include_episode(items, idxs, held=False, mode="any") -> list:
    """Episode checkbox ticked: keep the current pick, else pick the default. -> changed indices.
    held=True (the user ticked the episode by hand): a held-only episode picks its first held row."""
    if picked(items, idxs) is not None:
        return []
    n = default_pick(items, idxs, held, mode)
    return [] if n is None else set_tick(items, n, True)


def clear_episode(items, idxs) -> list:
    """Episode checkbox unticked: no row of the episode is queued."""
    out = []
    for n in idxs:
        out += set_tick(items, n, False)
    return out


def _best_of(items, idxs, source):
    return next((n for n in idxs if items[n].source == source and items[n].checkable and not is_held(items[n])
                 and not items[n].ambiguous), None)


def select_all_new(items, mode="any") -> int:
    """Bulk: every episode with a usable row and no pick gets its default pick. -> episodes changed."""
    return sum(1 for _, idxs in group_episodes(items) if include_episode(items, idxs, mode=mode))


def apply_subs_mode(items, mode: str) -> int:
    """v7.19 subtitle preference, re-applied from the scan's items (no rescan, no network):
    1. soft-only / hard-only hide the candidate mirror rows (new / duration-held) of the other kind: unticked,
       not tickable, `hidden` = the episode reason; rows hidden by an earlier mode are shown again first.
    2. every episode gets its default pick for the mode again (manual picks are replaced, like after a scan).
    With mode 'any' on a fresh scan this is exactly the v7.18 default. -> episodes whose pick changed."""
    for it in items:
        if it.hidden:
            it.checkable, it.hidden = it.base_checkable, ""
        if (mode in ("soft-only", "hard-only") and it.status in ("new", HELD) and it.checkable
                and subspref.hides(mode, it.subs)):
            it.base_checkable, it.hidden = it.checkable, subspref.none_reason(mode)
            it.checkable, it.ticked = False, False
    for it in items:                       # hidden rows are never ticked (and so never downloaded)
        if it.hidden:
            it.ticked = False
    n_changed = 0
    for key, idxs in group_episodes(items):
        before = picked(items, idxs)
        want = default_pick(items, idxs, mode=mode)
        if want is None:
            clear_episode(items, idxs)
        elif before != want:
            set_tick(items, want, True)
        if picked(items, idxs) != before:
            n_changed += 1
    return n_changed


def subs_hidden_only(items, idxs) -> bool:
    """v7.19: the subs mode hid every candidate mirror of the episode (greyed, not tickable, with the reason)."""
    return (any(items[n].hidden for n in idxs) and default_pick(items, idxs) is None
            and default_pick(items, idxs, held=True) is None)


def clear_all(items) -> int:
    return sum(1 for _, idxs in group_episodes(items) if clear_episode(items, idxs))


def prefer_source(items, source) -> int:
    """Bulk "prefer <source> for all": every PICKED episode moves to that source's best passing row where the
    source has one; otherwise (and for skipped episodes) the current pick is kept. -> episodes switched."""
    n_sw = 0
    for _, idxs in group_episodes(items):
        cur, best = picked(items, idxs), _best_of(items, idxs, source)
        if cur is not None and best is not None and cur != best and items[cur].source != source:
            set_tick(items, best, True)
            n_sw += 1
    return n_sw


def take_all_from(items, source) -> tuple:
    """Bulk "take all from <source>" (mockup B): every episode the source can supply is picked from it (skipped
    episodes too); episodes it cannot supply are cleared. -> (episodes taken, episodes cleared)."""
    taken = cleared = 0
    for _, idxs in group_episodes(items):
        cur, best = picked(items, idxs), _best_of(items, idxs, source)
        if best is not None:
            if cur is None or items[cur].source != source:
                set_tick(items, best, True)
            taken += 1
        elif cur is not None:
            clear_episode(items, idxs)
            cleared += 1
    return taken, cleared


def tree_summary(items) -> str:
    """Live summary: "N episodes picked · animexin 3 · youtube 1 · M without a usable source"."""
    groups = group_episodes(items)
    per: dict = {}
    none = held = 0
    hid: dict = {}
    for _, idxs in groups:
        n = picked(items, idxs)
        if n is not None:
            per[items[n].source] = per.get(items[n].source, 0) + 1
        elif held_only(items, idxs):
            held += 1
        elif subs_hidden_only(items, idxs):                 # v7.19: counted by reason, not as "without a source"
            r = next(items[i].hidden for i in idxs if items[i].hidden)
            hid[r] = hid.get(r, 0) + 1
        elif default_pick(items, idxs) is None and not any(items[i].status in ("staged", "owned") for i in idxs):
            none += 1
    total = sum(per.values())
    parts = [f"{total} of {len(groups)} episode{'s' if len(groups) != 1 else ''} picked"]
    parts += [f"{k} {per[k]}" for k in SOURCES if k in per]
    if held:
        parts.append(f"{held} held for duration (tick to include)")
    parts += [f"{v} {k}" for k, v in hid.items()]
    if none:
        parts.append(f"{none} without a usable source")
    return SEP.join(parts)


def episode_reason(items, idxs) -> str:
    """Why an episode cannot be picked: the distinct skip labels of its rows (v7.19: the subs mode's reason
    first, for the mirrors it hid)."""
    hid = [items[n].hidden for n in idxs if items[n].hidden]
    return "; ".join(dict.fromkeys(hid + [SKIP_LABELS.get(items[n].status, items[n].status)
                                          if items[n].status not in ("new", HELD) else status_text(items[n])
                                          for n in idxs if not items[n].hidden]))


# ---- themes (v7): dark is the default; every fg/bg pair the GUI paints is checked for >= 4.5:1 in the tests ----
# bar: the progress text is drawn centred over both the filled bar and the empty track, so bar_text must be
# readable on both (dark: white text, darker bar; light: dark text, lighter bar).
THEMES = {
    "dark": {"window": "#1e2025", "base": "#16181c", "alt": "#1b1e23", "text": "#e6edf3", "button": "#2a2e35",
             "highlight": "#2f6feb", "hl_text": "#ffffff", "muted": "#9aa4af", "ok_fg": "#56d364", "ok_bg": "#12361f",
             "err": "#ff7b72", "bar": "#1a66e0", "track": "#30363d", "bar_text": "#ffffff",
             "src": {"animexin": "#c9a5ff", "animekhor": "#ffa657", "lmanime": "#56d4dd", "animekill": "#e3b341",
                     "donghuastream": "#f778ba", "youtube": "#ff8e86"}},
    "light": {"window": "#f6f8fa", "base": "#ffffff", "alt": "#f3f5f7", "text": "#1f2328", "button": "#eef1f4",
              "highlight": "#0969da", "hl_text": "#ffffff", "muted": "#656d76", "ok_fg": "#116329",
              "ok_bg": "#dcf5e1", "err": "#cf222e", "bar": "#54aeff", "track": "#e3e6ea", "bar_text": "#1f2328",
              "src": {"animexin": "#7a4bd0", "animekhor": "#b04600", "lmanime": "#07707b", "animekill": "#8a6100",
                      "donghuastream": "#a8286f", "youtube": "#cf222e"}},
}
TONES = ("text", "muted", "err", "ok_fg")             # foreground tones of tree cells (plus the source colours)


def paint_fg(theme: dict, tone: str, selected: bool = False) -> str:
    """Colour a cell's text is painted with: its tone (or 'src.<kind>'), but on a selected row always the
    highlight text colour (the tree's SelectionDelegate / StatusDelegate apply this)."""
    if selected:
        return theme["hl_text"]
    return theme["src"][tone[4:]] if tone.startswith("src.") else theme[tone]


def contrast_pairs(theme: dict) -> list:
    """Every (label, fg, bg) text pair the GUI paints -> the contrast test checks them all."""
    tones = TONES + tuple(f"src.{k}" for k in SOURCES)
    pairs = [(f"{t}/{bg}", paint_fg(theme, t), theme[bg]) for t in tones for bg in ("base", "alt", "window")]
    pairs += [(f"{t}/ok_bg", paint_fg(theme, t), theme["ok_bg"]) for t in tones]
    pairs += [(f"selected {t}/highlight", paint_fg(theme, t, True), theme["highlight"]) for t in tones]
    pairs += [("hl_text/highlight", theme["hl_text"], theme["highlight"]),
              ("bar_text/bar", theme["bar_text"], theme["bar"]), ("bar_text/track", theme["bar_text"], theme["track"]),
              ("text/button", theme["text"], theme["button"]), ("muted/button", theme["muted"], theme["button"])]
    return pairs


def _lum(hexcol: str) -> float:
    h = hexcol.lstrip("#")
    ch = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    ch = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in ch]
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]


def contrast(fg: str, bg: str) -> float:
    """WCAG contrast ratio of two #rrggbb colours (1..21)."""
    a, b = sorted((_lum(fg), _lum(bg)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def scan_finished_text(base: str, notes=()) -> str:
    """Status line after a scan: the base message plus each per-source note (posts outside the season, episode
    pages cut off by the request budget), e.g. 'Scan finished. lmanime: 12 episode pages not fetched: ...'."""
    return " ".join([base] + [n.rstrip(".") + "." for n in notes if n])
