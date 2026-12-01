"""v7.21: settings.ini sections ([general] [quality] [subtitles] [mirrors] [network]) with a fallback to the old
one-section layout, and the section-aware one-line writer. Fixtures and temp copies only: never the user's live
settings.ini / shows_discovered.ini."""
import dataclasses
import os
import re
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from donghua import settings as S  # noqa: E402

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.p = os.path.join(self.d, "settings.ini")
        self.none = os.path.join(self.d, "none.ini")

    def put(self, text="", fixture=None):
        if fixture:
            shutil.copy(os.path.join(FIX, fixture), self.p)
        else:
            with open(self.p, "w", encoding="utf-8", newline="") as f:
                f.write(text)

    def text(self):
        with open(self.p, encoding="utf-8", newline="") as f:
            return f.read()

    def load(self):
        return S.load(self.p, self.none)


class Layouts(Base):
    def test_old_and_new_layout_load_to_equal_settings(self):
        self.put(fixture="settings_old_layout.ini")
        old = self.load()
        self.put(fixture="settings_new_layout.ini")
        new = self.load()
        a, b = dataclasses.asdict(old), dataclasses.asdict(new)
        self.assertEqual(set(a), set(b))
        for k in a:
            self.assertEqual(a[k], b[k], k)
        self.assertEqual(old, new)
        # the values are not defaults: a loader that ignored a section would show up here
        self.assertEqual((new.height, new.min_minutes, new.max_minutes, new.site_max_minutes), (720, 9.0, 41.0, 66.0))
        self.assertEqual((new.subtitles, new.subs_preference, new.accept_ambiguous_sub_label), (False, "soft-only", True))
        self.assertEqual((new.request_delay, new.max_page_requests, new.probe_cache_days), (2.5, 77, 3.0))
        self.assertEqual((new.max_parallel_sources, new.max_parallel_downloads), (2, 4))
        self.assertEqual((new.mirror_priority, new.min_1080_rule), (("dailymotion", "ok.ru"), "strict_height"))
        self.assertEqual(new.cookies_file, os.path.join(self.d, "cookies.txt"))
        self.assertEqual((new.sources[0].name, new.sources[0].season, new.sources[0].episode_offset), ("demo", 2, -3))

    def test_old_key_max_page_requests_and_new_key_request_budget(self):
        self.put("[general]\nmax_page_requests = 55\n")
        self.assertEqual(self.load().max_page_requests, 55)
        self.put("[network]\nrequest_budget = 66\n[general]\nmax_page_requests = 55\n")
        self.assertEqual(self.load().max_page_requests, 66)
        self.put("[general]\nstaging_dir =\n")
        self.assertEqual(self.load().max_page_requests, S.DEFAULT_REQUEST_BUDGET)

    def test_new_section_wins_over_a_stray_general_key(self):
        self.put("[general]\nheight = 480\n[quality]\nheight = 1080\n")
        self.assertEqual(self.load().height, 1080)

    def test_end_of_line_comments_are_not_part_of_the_value(self):
        self.put("[general]\nstaging_dir =  ; empty = default\n[mirrors]\nmirror_priority = ok.ru ; first\n"
                 "[quality]\nmin_minutes = 8 ; minutes\n")
        s = self.load()
        self.assertEqual((s.staging_dir, s.mirror_priority, s.min_minutes), ("staging", ("ok.ru",), 8.0))

    def test_bad_value_error_names_the_key(self):
        self.put("[network]\nrequest_delay = fast\n")
        with self.assertRaisesRegex(ValueError, r"\[network\] request_delay"):
            self.load()
        self.put("[general]\nheight = tall\n")
        with self.assertRaisesRegex(ValueError, r"\[general\] height"):
            self.load()

    def test_no_general_section_is_fine(self):
        self.put("[quality]\nheight = 720\n")
        self.assertEqual(self.load().height, 720)

    def test_live_style_file_has_no_comment_blocks(self):
        with open(os.path.join(FIX, "settings_new_layout.ini"), encoding="utf-8") as f:
            full_lines = [ln for ln in f if ln.lstrip().startswith(";")]
        self.assertLessEqual(len(full_lines), 1)          # the header line only


