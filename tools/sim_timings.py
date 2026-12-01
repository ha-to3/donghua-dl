"""v7.16 SIMULATED scan timings (not live): the real Engine.scan with tests/sim_worker.SimWorker, no docker/network.

4 sources x 25 episodes (one English mirror each, spread over ok.ru / dailymotion / rumble), every probe sleeps 3 s.
"before" = v7.15 behaviour on this code: max_parallel_sources = 1, fresh (no cache), no Sonarr ownership known.
Usage: python tools/sim_timings.py [probe_seconds] > report.json"""
import json
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.sim_worker import KINDS, FakeSonarr, SimWorker, settings_text, sim_scan  # noqa: E402
from tests.test_v72 import write  # noqa: E402

PROBE_S = float(sys.argv[1]) if len(sys.argv) > 1 else 3.0
N = 25


class HalfOwned(FakeSonarr):
    n = N
    owned = set(range(1, 13))           # 12 of 25 episodes already in Sonarr


class Unknown(FakeSonarr):
    n = N
    down = True                         # before: v7.15 did not read Sonarr episode files


def one(label, parallel, fresh, sonarr, keep_cache=None):
    d = keep_cache or tempfile.mkdtemp()
    write(d, "settings.ini", settings_text(kinds=KINDS, parallel=parallel, sonarr_url="http://fake"))
    work = os.path.join(d, "cache", "work")
    os.makedirs(work, exist_ok=True)
    sim = SimWorker(work, n_eps=N, probe_s=PROBE_S)
    t = time.monotonic()
    res, _ = sim_scan(d, sim, fresh=fresh, sonarr=sonarr, kinds=KINDS)
    wall = time.monotonic() - t
    row = {"case": label, "wall_s": round(wall, 1), "probes": len(sim.probed),
           "pages": sum(sim.page_urls.values()), "rows": len(res.items)}
    print(json.dumps(row), flush=True)
    return d, row


def main():
    rows = []
    d, r = one("before: first scan (serial, no cache)", 1, True, Unknown)
    rows.append(r)
    shutil.rmtree(d, True)
    d, r = one("before: half-owned season (serial, no owned skip)", 1, True, Unknown)
    rows.append(r)
    shutil.rmtree(d, True)
    d, r = one("after: first scan (4 lanes, cold cache)", 4, False, Unknown)
    rows.append(r)
    _, r = one("after: warm-cache repeat scan", 4, False, Unknown, keep_cache=d)
    rows.append(r)
    shutil.rmtree(d, True)
    d, r = one("after: half-owned season (4 lanes, cold cache, 12/25 owned)", 4, False, HalfOwned)
    rows.append(r)
    shutil.rmtree(d, True)
    print("SIMULATED, NOT LIVE: probe stub %.1f s, %d sources x %d mirrors" % (PROBE_S, len(KINDS), N))


if __name__ == "__main__":
    main()
