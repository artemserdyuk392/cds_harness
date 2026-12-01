"""Домен IAD: название из шапки, индекс без «Содержимого ссылок», период, recent, чтение по частям."""

from __future__ import annotations

import datetime as dt
import unittest

from helpers import IAD, IAD_CARDS, TmpCase, iad_text, make_domain, make_iad

from lbz import iad, ops, search
from lbz.domain import Domains, LbzError

PERSONAL = "personal_KB_TestUU"
TODAY = dt.date(2026, 11, 20)


class IadBase(TmpCase):
    def setUp(self):
        super().setUp()
        self.mine = make_domain(self.tmp, PERSONAL, {"Заметки/Идея про git.md": "Заметка про систему контроля версий.\n"})
        self.other = make_domain(self.tmp, "other_domain", {"Разное/Про git.md": "Другой домен тоже знает про git.\n"})
        self.iad = make_iad(self.tmp)
        self.doms = Domains(self.tmp, PERSONAL)

    def tearDown(self):
        for d in self.doms.all():
            search.drop(d)


class CardTests(IadBase):
    def test_title_from_front_matter_h1_and_filename(self):
        d = self.doms.get(IAD)
        c = d.read_card("Агенты/2026-W44-14001_agent-git.md")
        self.assertEqual(c.title, "Агент заменил git: система контроля версий")     # в шапке в кавычках, с двоеточием
        self.assertEqual((c.week_text, c.post_date, c.decision), ("2026-W44", "28.10.2026", "не принято"))
        c = d.read_card("Индустрия/2026-W46-14021_market.md")                        # шапки нет: заголовок H1
        self.assertEqual(c.title, "Обзор рынка труда в ИТ")
        (self.iad / "Индустрия" / "2026-W46-14022_bare.md").write_text("Просто текст без шапки и заголовка.\n", encoding="utf-8")
        self.assertEqual(d.read_card("Индустрия/2026-W46-14022_bare.md").title, "2026-W46-14022_bare")

    def test_other_domains_keep_title_from_filename(self):
        c = self.doms.get("other_domain").read_card("Разное/Про git.md")
        self.assertEqual(c.title, "Про git")
        self.assertNotIsInstance(c, iad.IadCard)

    def test_index_body_excludes_links_by_default(self):
        d = self.doms.get(IAD)
        c = d.read_card("Агенты/2026-W44-14001_agent-git.md")
        self.assertNotIn("зеркалорыба", c.body)
        self.assertIn("зеркалорыба", c.text)
        self.assertGreater(c.links_chars, 0)
        self.assertIn("зеркалорыба", iad.IadDomain(self.iad, IAD, index_links=True).read_card("Агенты/2026-W44-14001_agent-git.md").body)

    def test_split_links_stops_at_next_section(self):
        body = "## А\nтекст\n## Содержимое ссылок\nссылки\n## Б\nконец\n"
        brief, links = iad.split_links(body)
        self.assertIn("конец", brief)
        self.assertNotIn("ссылки", brief)
        self.assertIn("ссылки", links)

    def test_source_links_primary_first(self):
        d = self.doms.get(IAD)
        links = iad.source_links(d.read_card("Агенты/2026-W44-14001_agent-git.md").text)
        self.assertEqual(links[0][0], "https://example.org/main")


