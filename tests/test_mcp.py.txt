"""MCP-сервер без модели: клиент на stdlib прогоняет initialize → tools/list → каждый инструмент."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest

from helpers import ROOT, TmpCase, git, make_domain

import lbz_mcp

PERSONAL = "personal_KB_TestUU"
FILES = {
    "README.md": "# Домен\n\nОписание домена.\n",
    "Заметки/Оценка ответа.md": "Как проверять ответ модели: сверять источники и цифры.\n",
    "Заметки/Идеи.md": "Идея про поиск по базе знаний.\n",
    "Источники/Список.md": "Список источников про безопасность данных.\n",
}


class Client:
    def __init__(self, domains, personal=PERSONAL, extra=()):
        self.p = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "lbz_mcp.py"), "--domains", str(domains), "--personal", personal] + list(extra),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=dict(os.environ, LBZ_SCOPE_FILE=str(os.path.join(str(domains), ".нет-файла-выбора.json"))))
        self.n = 0
        self.raw_out = []

    def send(self, obj):
        self.p.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        self.p.stdin.flush()

    def read(self):
        line = self.p.stdout.readline()
        self.raw_out.append(line)
        return json.loads(line.decode("utf-8"))

    def request(self, method, params=None):
        self.n += 1
        self.send({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}})
        r = self.read()
        assert r["id"] == self.n, r
        return r

    def notify(self, method, params=None):
        self.send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def call(self, name, **args):
        r = self.request("tools/call", {"name": name, "arguments": args})["result"]
        return r["content"][0]["text"], r["isError"]

    def close(self):
        self.p.stdin.close()
        err = self.p.stderr.read().decode("utf-8", "replace")
        self.p.wait(timeout=10)
        self.p.stdout.close()
        self.p.stderr.close()
        return err


class McpTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.mine = make_domain(self.tmp, PERSONAL, FILES)
        self.other = make_domain(self.tmp, "other_domain", FILES)
        self.c = Client(self.tmp)
        self.addCleanup(self.finish)
        self.err = ""

    def finish(self):
        self.err = self.c.close()

    def handshake(self):
        r = self.c.request("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                          "clientInfo": {"name": "t", "version": "0"}})
        self.c.notify("notifications/initialized")
        return r["result"]

    def test_handshake_and_negotiation(self):
        probe = self.c.request("server/discover")
        self.assertEqual(probe["error"]["code"], -32601)          # SDK отступает на legacy initialize
        res = self.handshake()
        self.assertEqual(res["protocolVersion"], "2025-11-25")
        self.assertEqual(res["serverInfo"]["name"], "lbz")
        self.assertIn("tools", res["capabilities"])
        old = self.c.request("initialize", {"protocolVersion": "2024-11-05"})["result"]
        self.assertEqual(old["protocolVersion"], "2024-11-05")
        new = self.c.request("initialize", {"protocolVersion": "2026-07-28"})["result"]
        self.assertEqual(new["protocolVersion"], "2025-11-25")
        self.assertEqual(self.c.request("ping")["result"], {})
        self.assertEqual(self.c.request("resources/list")["error"]["code"], -32601)

    def test_instructions_size_and_content(self):
        text = self.handshake()["instructions"]
        self.assertLessEqual(len(text.encode("utf-8")), 3072)
        for key in ("search_my_kb", "search_domain", "search_all", "present", "synonyms", "confident=false", "create_category=true",
                    "changes", "publish", "recent", "disabled_by_user", "full=true", "weeks", "выключен", "import_mail", "Входящие письма"):
            self.assertIn(key, text)

    def test_notification_gets_no_reply_and_garbage_survives(self):
        self.c.notify("notifications/initialized")
        self.c.notify("notifications/cancelled", {"requestId": 1})
        self.c.p.stdin.write("{не json\n".encode("utf-8"))
        self.c.p.stdin.flush()
        self.assertEqual(self.c.read()["error"]["code"], -32700)
        self.assertEqual(self.c.request("ping")["result"], {})

    def test_tools_list(self):
        self.handshake()
        tools = self.c.request("tools/list")["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["domains", "search_my_kb", "search_domain", "search_all", "read_card",
                                                      "recent", "tree", "save_card", "edit_card", "move_card", "withdraw_card",
                                                      "import_mail", "changes"])
        for t in tools:
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertTrue(t["description"])
        self.assertEqual([t["name"] for t in tools], [t["name"] for t in lbz_mcp.TOOLS])

    def test_read_tools(self):
        self.handshake()
        text, err = self.c.call("domains")
        self.assertFalse(err)
        self.assertIn("личный (чтение и запись)", text)
        self.assertIn("только чтение", text)
        res = json.loads(self.c.call("search_my_kb", query="как проверять ответ модели", synonyms=["сверка"])[0])
        self.assertTrue(res["confident"])
        self.assertEqual(res["hits"][0]["path"], "Заметки/Оценка ответа.md")
        self.assertEqual([h["n"] for h in res["hits"]], list(range(1, len(res["hits"]) + 1)))
        nothing = json.loads(self.c.call("search_my_kb", query="квантовая хромодинамика бозон")[0])
        self.assertFalse(nothing["confident"])
        self.assertEqual(nothing["hits"], [])
        scoped = json.loads(self.c.call("search_domain", query="идея", domain="other_domain", limit=500)[0])
        self.assertEqual(scoped["domain"], "other_domain")                    # в выдаче одного домена домен указан один раз, сверху
        self.assertTrue(scoped["hits"] and all("domain" not in h for h in scoped["hits"]))
        self.assertIn("Идея про поиск", self.c.call("read_card", domain="other_domain", path="Заметки/Идеи.md")[0])
        self.assertIn("Заметки: 2", self.c.call("tree", domain=PERSONAL)[0])

    def test_tool_errors_are_short_strings(self):
        self.handshake()
        for name, args in (("read_card", {"domain": "other_domain", "path": "../x.md"}),
                           ("read_card", {"domain": "other_domain", "path": "README.md"}),
                           ("read_card", {"domain": "нет", "path": "a/b.md"}),
                           ("search_my_kb", {"query": ""}), ("search_my_kb", {}), ("search_domain", {"query": "x"}), ("search_domain", {"domain": "нет-такого", "query": "x"}),
                           ("search_all", {}), ("search", {"query": "x"}),
                           ("save_card", {"category": "Заметки", "title": "x"}),
                           ("нет_такого", {})):
            text, err = self.c.call(name, **args)
            self.assertTrue(err, name)
            self.assertNotIn("Traceback", text)
            self.assertLess(len(text), 400)

    def test_write_cycle_and_changes(self):
        self.handshake()
        text, err = self.c.call("save_card", category="Заметки", title="Новое знание про индекс", text="Индекс живёт в памяти.")
        self.assertFalse(err, text)
        self.assertTrue((self.mine / "Заметки/Новое знание про индекс.md").exists())
        found = json.loads(self.c.call("search_my_kb", query="индекс память")[0])
        self.assertEqual(found["hits"][0]["path"], "Заметки/Новое знание про индекс.md")      # индекс обновился сам
        text, err = self.c.call("save_card", category="Новая", title="Ещё", text="Тест.")
        self.assertTrue(err)
        self.assertIn("create_category", text)
        self.assertFalse(self.c.call("edit_card", path="Заметки/Идеи.md", old_text="по базе", new_text="по заметкам")[1])
        self.assertFalse(self.c.call("move_card", path="Источники/Список.md", title="Список источников")[1])
        self.assertFalse(self.c.call("withdraw_card", path="Заметки/Оценка ответа.md")[1])
        text, err = self.c.call("changes")
        self.assertFalse(err)
        for part in ("Создана КЗ «Новое знание про индекс»", "Изменено содержание КЗ «Идеи»",
                     "«Список» → «Список источников»", "Выведена из обращения КЗ «Оценка ответа»", "publish"):
            self.assertIn(part, text)
        self.assertEqual(git(self.other, "status", "--porcelain"), "")

    def test_cannot_write_to_foreign_domain(self):
        self.handshake()
        before = {p.name: p.read_bytes() for p in (self.other / "Заметки").iterdir()}
        attempts = (("edit_card", {"path": "../other_domain/Заметки/Идеи.md", "old_text": "Идея", "new_text": "X"}),
                    ("withdraw_card", {"path": "../other_domain/Заметки/Идеи.md"}),
                    ("move_card", {"path": "../other_domain/Заметки/Идеи.md", "title": "Взлом"}),
                    ("save_card", {"category": "../other_domain/Заметки", "title": "Взлом", "text": "x"}),
                    ("save_card", {"category": "/tmp", "title": "Взлом", "text": "x", "create_category": True}))
        for name, args in attempts:
            text, err = self.c.call(name, **args)
            self.assertTrue(err, name)
        self.assertEqual({p.name: p.read_bytes() for p in (self.other / "Заметки").iterdir()}, before)
        self.assertEqual(git(self.other, "status", "--porcelain"), "")

    def test_stdout_is_protocol_only(self):
        self.handshake()
        self.c.call("domains")
        self.c.call("search_my_kb", query="идея")
        for line in self.c.raw_out:
            msg = json.loads(line.decode("utf-8"))
            self.assertEqual(msg["jsonrpc"], "2.0")


class FixtureSmokeTests(TmpCase):
    """Самопроверка без настоящих данных: шаги из tests/fixtures/mcp-smoke.json по синтетическим доменам (git-репозитории собираются на лету)."""

    def test_smoke_steps_on_synthetic_domains(self):
        spec = json.loads((ROOT / "tests" / "fixtures" / "mcp-smoke.json").read_text(encoding="utf-8"))
        dom = self.tmp / "domains"
        shutil.copytree(str(ROOT / "tests" / "fixtures" / "domains"), str(dom))
        for d in sorted(p for p in dom.iterdir() if p.is_dir()):
            git(d, "init", "-q")
            git(d, "add", "-A")
            git(d, "commit", "-q", "-m", "fixture")
        c = Client(dom, personal=spec["personal"], extra=["--iad", spec["iad"]])
        try:
            self.assertEqual(c.request("initialize", {"protocolVersion": "2025-11-25"})["result"]["serverInfo"]["name"], "lbz")
            for step in spec["steps"]:
                text, err = c.call(step["tool"], **step.get("args", {}))
                label = "%s %s" % (step["tool"], step.get("args", ""))
                if step.get("error"):
                    self.assertTrue(err, label)
                    continue
                self.assertFalse(err, "%s: %s" % (label, text))
                for s in step.get("contains", []):
                    self.assertIn(s, text, label)
                for s in step.get("absent", []):
                    self.assertNotIn(s, text, label)
                if step.get("hit"):
                    res = json.loads(text)
                    hits = [h for b in res["blocks"] for h in b["hits"]] if "blocks" in res else \
                        [dict(h, domain=h.get("domain") or res.get("domain")) for h in res["hits"]]
                    self.assertTrue(any(all(h.get(k) == v for k, v in step["hit"].items()) for h in hits), label)
        finally:
            c.close()


class NoPersonalTests(TmpCase):
    def test_no_personal_means_no_writes(self):
        make_domain(self.tmp, "d", FILES)
        c = Client(self.tmp, personal="")
        try:
            c.request("initialize", {"protocolVersion": "2025-11-25"})
            text, err = c.call("save_card", category="Заметки", title="Новая", text="т")
            self.assertTrue(err)
            self.assertIn("--personal", text)
            self.assertTrue(c.call("changes")[1])
        finally:
            c.close()

    def test_bad_domains_path_exits_with_message(self):
        r = subprocess.run([sys.executable, "-B", str(ROOT / "lbz_mcp.py"), "--domains", str(self.tmp / "нет")],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 2)
        self.assertIn("не найдена", r.stderr)
        self.assertEqual(r.stdout, "")


if __name__ == "__main__":
    unittest.main()
