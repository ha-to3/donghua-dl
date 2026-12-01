"""v7.12: Settings storage (.env writer, app_settings.json) and "Import staged now" against a fake Sonarr.
A local stub HTTP server plays Sonarr + the NAS (its filesystem view is a folder on disk); no real network, Sonarr or NAS."""
import configparser
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from donghua import appsettings, envfile, importer  # noqa: E402
from donghua.sonarr import Sonarr, SonarrError  # noqa: E402
from gui.engine import Engine, EngineError  # noqa: E402

SECRET = "SECRET-key-0123456789abcdef"
SPATH = "/data/imp"                      # the import folder as Sonarr sees it


class FakeSonarr:
    """State + request log. `accept` = set of (season, episode) the fake imports; the rest are rejected."""

    def __init__(self, pc_dir):
        self.pc_dir = pc_dir
        self.requests = []
        self.accept = {(3, 1), (3, 2)}
        self.has_file = {}
        self.history = []
        self.polls = 0
        self.msg = ""
        self.mode = None
        self.last_body = None
        self.sees_folder = True
        self.cid = 41

    def pc(self, spath):
        return os.path.join(self.pc_dir, *spath[len(SPATH):].strip("/").split("/")) if spath.startswith(SPATH) else None


def make_handler(fs: FakeSonarr):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, obj, code=200):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _record(self, body=None):
            fs.requests.append((self.command, self.path, self.headers.get("X-Api-Key"), body))

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            self._record()
            if self.headers.get("X-Api-Key") != SECRET:
                return self._send({}, 401)
            if u.path == "/api/v3/system/status":
                return self._send({"version": "4.0.9.2244"})
            if u.path == "/api/v3/rootfolder":
                return self._send([{"path": "/data"}, {"path": "/tv"}])
            if u.path == "/api/v3/filesystem":
                p = q.get("path", "")
                local = fs.pc(p.rstrip("/")) if fs.sees_folder else None
                if p == "/data":
                    return self._send({"parent": "/", "directories": [{"name": "imp", "path": SPATH}], "files": []})
                if not fs.sees_folder:
                    return self._send({"parent": None, "directories": [], "files": []})
                if not local or not os.path.isdir(local):
                    return self._send({"message": "nope"}, 404)
                files = [{"name": n, "path": p + "/" + n} for n in os.listdir(local) if os.path.isfile(os.path.join(local, n))]
                dirs = [{"name": n, "path": p + "/" + n} for n in os.listdir(local) if os.path.isdir(os.path.join(local, n))]
                return self._send({"parent": "/data", "directories": dirs, "files": files if q.get("includeFiles") == "true" else []})
            if u.path == "/api/v3/series":
                return self._send([{"id": 5, "title": "Jade Dynasty"}])
            if u.path == "/api/v3/episode":
                return self._send([{"id": 100 + e, "seasonNumber": 3, "episodeNumber": e, "hasFile": fs.has_file.get(e, False)}
                                   for e in (1, 2, 3)])
            if u.path == "/api/v3/history/series":
                return self._send(list(fs.history))
            m = re.match(r"/api/v3/command/(\d+)$", u.path)
            if m:
                fs.polls += 1
                return self._send({"id": int(m.group(1)), "status": "started" if fs.polls < 2 else "completed",
                                   "message": fs.msg})
            return self._send({}, 404)

        def _body_write(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            self._record(body)
            return body

        def do_POST(self):
            body = self._body_write()
            if self.path != "/api/v3/command":
                return self._send({}, 405)
            fs.last_body, fs.mode = body, body.get("importMode")
            folder = fs.pc(body["path"])
            for name in sorted(os.listdir(folder)):
                m = re.search(r"S(\d+)E(\d+)", name)
                if not m or not name.endswith(".mkv"):
                    continue
                s, e = int(m.group(1)), int(m.group(2))
                if (s, e) in fs.accept:
                    fs.has_file[e] = True
                    fs.history.append({"id": 900 + e, "episodeId": 100 + e, "eventType": "downloadFolderImported"})
                    if fs.mode == "Move":
                        os.remove(os.path.join(folder, name))
            self._send({"id": fs.cid, "status": "queued"}, 201)

        def do_PUT(self):
            self._body_write()
            self._send({}, 405)

        def do_DELETE(self):
            self._record()
            self._send({}, 405)
    return H


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.tmp.name
        self.home = os.path.join(t, "home")
        self.staging = os.path.join(t, "staging")
        self.nas = os.path.join(t, "nas")
        for d in (self.home, os.path.join(self.home, "cache"), self.staging, self.nas):
            os.makedirs(d)
        self.fs = FakeSonarr(self.nas)
        self.srv = HTTPServer(("127.0.0.1", 0), make_handler(self.fs))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.sonarr = Sonarr(self.url, SECRET, timeout=5)

    def stage(self, episodes=(1, 2), subs=True):
        d = os.path.join(self.staging, "Jade Dynasty", "Season 03")
        os.makedirs(d, exist_ok=True)
        hist = {"episodes": {}, "videos": {}}
        for e in episodes:
            base = f"Jade Dynasty - S03E{e:02d} - TBA WEBDL-1080p"
            open(os.path.join(d, base + ".mkv"), "wb").write(b"v" * 1000 + bytes([e]))
            if subs:
                open(os.path.join(d, base + ".en.srt"), "w").write("1\n")
            hist["episodes"][f"jade dynasty|S03E{e:02d}"] = {"video_id": f"v{e}", "subs": "soft",
                                                              "path": f"/staging/Jade Dynasty/Season 03/{base}.mkv"}
        open(os.path.join(d, "Jade Dynasty - S03E09 - TBA WEBDL-1080p.mkv.part"), "wb").write(b"half")
        json.dump(hist, open(os.path.join(self.home, "cache", "history.json"), "w"))
        return d

    def items(self):
        return importer.staged_episodes(os.path.join(self.home, "cache", "history.json"), self.staging)

    def run_import(self, mode="Move", items=None):
        return importer.run_import(self.sonarr, items if items is not None else self.items(), self.nas, SPATH, mode,
                                   sleep=lambda s: None)

    def writes(self):
        return [r for r in self.fs.requests if r[0] != "GET"]


class EnvWriter(unittest.TestCase):
    def test_preserves_lines_endings_and_updates(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, ".env")
            raw = b"# comment\r\nA=1\r\n\r\nSONARR_API_KEY=old\nKEEP=x   # not a comment\r\nTMDB_READ_TOKEN=\r\nLAST=z"
            open(p, "wb").write(raw)
            keys = envfile.update_env(p, {"SONARR_API_KEY": "new1", "TMDB_READ_TOKEN": "tok", "SONARR_URL": "http://h:8989",
                                          "EMPTY": "  ", "NONE": None})
            out = open(p, "rb").read()
            self.assertEqual(keys, ["SONARR_API_KEY", "SONARR_URL", "TMDB_READ_TOKEN"])
            self.assertEqual(out, b"# comment\r\nA=1\r\n\r\nSONARR_API_KEY=new1\nKEEP=x   # not a comment\r\n"
                                  b"TMDB_READ_TOKEN=tok\r\nLAST=z\r\nSONARR_URL=http://h:8989\r\n")
            self.assertNotIn(b"EMPTY", out)

    def test_blank_keeps_file_untouched_and_creates_when_missing(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, ".env")
            self.assertEqual(envfile.update_env(p, {"A": ""}), [])
            self.assertFalse(os.path.exists(p))
            envfile.update_env(p, {"A": "1"})
            self.assertEqual(open(p, "rb").read(), b"A=1\n")
            before = open(p, "rb").read()
            envfile.update_env(p, {"A": ""})
            self.assertEqual(open(p, "rb").read(), before)

    def test_atomic_replace_leaves_no_temp_and_failure_keeps_original(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, ".env")
            open(p, "wb").write(b"A=1\n")
            from unittest import mock
            with mock.patch("os.replace", side_effect=OSError("boom " + SECRET)):
                with self.assertRaises(envfile.EnvError) as cm:
                    envfile.update_env(p, {"B": SECRET})
            self.assertNotIn(SECRET, str(cm.exception))
            self.assertEqual(open(p, "rb").read(), b"A=1\n")
            self.assertEqual(os.listdir(t), [".env"])
            with mock.patch("os.replace", wraps=os.replace) as rp:
                envfile.update_env(p, {"B": "2"})
                self.assertEqual(rp.call_count, 1)

    def test_bad_values_never_echoed(self):
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(envfile.EnvError) as cm:
                envfile.update_env(os.path.join(t, ".env"), {"K": "a\nb" + SECRET})
            self.assertNotIn(SECRET, str(cm.exception))

    def test_secret_never_logged_by_engine_save(self):
        with tempfile.TemporaryDirectory() as t:
            e = Engine(home=t)
            logs = []
            e.log = logs.append
            self.assertEqual(e.save_settings({"import_mode": "Move"}, "http://h:1", SECRET, "t" * 40), [])
            self.assertEqual(logs, [])
            snap = e.settings_snapshot()
            self.assertTrue(snap["sonarr_key_set"] and snap["tmdb_set"])
            self.assertNotIn(SECRET, json.dumps(snap))
            self.assertNotIn(SECRET, open(os.path.join(t, "app_settings.json")).read())
            self.assertIn("TMDB_READ_TOKEN=", open(os.path.join(t, ".env")).read())
            e.save_settings({"import_mode": "Move"}, "", "", "a" * 32)
            self.assertIn("TMDB_API_KEY=", open(os.path.join(t, ".env")).read())
            self.assertIn(SECRET, open(os.path.join(t, ".env")).read())       # blank key kept the stored one


class AppSettings(unittest.TestCase):
    def test_overrides_settings_ini_staging_and_ini_untouched(self):
        with tempfile.TemporaryDirectory() as t:
            ini = os.path.join(t, "settings.ini")
            open(ini, "w").write("[general]\nstaging_dir = from_ini\nsonarr_url =\n")
            before = open(ini, "rb").read()
            os.makedirs(os.path.join(t, "cache"))
            new = os.path.join(t, "newstage")
            os.makedirs(new)
            e = Engine(home=t)
            e.load_config()
            self.assertTrue(e.staging.endswith("from_ini"))
            open(os.path.join(t, ".env"), "w").write("DONGHUA_STAGING_DIR=from_env\n")
            e.load_config()
            self.assertTrue(e.staging.endswith("from_env"))
            self.assertEqual(e.save_settings({"staging_dir": new, "import_mode": "Copy"}), [])
            e.load_config()
            self.assertEqual(e.staging, os.path.normpath(new))
            self.assertEqual(appsettings.load(t)["import_mode"], "Copy")
            self.assertEqual(open(ini, "rb").read(), before)

    def test_validation_and_old_staged_files_untouched(self):
        with tempfile.TemporaryDirectory() as t:
            old = os.path.join(t, "old")
            os.makedirs(old)
            open(os.path.join(old, "keep.mkv"), "w").write("x")
            e = Engine(home=t)
            errs = e.save_settings({"staging_dir": os.path.join(t, "missing"), "import_pc_dir": os.path.join(t, "nope")},
                                   "ftp://x")
            self.assertEqual(len(errs), 3)
            self.assertFalse(os.path.exists(os.path.join(t, "app_settings.json")))
            self.assertEqual(os.listdir(old), ["keep.mkv"])
            self.assertEqual(appsettings.check_url("http://nas:8989"), "")

    def test_gitignored(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.assertIn("app_settings.json", open(os.path.join(root, ".gitignore")).read())


class SonarrWrites(Env):
    def test_status_browse_and_only_one_write_kind_allowed(self):
        e = Engine(home=self.home)
        e.save_settings({"import_mode": "Move"}, self.url, SECRET)
        self.assertEqual(e.test_sonarr(), "OK - Sonarr 4.0.9.2244")
        self.assertEqual([d["path"] for d in e.sonarr_browse()["dirs"]], ["/data", "/tv"])
        self.assertEqual(e.sonarr_browse("/data")["dirs"][0]["path"], SPATH)
        for bad in (lambda: self.sonarr._call("PUT", "/api/v3/series", body={}),
                    lambda: self.sonarr._call("DELETE", "/api/v3/series/1"),
                    lambda: self.sonarr._call("POST", "/api/v3/series", body={"name": "DownloadedEpisodesScan"}),
                    lambda: self.sonarr._call("POST", "/api/v3/command", body={"name": "RescanSeries", "importMode": "Move"}),
                    lambda: self.sonarr.scan_import("/data/imp", "Hardlink")):
            with self.assertRaises(SonarrError):
                bad()
        self.assertEqual(self.writes(), [])

    def test_wrong_key_error_has_no_secret(self):
        with self.assertRaises(EngineError) as cm:
            Engine(home=self.home).test_sonarr(self.url, "WRONG")
        self.assertIn("401", str(cm.exception))
        self.assertNotIn("WRONG", str(cm.exception))

    def test_marker_ok_and_removed(self):
        ok, text = importer.test_import_folder(self.sonarr, self.nas, SPATH, sleep=lambda s: None)
        self.assertTrue(ok, text)
        self.assertEqual(os.listdir(self.nas), [])
        self.assertEqual(self.writes(), [])

    def test_marker_fail_message_and_removed(self):
        self.fs.sees_folder = False
        ok, text = importer.test_import_folder(self.sonarr, self.nas, SPATH, sleep=lambda s: None)
        self.assertFalse(ok)
        self.assertIn("can't see this folder", text)
        self.assertEqual(os.listdir(self.nas), [])


class ImportFlow(Env):
    def test_staged_list_skips_partial_and_finds_sidecars(self):
        self.stage()
        its = self.items()
        self.assertEqual([i.se for i in its], ["S03E01", "S03E02"])
        self.assertTrue(all(len(i.sidecars) == 1 for i in its))

    def test_move_imports_deletes_local_and_posts_exact_command(self):
        d = self.stage()
        res = self.run_import("Move")
        self.assertEqual(importer.summary(res), (2, 0, 0))
        self.assertEqual(self.fs.last_body, {"name": "DownloadedEpisodesScan", "path": "/data/imp/Jade Dynasty",
                                             "importMode": "Move"})
        posts = [r for r in self.writes()]
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0][:2], ("POST", "/api/v3/command"))
        self.assertEqual({m for m, *_ in self.fs.requests}, {"GET", "POST"})       # never PUT / DELETE
        left = os.listdir(d)
        self.assertEqual(left, ["Jade Dynasty - S03E09 - TBA WEBDL-1080p.mkv.part"])   # video + srt gone, partial untouched
        self.assertTrue(all(r.deleted_local for r in res))
        self.assertGreaterEqual(self.fs.polls, 2)           # polled until completed
        # sidecar was copied next to the video before Sonarr's Move
        self.assertTrue(os.path.isfile(os.path.join(self.nas, "Jade Dynasty", "Jade Dynasty - S03E01 - TBA WEBDL-1080p.en.srt")))

    def test_copy_mode_never_deletes(self):
        d = self.stage()
        res = self.run_import("Copy")
        self.assertEqual(importer.summary(res), (2, 0, 0))
        self.assertEqual(self.fs.last_body["importMode"], "Copy")
        self.assertEqual(len([f for f in os.listdir(d) if not f.endswith(".part")]), 4)
        self.assertFalse(any(r.deleted_local for r in res))

    def test_rejected_and_unknown_deleted_once_nas_verified(self):
        # v7.13 (rule 2026-11-30): was ..._keep_local. Rejected episodes whose NAS copy verified are now
        # deleted locally too; the NAS copy stays in the import folder for the user to handle in Sonarr.
        d = self.stage((1, 2, 3))
        self.fs.accept = {(3, 1)}
        self.fs.msg = "Not a quality upgrade"
        res = self.run_import("Move")
        self.assertEqual(importer.summary(res), (1, 2, 0))
        rej = [r for r in res if r.status == importer.REJECTED]
        self.assertTrue(all(r.reason for r in rej))
        names = os.listdir(d)
        self.assertNotIn("Jade Dynasty - S03E02 - TBA WEBDL-1080p.mkv", names)
        self.assertNotIn("Jade Dynasty - S03E03 - TBA WEBDL-1080p.mkv", names)
        self.assertNotIn("Jade Dynasty - S03E01 - TBA WEBDL-1080p.mkv", names)
        self.assertTrue(os.path.isfile(os.path.join(self.nas, "Jade Dynasty", "Jade Dynasty - S03E02 - TBA WEBDL-1080p.mkv")))
        self.assertEqual(importer.left_on_nas(res), ["Jade Dynasty S03E02", "Jade Dynasty S03E03"])

    def test_unknown_reason_default_text(self):
        self.stage((1,))
        self.fs.accept = set()
        res = self.run_import("Move")
        self.assertEqual(res[0].reason, importer.NOT_IMPORTED)
        self.assertEqual(len(self.items()), 0)          # v7.13: verified on the NAS -> deleted locally

    def test_timeout_deletes_once_nas_verified(self):
        # v7.13: a poll timeout no longer protects the local copy once its NAS copy verified (deleted after the poll)
        self.stage((1,))
        self.fs.polls = -10_000                      # never completes
        self.fs.accept = set()
        res = importer.run_import(self.sonarr, self.items(), self.nas, SPATH, "Move", timeout=0, sleep=lambda s: None)
        self.assertEqual(res[0].status, importer.REJECTED)
        self.assertEqual(len(self.items()), 0)
        self.assertTrue(res[0].deleted_local and res[0].on_nas_not_imported)

    def test_existing_nas_file_is_skipped_not_overwritten(self):
        self.stage((1, 2))
        dest = os.path.join(self.nas, "Jade Dynasty")
        os.makedirs(dest)
        p = os.path.join(dest, "Jade Dynasty - S03E01 - TBA WEBDL-1080p.mkv")
        open(p, "wb").write(b"OLD")
        res = self.run_import("Move")
        self.assertEqual(importer.summary(res), (1, 0, 1))
        self.assertEqual(open(p, "rb").read(), b"OLD") if os.path.exists(p) else None
        self.assertEqual(len(self.items()), 1 + 0)        # E01 still local (skipped), E02 imported and removed
        self.assertEqual(self.items()[0].se, "S03E01")

    def test_series_missing_in_sonarr_is_skipped(self):
        d = os.path.join(self.staging, "Other Show", "Season 01")
        os.makedirs(d)
        open(os.path.join(d, "Other Show - S01E01 - TBA WEBDL-1080p.mkv"), "wb").write(b"x")
        json.dump({"episodes": {"other show|S01E01": {"video_id": "x", "path": "/staging/Other Show/Season 01/Other Show - S01E01 - TBA WEBDL-1080p.mkv"}}},
                  open(os.path.join(self.home, "cache", "history.json"), "w"))
        res = self.run_import("Move")
        self.assertEqual(res[0].status, importer.SKIPPED)
        self.assertEqual(self.writes(), [])
        self.assertEqual(len(self.items()), 1)


