"""Версия 1.3.1: отрывки тела КЗ в выдаче поиска, ответ без общего числа и с указанием модели, домены в описании search_domain."""

from __future__ import annotations

import json
import unittest

from helpers import IAD, TmpCase, make_domain, make_iad
from test_mcp import Client

from lbz import fragments, ops, scope as scopes, search
from lbz.domain import Domains

import lbz_mcp

PERSONAL = "personal_KB_TestUU"

LORA = """# Доклад про адаптеры

## Вступление

Сегодня говорили о том, как дообучать большие модели без больших затрат. Это общая часть, которая почти ничего не сообщает.

## LoRa

LoRa адаптеры позволяют дообучать большую модель, обучая только малую долю параметров. Это дешевле полного дообучения и занимает меньше памяти видеокарты.

## Детали

Адаптеры LoRa подключаются к слоям внимания: матрица весов раскладывается на две малые матрицы ранга r. При выводе адаптер можно слить с базовой моделью, и задержка не растёт.

## Посторонее

Отдельный абзац про обед в столовой и расписание автобусов, к теме не относится вообще никак, но он длинный и занимает место в тексте карточки.

## Итоги

Выводы: LoRa подходит для небольших команд, у которых мало видеопамяти.
"""


def lora_cards(n=8):
    cards = {"Доклады/Доклад про LoRa.md": LORA}
    for i in range(n):
        cards["Доклады/Ещё про адаптеры %d.md" % i] = (
            "# Заметка %d\n\nАдаптеры LoRa в заметке %d: коротко об обучении малой части параметров модели. " % (i, i) +
            "Это второе предложение, чтобы текст не был совсем коротким. " * 3 + "\n\nПродолжение про адаптеры номер %d и их применение в работе.\n" % i)
    return cards


class FragmentsTests(unittest.TestCase):
    def terms(self, q):
        return search.query_terms(q)

    def test_picks_relevant_paragraphs_in_text_order_within_budget(self):
        frs = fragments.pick(LORA, self.terms("что рассказывали про LoRa адаптеры"))
        self.assertTrue(1 <= len(frs) <= 3)
        joined = "\n".join(frs)
        self.assertIn("дообучать большую модель, обучая только малую долю", joined)
        self.assertIn("матрица весов раскладывается", joined)
        self.assertNotIn("обед в столовой", joined)
        self.assertNotIn("##", joined)
        self.assertLessEqual(sum(len(f) for f in frs), fragments.MAX_CHARS + 8)
        self.assertLess(joined.index("малую долю"), joined.index("матрица весов"))          # порядок как в тексте

    def test_long_body_is_cut_to_budget_without_breaking_words(self):
        body = "\n\n".join("Абзац %d про адаптеры LoRa и ещё много слов подряд для объёма. " % i * 12 for i in range(10))
        frs = fragments.pick(body, self.terms("адаптеры LoRa"))
        self.assertLessEqual(len(frs), fragments.MAX_PARTS)
        self.assertLessEqual(sum(len(f) for f in frs), fragments.MAX_CHARS + 8)
        for f in frs:
            self.assertFalse(f.endswith("Аб…"))
            self.assertRegex(f, r"(…|[.!?])$|^…")

    def test_synonym_terms_count_but_weigh_less(self):
        body = "Первый абзац рассказывает про дообучение моделей и так далее, коротко.\n\nВторой абзац рассказывает про тонкую настройку и адаптацию."
        frs = fragments.pick(body, self.terms("адаптеры"), self.terms("тонкая настройка"), max_parts=1)
        self.assertEqual(len(frs), 1)
        self.assertIn("тонкую настройку", frs[0])

    def test_no_match_falls_back_to_first_paragraphs_and_skips_service_lines(self):
        body = ("# Тема\n\nНеделя: 2026-W44 (00.00) · Дата поста: 28.10.2026 · Решение команды: изучить · Тема в боте: w44-1\n\n"
                "Первый содержательный абзац статьи о совсем другом предмете.\n\nВторой абзац тоже о другом предмете, подробнее.")
        frs = fragments.pick(body, self.terms("квантовая хромодинамика"))
        self.assertTrue(frs)
        self.assertNotIn("Неделя:", "\n".join(frs))
        self.assertIn("Первый содержательный", frs[0])

    def test_empty_and_tiny_bodies(self):
        self.assertEqual(fragments.pick("", ["lora"]), [])
        self.assertEqual(fragments.pick("# Заголовок", ["lora"]), [])


class SearchFragmentsTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.dom = self.tmp / "домены"
        self.dom.mkdir()
        make_domain(self.dom, PERSONAL, {"Заметки/Идея.md": "Идея про поиск.\n"})
        make_domain(self.dom, "knowledge_base_ai_club", dict(lora_cards(), **{"README.md": "# Клуб ИИ\n\nВстречи сообщества.\n"}))
        make_domain(self.dom, "knowledge_base_qa", {"Про/Планирование релизов.md": "Планирование релизов: как собирать план из задач и рисков.\n"})
        make_iad(self.dom)
        self.doms = Domains(self.dom, PERSONAL)

    def test_top_five_get_fragments_others_get_snippet(self):
        r = ops.search_domain(self.doms, "ai club", "LoRa адаптеры", limit=8, fragments=5)
        self.assertEqual(r["domain"], "knowledge_base_ai_club")
        with_frag = [h for h in r["hits"] if h.get("fragments")]
        self.assertEqual(len(with_frag), 5)
        self.assertEqual([h["n"] for h in with_frag], [1, 2, 3, 4, 5])
        self.assertTrue(all("fragments" not in h for h in r["hits"][5:]))
        view = ops.model_view(r)
        self.assertTrue(all("fragments" in h and "snippet" not in h for h in view["hits"][:5]))
        self.assertTrue(all("snippet" not in h and "fragments" not in h and "open" in h and "path" in h for h in view["hits"][5:]))
        self.assertTrue(all("domain" not in h and "category" not in h for h in view["hits"]))      # домен указан один раз, сверху

    def test_view_has_no_total_no_present_files_and_ends_with_instruction(self):
        r = ops.search_domain(self.doms, "ai club", "LoRa адаптеры", fragments=5)
        view = ops.model_view(r)
        for bad in ("total", "shown", "present_files", "terms", "synonym_terms"):
            self.assertNotIn(bad, view)
        self.assertEqual(list(view)[-1], "instruction")
        self.assertEqual(list(view)[0], "confident")
        self.assertIn("СВОИМИ СЛОВАМИ", view["instruction"].upper().replace("своими словами", "СВОИМИ СЛОВАМИ"))
        for part in ("read_card", "present", "не больше 8", "по одной карточке"):
            self.assertIn(part, view["instruction"])
        text = json.dumps(view, ensure_ascii=False)
        self.assertNotRegex(text, r"Нашёл|материал[а-я]* \d+|\b51\b")

    def test_view_without_hits_says_so(self):
        r = ops.search_my_kb(self.doms, "квантовая хромодинамика бозон", fragments=5)
        view = ops.model_view(r)
        self.assertEqual(view["hits"], [])
        self.assertIn("Совпадений нет", view["instruction"])
        self.assertIn("не выдумывай", view["instruction"])

    def test_search_all_fragments_only_for_five_best_across_blocks(self):
        r = ops.search_all(self.doms, "LoRa адаптеры планирование релизов", fragments=5)
        view = ops.model_view(r)
        hits = [h for b in view["blocks"] for h in b["hits"]]
        self.assertLessEqual(sum(1 for h in hits if "fragments" in h), 5)
        self.assertGreaterEqual(sum(1 for h in hits if "fragments" in h), 2)
        self.assertEqual(list(view)[-1], "instruction")
        self.assertNotIn("total", json.dumps(view))
        for b in view["blocks"]:
            self.assertNotIn("total", b)

    def test_result_size_is_bounded(self):
        r = ops.search_domain(self.doms, "ai club", "LoRa адаптеры", limit=20, fragments=5)
        text = json.dumps(ops.model_view(r), ensure_ascii=False)
        frag_chars = sum(len(f) for h in ops.model_view(r)["hits"] for f in h.get("fragments", []))
        self.assertLessEqual(frag_chars, 5 * (fragments.MAX_CHARS + 8))
        self.assertLess(len(text), 12000)

    def test_iad_fragments_skip_links_section(self):
        r = ops.search_domain(self.doms, "iad", "зеркалорыба замена системы контроля версий", fragments=5)
        frs = " ".join(f for h in r["hits"] for f in h.get("fragments", []))
        self.assertNotIn("зеркалорыба", frs)                    # «Содержимое ссылок» не в теле и не в отрывках
        self.assertTrue(any(h.get("fragments") for h in r["hits"]))
        self.assertNotIn("Неделя:", frs)

    def test_cli_result_is_unchanged(self):
        r = ops.search_my_kb(self.doms, "идея")
        self.assertIn("total", r)
        self.assertNotIn("fragments", r["hits"][0])


class DomainDescriptionTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.dom = self.tmp / "домены"
        self.dom.mkdir()
        make_domain(self.dom, PERSONAL, {"Заметки/Идея.md": "Идея.\n"})
        for n in ("knowledge_base_ai_club", "knowledge_base_qa", "knowledge_base_hr", "knowledge_base_ops"):
            make_domain(self.dom, n, {"Раздел/КЗ.md": "Текст про %s.\n" % n})
        make_domain(self.dom, "knowledge_base_labs", {"README.md": "# Исследовательская лаборатория\n\nОписание.\n", "Раздел/КЗ.md": "Текст.\n"})
        make_iad(self.dom)
        self.doms = Domains(self.dom, PERSONAL)

    def test_labels(self):
        self.assertEqual(ops.domain_label("knowledge_base_ai_club"), "ai_club (ai club, AI Club)")
        self.assertEqual(ops.domain_label("ai_club"), "ai_club (ai club, AI Club)")
        self.assertEqual(ops.domain_label("knowledge_base_iad", True), "IAD")
        self.assertEqual(ops.domain_label("knowledge_base_qa"), "qa")
        self.assertEqual(ops.domain_label("knowledge_base_labs", False, "Исследовательская лаборатория"), "labs (Исследовательская лаборатория)")

    def test_hints_exclude_personal_and_list_real_domains(self):
        hints = ops.domain_hints(self.doms)
        text = "; ".join(hints)
        self.assertNotIn(PERSONAL, text)
        self.assertNotIn("TestUU", text)
        for part in ("ai_club (ai club, AI Club)", "IAD", "qa", "hr", "ops", "labs (Исследовательская лаборатория)"):
            self.assertIn(part, hints)
        many = Domains(self.dom, PERSONAL)
        self.assertLessEqual(len(ops.domain_hints(many, limit=3)), 4)
        self.assertIn("ещё", ops.domain_hints(many, limit=3)[-1])

    def test_tools_list_built_at_start_from_real_domains(self):
        c = Client(self.dom)
        self.addCleanup(c.close)
        c.request("initialize", {"protocolVersion": "2025-11-25"})
        tools = {t["name"]: t for t in c.request("tools/list")["result"]["tools"]}
        desc = tools["search_domain"]["description"]
        for part in ("ai_club (ai club, AI Club)", "IAD", "qa", "hr", "ops", "слово «домен» не обязательно",
                     "«Поищи в ai club", "Веб-поиска"):
            self.assertIn(part, desc)
        self.assertNotIn(PERSONAL, desc)
        self.assertIn("ai_club", tools["search_domain"]["inputSchema"]["properties"]["domain"]["description"])
        self.assertIn("Веб-поиска", tools["search_all"]["description"])
        self.assertIn("Веб-поиска", tools["search_my_kb"]["description"])
        self.assertEqual([t["name"] for t in tools.values()], [t["name"] for t in lbz_mcp.TOOLS])

    def test_phrases_without_the_word_domain_resolve(self):
        for phrase, want in (("ai club", "knowledge_base_ai_club"), ("AI Club", "knowledge_base_ai_club"),
                             ("qa", "knowledge_base_qa"), ("hr", "knowledge_base_hr"), ("ops", "knowledge_base_ops"),
                             ("labs", "knowledge_base_labs"), ("IAD", IAD)):
            self.assertEqual(ops.resolve_domain(self.doms, phrase).name, want, phrase)

    def test_static_tools_without_hints(self):
        tools = lbz_mcp.build_tools()
        self.assertEqual(tools, json.loads(json.dumps(lbz_mcp.TOOLS, ensure_ascii=False)))
        listed = lbz_mcp.build_tools(["a", "b"])
        self.assertIn("a; b", [t for t in listed if t["name"] == "search_domain"][0]["description"])


class McpFragmentsTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.dom = self.tmp / "домены"
        self.dom.mkdir()
        make_domain(self.dom, PERSONAL, {"Заметки/Идея.md": "Идея про поиск.\n"})
        make_domain(self.dom, "knowledge_base_ai_club", lora_cards())
        self.c = Client(self.dom)
        self.addCleanup(self.c.close)
        self.c.request("initialize", {"protocolVersion": "2025-11-25"})

    def test_over_mcp_answer_material_and_ending(self):
        text, err = self.c.call("search_domain", domain="ai club", query="что рассказывали про LoRa адаптеры", synonyms=["адаптация"])
        self.assertFalse(err, text)
        res = json.loads(text)
        self.assertEqual(list(res)[-1], "instruction")
        self.assertEqual(sum(1 for h in res["hits"] if h.get("fragments")), 5)
        self.assertTrue(text.rstrip().endswith('"}'))
        self.assertNotIn("total", res)
        self.assertNotIn("present_files", res)
        best = res["hits"][0]
        self.assertTrue(best["open"].endswith(best["path"]))
        for t in ("search_my_kb", "search_all"):
            args = {"query": "идея поиск"} if t == "search_my_kb" else {"query": "LoRa адаптеры"}
            out = json.loads(self.c.call(t, **args)[0])
            self.assertEqual(list(out)[-1], "instruction")

    def test_descriptions_and_skills_tell_to_answer_not_list(self):
        tools = {t["name"]: t["description"] for t in lbz_mcp.TOOLS}
        for n in ("search_my_kb", "search_domain", "search_all"):
            self.assertIn("СВОИМИ СЛОВАМИ", tools[n])
            self.assertIn("fragments", tools[n])
        self.assertIn("fragments", lbz_mcp.INSTRUCTIONS)
        self.assertIn("web_search", lbz_mcp.INSTRUCTIONS)
        self.assertLessEqual(len(lbz_mcp.INSTRUCTIONS.encode("utf-8")), 3072)


if __name__ == "__main__":
    unittest.main()
