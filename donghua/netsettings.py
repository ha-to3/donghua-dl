"""v7.23 [network] vpn / flaresolverr option parsing and constants, pure (no docker, no Qt, no I/O).

Shared by settings.py (which both builds load) and netmode.py (Docker build: compose builders; it re-exports
everything here). The lite build never imports netmode - it forces vpn = none, flaresolverr = off after loading.
"""
from __future__ import annotations

import logging

VPN_MODES = ("gluetun", "external", "none")
FLARE_MODES = ("off", "auto", "always")
DEFAULT_VPN = "gluetun"            # a settings.ini without `vpn` behaves exactly as before v7.23
DEFAULT_FLARESOLVERR = "auto"      # a settings.ini without `flaresolverr`: sidecar with the stack, used on a challenge
BANNER_TEXT = "Direct connection - your IP is visible to these sites"
FLARE_OFF_TEXT = "enable flaresolverr to use this site"
log = logging.getLogger("donghua.netmode")      # name kept: the v7.23 tests listen to it


def parse_vpn(raw, container: str = "", say=None) -> str:
    """`vpn` value -> gluetun | external | none. Empty / missing -> gluetun. Anything else, or `external` without a
    vpn_container, -> gluetun plus one log line (gluetun is the strict mode)."""
    say = say or log.warning
    v = str(raw if raw is not None else "").strip().lower()
    if not v:
        return DEFAULT_VPN
    if v not in VPN_MODES:
        say(f"vpn {raw!r} is not one of {', '.join(VPN_MODES)}; using {DEFAULT_VPN}")
        return DEFAULT_VPN
    if v == "external" and not (container or "").strip():
        say(f"vpn = external needs vpn_container (the name of the container to join); using {DEFAULT_VPN}")
        return DEFAULT_VPN
    return v


def parse_flaresolverr(raw, say=None) -> str:
    """`flaresolverr` value -> off | auto | always | the URL (http:// or https://, kept as written).
    Empty / missing -> auto. Anything else -> auto plus one log line."""
    say = say or log.warning
    v = str(raw if raw is not None else "").strip()
    if not v:
        return DEFAULT_FLARESOLVERR
    if v.lower() in FLARE_MODES:
        return v.lower()
    if v.lower().startswith(("http://", "https://")) and len(v.split("://", 1)[1]) > 0:
        return v
    say(f"flaresolverr {raw!r} is not one of {', '.join(FLARE_MODES)} or an http(s) URL; using {DEFAULT_FLARESOLVERR}")
    return DEFAULT_FLARESOLVERR


def is_url(flaresolverr: str) -> bool:
    return str(flaresolverr).lower().startswith(("http://", "https://"))


def sidecar_needed(flaresolverr: str) -> bool:
    """auto / always start the FlareSolverr sidecar; off and a URL start nothing."""
    return flaresolverr in ("auto", "always")


def vpn_label(vpn: str) -> str:
    """Provider text of the GUI VPN strip for the non-gluetun modes."""
    return {"external": "external container", "none": "none (direct)"}.get(vpn, vpn)
