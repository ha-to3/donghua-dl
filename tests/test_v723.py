"""v7.23: VPN and FlareSolverr become options ([network] vpn / vpn_container / flaresolverr), public-release files.
Loader defaults and fallbacks, the compose -f builder, the worker leak-guard mode switch (gluetun output byte for byte
as before), flaresolverr = off, run.py / the engine stop only what they started, the example files, setup_env prompts.
Fixtures and temp dirs only: no network, no docker, never the user's live settings.ini / shows_discovered.ini / history."""
import contextlib
import importlib.util
import io
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import run  # noqa: E402
import setup_env  # noqa: E402
from donghua import netmode, settings as settings_mod  # noqa: E402
from donghua.sources import fetch as fetch_mod  # noqa: E402
from donghua.sources.fetch import Fetcher, SourceBlocked  # noqa: E402


def load_module(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


worker = load_module("donghua_worker_v723", os.path.join("container", "worker.py"))
RUN_GLOBALS = ("HERE", "CACHE", "WORK", "SUBCHECK", "COMPOSE", "worker", "say")
EXAMPLE = os.path.join(ROOT, "settings.example.ini")


def read(rel):
    with open(os.path.join(ROOT, *rel.split("/")), encoding="utf-8") as f:
        return f.read()


class Tmp(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def write(self, name, text):
        p = os.path.join(self.d, name)
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return p

    def load(self, text):
        return settings_mod.load(self.write("settings.ini", text), discovered="")


# ------------------------------------------------------------------ loader
class Loader(Tmp):
    def test_missing_keys_behave_as_before(self):
        s = self.load("[general]\nstaging_dir = x\n")
        self.assertEqual((s.vpn, s.vpn_container, s.flaresolverr, s.vpn_set), ("gluetun", "", "auto", False))

    def test_each_vpn_value(self):
        for v in ("gluetun", "none"):
            s = self.load(f"[network]\nvpn = {v}\n")
            self.assertEqual((s.vpn, s.vpn_set), (v, True))
        s = self.load("[network]\nvpn = External ; my vpn\nvpn_container = wg-vpn ; the container\n")
        self.assertEqual((s.vpn, s.vpn_container), ("external", "wg-vpn"))

    def test_old_layout_general_section_is_read(self):
        self.assertEqual(self.load("[general]\nvpn = none\n").vpn, "none")

    def test_invalid_vpn_logs_and_falls_back_to_gluetun(self):
        with self.assertLogs("donghua.netmode", "WARNING") as cm:
            s = self.load("[network]\nvpn = tor\n")
        self.assertEqual(s.vpn, "gluetun")
        self.assertIn("'tor'", cm.output[0])

    def test_external_without_container_falls_back_with_a_log_line(self):
        with self.assertLogs("donghua.netmode", "WARNING") as cm:
            s = self.load("[network]\nvpn = external\n")
        self.assertEqual(s.vpn, "gluetun")
        self.assertIn("vpn_container", cm.output[0])

    def test_flaresolverr_values(self):
        for raw, want in (("off", "off"), ("AUTO", "auto"), ("always", "always"),
                          ("http://192.0.2.5:8191/v1", "http://192.0.2.5:8191/v1")):
            self.assertEqual(self.load(f"[network]\nflaresolverr = {raw}\n").flaresolverr, want)
        with self.assertLogs("donghua.netmode", "WARNING"):
            self.assertEqual(self.load("[network]\nflaresolverr = maybe\n").flaresolverr, "auto")

    def test_inline_comment_needs_a_space_before_the_semicolon(self):
        s = self.load("[network]\nflaresolverr = http://192.0.2.5:8191/v1;x ; note\n")
        self.assertEqual(s.flaresolverr, "http://192.0.2.5:8191/v1;x")
        s = self.load("[network]\nflaresolverr = http://192.0.2.5:8191/v1 ;x\n")
        self.assertEqual(s.flaresolverr, "http://192.0.2.5:8191/v1")

    def test_loading_never_writes_the_file(self):
        p = self.write("settings.ini", "[general]\nstaging_dir = x\n")
        with open(p, "rb") as f:
            before = f.read()
        settings_mod.load(p, discovered="")
        with open(p, "rb") as f:
            self.assertEqual(f.read(), before)


# ------------------------------------------------------------------ compose -f list
class ComposeFiles(unittest.TestCase):
    def test_all_combinations(self):
        cf = netmode.compose_files
        base = "docker-compose.yml"
        self.assertEqual(cf("gluetun", "auto"), [base, "compose/vpn.yml", "compose/vpn-flaresolverr.yml"])
        self.assertEqual(cf("gluetun", "always"), cf("gluetun", "auto"))
        self.assertEqual(cf("gluetun", "off"), [base, "compose/vpn.yml"])
        self.assertEqual(cf("none", "auto"), [base, "compose/flaresolverr.yml"])
        self.assertEqual(cf("none", "off"), [base])
        self.assertEqual(cf("external", "auto"), [base, "compose/external.yml", "compose/external-flaresolverr.yml"])
        self.assertEqual(cf("external", "off"), [base, "compose/external.yml"])

    def test_a_flaresolverr_url_starts_no_sidecar(self):
        url = "http://192.0.2.5:8191/v1"
        for vpn, extra in (("gluetun", ["compose/vpn.yml"]), ("none", []), ("external", ["compose/external.yml"])):
            self.assertEqual(netmode.compose_files(vpn, url), ["docker-compose.yml"] + extra)
            self.assertNotIn("flaresolverr", netmode.up_services(vpn, url))

    def test_services_and_container_names(self):
        self.assertEqual(netmode.up_services("gluetun", "auto"), ["gluetun", "flaresolverr"])
        self.assertEqual(netmode.up_services("none", "off"), [])
        self.assertEqual(netmode.up_services("external", "always"), ["flaresolverr"])
        self.assertEqual(netmode.container_names("gluetun", "auto"),
                         {"gluetun": "donghua-gluetun", "flaresolverr": "donghua-flaresolverr"})

    def test_command_uses_absolute_paths_and_project_directory(self):
        cmd = netmode.compose_command(ROOT, "gluetun", "auto")
        self.assertEqual(cmd[:5], ["docker", "compose", "--project-directory", ROOT, "-f"])
        self.assertEqual(cmd.count("-f"), 3)
        self.assertEqual(cmd[5], os.path.join(ROOT, "docker-compose.yml"))
        self.assertEqual(cmd[-1], os.path.join(ROOT, "compose", "vpn-flaresolverr.yml"))

    def test_env_for_the_modes(self):
        e = netmode.compose_env("gluetun", "", "auto")
        self.assertEqual(e, {"DONGHUA_VPN_MODE": "gluetun", "DONGHUA_FLARESOLVERR_MODE": "auto"})
        e = netmode.compose_env("external", "wg-vpn", "off")
        self.assertEqual((e["VPN_CONTAINER"], e["DONGHUA_FLARESOLVERR_MODE"]), ("wg-vpn", "off"))
        self.assertNotIn("DONGHUA_FLARESOLVERR_URL", e)
        e = netmode.compose_env("none", "", "http://192.0.2.5:8191/v1")
        self.assertEqual((e["DONGHUA_FLARESOLVERR_URL"], e["DONGHUA_FLARESOLVERR_MODE"]),
                         ("http://192.0.2.5:8191/v1", "url"))
        self.assertNotIn("DONGHUA_FLARESOLVERR_URL", netmode.compose_env("external", "x", "auto"))

    def test_run_apply_net_points_compose_at_the_builder_result(self):
        keep = run.COMPOSE
        try:
            cfg = settings_mod.Settings("s", "", 8, 35, 1080, False, True, "", vpn="none", flaresolverr="off")
            env = run.apply_net(cfg)
            self.assertEqual(run.COMPOSE, netmode.compose_command(run.HERE, "none", "off"))
            self.assertEqual(env["DONGHUA_VPN_MODE"], "none")
        finally:
            run.COMPOSE = keep


class ComposeFileContents(unittest.TestCase):
    """The shipped files, read as text (names and wiring the gluetun mode must keep)."""

    def live(self, rel):
        lines = [re.sub(r"\s+#.*$", "", ln) for ln in read(rel).splitlines() if not ln.lstrip().startswith("#")]
        return [ln for ln in lines if ln.strip()]

    def test_base_file_is_the_downloader_on_the_normal_network(self):
        text = "\n".join(self.live("docker-compose.yml"))
        self.assertIn("name: donghua-dl", text)
        self.assertIn("container_name: donghua-downloader", text)
        self.assertIn("image: donghua-downloader:latest", text)
        for word in ("gluetun", "network_mode", "depends_on", "flaresolverr:"):
            self.assertNotIn(word, text)

    def test_gluetun_mode_keeps_the_old_names_and_wiring(self):
        vpn = "\n".join(self.live("compose/vpn.yml"))
        side = "\n".join(self.live("compose/vpn-flaresolverr.yml"))
        self.assertIn("container_name: donghua-gluetun", vpn)
        self.assertIn("image: qmcgaw/gluetun:v3", vpn)
        self.assertIn("WIREGUARD_PRIVATE_KEY=${WIREGUARD_PRIVATE_KEY:?run setup_env.py first}", vpn)
        self.assertIn('network_mode: "service:gluetun"', vpn)
        self.assertIn("condition: service_healthy", vpn)
        self.assertIn("container_name: donghua-flaresolverr", side)
        self.assertIn("image: ghcr.io/flaresolverr/flaresolverr:v3.5.2", side)
        self.assertIn('network_mode: "service:gluetun"', side)
        self.assertIn("FLARESOLVERR_URL=http://127.0.0.1:8191/v1", side)

    def test_merged_gluetun_auto_equals_the_old_single_file(self):
        """Parsed YAML of base + vpn.yml + vpn-flaresolverr.yml against the pre-v7.23 docker-compose.yml content
        (the downloader gains only the two pass-through mode variables)."""
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")

        def merge(a, b):
            for k, v in b.items():
                if isinstance(v, dict) and isinstance(a.get(k), dict):
                    merge(a[k], v)
                elif k == "environment":
                    keyed = {e.split("=", 1)[0]: e for e in a.get(k, [])}
                    keyed.update({e.split("=", 1)[0]: e for e in v})
                    a[k] = list(keyed.values())
                else:
                    a[k] = v
            return a
        merged = {}
        for rel in netmode.compose_files("gluetun", "auto"):
            merge(merged, yaml.safe_load(read(rel)))
        self.assertEqual(merged["name"], "donghua-dl")
        old_gluetun = {
            "image": "qmcgaw/gluetun:v3", "container_name": "donghua-gluetun", "cap_add": ["NET_ADMIN"],
            "devices": ["/dev/net/tun:/dev/net/tun"], "restart": "no",
            "environment": ["VPN_SERVICE_PROVIDER=airvpn", "VPN_TYPE=wireguard",
                            "WIREGUARD_PRIVATE_KEY=${WIREGUARD_PRIVATE_KEY:?run setup_env.py first}",
                            "WIREGUARD_PRESHARED_KEY=${WIREGUARD_PRESHARED_KEY:?run setup_env.py first}",
                            "WIREGUARD_ADDRESSES=${WIREGUARD_ADDRESSES:?run setup_env.py first}",
                            "WIREGUARD_MTU=${WIREGUARD_MTU:-1320}", "SERVER_COUNTRIES=${SERVER_COUNTRIES:-}",
                            "SERVER_REGIONS=${SERVER_REGIONS:-}", "SERVER_CITIES=${SERVER_CITIES:-}",
                            "SERVER_NAMES=${SERVER_NAMES:-}", "FIREWALL=on", "TZ=${TZ:-UTC}", "UPDATER_PERIOD=0"]}
        old_flare = {"image": "ghcr.io/flaresolverr/flaresolverr:v3.5.2", "container_name": "donghua-flaresolverr",
                     "network_mode": "service:gluetun", "depends_on": {"gluetun": {"condition": "service_healthy"}},
                     "environment": ["LOG_LEVEL=info", "TZ=${TZ:-UTC}"], "restart": "no"}
        self.assertEqual(merged["services"]["gluetun"], old_gluetun)
        self.assertEqual(merged["services"]["flaresolverr"], old_flare)
        dl = merged["services"]["downloader"]
        self.assertEqual((dl["network_mode"], dl["depends_on"], dl["image"], dl["container_name"], dl["restart"]),
                         ("service:gluetun", {"gluetun": {"condition": "service_healthy"}},
                          "donghua-downloader:latest", "donghua-downloader", "no"))
        self.assertEqual(dl["build"], {"context": ".", "dockerfile": "Dockerfile"})
        self.assertEqual(dl["volumes"], ["${STAGING_DIR:?run.py sets this}:/staging", "./cache/work:/work",
                                         "./cache/subcheck:/subcheck", "${COOKIES_FILE:-./cache/cookies.txt}:/cookies.txt:ro"])
        self.assertEqual(sorted(dl["environment"]),
                         sorted(["REAL_IP", "MIN_1080_RULE", "DONGHUA_VPN_MODE", "DONGHUA_FLARESOLVERR_MODE",
                                 "FLARESOLVERR_URL=http://127.0.0.1:8191/v1"]))

    def test_wireguard_values_are_only_required_by_vpn_yml(self):
        for rel in ("docker-compose.yml", "compose/flaresolverr.yml", "compose/vpn-flaresolverr.yml", "compose/external.yml",
                    "compose/external-flaresolverr.yml"):
            self.assertNotIn("WIREGUARD", read(rel), rel)
        self.assertIn("WIREGUARD", read("compose/vpn.yml"))

    def test_sidecar_on_the_normal_network_is_published_on_loopback_only(self):
        text = "\n".join(self.live("compose/flaresolverr.yml"))
        self.assertIn('"127.0.0.1:8191:8191"', text)
        self.assertNotIn("network_mode", text)

    def test_every_vpn_mode_puts_the_sidecar_in_the_vpn_netns_only_none_is_separate(self):
        want = {"gluetun": 'network_mode: "service:gluetun"',
                "external": 'network_mode: "container:${VPN_CONTAINER'}
        for vpn in ("gluetun", "external", "none"):
            side = [f for f in netmode.compose_files(vpn, "auto") if "flaresolverr" in f]
            self.assertEqual(len(side), 1, vpn)
            text = read(side[0])
            live = "\n".join(self.live(side[0]))
            if vpn == "none":
                self.assertNotIn("network_mode", live)
                self.assertIn('"127.0.0.1:8191:8191"', live)
            else:
                self.assertIn(want[vpn], live, vpn)
                self.assertNotIn("ports:", live, vpn)
                self.assertIn("http://127.0.0.1:8191/v1", text, vpn)
        self.assertEqual(netmode.compose_files("none", "off"), ["docker-compose.yml"])

    def test_sidecar_image_is_pinned_and_tz_is_not_a_location(self):
        side = ("compose/flaresolverr.yml", "compose/vpn-flaresolverr.yml", "compose/external-flaresolverr.yml")
        for rel in side:
            self.assertRegex(read(rel), r"flaresolverr:v\d+\.\d+\.\d+", rel)
        for rel in side + ("compose/vpn.yml",):
            self.assertIn("TZ=${TZ:-UTC}", read(rel), rel)
            self.assertNotIn("America/", read(rel), rel)

    def test_external_joins_the_named_container(self):
        self.assertIn('network_mode: "container:${VPN_CONTAINER', read("compose/external.yml"))


# ------------------------------------------------------------------ worker leak guard
class LeakGuard(unittest.TestCase):
    OLD_OK = ("[vpn-check] container IP: 203.0.113.9  |  host real IP: 198.51.100.7\n"
              "[vpn-check] OK: traffic leaves through the VPN.\n")
    OLD_SAME = ("[vpn-check] container IP: 198.51.100.7  |  host real IP: 198.51.100.7\n"
                "[vpn-check] ABORT: container IP equals host real IP - NOT going through the VPN.\n")

    def guard(self, mode, real="198.51.100.7", ip="203.0.113.9"):
        env = {"REAL_IP": real}
        if mode is not None:
            env["DONGHUA_VPN_MODE"] = mode
        calls = []
        buf = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(worker, "public_ip", lambda: calls.append(1) or (ip, [])), \
                contextlib.redirect_stdout(buf):
            rc = worker.leak_guard()
        return rc, buf.getvalue(), len(calls)

    def test_gluetun_output_is_byte_identical_to_the_old_guard(self):
        for mode in (None, "gluetun", "external", "bogus", ""):
            self.assertEqual(self.guard(mode), (0, self.OLD_OK, 1), mode)
            self.assertEqual(self.guard(mode, ip="198.51.100.7"), (4, self.OLD_SAME, 1), mode)

    def test_missing_real_ip_and_no_connectivity_stay_strict(self):
        for mode in (None, "gluetun", "external"):
            self.assertEqual(self.guard(mode, real="")[:2], (3, "[vpn-check] ABORT: REAL_IP not provided.\n"))
        env = {"REAL_IP": "198.51.100.7"}
        buf = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(worker, "public_ip", lambda: (None, ["u: OSError"])), contextlib.redirect_stdout(buf):
            self.assertEqual(worker.leak_guard(), 3)
        self.assertEqual(buf.getvalue(),
                         "[vpn-check] ABORT: no public IP reachable inside the VPN namespace: u: OSError\n")

    def test_none_skips_the_guard_with_one_log_line(self):
        rc, out, looked_up = self.guard("none", real="")
        self.assertEqual((rc, looked_up), (0, 0))
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertIn("SKIPPED", out)
        self.assertEqual(self.guard("NONE")[0], 0)

    def test_mode_parser(self):
        for raw, want in ((None, "gluetun"), ("", "gluetun"), ("none", "none"), ("external", "external"), ("x", "gluetun")):
            with mock.patch.dict(os.environ, {} if raw is None else {"DONGHUA_VPN_MODE": raw}, clear=True):
                self.assertEqual(worker.vpn_mode(), want)


# ------------------------------------------------------------------ flaresolverr = off
CHALLENGE = "<html><head><title>Just a moment...</title></head><body>_cf_chl_opt</body></html>"


class FlareOff(Tmp):
    def fetcher(self, mode):
        f = Fetcher(os.path.join(self.d, "html"), min_gap=1.5, bypass=None)
        f._spend = lambda: None
        f._raw = lambda url: (200, CHALLENGE, {})
        return f

    def test_challenge_with_off_stops_the_source_with_the_hint(self):
        with mock.patch.dict(os.environ, {"DONGHUA_FLARESOLVERR_MODE": "off"}):
            f = self.fetcher("off")
            with self.assertRaises(SourceBlocked) as cm:
                f.get("https://example-site/series/")
        self.assertIn("enable flaresolverr to use this site", str(cm.exception))
        self.assertTrue(f.blocked)
        with self.assertRaises(SourceBlocked):                # the source stays stopped, no more requests
            f.get("https://example-site/other/")

    def test_other_modes_keep_the_old_message(self):
        with mock.patch.dict(os.environ, {"DONGHUA_FLARESOLVERR_MODE": "auto"}):
            with self.assertRaises(SourceBlocked) as cm:
                self.fetcher("auto").get("https://example-site/series/")
        self.assertIn("no bypass configured", str(cm.exception))
        self.assertNotIn("enable flaresolverr", str(cm.exception))

    def test_a_blocked_series_is_reported_as_stopped_never_as_zero_episodes(self):
        work = os.path.join(self.d, "work")
        os.makedirs(work)
        msg = f"challenge page at https://example-site/series/ - {fetch_mod.FLARE_OFF_TEXT}"

        def fake_worker(env, cmd, kind, url, out, *rest):
            import json
            with open(os.path.join(work, os.path.basename(out)), "w", encoding="utf-8") as fh:
                json.dump({"heading": "", "posts": [], "requests": 1, "blocked": msg}, fh)
            return 0
        said = []
        keep = {k: getattr(run, k) for k in RUN_GLOBALS}
        try:
            run.WORK, run.worker, run.say = work, fake_worker, lambda m="": said.append(str(m))
            cfg = settings_mod.Settings("s", "", 8, 35, 1080, False, True, "")
            src = settings_mod.Source("show", "https://example-site/series/", "Show", kind="animexin")
            res = run.site_entries({}, "animexin", src, cfg, "Show", lambda *a: False, set())
        finally:
            for k, v in keep.items():
                setattr(run, k, v)
        self.assertIsNone(res)
        text = "\n".join(said)
        self.assertIn("SOURCE STOPPED", text)
        self.assertIn("enable flaresolverr to use this site", text)
        self.assertNotIn("0 posts", text)
        self.assertNotIn("fetching 0", text)


# ------------------------------------------------------------------ run.py / engine stop only their own containers
class OwnContainers(Tmp):
    def test_stack_up_records_only_services_that_were_not_running(self):
        cfg = settings_mod.Settings("s", "", 8, 35, 1080, False, True, "")          # gluetun + auto
        calls = []
        rc, started = run.stack_up(lambda *a: calls.append(a) or 0, cfg, {}, running=lambda names: set())
        self.assertEqual((rc, started), (0, ["gluetun", "flaresolverr"]))
        self.assertEqual(calls[0][:3], ("up", "-d", "--wait"))
        self.assertEqual(calls[0][-2:], ("gluetun", "flaresolverr"))
        rc, started = run.stack_up(lambda *a: 0, cfg, {}, running=lambda names: {"donghua-gluetun"})
        self.assertEqual(started, ["flaresolverr"])
        rc, started = run.stack_up(lambda *a: 0, cfg, {}, running=lambda names: set(names))
        self.assertEqual(started, [])

    def test_nothing_to_start_means_no_compose_call(self):
        cfg = settings_mod.Settings("s", "", 8, 35, 1080, False, True, "", vpn="none", flaresolverr="off")
        calls = []
        self.assertEqual(run.stack_up(lambda *a: calls.append(a) or 0, cfg, {}, running=lambda n: set()), (0, []))
        self.assertEqual(calls, [])

    def test_stack_down_stops_and_removes_only_the_started_services(self):
        calls = []
        run.stack_down(lambda *a: calls.append(a) or 0, ["flaresolverr"])
        self.assertEqual(calls, [("stop", "flaresolverr"), ("rm", "-f", "flaresolverr")])
        calls.clear()
        run.stack_down(lambda *a: calls.append(a) or 0, [])
        self.assertEqual(calls, [])

    def test_no_blanket_down_anywhere(self):
        for rel in ("run.py", "gui/engine.py"):
            text = read(rel)
            self.assertNotIn('"down"', text, rel)
            self.assertNotIn("remove-orphans", text, rel)

    def test_run_main_leaves_a_container_that_was_already_running_alone(self):
        rc, calls, out = self.run_main(already={"donghua-gluetun"})
        self.assertEqual(rc, 0, out)
        self.assertNotIn("down", [c[0] for c in calls])
        self.assertIn(("up", "-d", "--wait", "--wait-timeout", run.VPN_HEALTHY_TIMEOUT, "gluetun"), calls)
        self.assertEqual([c for c in calls if c[0] in ("stop", "rm")], [])

    def test_run_main_stops_and_removes_only_what_it_started(self):
        rc, calls, out = self.run_main(already=set())
        self.assertEqual(rc, 0, out)
        self.assertNotIn("down", [c[0] for c in calls])
        self.assertEqual([c for c in calls if c[0] in ("stop", "rm")], [("stop", "gluetun"), ("rm", "-f", "gluetun")])

    def run_main(self, already):
        """run.main --dry-run with a fake compose / worker. -> (exit code, compose calls, output lines)."""
        cache = os.path.join(self.d, "cache")
        self.write(".env", "")
        self.write("settings.ini", "[network]\nvpn = gluetun\nflaresolverr = off\n\n[source:show]\nsource = animexin\n"
                                   "animexin_url = https://example-site/show/\nseries = Show\n")
        calls, out = [], []

        def fake_compose(*a, env=None, quiet=False):
            calls.append(a)
            return 0

        def fake_worker(env, cmd, kind, url, outp, *rest):
            import json
            os.makedirs(os.path.join(cache, "work"), exist_ok=True)
            with open(os.path.join(cache, "work", os.path.basename(outp)), "w", encoding="utf-8") as fh:
                json.dump({"heading": "H", "posts": [], "requests": 1, "blocked": ""}, fh)
            return 0
        keep = {k: getattr(run, k) for k in RUN_GLOBALS}
        try:
            run.HERE, run.CACHE, run.WORK, run.SUBCHECK = self.d, cache, os.path.join(cache, "work"), os.path.join(cache, "subcheck")
            run.say = lambda m="": out.append(str(m))
            run.worker = fake_worker
            argv = ["run.py", "--settings", os.path.join(self.d, "settings.ini"), "--dry-run", "--source", "show"]
            with mock.patch.object(sys, "argv", argv), mock.patch.object(run, "compose", fake_compose), \
                    mock.patch.object(run, "running_now", lambda names: set(already)), \
                    mock.patch.object(run, "host_real_ip", lambda: "198.51.100.7"), \
                    mock.patch.object(run, "read_env_value", lambda name: ""), contextlib.redirect_stdout(io.StringIO()):
                rc = run.main()
        finally:
            for k, v in keep.items():
                setattr(run, k, v)
        return rc, calls, out

    def write(self, name, text):
        with open(os.path.join(self.d, name), "w", encoding="utf-8") as f:
            f.write(text)


class EngineModes(Tmp):
    def engine(self, network, **cfg):
        from gui.engine import Engine
        self.keep = {k: getattr(run, k) for k in RUN_GLOBALS}
        self.addCleanup(lambda: [setattr(run, k, v) for k, v in self.keep.items()])
        self.write("settings.ini", "[network]\n" + network)
        eng = Engine(self.d)
        eng.load_config()
        eng.calls = []
        eng._compose = lambda *a: eng.calls.append(a) or 0

        def fake_worker(env, *a, **k):
            eng.calls.append(("worker",) + a)
            eng.leak_ok = True
            return 0
        eng._worker = fake_worker
        return eng

    def write(self, name, text):
        with open(os.path.join(self.d, name), "w", encoding="utf-8") as f:
            f.write(text)

    def test_none_mode_has_no_vpn_step_and_no_leak_check(self):
        eng = self.engine("vpn = none\nflaresolverr = off\n")
        self.assertEqual(eng.vpn_mode, "none")
        with mock.patch.object(run, "host_real_ip", side_effect=AssertionError("no real-IP lookup in none mode")), \
                mock.patch.object(run, "running_now", side_effect=AssertionError("nothing to inspect")):
            eng._prepare_env()
            eng.bring_up_vpn()
        self.assertEqual(eng.env["REAL_IP"], "")
        self.assertEqual(eng.env["DONGHUA_VPN_MODE"], "none")
        self.assertEqual(eng.calls, [("build", "--quiet", "downloader")])
        self.assertIsNone(eng.leak_ok)
        self.assertFalse(eng.vpn_probe())
        from gui import model
        self.assertIn("direct connection", model.vpn_text("none", False, None, mode="none"))

    def test_gluetun_auto_matches_the_old_sequence_and_stops_only_its_own(self):
        eng = self.engine("flaresolverr = auto\n")
        self.assertEqual(eng.vpn_mode, "gluetun")
        with mock.patch.object(run, "host_real_ip", lambda: "198.51.100.7"), \
                mock.patch.object(run, "running_now", lambda names: {"donghua-gluetun"}):
            eng._prepare_env()
            eng.bring_up_vpn()
        self.assertEqual(eng.env["REAL_IP"], "198.51.100.7")
        self.assertEqual(eng.calls[0], ("build", "--quiet", "downloader"))
        self.assertEqual(eng.calls[1][-2:], ("gluetun", "flaresolverr"))
        self.assertEqual(eng.calls[2], ("worker", "leak-check"))
        self.assertEqual(eng.started_services, ["flaresolverr"])        # Gluetun was already running: not ours
        eng.calls.clear()
        eng.shutdown()
        self.assertEqual(eng.calls, [("stop", "flaresolverr"), ("rm", "-f", "flaresolverr")])
        eng.calls.clear()
        eng.shutdown()
        self.assertEqual(eng.calls, [])

    def test_external_joins_the_named_container_and_still_checks_for_leaks(self):
        eng = self.engine("vpn = external\nvpn_container = wg-vpn\nflaresolverr = off\n")
        self.assertEqual((eng.vpn_mode, eng.provider), ("external", "external container"))
        with mock.patch.object(run, "host_real_ip", lambda: "198.51.100.7"):
            eng._prepare_env()
            eng.bring_up_vpn()
        self.assertEqual(eng.env["VPN_CONTAINER"], "wg-vpn")
        self.assertEqual([c[0] for c in eng.calls], ["build", "worker"])
        self.assertEqual(eng.run.COMPOSE, netmode.compose_command(eng.home, "external", "off"))


# ------------------------------------------------------------------ example files and repo hygiene
class PublicFiles(Tmp):
    def test_example_settings_parse_with_the_loader_and_carry_the_code_defaults(self):
        p = os.path.join(self.d, "settings.ini")
        shutil.copyfile(EXAMPLE, p)
        s = settings_mod.load(p, discovered="")
        self.assertEqual((s.request_delay, s.max_page_requests, s.max_minutes, s.site_max_minutes),
                         (1.5, 40, 35, 70))
        self.assertEqual((s.max_parallel_sources, s.max_parallel_downloads, s.probe_cache_days), (4, 2, 7.0))
        self.assertEqual((s.vpn, s.vpn_set, s.flaresolverr, s.sources), ("gluetun", False, "auto", []))
        self.assertEqual((s.min_minutes, s.height, s.subs_preference), (8, 1080, "any"))

    def test_example_first_line_and_every_key(self):
        text = read("settings.example.ini")
        self.assertEqual(text.splitlines()[0],
                         "; donghua-dl settings - copy to settings.ini. Hover a setting in the app for help.")
        for key in settings_mod.SECTION_OF:
            if key == "max_page_requests":
                continue                                    # legacy alias of request_budget
            self.assertRegex(text, rf"(?m)^;? ?{key} ?=", key)
        for sec in ("[general]", "[quality]", "[subtitles]", "[mirrors]", "[network]"):
            self.assertIn(sec, text)

    def test_example_source_block_parses_once_uncommented(self):
        text = read("settings.example.ini")
        head, _, block = text.partition("; [source:jade-dynasty]")
        block = "[source:jade-dynasty]" + "".join(ln[2:] if ln.startswith("; ") else ln for ln in block.splitlines(True))
        s = settings_mod.load(self.write("s.ini", head + "\n" + block), discovered="")
        self.assertEqual([x.kind for x in s.sources], list(settings_mod.KINDS))
        self.assertTrue(all(x.playlist_url.startswith("https://example-site/") for x in s.sources))
        self.assertEqual(s.sources[0].series, "Jade Dynasty")

    def test_no_em_dash_no_settings_md_no_old_wording_in_public_files(self):
        for rel in ("settings.example.ini", "README.md", "docker-compose.yml", "setup_env.py", "run.py",
                    "compose/vpn.yml", "compose/flaresolverr.yml", "compose/vpn-flaresolverr.yml", "compose/external.yml",
                    "donghua/netmode.py"):
            text = read(rel)
            self.assertNotIn(chr(0x2014), text, rel)
            self.assertNotIn("SETTINGS.md", text, rel)
            self.assertNotIn("mas" + "ter", text.lower(), rel)
        readme = read("README.md")
        self.assertNotIn("run_download", readme)
        self.assertNotIn("run_gui.cmd", readme)

    def test_gitignore_has_the_private_files_and_not_the_examples(self):
        lines = read(".gitignore").splitlines()
        for want in (".env", "settings.ini", "*.bak-*", "*.bak", "gui_prefs.json", "run_*.cmd", "HANDOFF.md*",
                     "PROJECT_MAP.md", "docs/SETTINGS.md", "app_settings.json", "staging/", "dist/", "build/",
                     "_backup/", "cache/", "cookies.txt", "*.conf"):
            self.assertIn(want, lines)
        self.assertEqual(len(lines), len(set(lines)))
        self.assertNotIn("*.example.ini", lines)
        self.assertFalse([ln for ln in lines if ln.startswith(".env") and ln != ".env" and not ln.endswith(".tmp") and ln not in (".env.*", "!.env.example")])


# ------------------------------------------------------------------ setup_env
WG_CONF = """[Interface]
PrivateKey = KEY-PRIVATE
Address = 203.0.113.2/32, fd00::2/128
MTU = 1320

[Peer]
PresharedKey = KEY-PRESHARED
"""


class SetupEnv(Tmp):
    def run_setup(self, argv=(), answers=(), interactive=True, settings=None):
        env_path, set_path = os.path.join(self.d, ".env"), os.path.join(self.d, "settings.ini")
        if settings is not None:
            with open(set_path, "w", encoding="utf-8", newline="") as f:
                f.write(settings)
        asked, it = [], iter(answers)

        def ask(prompt):
            asked.append(prompt)
            return next(it)
        with mock.patch.object(setup_env, "ENV_PATH", env_path), mock.patch.object(setup_env, "SETTINGS_PATH", set_path), \
                mock.patch.object(setup_env, "EXAMPLE_PATH", EXAMPLE), mock.patch.object(setup_env, "DEFAULT_CONF", ""), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            rc = setup_env.main(list(argv), ask=ask, interactive=interactive)
        def slurp(path):
            if not os.path.isfile(path):
                return None
            with open(path, encoding="utf-8") as f:
                return f.read()
        env, sett = slurp(env_path), slurp(set_path)
        return rc, asked, env, sett, out.getvalue()

    def conf(self):
        p = os.path.join(self.d, "wg.conf")
        with open(p, "w", encoding="utf-8") as f:
            f.write(WG_CONF)
        return p

    def test_none_asks_once_writes_vpn_and_no_vpn_values(self):
        rc, asked, env, sett, _ = self.run_setup(answers=["none"])
        self.assertEqual(rc, 0)
        self.assertEqual(len(asked), 1)
        self.assertIn("vpn = none", sett)
        self.assertIn("flaresolverr = auto", sett)               # created from the example
        self.assertNotIn("WIREGUARD", env)
        self.assertNotIn("SERVER_", env)
        self.assertIn("SONARR_API_KEY=", env)

    def test_external_asks_for_the_container_only(self):
        rc, asked, env, sett, _ = self.run_setup(answers=["external", "wg-vpn"])
        self.assertEqual((rc, len(asked)), (0, 2))
        self.assertIn("vpn = external", sett)
        self.assertRegex(sett, r"(?m)^vpn_container = wg-vpn")
        self.assertNotIn("WIREGUARD", env)

    def test_gluetun_with_a_conf_argument_keeps_the_old_non_interactive_flags(self):
        rc, asked, env, sett, _ = self.run_setup(argv=[self.conf(), "--country", "Germany"], interactive=False)
        self.assertEqual((rc, asked), (0, []))
        self.assertIn("vpn = gluetun", sett)
        self.assertIn("WIREGUARD_PRIVATE_KEY=KEY-PRIVATE", env)
        self.assertIn("WIREGUARD_ADDRESSES=203.0.113.2/32", env)
        self.assertNotIn("fd00", env)
        self.assertIn("SERVER_COUNTRIES=Germany", env)

    def test_gluetun_choice_asks_vpn_then_the_conf_path(self):
        rc, asked, env, sett, _ = self.run_setup(answers=["gluetun", self.conf()])
        self.assertEqual((rc, len(asked)), (0, 2))
        self.assertIn("WIREGUARD_PRESHARED_KEY=KEY-PRESHARED", env)

    def test_a_settings_ini_that_already_has_vpn_is_not_asked_or_rewritten(self):
        text = "[network]\nvpn = none ; mine\nrequest_delay = 2\n"
        rc, asked, env, sett, _ = self.run_setup(settings=text)
        self.assertEqual((rc, asked), (0, []))
        self.assertEqual(sett, text)
        self.assertNotIn("WIREGUARD", env)

    def test_no_terminal_and_no_conf_defaults_to_gluetun_and_reports_the_missing_conf(self):
        rc, asked, env, sett, out = self.run_setup(interactive=False, settings="[network]\nrequest_delay = 2\n")
        self.assertEqual((rc, asked), (1, []))
        self.assertIn("WireGuard config not found", out)
        self.assertIn("vpn = gluetun", sett)
        self.assertIsNone(env)

    def test_existing_private_values_survive_a_rewrite(self):
        with open(os.path.join(self.d, ".env"), "w", encoding="utf-8") as f:
            f.write("SONARR_API_KEY=abc\nSONARR_URL=http://192.0.2.1:8989\nTMDB_READ_TOKEN=tok\nOTHER=1\n")
        rc, asked, env, sett, _ = self.run_setup(answers=["none"])
        self.assertIn("SONARR_API_KEY=abc", env)
        self.assertIn("SONARR_URL=http://192.0.2.1:8989", env)
        self.assertIn("TMDB_READ_TOKEN=tok", env)
        self.assertNotIn("OTHER", env)


if __name__ == "__main__":
    unittest.main()