class SearchTests(IadBase):
    def test_link_only_word_not_found_but_title_word_is(self):
        r = ops.search_domains(self.doms, "зеркалорыба", sources=["iad"])
        self.assertEqual(r["total"], 0)
        r = ops.search_domains(self.doms, "холодильников разморозка", sources=["iad"])
        self.assertEqual(r["hits"][0]["title"], "Взлом холодильников в магазинах")

    def test_iad_hit_has_week_post_date_and_decision(self):
        r = ops.search_domains(self.doms, "уязвимости патчи", sources=["iad"])
        h = r["hits"][0]
        self.assertEqual((h["week"], h["post_date"], h["decision"], h["source"]), ("2026-W46", "12.11.2026", "изучить", "iad"))
        r = ops.search_domains(self.doms, "заметка", sources=["lbz"])
        self.assertNotIn("week", r["hits"][0])

    def test_sources_split_the_results(self):
        every = ops.search_domains(self.doms, "git контроля версий")
        self.assertEqual({h["domain"] for h in every["hits"]}, {PERSONAL, "other_domain", IAD})
        self.assertEqual([s["source"] for s in every["searched"]], ["lbz", "iad", "domains"])
        for src, name in (("lbz", PERSONAL), ("iad", IAD), ("domains", "other_domain")):
            r = ops.search_domains(self.doms, "git контроля версий", sources=[src])
            self.assertEqual({h["domain"] for h in r["hits"]}, {name})
            self.assertEqual(r["searched"], [{"source": src, "domains": [name]}])

    def test_unknown_source_is_an_error(self):
        with self.assertRaisesRegex(LbzError, "Неизвестный источник"):
            ops.search_domains(self.doms, "git", sources=["wiki"])

    def test_period_weeks_since_and_notes(self):
        r = ops.search_domains(self.doms, "холодильников модель рынок труда", sources=["iad"], weeks=1, today=TODAY)
        self.assertEqual({h["week"] for h in r["hits"]}, {"2026-W46"})
        self.assertIn("2026-W46", r["period"])
        r = ops.search_domains(self.doms, "холодильников модель рынок труда", sources=["iad"], weeks=2, today=TODAY)
        self.assertEqual({h["week"] for h in r["hits"]}, {"2026-W45", "2026-W46"})
        r = ops.search_domains(self.doms, "холодильников модель рынок труда агент", sources=["iad"], since="2026-11-05", today=TODAY)
        self.assertEqual({h["week"] for h in r["hits"]}, {"2026-W45", "2026-W46"})
        r = ops.search_domains(self.doms, "git контроля версий", weeks=1, today=TODAY)
        self.assertEqual({h["domain"] for h in r["hits"]} - {IAD}, {PERSONAL, "other_domain"})   # другие не фильтруются
        self.assertTrue(any("только к iad" in n for n in r["notes"]))
        self.assertTrue(r["total"] >= 2)

    def test_period_without_iad_is_noted_not_applied(self):
        r = ops.search_domains(self.doms, "git", sources=["domains"], weeks=1, today=TODAY)
        self.assertTrue(r["hits"])
        self.assertTrue(any("относится только к iad" in n for n in r["notes"]))

    def test_period_notes_stale_base(self):
        r = ops.search_domains(self.doms, "холодильников", sources=["iad"], weeks=1, today=dt.date(2027, 1, 20))
        self.assertIn("база не обновлялась", r["period"])

    def test_bad_period_values(self):
        for kw in ({"weeks": 0}, {"weeks": "много"}, {"since": "вчера"}):
            with self.assertRaises(LbzError, msg=kw):
                ops.search_domains(self.doms, "git", sources=["iad"], **kw)

    def test_search_without_filters_matches_plain_search(self):
        """Параметры по умолчанию не меняют выдачу: тот же порядок и баллы, что у search.search."""
        items = [(d.name, d) for d in self.doms.all()]
        plain = search.search(items, "git контроля версий", require_all=False, limit=8)
        r = ops.search_domains(self.doms, "git контроля версий")
        self.assertEqual([(h.owner, h.card.path) for h in plain.hits], [(h["domain"], h["path"]) for h in r["hits"]])


