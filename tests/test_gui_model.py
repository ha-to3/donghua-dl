"""Unit tests for gui.model (pure functions, no Qt, no Docker)."""
import unittest

from donghua import planner
from donghua.settings import Source
from gui import model as m


def row(status="new", season=3, episode=7, source="animexin", mirror="ok.ru", has_1080=True, max_h=1080,
        reason="", post="https://animexin.dev/ep-7/", series="Jade Dynasty"):
    e = planner.Entry("ep-7", "Episode 7", 1300.0, source=source, mirror=mirror, has_1080=has_1080,
                      max_height=max_h, post_url=post)
    return planner.Row(e, status, season, episode, reason=reason, series=series)


class MakeItem(unittest.TestCase):
    def test_new_row_is_ticked_and_checkable(self):
        it = m.make_item(0, row())
        self.assertTrue(it.ticked and it.checkable)
        self.assertEqual((it.se, it.source, it.mirror, it.quality), ("S03E07", "animexin", "ok.ru", "1080p"))

    def test_every_other_status_is_unticked_and_uncheckable(self):
        for st in ("staged", "dup-skipped", "compilation", "extra", "no-1080p", "non-english", "no-info", "unmatched"):
            it = m.make_item(1, row(status=st))
            self.assertFalse(it.ticked, st)
            self.assertFalse(it.checkable, st)
            self.assertNotEqual(m.status_tone(it), "normal", st)

    def test_plan_only_when_sonarr_is_unavailable(self):
        it = m.make_item(0, row(), can_stage=False)
        self.assertFalse(it.ticked or it.checkable)
        self.assertIn("Sonarr", it.reason)
        self.assertEqual(m.status_text(it), "new (plan only)")

    def test_skipped_reason_and_labels(self):
        it = m.make_item(2, row(status="no-1080p", reason="max height 720", has_1080=False, max_h=720))
        self.assertEqual(it.reason, "max height 720")
        self.assertEqual(it.quality, "720p")
        self.assertEqual(m.status_text(it), "skipped: no 1080p")
        self.assertEqual(m.status_tooltip(it), "max height 720")
        self.assertEqual(m.make_item(3, row(status="staged")).reason, "already in the history or in the staging folder")

    def test_row_without_series_season_or_probe(self):
        it = m.make_item(0, row(status="compilation", season=None, episode=None, has_1080=False, max_h=None, series=""))
        self.assertEqual((it.se, it.quality, it.show), ("-", "-", ""))

    def test_source_page_url(self):
        self.assertEqual(m.source_page_url("animexin", "https://x/p/", "id"), "https://x/p/")
        self.assertEqual(m.source_page_url("youtube", "", "abc"), "https://www.youtube.com/watch?v=abc")
        self.assertEqual(m.source_page_url("animekhor", "", "abc"), "")

    def test_is_actionable(self):
        self.assertTrue(m.is_actionable("new"))
        self.assertFalse(m.is_actionable("new", can_stage=False))
        self.assertFalse(m.is_actionable("staged"))


class Counting(unittest.TestCase):
    def setUp(self):
        self.items = [m.make_item(0, row()), m.make_item(1, row(episode=8)), m.make_item(2, row(status="staged")),
                      m.make_item(3, row(status="dup-skipped")), m.make_item(4, row(status="extra"))]

    def test_counts_and_footer(self):
        self.assertEqual(m.count_ticked(self.items), 2)
        self.assertEqual(m.count_staged(self.items), 1)
        self.assertEqual(m.footer_text(self.items), "5 rows \u00b7 2 ticked \u00b7 1 already staged")
        self.items[0].ticked = False
        self.assertEqual(m.count_ticked(self.items), 1)

    def test_unchecked_uncheckable_never_counts(self):
        self.items[2].ticked = True            # forced, but not checkable
        self.assertEqual(m.count_ticked(self.items), 2)

    def test_download_button(self):
        self.assertEqual(m.download_label(0), "Download 0")
        self.assertEqual(m.download_label(5), "Download 5")
        self.assertFalse(m.download_enabled(0, False))
        self.assertFalse(m.download_enabled(3, True))
        self.assertTrue(m.download_enabled(3, False))

    def test_summary_after_queue(self):
        a, b, c, d = self.items[0], self.items[1], self.items[2], self.items[3]
        a.state, b.state = m.STAGED, m.ERROR
        extra = m.make_item(5, row(episode=9))
        extra.state = m.NO1080
        pending = m.make_item(6, row(episode=10))
        pending.state = m.CANCELLED
        s = m.build_summary([a, b, c, d, extra, pending])
        self.assertEqual(s, {"downloaded": 1, "skipped-duplicate": 1, "no-1080p": 1, "errors": 1, "not run": 1})
        self.assertEqual(m.summary_text(s), "1 downloaded \u00b7 1 skipped-duplicate \u00b7 1 errors \u00b7 1 no-1080p"
                                            " \u00b7 1 not run (cancelled)")
        self.assertEqual(m.summary_text(m.build_summary([])), "0 downloaded \u00b7 0 skipped-duplicate \u00b7 0 errors")