class Writer(Base):
    def count(self, key):
        return len(re.findall(rf"(?m)^\s*{key}\s*=", self.text()))

    def test_new_layout_updates_in_place_in_its_section(self):
        self.put(fixture="settings_new_layout.ini")
        before = self.text()
        S.save_subs_preference(self.p, "hard-only")
        self.assertEqual(self.text(), before.replace("subs_preference = soft-only ;", "subs_preference = hard-only ;"))
        self.assertEqual(S.save_parallel_downloads(self.p, 9), 5)
        self.assertIn("max_parallel_downloads = 5\n", self.text())
        self.assertEqual((self.load().subs_preference, self.load().max_parallel_downloads), ("hard-only", 5))
        self.assertEqual((self.count("subs_preference"), self.count("max_parallel_downloads")), (1, 1))

    def test_old_layout_updates_in_place_in_general(self):
        self.put(fixture="settings_old_layout.ini")
        before = self.text()
        S.save_subs_preference(self.p, "any")
        S.save_parallel_downloads(self.p, 3)
        want = before.replace("subs_preference = soft-only", "subs_preference = any") \
                     .replace("max_parallel_downloads = 4", "max_parallel_downloads = 3")
        self.assertEqual(self.text(), want)
        self.assertNotIn("[subtitles]", self.text())
        self.assertNotIn("[network]", self.text())

    def test_missing_keys_go_to_their_sections(self):
        self.put("; head\n[general]\nstaging_dir =\n\n[subtitles]\ndownload_subtitles = true\n\n[network]\n"
                 "request_delay = 1.5\nmax_parallel_sources = 4\n; trailing note\n\n; [source:x]\n; series = X\n")
        S.save_subs_preference(self.p, "prefer-hard")
        S.save_parallel_downloads(self.p, 3)
        lines = self.text().split("\n")
        i = lines.index("download_subtitles = true")
        self.assertEqual(lines[i + 1], "subs_preference = prefer-hard " + S.SUBS_COMMENT)
        j = lines.index("max_parallel_sources = 4")
        self.assertEqual(lines[j + 1], "max_parallel_downloads = 3 " + S.PARALLEL_COMMENT)
        s = self.load()
        self.assertEqual((s.subs_preference, s.max_parallel_downloads), ("prefer-hard", 3))
        self.assertEqual(sum(1 for ln in lines if ln.startswith(";")), 4)    # head, trailing note, 2 disabled lines

    def test_missing_section_is_created_without_a_comment_block(self):
        self.put("[general]\nstaging_dir =\n\n[source:x]\nseries = X\nanimexin_url = https://a.test/\n")
        S.save_subs_preference(self.p, "soft-only")
        S.save_parallel_downloads(self.p, 4)
        t = self.text()
        self.assertEqual(t, "[general]\nstaging_dir =\n\n[subtitles]\nsubs_preference = soft-only " + S.SUBS_COMMENT
                         + "\n\n[network]\nmax_parallel_downloads = 4 " + S.PARALLEL_COMMENT
                         + "\n\n[source:x]\nseries = X\nanimexin_url = https://a.test/\n")
        s = self.load()
        self.assertEqual((s.subs_preference, s.max_parallel_downloads, len(s.sources)), ("soft-only", 4, 1))

    def test_missing_section_at_end_of_file_without_final_newline(self):
        self.put("[general]\nstaging_dir =")
        S.save_parallel_downloads(self.p, 2)
        self.assertEqual(self.text(), "[general]\nstaging_dir =\n\n[network]\nmax_parallel_downloads = 2 "
                         + S.PARALLEL_COMMENT + "\n")

    def test_repeated_saves_are_idempotent_and_never_duplicate(self):
        for start in ("settings_old_layout.ini", "settings_new_layout.ini", ""):
            self.put(text="[general]\nstaging_dir =\n", fixture=start)
            S.save_subs_preference(self.p, "prefer-hard")
            S.save_parallel_downloads(self.p, 3)
            once = self.text()
            for _ in range(3):
                S.save_subs_preference(self.p, "prefer-hard")
                S.save_parallel_downloads(self.p, 3)
            self.assertEqual(self.text(), once, start)
            self.assertEqual((self.count("subs_preference"), self.count("max_parallel_downloads")), (1, 1), start)
            for mode in ("any", "soft-only", "prefer-hard"):          # changing the value keeps one line, one comment
                S.save_subs_preference(self.p, mode)
            self.assertEqual(self.count("subs_preference"), 1, start)
            self.assertLessEqual(self.text().count(S.SUBS_COMMENT), 1, start)
            self.assertEqual(self.load().subs_preference, "prefer-hard", start)

    def test_crlf_files_keep_crlf(self):
        self.put("[general]\r\nstaging_dir =\r\n\r\n[subtitles]\r\ndownload_subtitles = true\r\n\r\n[network]\r\n"
                 "request_delay = 1.5\r\n")
        S.save_subs_preference(self.p, "soft-only")
        S.save_parallel_downloads(self.p, 3)
        t = self.text()
        self.assertEqual(t.count("\n"), t.count("\r\n"))
        self.assertIn("subs_preference = soft-only " + S.SUBS_COMMENT + "\r\n", t)
        self.assertIn("max_parallel_downloads = 3 " + S.PARALLEL_COMMENT + "\r\n", t)

    def test_in_place_update_keeps_the_existing_end_of_line_comment(self):
        self.put("[subtitles]\nsubs_preference = any ; my note\n")
        S.save_subs_preference(self.p, "soft-only")
        self.assertEqual(self.text(), "[subtitles]\nsubs_preference = soft-only ; my note\n")

    def test_save_rejects_invalid_and_leaves_no_tmp_file(self):
        self.put("[general]\nstaging_dir =\n")
        with self.assertRaises(ValueError):
            S.save_subs_preference(self.p, "bogus")
        with self.assertRaises(ValueError):
            S.save_parallel_downloads(self.p, "abc")
        S.save_parallel_downloads(self.p, 2)
        self.assertEqual(os.listdir(self.d), ["settings.ini"])


if __name__ == "__main__":
    unittest.main()