class RecentTests(IadBase):
    def test_last_week_and_order(self):
        r = ops.recent(self.doms, 1, today=TODAY)
        self.assertEqual([i["title"] for i in r["items"]], ["Обзор рынка труда в ИТ", "Модель для поиска уязвимостей"])
        self.assertEqual(r["latest"], "2026-W46")
        self.assertEqual(r["items"][0]["decision"], "не принято")
        self.assertEqual(ops.recent(self.doms, 3, today=TODAY)["total"], 4)

    def test_category_and_decision_filters(self):
        r = ops.recent(self.doms, 3, category="Безопасность", today=TODAY)
        self.assertEqual({i["category"] for i in r["items"]}, {"Безопасность"})
        r = ops.recent(self.doms, 3, decision="ИЗУЧИТЬ", today=TODAY)
        self.assertEqual([i["title"] for i in r["items"]], ["Модель для поиска уязвимостей"])
        r = ops.recent(self.doms, 3, decision="PoC", today=TODAY)
        self.assertEqual(r["items"], [])
        self.assertIn("изучить", ops.render_recent(r))

    def test_limit_and_render(self):
        r = ops.recent(self.doms, 3, limit=2, today=TODAY)
        self.assertEqual((r["total"], r["shown"]), (4, 2))
        text = ops.render_recent(r)
        self.assertIn("[2026-W46 · пост 13.11.2026 · решение: не принято]", text)
        self.assertIn("Индустрия/2026-W46-14021_market.md", text)

    def test_needs_iad_domain(self):
        d = Domains(self.tmp, PERSONAL, iad="нет_такого")
        with self.assertRaisesRegex(LbzError, "Домена IAD"):
            ops.recent(d)


class ReadTests(IadBase):
    PATH = "Агенты/2026-W44-14001_agent-git.md"

    def test_brief_by_default_and_full_on_request(self):
        brief = ops.read_card(self.doms, IAD, self.PATH)
        self.assertIn("## Применимость для проекта", brief)
        self.assertNotIn("зеркалорыба", brief)
        self.assertIn("full=true", brief)
        full = ops.read_card(self.doms, IAD, self.PATH, full=True)
        self.assertIn("зеркалорыба", full)

    def test_read_in_parts(self):
        text = (self.iad / self.PATH).read_text(encoding="utf-8")
        got, offset = "", 0
        while True:
            part = ops.read_card(self.doms, IAD, self.PATH, full=True, max_chars=200, offset=offset)
            body, _, footer = part.rpartition("\n[Показаны символы")
            got += body
            if "Продолжение: offset=" not in footer:
                break
            offset = int(footer.split("offset=")[1].split(".")[0])
        self.assertEqual(got.rstrip("\n"), text.rstrip("\n"))
        with self.assertRaisesRegex(LbzError, "за концом"):
            ops.read_card(self.doms, IAD, self.PATH, full=True, offset=10 ** 6)

    def test_other_domains_read_whole_text(self):
        text = ops.read_card(self.doms, "other_domain", "Разное/Про git.md")
        self.assertEqual(text, "Другой домен тоже знает про git.\n")

    def test_iad_is_read_only(self):
        d = self.doms.get(IAD)
        self.assertFalse(d.writable)
        with self.assertRaisesRegex(LbzError, "только для чтения"):
            d.save_card("Агенты", "Новая", "Текст.")
        with self.assertRaisesRegex(LbzError, "только для чтения"):
            d.edit_card(self.PATH, "Компания", "Фирма")
        with self.assertRaisesRegex(LbzError, "только для чтения"):
            d.withdraw_card(self.PATH)
        with self.assertRaisesRegex(LbzError, "только для чтения"):
            d.move_card(self.PATH, "Безопасность")

    def test_personal_and_iad_must_differ(self):
        with self.assertRaisesRegex(LbzError, "совпадают"):
            Domains(self.tmp, IAD, iad=IAD)


class PeriodUnits(unittest.TestCase):
    def test_week_helpers(self):
        self.assertEqual(iad.week_of_path("Агенты/2026-W44-14001_x.md"), (2026, 44))
        self.assertIsNone(iad.week_of_path("Агенты/без-ключа.md"))
        self.assertIsNone(iad.week_of_path("Агенты/2026-W99-1_x.md"))
        self.assertEqual(iad.parse_date("05.10.2026"), dt.date(2026, 10, 5))
        self.assertEqual(iad.parse_date("2026-W46"), dt.date(2026, 11, 9))
        with self.assertRaises(LbzError):
            iad.parse_date("2026-13-40")


if __name__ == "__main__":
    unittest.main()
