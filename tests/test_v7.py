"""v7: lmanime + animekill parsers (saved fixtures), settings kinds / --add-source, run.py source selection,
Find show save, and the episode-tree model helpers + theme contrast (no Qt needed here)."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import run  # noqa: E402
from donghua import discovered, planner  # noqa: E402
from donghua import settings as settings_mod  # noqa: E402
from donghua.sources import animekhor, animekill as akl, lmanime as lm  # noqa: E402
from gui import model as m  # noqa: E402

FX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def rd(name):
    with open(os.path.join(FX, name), encoding="utf-8", errors="replace") as f:
        return f.read()


class LmanimeTests(unittest.TestCase):
    def test_search_and_series(self):
        hits = lm.parse_search(rd("lm_search_renegade.html"))
        self.assertIn(("Renegade Immortal", "https://lmanime.com/renegade-immortal/"), [(h.title, h.url) for h in hits])
        title, posts, _ = lm.parse_series(rd("lm_series_jd.html"), "https://lmanime.com/x/")
        self.assertEqual((title, len(posts), posts[0].number), ("Jade Dynasty", 94, "94"))
        self.assertEqual(animekhor.classify_post(posts[0].title).episode, 94)   # absolute numbering on lmanime

    def test_episode_servers_english_only_unless_ambiguous_accepted(self):
        page = rd("lm_episode_jd_e94.html")
        ep = lm.parse_episode(page)
        self.assertEqual([(x.host, x.lang) for x in ep.mirrors], [("dailymotion", "en")])
        strict = lm.server_links(page)
        self.assertTrue(strict and all("English" in lab for _, lab, _ in strict))
        self.assertTrue(all(u.startswith("https://lmanime.com/jade-dynasty-episode-94/v/") for _, _, u in strict))
        self.assertGreaterEqual(len(lm.server_links(page, True)), len(strict))

    def test_expand_servers_reads_the_player_iframe(self):
        srv = rd("lm_server_ri168_v2.html")
        self.assertTrue(lm._player_iframe(srv).startswith("//ok.ru/videoembed/"))
        seen = []
        ep = lm.expand_servers(rd("lm_episode_jd_e94.html"), lambda u: seen.append(u) or srv)
        self.assertEqual([(x.host, x.index) for x in ep.mirrors][:2], [("dailymotion", 1), ("ok.ru", 2)])
        self.assertTrue(seen and all("/v/" in u and "blackhole" not in u for u in seen))


class AnimekillTests(unittest.TestCase):
    def test_series_and_episode(self):
        title, posts, _ = akl.parse_series(rd("akl_series_jd3.html"))
        self.assertEqual((title, len(posts)), ("Jade dynasty Season 3", 27))
        self.assertEqual(posts[0].url, "https://animekill.com/jade-dynasty-season-3-episode-26")
        ep = akl.parse_episode(rd("akl_episode_ri168.html"))
        self.assertEqual([(x.host, x.lang) for x in ep.mirrors], [("dailymotion", "en")])
        self.assertTrue(ep.mirrors[0].ytdlp_url.startswith("https://www.dailymotion.com/video/"))

    def test_short_drama_is_never_an_episode(self):
        _, posts, _ = akl.parse_series(rd("akl_series_shortdrama.html"))
        self.assertTrue(posts and all("(Short Drama)" in p.title for p in posts))
        self.assertEqual({animekhor.classify_post(p.title).kind for p in posts}, {"extra"})
        self.assertEqual(akl.search_hit_type(rd("akl_series_shortdrama.html"))[1], "SHORT_DRAMA_ANIME")

    def test_sitemap_search(self):
        hits = [(h.title, h.url) for h in akl.parse_search(rd("akl_sitemap_animes.xml"), "Renegade Immortal")]
        self.assertEqual(hits[0], ("Renegade Immortal", "https://animekill.com/anime/renegade-immortal"))
        self.assertFalse(any("/api/" in u or "/_next/" in u for _, u in hits))

    def test_source_never_requests_robots_disallowed_paths(self):
        with open(akl.__file__, encoding="utf-8") as f:
            src = f.read()
        for bad in ('"/api/', "'/api/", '"/_next/', "'/_next/"):
            self.assertNotIn(bad, src)


INI = ("[general]\nstaging_dir = x\n\n[source:jd]\nseries = Jade Dynasty\ndefault_season = 3\n"
       "animexin_url = https://animexin.dev/jd/\nanimekill_url = https://animekill.com/anime/jade-dynasty-season-3\n"
       "\n[source:ri]\nseries = Renegade Immortal\nlmanime_url = https://lmanime.com/renegade-immortal/\n")


class SettingsRunTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.ini = os.path.join(self.dir, "settings.ini")
        with open(self.ini, "w", encoding="utf-8") as f:
            f.write(INI)
        self.cfg = settings_mod.load(self.ini, discovered="")

    def test_new_kinds_load_in_order(self):
        self.assertEqual([(s.name, s.kind) for s in self.cfg.sources],
                         [("jd", "animexin"), ("jd", "animekill"), ("ri", "lmanime")])

    def test_source_filter_by_section_or_kind(self):
        sel = run.select_sources(self.cfg.sources, "animekill,ri")
        self.assertEqual([(s.name, s.kind) for s in sel], [("jd", "animekill"), ("ri", "lmanime")])
        self.assertFalse(run.unknown_sources(self.cfg.sources, "jd,lmanime"))
        self.assertIn("nope", run.unknown_sources(self.cfg.sources, "nope"))

    def test_add_source_in_memory(self):
        before = open(self.ini, encoding="utf-8").read()
        new = settings_mod.add_sources(self.cfg, "jd", ["lmanime=https://lmanime.com/jade-dynasty/@-68"])
        self.assertEqual((new[0].kind, new[0].episode_offset, new[0].series), ("lmanime", -68, "Jade Dynasty"))
        self.assertEqual([s.kind for s in self.cfg.sources if s.name == "jd"], ["animexin", "animekill", "lmanime"])
        self.assertEqual(open(self.ini, encoding="utf-8").read(), before)          # settings.ini untouched
        for bad in (["youtube=https://y/"], ["animexin=https://animexin.dev/x/"], ["lmanime=nope"]):
            with self.assertRaises(ValueError):
                settings_mod.add_sources(self.cfg, "jd", bad)
        with self.assertRaises(ValueError):
            settings_mod.add_sources(self.cfg, "", ["lmanime=https://lmanime.com/x/"])

    def test_find_show_saves_new_site_urls(self):
        disc = os.path.join(self.dir, "shows_discovered.ini")
        discovered.save_pick(disc, "Renegade Immortal", 1, {"lmanime": "https://lmanime.com/renegade-immortal/",
                                                           "animekill": "https://animekill.com/anime/renegade-immortal"})
        txt = open(disc, encoding="utf-8").read()
        self.assertIn("lmanime_url = https://lmanime.com/renegade-immortal/", txt)
        self.assertIn("animekill_url = https://animekill.com/anime/renegade-immortal", txt)


def _items(spec):
    """spec: [(source, ep, status, alt)] -> PlanItems as make_items would build them."""
    out = []
    for i, (src, ep, st, alt) in enumerate(spec):
        e = planner.Entry(f"{src}{ep}{i}", f"Ep {ep}", 1300.0, source=src, mirror="ok.ru", has_1080=st == "new",
                          max_height=1080 if st == "new" else 720)
        out.append(m.make_item(i, planner.Row(e, st, 1, ep, series="Renegade Immortal", alt=alt)))
    return out


class TreeModelTests(unittest.TestCase):
    def setUp(self):
        self.items = _items([("animexin", 1, "new", False), ("lmanime", 1, "new", True),
                             ("lmanime", 2, "new", False), ("animekill", 2, "new", True),
                             ("animexin", 3, "no-1080p", False)])

    def test_grouping_and_defaults(self):
        g = m.group_episodes(self.items)
        self.assertEqual([idx for _, idx in g], [[0, 1], [2, 3], [4]])
        self.assertEqual(m.source_groups(self.items, [0, 1]), [("animexin", [0]), ("lmanime", [1])])
        self.assertEqual(m.usable_text(self.items, [4]), "0 of 1 usable")
        self.assertEqual([m.picked(self.items, idx) for _, idx in g], [0, 2, None])
        self.assertEqual(m.tree_summary(self.items),
                         "2 of 3 episodes picked \u00b7 animexin 1 \u00b7 lmanime 1 \u00b7 1 without a usable source")

    def test_one_pick_per_episode_and_include_toggle(self):
        m.set_tick(self.items, 1, True)
        self.assertEqual(m.picked(self.items, [0, 1]), 1)
        self.assertFalse(self.items[0].ticked)
        m.clear_episode(self.items, [0, 1])
        self.assertIsNone(m.picked(self.items, [0, 1]))
        m.include_episode(self.items, [0, 1])
        self.assertEqual(m.picked(self.items, [0, 1]), 0)                  # default = try-order winner
        self.assertEqual(m.include_episode(self.items, [4]), [])            # nothing usable: stays skipped

    def test_bulk_prefer_and_take_all(self):
        self.assertEqual(m.prefer_source(self.items, "lmanime"), 1)        # E1 moves; E2 already lmanime
        self.assertEqual(m.picked(self.items, [0, 1]), 1)
        self.assertEqual(m.take_all_from(self.items, "animekill"), (1, 1))  # E2 taken, E1 cleared
        self.assertEqual((m.picked(self.items, [0, 1]), m.picked(self.items, [2, 3])), (None, 3))
        self.assertEqual(m.clear_all(self.items), 1)
        self.assertEqual(m.select_all_new(self.items), 2)
        self.assertEqual(sum(i.ticked for i in self.items), 2)

    def test_theme_contrast_is_readable(self):
        for name, t in m.THEMES.items():
            for fg in ("text", "muted", "err", "ok_fg") + tuple(f"src.{k}" for k in m.SOURCES):
                col = t["src"][fg[4:]] if fg.startswith("src.") else t[fg]
                for bg in ("base", "alt", "window"):
                    self.assertGreaterEqual(m.contrast(col, t[bg]), 4.5, (name, fg, bg))
            self.assertGreaterEqual(m.contrast(t["ok_fg"], t["ok_bg"]), 4.5, name)
            self.assertGreaterEqual(m.contrast(t["hl_text"], t["highlight"]), 4.5, name)


if __name__ == "__main__":
    unittest.main()
