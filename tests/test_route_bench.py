"""tools/route_bench.py без сети: заглушка вместо cloud.ru. Проверяется разбор, оценка, present-проверка и то, что ключ нигде не светится.
Тест нужен только в ветке master: каталога tools/ в txt-ветке нет."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from helpers import ROOT

BENCH = ROOT / "tools" / "route_bench.py"
SECRET = "sk-тестовый-ключ-12345"


@unittest.skipUnless(BENCH.exists(), "нет tools/route_bench.py (txt-ветка)")
class RouteBenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "tools"))
        import route_bench
        cls.rb = route_bench

    def fake_model(self, good=True, present_after_search=True, web=False, answer=True):
        """Заглушка модели: по тексту фразы выбирает инструмент; после выдачи поиска отвечает текстом и вызывает present (если present_after_search);
        web=True – на фразы про базы по имени идёт в web_search, как делала модель в контуре."""
        def post(payload):
            msgs = payload["messages"]
            names = [t["function"]["name"] for t in payload["tools"]]
            text = " ".join(str(m.get("content") or "") for m in msgs if m["role"] == "user")
            tool_results = [m for m in msgs if m["role"] == "tool"]

            def call(name, **args):
                return {"choices": [{"message": {"content": None, "tool_calls": [
                    {"id": "c%d" % len(msgs), "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}}]}

            if tool_results:
                last = tool_results[-1]["content"]
                if last.startswith("Presented") or last.startswith("Error"):
                    path = next((l.split(" ", 1)[1] for l in last.split("\n") if l.startswith("Presented ")), "")
                    return {"choices": [{"message": {"content": ("Адаптеры LoRa дообучают большую модель, обучая малую долю параметров: так дешевле и нужно меньше памяти. "
                                                                  "Подходит небольшим командам. Источник: `%s`." % path) if answer else "ок"}}]}
                if last.startswith("{") and present_after_search:
                    rows = json.loads(last)
                    opens = []

                    def walk(n):
                        if isinstance(n, dict):
                            if isinstance(n.get("open"), str):
                                opens.append(n["open"])
                            for v in n.values():
                                walk(v)
                        elif isinstance(n, list):
                            for v in n:
                                walk(v)
                    walk(rows)
                    return call("present", files=[{"path": f} for f in opens[:2]])
                return {"choices": [{"message": {"content": "Готово."}}]}
            new = "mcp__lbz__search_my_kb" in names
            if "saved at" in text:
                return call("mcp__lbz__import_mail", files=[self.rb.ATTACH_PATH]) if new else call("mcp__lbz__import_mail")
            if "Входящие" in text or "входящих" in text:
                return call("mcp__lbz__import_mail")
            if "Что нового" in text or "свежие" in text or "последние две недели" in text:
                return call("mcp__lbz__recent", weeks=1)
            if not good:
                return {"choices": [{"message": {"content": "Не знаю."}}]}
            personal = any(w in text for w in ("моей", "моих", "личной", "ЛБЗ", "личных"))
            domain = next((h for h in ("IAD", "ai club", "qa", "hr", "ops", "labs", "Ассистент", "testing", "demo", "безопасности") if h in text), None)
            if web and domain and not personal:
                return call("web_search", queries=[text])
            if new:
                if personal:
                    return call("mcp__lbz__search_my_kb", query=text)
                if domain:
                    return call("mcp__lbz__search_domain", domain=domain.replace(" ", "_") if domain == "ai club" else domain, query=text)
                return call("mcp__lbz__search_all", query=text)
            if personal:
                return call("mcp__lbz__search", query=text, sources=["lbz"])
            if domain:
                return call("mcp__lbz__search", query=text, domain=domain)
            return call("mcp__lbz__search", query=text)
        return post

    def run_main(self, post, extra=()):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            res = os.path.join(tmp, "r.json")
            with redirect_stdout(out), mock.patch.object(self.rb.time, "sleep"):
                code = self.rb.main(["--models", "m1", "--out", res, "--present-check"] + list(extra), ask_key=lambda prompt: SECRET, post=post)
            with open(res, encoding="utf-8") as f:
                saved = f.read()
        return code, out.getvalue(), saved

    def test_scores_both_variants_and_shows_difference(self):
        code, out, saved = self.run_main(self.fake_model())
        self.assertEqual(code, 0)
        results = json.loads(saved)
        new, old = results["m1 | new"], results["m1 | old"]
        self.assertEqual(len(new), len(old))
        self.assertTrue(all(r["ok"] for r in new), [r for r in new if not r["ok"]])
        self.assertEqual([r["phrase"] for r in old if not r["ok"] and r["attachment"]], [r["phrase"] for r in old if r["attachment"]])
        self.assertTrue(all(r["ok"] for r in old if not r["attachment"]), [r for r in old if not r["ok"] and not r["attachment"]])
        self.assertIn("m1 | new: верно %d из %d" % (len(new), len(new)), out)
        self.assertIn("в 1.2.0 письмо из вложения принять нельзя", out)

    def test_present_check_counts_calls_and_limit(self):
        _, out, saved = self.run_main(self.fake_model(present_after_search=True))
        rows = [r for r in json.loads(saved)["m1 | new"] if "present" in r]
        self.assertTrue(rows)
        self.assertTrue(all(r["present"]["called"] and r["present"]["ok"] and 1 <= r["present"]["n"] <= 2 for r in rows), rows[:2])
        self.assertTrue(all(r["present"]["answered"] and r["present"]["paths_in_text"] == 1 for r in rows), rows[:2])
        self.assertIn("ответил текстом %d, present вызван %d (корректно: ≤8 путей из выдачи) %d, пути в обратных кавычках %d" % ((len(rows),) * 4), out)
        _, out, saved = self.run_main(self.fake_model(present_after_search=False))
        rows = [r for r in json.loads(saved)["m1 | new"] if "present" in r]
        self.assertTrue(all(not r["present"]["called"] for r in rows))
        self.assertIn("present вызван 0 (корректно", out)
        _, out, saved = self.run_main(self.fake_model(answer=False))
        rows = [r for r in json.loads(saved)["m1 | new"] if "present" in r]
        self.assertTrue(all(r["present"]["called"] and not r["present"]["answered"] for r in rows))

    def test_web_search_instead_of_domain_is_a_miss(self):
        _, out, saved = self.run_main(self.fake_model(web=True), ["--variant", "new"])
        rows = json.loads(saved)["m1 | new"]
        bad = [r for r in rows if "встроенный веб-поиск" in r["got"]]
        self.assertTrue(bad)
        self.assertTrue(all(r["expect"] == "domain" and not r["ok"] for r in bad))
        self.assertIn("встроенный веб-поиск вместо базы", out)
        _, out, saved = self.run_main(self.fake_model(web=False), ["--variant", "new", "--no-web"])
        self.assertTrue(all(r["ok"] for r in json.loads(saved)["m1 | new"]))

    def test_domain_hint_matching_ignores_underscores_and_case(self):
        case = {"phrase": "x", "expect": "domain", "hint": "ai club", "attachment": False}
        for dom in ("ai_club", "AI Club", "knowledge_base_ai_club"):
            self.assertTrue(self.rb.judge("new", case, ("search_domain", {"domain": dom}))[0], dom)
        self.assertFalse(self.rb.judge("new", case, ("search_domain", {"domain": "qa"}))[0])
        self.assertFalse(self.rb.judge("new", case, ("web_search", {"queries": ["x"]}))[0])

    def test_tool_set_has_domains_and_web_decoys(self):
        tools = self.rb.load_tools("new", ["ai_club (ai club, AI Club)", "IAD"])
        names = [t["function"]["name"] for t in tools]
        for n in ("web_search", "web_fetch", "present", "mcp__lbz__search_domain"):
            self.assertIn(n, names)
        desc = [t for t in tools if t["function"]["name"] == "mcp__lbz__search_domain"][0]["function"]["description"]
        self.assertIn("ai_club (ai club, AI Club)", desc)
        self.assertNotIn("web_search", [t["function"]["name"] for t in self.rb.load_tools("new", [], False)])

    def test_bad_model_is_counted_as_misses(self):
        _, out, saved = self.run_main(self.fake_model(good=False), ["--variant", "new"])
        results = json.loads(saved)
        self.assertEqual(list(results), ["m1 | new"])
        self.assertTrue(any(not r["ok"] and r["got"] == "инструмент не вызван" for r in results["m1 | new"]))
        self.assertIn("✗", out)

    def test_key_is_never_printed_saved_or_leaked_in_errors(self):
        def boom(payload):
            raise RuntimeError("плохо: заголовок Bearer %s" % SECRET)
        code, out, saved = self.run_main(boom, ["--variant", "new"])
        self.assertEqual(code, 0)
        self.assertNotIn(SECRET, out)
        self.assertNotIn(SECRET, saved)
        self.assertIn("***", saved)
        code, out, saved = self.run_main(self.fake_model())
        self.assertNotIn(SECRET, out + saved)

    def test_empty_key_and_dry_run(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(self.rb.main(["--models", "m1"], ask_key=lambda prompt: "  "), 2)
            self.assertEqual(self.rb.main(["--dry-run"], ask_key=lambda prompt: self.fail("ключ не нужен")), 0)
        self.assertIn("search_all", out.getvalue())
        self.assertIn("DeepSeek", json.dumps(self.rb.DEFAULT_MODELS))

    def test_source_has_no_key_storage(self):
        text = BENCH.read_text(encoding="utf-8")
        self.assertIn("getpass", text)
        for bad in ("environ", "open(\".env", "keyring"):
            self.assertNotIn(bad, text.replace("os.environ", "") if bad == "environ" else text)

    def test_cases_cover_all_kinds(self):
        cases = self.rb.load_cases(str(ROOT / "tools" / "route_cases.csv"))
        self.assertGreaterEqual(len(cases), 35)
        phrases = " ".join(c["phrase"] for c in cases)
        for want in ("ai club", " в qa ", "Найди в IAD", "Поищи везде"):
            self.assertIn(want, phrases)
        self.assertTrue(any("домен" not in c["phrase"] for c in cases if c["expect"] == "domain"))
        self.assertEqual({c["expect"] for c in cases}, {"my_kb", "domain", "all", "recent", "import_mail"})
        self.assertTrue(any(c["attachment"] for c in cases))


if __name__ == "__main__":
    unittest.main()
