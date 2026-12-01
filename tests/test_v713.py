"""v7.13 import hardening: staging / NAS containment, hostile names, Sonarr body whitelist, NAS read-back verify and
the Move rule (decision 2026-11-30): a local file is deleted once ITS OWN NAS copy verified, whatever Sonarr
did. Uses the local stub Sonarr of test_v712 (no real network, Sonarr or NAS)."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from donghua import importer  # noqa: E402
from donghua.sonarr import Sonarr, SonarrError  # noqa: E402
from tests.test_v712 import SECRET, SPATH, Env  # noqa: E402

E1 = "Jade Dynasty - S03E01 - TBA WEBDL-1080p"
E2 = "Jade Dynasty - S03E02 - TBA WEBDL-1080p"


def can_symlink():
    with tempfile.TemporaryDirectory() as t:
        try:
            os.symlink(os.path.join(t, "x"), os.path.join(t, "l"))
            return True
        except (OSError, NotImplementedError):
            return False


SYMLINKS = can_symlink()


def nas_temps(root):
    return [f for _d, _s, fs in os.walk(root) for f in fs if f.startswith(".donghua-")]


class Base(Env):
    def hist_path(self):
        return os.path.join(self.home, "cache", "history.json")

    def write_hist(self, episodes):
        json.dump({"episodes": episodes, "videos": {}}, open(self.hist_path(), "w"))

    def corrupt_on_rename(self, match, how):
        """Patch os.rename so the renamed NAS file whose name ends with `match` is damaged right after the rename."""
        real = os.rename

        def wrapper(a, b):
            real(a, b)
            if b.endswith(match):
                data = open(b, "rb").read()
                open(b, "wb").write(data[:-1] + bytes([data[-1] ^ 1]) if how == "hash" else data + b"X")
        return mock.patch("os.rename", side_effect=wrapper)

    def nas_dir(self):
        return os.path.join(self.nas, "Jade Dynasty")


class Containment(Base):
    def test_dotdot_history_path_outside_staging_is_skipped_with_log(self):
        outside = os.path.join(self.tmp.name, "outside")
        sib = os.path.join(self.tmp.name, "staging2")
        for d in (outside, sib):
            os.makedirs(d)
            open(os.path.join(d, "Jade Dynasty - S03E05 - x.mkv"), "wb").write(b"precious")
        self.write_hist({
            "jade dynasty|S03E05": {"path": "/staging/../outside/Jade Dynasty - S03E05 - x.mkv"},
            "jade dynasty|S03E06": {"path": "/staging/Jade Dynasty/../../staging2/Jade Dynasty - S03E05 - x.mkv"},
        })
        logs = []
        self.assertEqual(importer.staged_episodes(self.hist_path(), self.staging, log=logs.append), [])
        self.assertEqual(len(logs), 2)
        self.assertTrue(all("outside the staging folder" in t for t in logs))
        res = self.run_import("Move", items=[])
        self.assertEqual(res, [])
        self.assertTrue(os.path.isfile(os.path.join(outside, "Jade Dynasty - S03E05 - x.mkv")))
        self.assertEqual(self.fs.requests, [])

    def test_realpath_forms_of_staging_still_list(self):
        self.stage((1,))
        odd = os.path.join(self.staging, "Jade Dynasty", "..") + os.sep        # non-normalised but the same folder
        its = importer.staged_episodes(self.hist_path(), odd)
        self.assertEqual([i.se for i in its], ["S03E01"])
        self.assertEqual(len(its[0].sidecars), 1)

    def test_inside_helper(self):
        root = os.path.join(self.tmp.name, "staging")
        self.assertTrue(importer.inside(root, os.path.join(root, "a", "b.mkv")))
        self.assertFalse(importer.inside(root, root))
        self.assertFalse(importer.inside(root, root + "2" + os.sep + "x.mkv"))
        self.assertFalse(importer.inside(root, os.path.join(root, "..", "x.mkv")))
        self.assertFalse(importer.inside(root, "Z:/elsewhere/x.mkv" if os.name == "nt" else "/elsewhere/x.mkv"))

    def test_delete_guard_refuses_item_without_or_outside_root(self):
        d = self.stage((1,))
        it = self.items()[0]
        for root in ("", os.path.join(self.tmp.name, "other")):
            it.root = root
            r = importer.Result(it, nas={it.video: importer.VERIFIED})
            importer._delete_verified(r)
            self.assertEqual(r.deleted, [])
            self.assertIn(E1 + ".mkv", os.listdir(d))

    @unittest.skipUnless(SYMLINKS, "symlinks not available")
    def test_symlinked_season_dir_pointing_outside_is_skipped(self):
        outside = os.path.join(self.tmp.name, "outside")
        os.makedirs(outside)
        open(os.path.join(outside, E1 + ".mkv"), "wb").write(b"precious")
        os.makedirs(os.path.join(self.staging, "Jade Dynasty"))
        os.symlink(outside, os.path.join(self.staging, "Jade Dynasty", "Season 03"), target_is_directory=True)
        self.write_hist({"jade dynasty|S03E01": {"path": f"/staging/Jade Dynasty/Season 03/{E1}.mkv"}})
        logs = []
        self.assertEqual(importer.staged_episodes(self.hist_path(), self.staging, log=logs.append), [])
        self.assertEqual(len(logs), 1)

    @unittest.skipUnless(SYMLINKS, "symlinks not available")
    def test_sidecar_link_outside_is_skipped_and_never_deleted(self):
        d = self.stage((1,), subs=False)
        outside = os.path.join(self.tmp.name, "outside.srt")
        open(outside, "w").write("precious\n")
        os.symlink(outside, os.path.join(d, E1 + ".en.srt"))
        logs = []
        its = importer.staged_episodes(self.hist_path(), self.staging, log=logs.append)
        self.assertEqual(its[0].sidecars, [])
        self.assertTrue(any("subtitle" in t and "outside" in t for t in logs))
        self.run_import("Move", items=its)
        self.assertTrue(os.path.isfile(outside))
        self.assertTrue(os.path.islink(os.path.join(d, E1 + ".en.srt")))
        self.assertNotIn(E1 + ".en.srt", os.listdir(self.nas_dir()))

    @unittest.skipUnless(SYMLINKS, "symlinks not available")
    def test_nas_show_folder_link_outside_import_folder_is_refused(self):
        self.stage((1,))
        away = os.path.join(self.tmp.name, "away")
        os.makedirs(away)
        os.symlink(away, self.nas_dir(), target_is_directory=True)
        res = self.run_import("Move")
        self.assertEqual(res[0].status, importer.SKIPPED)
        self.assertIn("outside the NAS import folder", res[0].reason)
        self.assertEqual(os.listdir(away), [])
        self.assertEqual(self.writes(), [])
        self.assertEqual(len(self.items()), 1)


class HostileNames(Base):
    def test_bad_name_cases(self):
        for bad in ("", "  ", ".", "..", "/abs", "C:\\x", "C:", "a/b", "a\\b", "a:b", "a\x00b", "a\nb", "CON", "con",
                    "con.txt", "Nul.srt", "PRN", "AUX.mkv", "COM1", "com9.x", "LPT1", "LPT9.mkv", "CON .mkv", "x.",
                    None, 5):
            self.assertTrue(importer.bad_name(bad), repr(bad))
        for good in ("Jade Dynasty", "CONSOLE", "COM10", "a.b", "Mr. Wang", E1 + ".en.srt", "..hidden"):
            self.assertEqual(importer.bad_name(good), "", good)

    def test_hostile_series_folders_never_reach_sonarr_or_nas(self):
        vid = os.path.join(self.staging, "x - S03E01.mkv")
        open(vid, "wb").write(b"v")
        for folder in ("..", ".", "", "/abs", "C:\\abs", "a/b", "a\\b", "CON", "lpt3.txt", "a:b"):
            it = importer.Staged(folder, 3, 1, vid, [], "", self.staging)
            res = self.run_import("Move", items=[it])
            self.assertEqual(res[0].status, importer.SKIPPED, folder)
            self.assertIn("show folder refused", res[0].reason)
        self.assertEqual(self.fs.requests, [])                     # not even a series GET
        self.assertEqual(os.listdir(self.nas), [])
        self.assertEqual(os.listdir(self.tmp.name).count("x - S03E01.mkv"), 0)
        self.assertTrue(os.path.isfile(vid))

    def test_sonarr_title_dotdot_from_history_key(self):
        # a history key ".." with a file straight in staging used to give the NAS folder ".." (QA v7.12 finding 1)
        open(os.path.join(self.staging, "x - S03E01.mkv"), "wb").write(b"v")
        self.write_hist({"..|S03E01": {"path": "/staging/x - S03E01.mkv"}})
        its = self.items()
        self.assertEqual(its[0].series_folder, "..")
        with mock.patch.object(importer, "resolve_series", return_value={"id": 5, "title": ".."}) as rs:
            res = self.run_import("Move", items=its)
        rs.assert_not_called()
        self.assertEqual(res[0].status, importer.SKIPPED)
        self.assertEqual(self.writes(), [])
        self.assertEqual(sorted(os.listdir(self.tmp.name)), ["home", "nas", "staging"])
        self.assertTrue(os.path.isfile(os.path.join(self.staging, "x - S03E01.mkv")))

    def test_hostile_file_name_skips_episode_without_post(self):
        d = os.path.join(self.staging, "Jade Dynasty")
        os.makedirs(d)
        for name in ("CON.mkv", "lpt1.en.srt.mkv", "a:b.mkv"):    # refused before the file is touched
            vid = d + os.sep + name          # not os.path.join: on Windows "a:" would restart the path as a drive
            res = self.run_import("Move", items=[importer.Staged("Jade Dynasty", 3, 1, vid, [], "", self.staging)])
            self.assertEqual(res[0].status, importer.SKIPPED)
            self.assertIn("file name refused", res[0].reason)
        self.assertEqual(self.writes(), [])
        self.assertFalse(os.path.exists(self.nas_dir()))

    def test_nas_target(self):
        self.assertEqual(importer.nas_target(self.nas, "Jade Dynasty", "a.mkv"),
                         (os.path.join(self.nas, "Jade Dynasty", "a.mkv"), ""))
        for folder, name in ((("..", "a.mkv")), ("Jade", ".."), ("Jade", "..\\a.mkv"), ("Jade", "/etc/x"),
                             ("Jade", "AUX.srt"), ("", "a.mkv")):
            path, why = importer.nas_target(self.nas, folder, name)
            self.assertEqual(path, "")
            self.assertTrue(why)


class BodyWhitelist(Base):
    def test_refusals_put_nothing_on_the_wire(self):
        ok = {"name": "DownloadedEpisodesScan", "path": "/data/imp/Jade Dynasty", "importMode": "Move"}
        bad_bodies = [
            {**ok, "EXTRA": "x"},
            {**ok, "sendUpdatesToClient": True},
            {k: v for k, v in ok.items() if k != "path"},
            {**ok, "path": ""},
            {**ok, "path": 5},
            {**ok, "path": ["/data"]},
            {**ok, "importMode": None},
            {**ok, "name": 1},
            None, [], "x",
        ]
        for body in bad_bodies:
            with self.assertRaises(SonarrError, msg=repr(body)):
                self.sonarr._call("POST", "/api/v3/command", body=body)
        with self.assertRaises(SonarrError):
            self.sonarr._call("POST", "/api/v3/command", params={"x": "1"}, body=dict(ok))
        for body in ({}, {"a": 1}, []):
            with self.assertRaises(SonarrError) as cm:
                self.sonarr._call("GET", "/api/v3/series", body=body)
            self.assertIn("GET never carries a body", str(cm.exception))
        self.assertEqual(self.fs.requests, [])

    def test_allowed_body_is_exactly_three_strings(self):
        os.makedirs(self.nas_dir())
        self.sonarr.scan_import(SPATH + "/Jade Dynasty", "Copy")
        self.assertEqual(self.fs.last_body, {"name": "DownloadedEpisodesScan", "path": SPATH + "/Jade Dynasty",
                                             "importMode": "Copy"})
        self.assertEqual(len(self.writes()), 1)
        self.assertIsInstance(self.sonarr.status(), dict)        # GET without body still works


class NasVerify(Base):
    def _check_video_fail(self, how, word):
        d = self.stage((1, 2))
        with self.corrupt_on_rename(E1 + ".mkv", how):
            res = self.run_import("Move")
        r1, r2 = res
        self.assertEqual(r1.status, importer.SKIPPED)
        self.assertIn(f"{word} mismatch", r1.reason)
        self.assertEqual(r1.nas_state, importer.FAILED)
        self.assertEqual(r1.deleted, [])
        self.assertIn(E1 + ".mkv", os.listdir(d))
        self.assertIn(E1 + ".en.srt", os.listdir(d))           # sidecars not copied when the video failed
        self.assertNotIn(E1 + ".mkv", os.listdir(self.nas_dir()))
        self.assertNotIn(E1 + ".en.srt", os.listdir(self.nas_dir()))
        self.assertEqual(nas_temps(self.nas), [])
        self.assertEqual(r2.status, importer.IMPORTED)
        self.assertTrue(r2.deleted_local)
        self.assertIn("local copy: kept", importer.describe(r1, "Move"))
        self.assertIn("NAS: verify failed", importer.describe(r1, "Move"))

    def test_hash_mismatch_keeps_local_and_removes_bad_copy(self):
        self._check_video_fail("hash", "SHA-256")

    def test_size_mismatch_keeps_local_and_removes_bad_copy(self):
        self._check_video_fail("size", "size")

    def test_one_sidecar_fails_only_that_sidecar_is_kept(self):
        d = self.stage((1,))
        open(os.path.join(d, E1 + ".zh.ass"), "w").write("[Script Info]\n")
        self.fs.accept = set()                                   # Sonarr rejects: deletes still happen
        with self.corrupt_on_rename(E1 + ".en.srt", "hash"):
            res = self.run_import("Move")
        r = res[0]
        self.assertEqual(r.status, importer.REJECTED)
        left = sorted(f for f in os.listdir(d) if not f.endswith(".part"))
        self.assertEqual(left, [E1 + ".en.srt"])
        self.assertFalse(r.deleted_local)
        nas = sorted(os.listdir(self.nas_dir()))
        self.assertEqual(nas, [E1 + ".mkv", E1 + ".zh.ass"])
        self.assertEqual(r.nas[os.path.join(d, E1 + ".en.srt")], importer.FAILED)
        text = importer.describe(r, "Move")
        self.assertIn("partly deleted, kept " + E1 + ".en.srt", text)
        self.assertIn("SHA-256 mismatch", text)

    def test_verify_hashes_local_before_copy(self):
        self.stage((1,), subs=False)
        calls = []
        real_hash, real_copy = importer.file_sha256, importer.shutil.copyfile
        with mock.patch.object(importer, "file_sha256", side_effect=lambda p: calls.append(("hash", p)) or real_hash(p)), \
                mock.patch.object(importer.shutil, "copyfile", side_effect=lambda a, b: calls.append(("copy", a)) or real_copy(a, b)):
            self.run_import("Copy")
        self.assertEqual([c[0] for c in calls], ["hash", "copy", "hash"])
        self.assertTrue(calls[0][1].startswith(self.staging) and calls[2][1].startswith(self.nas))


class MoveRule(Base):
    def _assert_deleted_and_on_nas(self, res, d):
        self.assertEqual([f for f in os.listdir(d) if not f.endswith(".part")], [])
        self.assertTrue(all(r.deleted_local and r.status == importer.REJECTED for r in res))
        self.assertTrue(os.path.isfile(os.path.join(self.nas_dir(), E1 + ".mkv")))
        self.assertEqual(importer.left_on_nas(res), [r.item.label for r in res])

    def test_rejected_deletes_once_verified_and_history_untouched(self):
        d = self.stage((1, 2))
        before = open(self.hist_path(), "rb").read()
        self.fs.accept = set()
        res = self.run_import("Move")
        self._assert_deleted_and_on_nas(res, d)
        self.assertEqual(open(self.hist_path(), "rb").read(), before)
        t = importer.describe(res[0], "Move")
        self.assertIn("NAS: verified", t)
        self.assertIn("Sonarr: not imported", t)
        self.assertIn("local copy: deleted", t)

    def test_timeout_deletes_once_verified(self):
        d = self.stage((1,))
        self.fs.polls = -10_000
        self.fs.accept = set()
        res = importer.run_import(self.sonarr, self.items(), self.nas, SPATH, "Move", timeout=0, sleep=lambda s: None)
        self.assertIn("did not finish", res[0].reason)
        self._assert_deleted_and_on_nas(res, d)

    def test_sonarr_unreachable_at_post_deletes_once_verified(self):
        d = self.stage((1,))
        orig = self.sonarr.scan_import

        def down(*a):
            self.srv.shutdown()
            self.srv.server_close()
            return orig(*a)
        with mock.patch.object(self.sonarr, "scan_import", side_effect=down):
            res = self.run_import("Move")
        self.assertIn("Sonarr command failed", res[0].reason)
        self.assertNotIn(SECRET, res[0].reason)
        self._assert_deleted_and_on_nas(res, d)

    def test_post_500_and_poll_failure_delete_once_verified(self):
        for target in ("scan_import", "command"):
            with self.subTest(target=target):
                d = self.stage((1,))
                self.fs.accept = set()
                for f in os.listdir(self.nas_dir()) if os.path.isdir(self.nas_dir()) else []:
                    os.remove(os.path.join(self.nas_dir(), f))
                with mock.patch.object(self.sonarr, target, side_effect=SonarrError("POST /api/v3/command failed: HTTP 500")):
                    res = self.run_import("Move")
                self.assertEqual(res[0].status, importer.REJECTED)
                self._assert_deleted_and_on_nas(res, d)

    def test_crash_in_sonarr_step_leaves_local_copies(self):
        d = self.stage((1, 2))
        with mock.patch.object(self.sonarr, "scan_import", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.run_import("Move")
        self.assertEqual(len([f for f in os.listdir(d) if not f.endswith(".part")]), 4)

    def test_preexisting_nas_sidecar_kept_locally_and_untouched(self):
        d = self.stage((1,))
        os.makedirs(self.nas_dir())
        old = os.path.join(self.nas_dir(), E1 + ".en.srt")
        open(old, "w").write("OLD\n")
        res = self.run_import("Move")
        r = res[0]
        self.assertEqual(r.status, importer.IMPORTED)
        self.assertEqual(open(old).read(), "OLD\n")
        self.assertEqual([f for f in os.listdir(d) if not f.endswith(".part")], [E1 + ".en.srt"])
        self.assertEqual(r.nas[os.path.join(d, E1 + ".en.srt")], importer.EXISTED)
        self.assertIn("already in the import folder", importer.describe(r, "Move"))

    def test_preexisting_nas_video_keeps_everything_and_nas_untouched(self):
        d = self.stage((1,))
        os.makedirs(self.nas_dir())
        old = os.path.join(self.nas_dir(), E1 + ".mkv")
        open(old, "wb").write(b"OLD")
        res = self.run_import("Move")
        self.assertEqual(res[0].nas_state, importer.EXISTED)
        self.assertEqual(res[0].deleted, [])
        self.assertEqual(open(old, "rb").read(), b"OLD")
        self.assertEqual(os.listdir(self.nas_dir()), [E1 + ".mkv"])
        self.assertEqual(len([f for f in os.listdir(d) if not f.endswith(".part")]), 2)
        self.assertEqual(self.writes(), [])
        self.assertIn("local copy: kept", importer.describe(res[0], "Move"))

    def test_copy_never_deletes_even_when_rejected_or_failed(self):
        d = self.stage((1, 2))
        self.fs.accept = {(3, 1)}
        with self.corrupt_on_rename(E2 + ".en.srt", "hash"):
            res = self.run_import("Copy")
        self.assertEqual(len([f for f in os.listdir(d) if not f.endswith(".part")]), 4)
        self.assertFalse(any(r.deleted for r in res))
        self.assertIn("local copy: kept (Copy mode)", importer.describe(res[1], "Copy"))
        self.assertEqual(self.fs.last_body["importMode"], "Copy")


if __name__ == "__main__":
    unittest.main()
