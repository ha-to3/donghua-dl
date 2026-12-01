"""v7.23: the [network] vpn / vpn_container / flaresolverr options, pure (no docker, no Qt, no I/O).

vpn = gluetun   the downloader joins a Gluetun container's network (compose/vpn.yml), kill switch + leak guard
vpn = external  the downloader joins the network of a container you already run (`vpn_container`), leak guard
vpn = none      direct connection, no VPN, no leak guard (the app shows a banner)
flaresolverr = off | auto | always | http://host:port   (auto / always start the sidecar, a URL starts nothing)

One builder (`compose_files`) is shared by run.py and gui/engine.py.
"""
from __future__ import annotations

import logging
import os

VPN_MODES = ("gluetun", "external", "none")
FLARE_MODES = ("off", "auto", "always")
DEFAULT_VPN = "gluetun"            # a settings.ini without `vpn` behaves exactly as before v7.23
DEFAULT_FLARESOLVERR = "auto"      # a settings.ini without `flaresolverr`: sidecar with the stack, used on a challenge
BANNER_TEXT = "Direct connection - your IP is visible to these sites"
FLARE_OFF_TEXT = "enable flaresolverr to use this site"
GLUETUN_FLARE_URL = "http://127.0.0.1:8191/v1"       # the sidecar inside Gluetun's network namespace
log = logging.getLogger("donghua.netmode")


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


def compose_files(vpn: str, flaresolverr: str) -> list:
    """-f list (paths relative to the project folder): the base file (downloader, normal network) plus
    gluetun   -> compose/vpn.yml, and compose/vpn-flaresolverr.yml when a sidecar is needed
    external -> compose/external.yml (the downloader joins `vpn_container`'s network), and
                compose/external-flaresolverr.yml when a sidecar is needed (the sidecar joins it too)
    none     -> compose/flaresolverr.yml when a sidecar is needed (the only mode where it has its own network)"""
    files = ["docker-compose.yml"]
    sidecar = sidecar_needed(flaresolverr)
    if vpn == "gluetun":
        files.append("compose/vpn.yml")
        if sidecar:
            files.append("compose/vpn-flaresolverr.yml")
    elif vpn == "external":
        files.append("compose/external.yml")
        if sidecar:
            files.append("compose/external-flaresolverr.yml")
    elif sidecar:
        files.append("compose/flaresolverr.yml")
    return files


def compose_command(home: str, vpn: str, flaresolverr: str) -> list:
    """The `docker compose ...` prefix run.py / the engine use."""
    cmd = ["docker", "compose", "--project-directory", home]
    for rel in compose_files(vpn, flaresolverr):
        cmd += ["-f", os.path.join(home, *rel.split("/"))]
    return cmd


def up_services(vpn: str, flaresolverr: str) -> list:
    """Services `compose up -d --wait` starts for the stack (the downloader itself runs per job via `compose run`)."""
    out = ["gluetun"] if vpn == "gluetun" else []
    if sidecar_needed(flaresolverr):
        out.append("flaresolverr")
    return out


def container_names(vpn: str, flaresolverr: str) -> dict:
    """{service: container name} of the services up_services() starts (the names are fixed in the compose files)."""
    names = {"gluetun": "donghua-gluetun", "flaresolverr": "donghua-flaresolverr"}
    return {s: names[s] for s in up_services(vpn, flaresolverr)}


def compose_env(vpn: str, vpn_container: str, flaresolverr: str) -> dict:
    """Environment values the compose files and the worker container read (merged over os.environ by the caller).
    DONGHUA_VPN_MODE drives the worker's leak guard; DONGHUA_FLARESOLVERR_MODE its challenge message."""
    env = {"DONGHUA_VPN_MODE": vpn, "DONGHUA_FLARESOLVERR_MODE": "url" if is_url(flaresolverr) else flaresolverr}
    if vpn == "external":
        env["VPN_CONTAINER"] = vpn_container
    if is_url(flaresolverr):
        env["DONGHUA_FLARESOLVERR_URL"] = flaresolverr
    return env


def vpn_label(vpn: str) -> str:
    """Provider text of the GUI VPN strip for the non-gluetun modes."""
    return {"external": "external container", "none": "none (direct)"}.get(vpn, vpn)
