"""v7.23: the [network] vpn / vpn_container / flaresolverr options, pure (no docker, no Qt, no I/O).

vpn = gluetun   the downloader joins a Gluetun container's network (compose/vpn.yml), kill switch + leak guard
vpn = external  the downloader joins the network of a container you already run (`vpn_container`), leak guard
vpn = none      direct connection, no VPN, no leak guard (the app shows a banner)
flaresolverr = off | auto | always | http://host:port   (auto / always start the sidecar, a URL starts nothing)

One builder (`compose_files`) is shared by run.py and gui/engine.py.
"""
from __future__ import annotations

import os

# The pure parsing + constants live in netsettings (shared with the docker-free lite build); re-exported here.
from .netsettings import (BANNER_TEXT, DEFAULT_FLARESOLVERR, DEFAULT_VPN, FLARE_MODES, FLARE_OFF_TEXT, VPN_MODES,  # noqa: F401
                          is_url, log, parse_flaresolverr, parse_vpn, sidecar_needed, vpn_label)

GLUETUN_FLARE_URL = "http://127.0.0.1:8191/v1"       # the sidecar inside Gluetun's network namespace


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
