"""Выбор источников: файл состояния, соблюдение в поиске, чтении и записи, команда scope, MCP без перезапуска."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

from helpers import IAD, ROOT, TmpCase, git, make_domain, make_iad
from test_mcp import Client

from lbz import ops, scope as scopes, search
from lbz.domain import Domains, LbzError

PERSONAL = "personal_KB_TestUU"


class ScopeFileTests(TmpCase):
    def test_parse(self):
        self.assertEqual(scopes.parse_sources("iad,lbz"), ["lbz", "iad"])
        self.assertEqual(scopes.parse_sources(" IAD; domains "), ["iad", "domains"])
        self.assertEqual(scopes.parse_sources("all"), ["lbz", "iad", "domains"])
        self.assertEqual(scopes.parse_sources("none"), [])
        self.assertEqual(scopes.parse_sources(["iad", "iad"]), ["iad"])
        with self.assertRaisesRegex(LbzError, "Неизвестный источник"):
            scopes.parse_sources("iad,wiki")

    def test_missing_file_allows_everything(self):
        sc = scopes.read(self.tmp / "нет.json")
        self.assertEqual((sc.exists, sc.enabled, sc.error), (False, ["lbz", "iad", "domains"], ""))

    def test_write_and_read_roundtrip_is_atomic_and_has_no_secrets(self):
        path = self.tmp / "state" / "lbz" / "scope.json"
        scopes.write("iad,lbz", path)
        sc = scopes.read(path)
        self.assertEqual((sc.enabled, sc.disabled), (["lbz", "iad"], ["domains"]))
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(sorted(data), ["sources", "updated", "version"])
        self.assertEqual([p.name for p in path.parent.iterdir()], ["scope.json"])
        scopes.write("none", path)
        self.assertEqual(scopes.read(path).enabled, [])

    def test_corrupt_file_closes_everything(self):
        path = self.tmp / "scope.json"
        for bad in ("{не json", '{"sources": "iad"}', '{"sources": ["wiki"]}', "[]", ""):
            path.write_text(bad, encoding="utf-8")
            sc = scopes.read(path)
            self.assertEqual(sc.enabled, [], bad)
            self.assertIn("lbz.py scope", sc.error)
            with self.assertRaises(LbzError):
                sc.check()

    def test_default_path_follows_env(self):
        old = {k: os.environ.get(k) for k in ("LBZ_SCOPE_FILE", "XDG_STATE_HOME")}
        try:
            os.environ["LBZ_SCOPE_FILE"] = str(self.tmp / "a.json")
            self.assertEqual(scopes.default_path(), self.tmp / "a.json")
            del os.environ["LBZ_SCOPE_FILE"]
            os.environ["XDG_STATE_HOME"] = str(self.tmp / "xdg")
            self.assertEqual(scopes.default_path(), self.tmp / "xdg" / "lbz" / "scope.json")
        finally:
            for k, v in old.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v


class EnforcementTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.mine = make_domain(self.tmp, PERSONAL, {"Заметки/Идея про git.md": "Заметка про систему контроля версий.\n"})
        make_domain(self.tmp, "other_domain", {"Разное/Про git.md": "Другой домен тоже знает про git.\n"})
        make_iad(self.tmp)
        self.doms = Domains(self.tmp, PERSONAL)
        self.addCleanup(lambda: [search.drop(d) for d in self.doms.all()])

    def sc(self, names):
        return scopes.write(names, self.tmp / ".scope.json")

    def test_disabled_source_is_not_searched_even_when_asked(self):
        sc = self.sc("lbz,domains")
        # явный sources=[iad] при выключенном iad: ничего не ищем и честно говорим почему
        with self.assertRaisesRegex(LbzError, "выключен(ы)? пользователем"):
            ops.search_domains(self.doms, "холодильников разморозка", sources=["iad"], scope=sc)
        r = ops.search_domains(self.doms, "холодильников git", sources=["iad", "lbz"], scope=sc)
        self.assertEqual({h["domain"] for h in r["hits"]}, {PERSONAL})
        self.assertEqual(r["disabled_by_user"], ["iad"])
        self.assertTrue(any("«iad» выключен пользователем" in n for n in r["notes"]))
        self.assertEqual([s["source"] for s in r["searched"]], ["lbz"])

    def test_default_search_covers_only_allowed(self):
        r = ops.search_domains(self.doms, "git контроля версий", scope=self.sc("iad,lbz"))
        self.assertEqual({h["domain"] for h in r["hits"]}, {PERSONAL, IAD})
        self.assertEqual(r["disabled_by_user"], ["domains"])
        self.assertTrue(any("Выключены пользователем: domains" in n for n in r["notes"]))
        self.assertNotIn("notes", ops.search_domains(self.doms, "git", scope=self.sc("all")))

    def test_everything_off_is_an_error_with_hint(self):
        with self.assertRaisesRegex(LbzError, "выключен"):
            ops.search_domains(self.doms, "git", scope=self.sc("none"))

    def test_domain_of_disabled_source_is_closed_for_search_read_tree_recent(self):
        sc = self.sc("lbz,domains")
        with self.assertRaisesRegex(LbzError, "выключен"):
            ops.search_domains(self.doms, "холодильников", domain=IAD, scope=sc)
        with self.assertRaisesRegex(LbzError, "выключен"):
            ops.read_card(self.doms, IAD, "Безопасность/2026-W45-14010_fridges.md", scope=sc)
        with self.assertRaisesRegex(LbzError, "выключен"):
            ops.recent(self.doms, 1, scope=sc)
        self.assertIn("Заметка про систему", ops.read_card(self.doms, PERSONAL, "Заметки/Идея про git.md", scope=sc))

    def test_corrupt_scope_closes_search(self):
        path = self.tmp / ".scope.json"
        path.write_text("{ сломано", encoding="utf-8")
        with self.assertRaisesRegex(LbzError, "не читается"):
            ops.search_domains(self.doms, "git", scope=scopes.read(path))

    def test_disabled_lbz_closes_changes(self):
        with self.assertRaisesRegex(LbzError, "выключен"):
            ops.changes_report(self.doms, self.sc("iad,domains"))

    def test_domains_info_hides_content_of_disabled_sources(self):
        rows = {r["domain"]: r for r in ops.domains_info(self.doms, self.sc("lbz"))}
        self.assertFalse(rows[IAD]["enabled"])
        self.assertIsNone(rows[IAD]["cards"])
        self.assertEqual(rows[IAD]["description"], "")
        self.assertTrue(rows[PERSONAL]["enabled"])


class McpScopeTests(TmpCase):
    """Сквозной прогон: MCP-сервер читает файл выбора при каждом вызове, без перезапуска."""

    def setUp(self):
        super().setUp()
        self.dom = self.tmp / "домены"
        self.dom.mkdir()
        self.mine = make_domain(self.dom, PERSONAL, {"Заметки/Идея про git.md": "Заметка про систему контроля версий.\n"})
        make_domain(self.dom, "other_domain", {"Разное/Про git.md": "Другой домен тоже знает про git.\n"})
        make_iad(self.dom)
        self.scope_file = self.tmp / "state" / "scope.json"
        self.c = Client(self.dom, extra=["--scope-file", str(self.scope_file)])
        self.addCleanup(self.c.close)
        self.c.request("initialize", {"protocolVersion": "2025-11-25"})

    def search(self, tool="search_all", **kw):
        text, err = self.c.call(tool, **kw)
        return text if err else json.loads(text), err

    @staticmethod
    def hits(res):
        return [h for b in res["blocks"] for h in b["hits"]] if "blocks" in res else res["hits"]

    def test_switching_without_restart_and_agent_cannot_override(self):
        r, err = self.search("search_domain", query="холодильников разморозка", domain="iad")
        self.assertFalse(err)
        self.assertEqual(r["domain"], IAD)
        scopes.write("lbz", self.scope_file)                            # человек выключил iad и domains
        text, err = self.search("search_domain", query="холодильников разморозка", domain="iad")
        self.assertTrue(err)
        self.assertIn("выключен пользователем", text)
        r, err = self.search(query="холодильников разморозка git")
        self.assertFalse(err)
        self.assertEqual({h["domain"] for h in self.hits(r)}, {PERSONAL})
        self.assertEqual([b["source"] for b in r["blocks"]], ["lbz"])
        self.assertEqual(r["disabled_by_user"], ["iad", "domains"])
        for name, args in (("read_card", {"domain": IAD, "path": "Безопасность/2026-W45-14010_fridges.md", "full": True}),
                           ("recent", {"weeks": 4}), ("tree", {"domain": IAD})):
            text, err = self.c.call(name, **args)
            self.assertTrue(err, name)
            self.assertIn("выключен пользователем", text)
        scopes.write("all", self.scope_file)                            # включил обратно
        self.assertFalse(self.c.call("recent", weeks=4)[1])
        text, _ = self.c.call("domains")
        self.assertIn("Источники: lbz –", text)
        scopes.write("iad", self.scope_file)
        text, _ = self.c.call("domains")
        self.assertIn("ВЫКЛЮЧЕН ПОЛЬЗОВАТЕЛЕМ", text)
        self.assertIn("%s | источник lbz | выключен пользователем" % PERSONAL, text)

    def test_disabled_lbz_blocks_every_write(self):
        scopes.write("iad,domains", self.scope_file)
        before = git(self.mine, "status", "--porcelain")
        for name, args in (("save_card", {"category": "Заметки", "title": "Новая", "text": "т"}),
                           ("edit_card", {"path": "Заметки/Идея про git.md", "old_text": "Заметка", "new_text": "X"}),
                           ("move_card", {"path": "Заметки/Идея про git.md", "title": "Другая"}),
                           ("withdraw_card", {"path": "Заметки/Идея про git.md"}), ("changes", {})):
            text, err = self.c.call(name, **args)
            self.assertTrue(err, name)
            self.assertIn("выключен пользователем", text)
        self.assertEqual(git(self.mine, "status", "--porcelain"), before)

    def test_corrupt_scope_file_closes_reading(self):
        self.scope_file.parent.mkdir(parents=True)
        self.scope_file.write_text("{ сломано", encoding="utf-8")
        text, err = self.search(query="git")
        self.assertTrue(err)
        self.assertIn("lbz.py scope", text)

    def test_iad_is_read_only_through_mcp(self):
        before = git(self.dom / IAD, "status", "--porcelain")
        for name, args in (("save_card", {"category": "Агенты", "title": "Взлом IAD", "text": "т"}),
                           ("edit_card", {"path": "Агенты/2026-W44-14001_agent-git.md", "old_text": "Компания", "new_text": "X"}),
                           ("withdraw_card", {"path": "Агенты/2026-W44-14001_agent-git.md"}),
                           ("save_card", {"category": "../%s/Агенты" % IAD, "title": "Взлом", "text": "т"})):
            self.assertTrue(self.c.call(name, **args)[1], name)
        self.assertEqual(git(self.dom / IAD, "status", "--porcelain"), before)
        self.assertEqual(before, "")

    def test_iad_tools_over_mcp(self):
        text, err = self.c.call("recent", weeks=1)
        self.assertFalse(err)
        self.assertIn("[2026-W46 · пост 12.11.2026 · решение: изучить] Модель для поиска уязвимостей", text)
        brief, _ = self.c.call("read_card", domain=IAD, path="Агенты/2026-W44-14001_agent-git.md")
        self.assertNotIn("зеркалорыба", brief)
        full, _ = self.c.call("read_card", domain=IAD, path="Агенты/2026-W44-14001_agent-git.md", full=True, max_chars=5000)
        self.assertIn("зеркалорыба", full)
        r, _ = self.search("search_domain", domain="iad", query="уязвимости патчи", weeks=1)
        self.assertEqual(r["hits"][0]["decision"], "изучить")


class CliScopeTests(TmpCase):
    def run_cli(self, *args):
        env = dict(os.environ, LBZ_SCOPE_FILE=str(self.tmp / "s.json"), PYTHONDONTWRITEBYTECODE="1")
        return subprocess.run([sys.executable, "-B", str(ROOT / "lbz.py")] + list(args), capture_output=True, text=True,
                              encoding="utf-8", env=env)

    def test_show_set_and_effect_on_search(self):
        dom = self.tmp / "домены"
        dom.mkdir()
        make_domain(dom, PERSONAL, {"Заметки/Идея про git.md": "Заметка про систему контроля версий.\n"})
        make_iad(dom)
        r = self.run_cli("scope")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("нет файла: разрешены все источники", r.stdout)
        r = self.run_cli("scope", "iad,lbz")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"domains\s+выключен")
        self.assertRegex(r.stdout, r"iad\s+включён")
        r = self.run_cli("--domains", str(dom), "--personal", PERSONAL, "search", "холодильников", "--sources", "iad")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Искали: iad (%s)" % IAD, r.stdout)
        self.assertIn("2026-W45 · пост 05.11.2026 · решение: отсеяно", r.stdout)
        self.run_cli("scope", "lbz")
        r = self.run_cli("--domains", str(dom), "--personal", PERSONAL, "search", "холодильников", "--sources", "iad")
        self.assertEqual(r.returncode, 1)
        self.assertIn("выключен", r.stderr)
        r = self.run_cli("scope", "--json")
        data = json.loads(r.stdout)
        self.assertEqual([(x["source"], x["enabled"]) for x in data["sources"]],
                         [("lbz", True), ("iad", False), ("domains", False)])
        r = self.run_cli("scope", "wiki")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Неизвестный источник", r.stderr)


if __name__ == "__main__":
    unittest.main()