class StatusCell(unittest.TestCase):
    def test_states(self):
        it = m.make_item(0, row())
        self.assertEqual((m.status_text(it), m.status_tone(it)), ("new", "normal"))
        it.state, it.pct = m.RUNNING, 41.6
        self.assertEqual((m.status_text(it), m.status_tone(it)), ("42%", "progress"))
        it.state = m.STAGED
        self.assertEqual((m.status_text(it), m.status_tone(it)), ("staged", "ok"))
        it.state, it.detail = m.ERROR, "ERROR: [ok.ru] boom " + "x" * 200
        self.assertEqual(m.status_tone(it), "error")
        self.assertLessEqual(len(m.status_text(it)), 60)
        self.assertTrue(m.status_text(it).endswith("..."))
        self.assertEqual(m.status_tooltip(it), it.detail)          # hover shows the full text
        it.state = m.QUEUED
        self.assertEqual(m.status_text(it), "queued")
        it.state = m.CANCELLED
        self.assertEqual(m.status_text(it), "cancelled")

    def test_truncate(self):
        self.assertEqual(m.truncate("short"), "short")
        self.assertEqual(m.truncate("a\n b   c"), "a b c")
        self.assertEqual(len(m.truncate("y" * 100, 20)), 20)
        self.assertEqual(m.truncate(""), "")


class ProgressParser(unittest.TestCase):
    def test_yt_dlp_lines(self):
        self.assertEqual(m.parse_progress("[download]  45.3% of ~ 123.45MiB at  2.30MiB/s ETA 00:12 (frag 12/60)"), 45.3)
        self.assertEqual(m.parse_progress("[download] 100% of  310.20MiB in 00:02:11 at 2.36MiB/s"), 100.0)
        self.assertEqual(m.parse_progress("[download]   0.0% of ~  50.00MiB at  Unknown B/s ETA Unknown"), 0.0)
        self.assertEqual(m.parse_progress("\x1b[0;94m[download]\x1b[0m  12.5% of 3MiB"), 12.5)   # colour codes stripped
        self.assertEqual(m.parse_progress("\x1b[Kk[download]   7.5% of 3MiB"), 7.5)

    def test_other_lines_are_ignored(self):
        for line in ("", None, "[download] Destination: /work/tmp/x/video.mp4", "[vpn-check] OK: traffic leaves",
                     "[download] 150% of x", "[Merger] Merging formats into x.mkv",
                     "[download] ok.ru: OK /staging/a.mkv 1920x1080 subs=x"):
            self.assertIsNone(m.parse_progress(line), line)

    def test_split_lines_on_carriage_return(self):
        lines, tail = m.split_lines("a\r[download]  1.0%\r[download]  2.0% of")
        self.assertEqual(lines, ["a", "[download]  1.0%"])
        self.assertEqual(tail, "[download]  2.0% of")
        self.assertEqual(m.split_lines("x\r\ny\n"), (["x", "y"], ""))
        self.assertEqual(m.split_lines(""), ([], ""))


class VpnStrip(unittest.TestCase):
    def test_text(self):
        self.assertEqual(m.vpn_text("airvpn", True, True), "VPN: airvpn \u00b7 connected \u00b7 leak guard OK")
        self.assertEqual(m.vpn_text("airvpn", True, False), "VPN: airvpn \u00b7 connected \u00b7 leak guard FAIL")
        self.assertEqual(m.vpn_text("airvpn", False, None), "VPN: airvpn \u00b7 disconnected \u00b7 leak guard not checked")

    def test_leak_lines(self):
        self.assertIs(m.parse_leak_line("[vpn-check] OK: traffic leaves through the VPN."), True)
        self.assertIs(m.parse_leak_line("[vpn-check] ABORT: container IP equals host real IP - NOT going through the VPN."), False)
        self.assertIs(m.parse_leak_line("[vpn-check] ABORT: REAL_IP not provided."), False)
        self.assertIsNone(m.parse_leak_line("[vpn-check] container IP: 1.2.3.4  |  host real IP: 5.6.7.8"))
        self.assertIsNone(m.parse_leak_line("unknown command leak-check"))

    def test_provider(self):
        self.assertEqual(m.vpn_provider("      - VPN_SERVICE_PROVIDER=airvpn\n      - VPN_TYPE=wireguard"), "airvpn")
        self.assertEqual(m.vpn_provider(""), "unknown")


class SourceBoxes(unittest.TestCase):
    def setUp(self):
        self.srcs = [Source("a", "u1", "S", kind="animexin"), Source("a", "u2", "S", kind="youtube", order=1),
                     Source("b", "u3", "T", kind="youtube")]

    def test_defaults_follow_configured_kinds(self):
        self.assertEqual(m.default_sources(self.srcs), ("animexin", "youtube"))
        self.assertEqual(m.default_sources([]), ())

    def test_filter_keeps_settings_order_and_does_not_mutate(self):
        out = m.filter_sources(self.srcs, ["youtube"])
        self.assertEqual([s.playlist_url for s in out], ["u2", "u3"])
        self.assertEqual(len(self.srcs), 3)
        self.assertEqual(m.filter_sources(self.srcs, []), [])
        self.assertEqual(len(m.filter_sources(self.srcs, ("animexin", "animekhor", "youtube"))), 3)


if __name__ == "__main__":
    unittest.main()