class CopyStep(unittest.TestCase):
    def test_temp_name_then_rename_and_partial_never_visible(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "a.mkv")
            open(src, "wb").write(b"x" * 5000)
            dest = os.path.join(t, "out")
            seen = []
            real = importer.shutil.copyfile

            def spy(a, b):
                real(a, b)
                seen.append((os.path.basename(b), os.listdir(dest)))
            with mock.patch.object(importer.shutil, "copyfile", spy):
                self.assertEqual(importer.copy_no_overwrite(src, dest), "copied")
            self.assertTrue(seen[0][0].startswith(".donghua-"))
            self.assertNotIn("a.mkv", seen[0][1])               # final name did not exist during the copy
            self.assertEqual(os.listdir(dest), ["a.mkv"])
            self.assertEqual(importer.copy_no_overwrite(src, dest), "exists")

    def test_size_mismatch_leaves_nothing(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "a.mkv")
            open(src, "wb").write(b"x" * 100)
            dest = os.path.join(t, "out")

            def short(a, b):
                open(b, "wb").write(b"x")
            with mock.patch.object(importer.shutil, "copyfile", short):
                with self.assertRaises(OSError):
                    importer.copy_no_overwrite(src, dest)
            self.assertEqual(os.listdir(dest), [])


class Blocker(unittest.TestCase):
    def test_blocker_text_until_settings_filled(self):
        with tempfile.TemporaryDirectory() as t:
            e = Engine(home=t)
            self.assertIn("Sonarr API key", e.import_blocker())
            e.save_settings({"import_pc_dir": t, "import_sonarr_dir": "/data/x", "import_mode": "Move"},
                            "http://h:8989", SECRET)
            self.assertEqual(e.import_blocker(), "")


if __name__ == "__main__":
    unittest.main()
