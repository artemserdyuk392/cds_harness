"""Версия 1.3.0: раздельный поиск (search_my_kb, search_domain, search_all), пути для present, письма из вложений чата, кодировка писем."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

import msgfactory
from helpers import IAD, ROOT, TmpCase, git, make_domain, make_iad
from test_mcp import Client

from lbz import mail, ops, scope as scopes
from lbz.domain import Domains, LbzError

import lbz_mcp

PERSONAL = "personal_KB_TestUU"


def many_cards(n, word):
    return {"Заметки/Заметка %02d.md" % i: "Про %s номер %d: подробности и выводы.\n" % (word, i) for i in range(n)}


class DomainNameTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.dom = self.tmp / "домены"
        self.dom.mkdir()
        make_domain(self.dom, PERSONAL, {"Заметки/Идея про git.md": "Заметка про систему контроля версий.\n"})
        make_domain(self.dom, "team_alpha_notes", {"README.md": "# Заметки команды Альфа\n\nПро проект Альфа.\n", "Разное/Альфа.md": "Текст альфа про git.\n"})
        make_domain(self.dom, "team_beta_notes", {"Разное/Бета.md": "Текст бета про git.\n"})
        make_domain(self.dom, "assistant_kb", {"README.md": "# Ассистент отдела\n\nОписание помощника.\n", "Основы/Помощник.md": "Помощник отвечает на вопросы про git.\n"})
        make_iad(self.dom)
        self.doms = Domains(self.dom, PERSONAL)

    def name(self, text, scope=None):
        return ops.resolve_domain(self.doms, text, scope).name

    def test_exact_alias_prefix_part_and_words(self):
        self.assertEqual(self.name(IAD), IAD)
        self.assertEqual(self.name("IAD"), IAD)
        self.assertEqual(self.name("иад"), IAD)
        self.assertEqual(self.name("KNOWLEDGE BASE IAD"), IAD)
        self.assertEqual(self.name("assistant"), "assistant_kb")
        self.assertEqual(self.name("ssistan"), "assistant_kb")             # часть имени
        self.assertEqual(self.name("alpha notes"), "team_alpha_notes")      # все слова
        self.assertEqual(self.name("команды Альфа"), "team_alpha_notes")    # слова из названия домена
        self.assertEqual(self.name(PERSONAL.lower()), PERSONAL)

    def test_ambiguous_lists_candidates(self):
        with self.assertRaisesRegex(LbzError, "team_alpha_notes, team_beta_notes"):
            self.name("team")

    def test_unknown_name_lists_domains(self):
        with self.assertRaises(LbzError) as cm:
            self.name("совсем нет такого")
        text = str(cm.exception)
        for n in (PERSONAL, IAD, "team_alpha_notes", "assistant_kb"):
            self.assertIn(n, text)
        self.assertIn("повтори вызов", text)
        with self.assertRaises(LbzError):
            self.name("   ")

    def test_disabled_source_is_not_resolved(self):
        sc = scopes.Scope(allowed={"lbz", "domains"})
        with self.assertRaisesRegex(LbzError, "выключен пользователем"):
            self.name("IAD", sc)
        with self.assertRaises(LbzError) as cm:
            self.name("нет такого", sc)
        self.assertIn("Выключены пользователем (недоступны): %s" % IAD, str(cm.exception))

    def test_search_domain_by_loose_name_and_note(self):
        r = ops.search_domain(self.doms, "assistant", "помощник git")
        self.assertEqual(r["domain"], "assistant_kb")
        self.assertTrue(all(h["domain"] == "assistant_kb" for h in r["hits"]))
        self.assertTrue(any("понято как домен" in n for n in r["notes"]))
        r = ops.search_domain(self.doms, IAD, "холодильников разморозка")
        self.assertFalse(any("понято как домен" in n for n in r.get("notes", [])))

    def test_search_domain_period_only_for_iad(self):
        r = ops.search_domain(self.doms, "iad", "уязвимости патчи", weeks=1)
        self.assertEqual(r["hits"][0]["decision"], "изучить")
        r = ops.search_domain(self.doms, "assistant", "помощник", weeks=1)
        self.assertTrue(any("только к iad" in n or "только для iad" in n for n in r["notes"]))


class SearchSplitTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.dom = self.tmp / "домены"
        self.dom.mkdir()
        files = {"Заметки/Идея про git.md": "Заметка про систему контроля версий.\n"}
        files.update(many_cards(10, "контроль версий"))
        make_domain(self.dom, PERSONAL, files)
        make_domain(self.dom, "other_domain", dict({"Разное/Про git.md": "Другой домен знает про git и контроль версий.\n"},
                                                    **{"Разное/Версия %02d.md" % i: "Контроль версий номер %d в другом домене.\n" % i for i in range(6)}))
        make_iad(self.dom)
        self.doms = Domains(self.dom, PERSONAL)

    def test_my_kb_searches_only_lbz(self):
        r = ops.search_my_kb(self.doms, "контроль версий")
        self.assertTrue(r["hits"])
        self.assertEqual({h["domain"] for h in r["hits"]}, {PERSONAL})
        self.assertEqual([s["source"] for s in r["searched"]], ["lbz"])

    def test_my_kb_without_personal_and_when_disabled(self):
        with self.assertRaisesRegex(LbzError, "Личный домен не задан"):
            ops.search_my_kb(Domains(self.dom, ""), "git")
        with self.assertRaisesRegex(LbzError, "выключен пользователем"):
            ops.search_my_kb(self.doms, "git", scope=scopes.Scope(allowed={"iad"}))

    def test_search_all_blocks_by_source(self):
        r = ops.search_all(self.doms, "контроль версий систем")
        self.assertEqual([b["source"] for b in r["blocks"]], ["lbz", "iad", "domains"])
        by = {b["source"]: b for b in r["blocks"]}
        self.assertTrue(all(h["domain"] == PERSONAL for h in by["lbz"]["hits"]))
        self.assertTrue(all(h["domain"] == "other_domain" for h in by["domains"]["hits"]))
        ns = [h["n"] for b in r["blocks"] for h in b["hits"]]
        self.assertEqual(ns, list(range(1, len(ns) + 1)))                   # сквозная нумерация
        self.assertLessEqual(len(by["lbz"]["hits"]), 5)                      # по 5 на блок

    def test_search_all_respects_scope_and_period(self):
        r = ops.search_all(self.doms, "холодильников разморозка git", scope=scopes.Scope(allowed={"lbz"}))
        self.assertEqual([b["source"] for b in r["blocks"]], ["lbz"])
        self.assertEqual(r["disabled_by_user"], ["iad", "domains"])
        r = ops.search_all(self.doms, "уязвимости патчи git", weeks=1)
        iad = next(b for b in r["blocks"] if b["source"] == "iad")
        self.assertEqual(iad["hits"][0]["decision"], "изучить")
        self.assertIn("только к блоку iad", " ".join(r["notes"]))
        with self.assertRaisesRegex(LbzError, "выключен пользователем"):
            ops.search_all(self.doms, "git", scope=scopes.Scope(allowed=set()))

    def test_open_paths_are_absolute_existing_files(self):
        for r in (ops.search_my_kb(self.doms, "контроль версий"), ops.search_domain(self.doms, "iad", "холодильников разморозка")):
            for h in r["hits"]:
                self.assertTrue(os.path.isabs(h["open"]), h["open"])
                self.assertTrue(os.path.isfile(h["open"]), h["open"])
                self.assertTrue(h["open"].endswith(h["path"]))

    def test_present_files_never_exceed_eight_and_are_best_first(self):
        r = ops.search_my_kb(self.doms, "контроль версий", limit=20)
        self.assertGreater(len(r["hits"]), 8)
        self.assertEqual(len(r["present_files"]), 8)
        self.assertEqual(r["present_files"], [h["open"] for h in r["hits"][:8]])
        self.assertEqual(len(set(r["present_files"])), 8)
        a = ops.search_all(self.doms, "контроль версий", limit=20)
        self.assertEqual(len(a["present_files"]), 8)
        self.assertEqual(len(set(a["present_files"])), 8)
        firsts = [b["hits"][0]["open"] for b in a["blocks"] if b["hits"]]
        self.assertGreater(len(firsts), 1)
        self.assertEqual(a["present_files"][:len(firsts)], firsts)          # по кругу: лучшие из разных блоков первыми
        self.assertEqual(ops.present_files(["a", "a", "b"] + ["c%d" % i for i in range(20)]), ["a", "b"] + ["c%d" % i for i in range(6)])

    def test_recent_has_files(self):
        rep = ops.recent(self.doms, weeks=4, today=dt.date(2026, 11, 20))
        self.assertTrue(all(os.path.isfile(i["open"]) for i in rep["items"]))
        text = ops.render_recent(rep)
        self.assertIn("файл: ", text)
        self.assertIn("Файлы (для present, до 8", text)
        line = [l for l in text.split("\n") if l.startswith("Файлы (для present")][0]
        self.assertLessEqual(len(json.loads(line.split(": ", 1)[1])), 8)


class McpSplitTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.dom = self.tmp / "домены"
        self.dom.mkdir()
        make_domain(self.dom, PERSONAL, {"Заметки/Идея про git.md": "Заметка про систему контроля версий.\n"})
        make_domain(self.dom, "other_domain", {"Разное/Про git.md": "Другой домен тоже знает про git.\n"})
        make_iad(self.dom)
        self.c = Client(self.dom)
        self.addCleanup(self.c.close)
        self.c.request("initialize", {"protocolVersion": "2025-11-25"})

    def test_tools_work_and_old_search_is_gone(self):
        names = [t["name"] for t in self.c.request("tools/list")["result"]["tools"]]
        self.assertNotIn("search", names)
        for n in ("search_my_kb", "search_domain", "search_all"):
            self.assertIn(n, names)
        text, err = self.c.call("search", query="git")
        self.assertTrue(err)
        self.assertIn("search_my_kb", text)
        r = json.loads(self.c.call("search_domain", domain="iad", query="холодильников разморозка")[0])
        self.assertEqual(r["domain"], IAD)
        text, err = self.c.call("search_domain", domain="нет такого", query="git")
        self.assertTrue(err)
        self.assertIn(IAD, text)
        self.assertIn("other_domain", text)
        r = json.loads(self.c.call("search_all", query="git")[0])
        self.assertEqual([b["source"] for b in r["blocks"]], ["lbz", "iad", "domains"])

    def test_read_card_starts_with_file_for_present(self):
        text, err = self.c.call("read_card", domain="other_domain", path="Разное/Про git.md")
        self.assertFalse(err)
        first = text.split("\n", 1)[0]
        self.assertTrue(first.startswith("Файл для present: "))
        path = first.split(": ", 1)[1]
        self.assertTrue(os.path.isabs(path) and os.path.isfile(path), path)
        self.assertIn("Другой домен тоже знает про git", text)

    def test_descriptions_route_and_mention_present(self):
        tools = {t["name"]: t for t in lbz_mcp.TOOLS}
        for n in ("search_my_kb", "search_domain", "search_all", "recent"):
            self.assertIn("present", tools[n]["description"], n)
        self.assertIn("в моей базе", tools["search_my_kb"]["description"])
        self.assertIn("неточно", tools["search_domain"]["description"])
        self.assertIn("не сказал, где искать", tools["search_all"]["description"])
        self.assertIn("не save_card", tools["import_mail"]["description"])
        self.assertIn("present", lbz_mcp.INSTRUCTIONS)
        self.assertLessEqual(len(lbz_mcp.INSTRUCTIONS.encode("utf-8")), 3072)


class SkillsTests(unittest.TestCase):
    """Правила маршрутизации и present продублированы в скиллах: на них модель смотрит внимательнее, чем на описания."""

    def skill(self, name):
        return (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")

    def test_skills_route_to_new_tools_and_repeat_present_rule(self):
        want = {"lbz-find": "search_my_kb", "iad": "search_domain", "kb": "search_all", "domain-find": "search_domain"}
        for name, tool in want.items():
            text = self.skill(name)
            self.assertIn(tool, text, name)
            self.assertIn("present", text, name)
            self.assertIn("8", text, name)
            self.assertIn("fragments", text, name)
            self.assertIn("СВОИМИ СЛОВАМИ", text, name)
            self.assertIn("по одной карточке", text, name)
            self.assertIn("web_search", text, name)
            self.assertNotIn("present_files", text, name)
            self.assertNotIn("search(", text, name)
            self.assertIn("disable-model-invocation: true", text, name)
        self.assertIn("IAD", self.skill("iad"))
        self.assertIn("/domain-find <домен> <вопрос>", self.skill("domain-find"))

    def test_mail_skill_handles_both_sources(self):
        text = self.skill("lbz-mail")
        self.assertIn("files", text)
        self.assertIn("saved at", text)
        self.assertIn("Входящие письма", text)
        self.assertIn("present", text)


# =====================================================================================================================
# Письма из вложений чата
# =====================================================================================================================
def fake_mail(subject, mid, plain="Текст письма."):
    return {"subject": subject, "from": "Иванов Иван <ivan@example.org>", "to": ["Петров <p@example.org>"], "cc": [], "bcc": [],
            "date": dt.datetime(2026, 11, 20, 12, 30, tzinfo=dt.timezone.utc), "message_id": mid, "in_reply_to": "",
            "attachments": [], "plain": plain, "html": "", "rtf": ""}


class AttachmentSourceTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.me = make_domain(self.tmp, PERSONAL, {"Заметки/Идея.md": "Идея.\n"})
        self.doms = Domains(self.tmp, PERSONAL)
        self.inbox = self.me / "Входящие письма"
        real = self.tmp / "share" / "attachments"
        self.sha = "5d" + "f0" * 31
        folder = real / "v1" / "files" / self.sha[:2] / self.sha
        folder.mkdir(parents=True)
        self.att = folder / "Письмо для вложения.msg"
        self.att.write_bytes(b"fake1")
        home = self.tmp / "dshhome"
        home.mkdir()
        os.symlink(str(real), str(home / "attachments"))                    # как в контуре: папка вложений – symlink
        self.att_dir = str(home / "attachments")
        self.via_link = str(home / "attachments" / "v1" / "files" / self.sha[:2] / self.sha / "Письмо для вложения.msg")
        self.mails = {"Письмо для вложения.msg": fake_mail("Вложенное письмо", "<att1@example.org>")}

    def reader(self, path):
        return dict(self.mails[path.name])

    def do_import(self, files=None, **kw):
        return mail.import_inbox(self.doms.personal_domain(), reader=self.reader, files=files, attachments_dir=self.att_dir, **kw)

    def test_attachment_through_symlink_is_imported_and_left_in_place(self):
        r = self.do_import([self.via_link])
        self.assertEqual([c["path"] for c in r["created"]], ["Письма/2026-11-20 Вложенное письмо.md"])
        self.assertEqual(r["created"][0]["from"], "вложение чата")
        self.assertTrue(self.att.exists())
        self.assertEqual(self.att.read_bytes(), b"fake1")
        self.assertFalse((self.inbox / "обработано").exists())             # во входящих ничего не создавалось и не двигалось
        text = mail.render_report(r)
        self.assertIn("вложение чата", text)
        self.assertIn("не перемещены и не удалены", text)

    def test_dry_run_changes_nothing(self):
        r = self.do_import([self.via_link], dry_run=True)
        self.assertEqual(len(r["created"]), 1)
        self.assertFalse((self.me / "Письма").exists())

    def test_second_import_of_same_attachment_is_duplicate(self):
        self.do_import([self.via_link])
        r = self.do_import([self.via_link])
        self.assertEqual(r["created"], [])
        self.assertEqual(len(r["duplicates"]), 1)
        self.assertTrue(self.att.exists())

    def test_files_given_means_inbox_is_not_read_unless_asked(self):
        self.inbox.mkdir()
        (self.inbox / "своё.msg").write_bytes(b"x")
        self.mails["своё.msg"] = fake_mail("Из папки", "<inb1@example.org>")
        r = self.do_import([self.via_link])
        self.assertEqual(len(r["created"]), 1)
        self.assertTrue((self.inbox / "своё.msg").exists())
        r = self.do_import([self.via_link], include_inbox=True)                  # оба источника
        self.assertEqual([c["file"] for c in r["created"]], ["своё.msg"])  # вложение уже было (дубль)
        self.assertEqual(len(r["duplicates"]), 1)
        self.assertFalse((self.inbox / "своё.msg").exists())               # из папки – в «обработано»
        self.assertTrue((self.inbox / "обработано" / "своё.msg").exists())
        self.assertTrue(self.att.exists())                                 # вложение не тронуто

    def test_both_sources_in_one_call(self):
        self.inbox.mkdir()
        (self.inbox / "своё.msg").write_bytes(b"x")
        self.mails["своё.msg"] = fake_mail("Из папки", "<inb2@example.org>")
        r = self.do_import([self.via_link], include_inbox=True)
        self.assertEqual(sorted(c["from"] for c in r["created"]), ["Входящие письма", "вложение чата"])
        self.assertIn("указанные файлы (1), папка «Входящие письма»", mail.render_report(r))

    def test_inbox_name_only_and_missing_file(self):
        self.inbox.mkdir()
        (self.inbox / "своё.msg").write_bytes(b"x")
        self.mails["своё.msg"] = fake_mail("Из папки", "<inb3@example.org>")
        r = self.do_import(["своё.msg", "нет-такого.msg"])
        self.assertEqual([c["file"] for c in r["created"]], ["своё.msg"])
        self.assertEqual(r["failed"][0]["file"], "нет-такого.msg")
        self.assertEqual(r["failed"][0]["reason"], "файл не найден")

    def test_not_msg_is_skipped(self):
        txt = self.att.parent / "заметка.txt"
        txt.write_text("текст", encoding="utf-8")
        r = self.do_import([str(txt)])
        self.assertEqual(r["not_msg"], ["заметка.txt"])
        self.assertEqual(r["created"], [])

    def test_paths_outside_allowed_folders_are_refused(self):
        outside = self.tmp / "чужое" / "x.msg"
        outside.parent.mkdir()
        outside.write_bytes(b"x")
        self.mails["x.msg"] = fake_mail("Чужое", "<x@example.org>")
        escape = os.path.join(self.att_dir, "..", "..", "чужое", "x.msg")
        link_in = self.att.parent / "ссылка.msg"
        os.symlink(str(outside), str(link_in))                             # symlink внутри вложений наружу
        for bad in (str(outside), escape, str(link_in), "/etc/passwd", "../чужое/x.msg", str(self.me / "Заметки" / "Идея.md")):
            with self.assertRaises(LbzError, msg=bad) as cm:
                self.do_import([bad])
            self.assertIn("вне разрешённых папок" if os.path.isabs(bad) else "не разрешён", str(cm.exception))
        self.assertTrue(outside.exists())
        self.assertFalse((self.me / "Письма").exists())

    def test_refusal_does_not_import_the_good_ones(self):
        with self.assertRaises(LbzError):
            self.do_import([self.via_link, "/etc/passwd"])
        self.assertFalse((self.me / "Письма").exists())

    def test_no_attachments_dir_means_chat_files_refused_with_hint(self):
        with self.assertRaisesRegex(LbzError, "--attachments-dir"):
            mail.import_inbox(self.doms.personal_domain(), reader=self.reader, files=[self.via_link], attachments_dir="")

    def test_default_attachments_dir_from_dsh_home(self):
        with mock.patch.dict(os.environ, {"DSH_HOME": str(self.tmp / "dshhome")}):
            self.assertEqual(ops.default_attachments_dir(), str(self.tmp / "dshhome" / "attachments"))
        with mock.patch.dict(os.environ, {"DSH_HOME": str(self.tmp / "нет")}):
            self.assertEqual(ops.default_attachments_dir(), "")
        env = {k: v for k, v in os.environ.items() if k != "DSH_HOME"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(ops.default_attachments_dir(), "")


@unittest.skipUnless(msgfactory.AVAILABLE, "нет пакета extract_msg")
class AttachmentThroughMcpTests(TmpCase):
    """Настоящий .msg во «вложении чата»: MCP-сервер читает его по пути из «saved at» (через symlink), вложение остаётся на месте."""

    def setUp(self):
        super().setUp()
        self.me = make_domain(self.tmp / "домены", PERSONAL, {"Заметки/Идея.md": "Идея.\n"})
        real = self.tmp / "share" / "attachments" / "v1" / "files" / "ab" / ("ab" + "0" * 62)
        real.mkdir(parents=True)
        self.att = real / "Письмо для вложения.msg"
        msgfactory.build_msg(self.att, subject="Закупка серверов", body="Нужны два сервера.", sender="Громов Пётр", sender_addr="gromov@example.org",
                             headers="Message-ID: <z7@example.org>\r\nFrom: Громов Пётр <gromov@example.org>\r\nDate: Fri, 20 Nov 2026 12:30:00 +0300\r\n")
        self.home = self.tmp / "dshhome"
        self.home.mkdir()
        os.symlink(str(self.tmp / "share" / "attachments"), str(self.home / "attachments"))
        self.path = str(self.home / "attachments" / "v1" / "files" / "ab" / ("ab" + "0" * 62) / "Письмо для вложения.msg")

    def client(self, extra=(), env=None):
        with mock.patch.dict(os.environ, env or {}):
            c = Client(self.tmp / "домены", extra=list(extra))
        self.addCleanup(c.close)
        c.request("initialize", {"protocolVersion": "2025-11-25"})
        return c

    def test_flag_and_report(self):
        c = self.client(["--attachments-dir", str(self.home / "attachments")])
        text, err = c.call("import_mail", files=[self.path])
        self.assertFalse(err, text)
        self.assertIn("Письма/2026-11-20 Закупка серверов.md", text)
        self.assertIn("вложение чата", text)
        self.assertTrue(os.path.isfile(self.path))
        self.assertTrue((self.me / "Письма" / "2026-11-20 Закупка серверов.md").exists())
        files_line = [l for l in text.split("\n") if l.startswith("Файлы новых КЗ")][0]
        opened = json.loads(files_line.split(": ", 1)[1])
        self.assertEqual(len(opened), 1)
        self.assertTrue(all(os.path.isabs(p) and os.path.isfile(p) for p in opened))

    def test_default_from_dsh_home_env(self):
        c = self.client(env={"DSH_HOME": str(self.home)})
        text, err = c.call("import_mail", files=[self.path], dry_run=True)
        self.assertFalse(err, text)
        self.assertIn("ПРОБНЫЙ ЗАПУСК", text)

    def test_without_flag_or_env_chat_files_are_refused(self):
        env = {k: v for k, v in os.environ.items() if k != "DSH_HOME"}
        with mock.patch.dict(os.environ, env, clear=True):
            c = self.client()
        text, err = c.call("import_mail", files=[self.path])
        self.assertTrue(err)
        self.assertIn("--attachments-dir", text)

    def test_foreign_path_refused_over_mcp(self):
        c = self.client(["--attachments-dir", str(self.home / "attachments")])
        text, err = c.call("import_mail", files=["/etc/passwd"])
        self.assertTrue(err)
        self.assertIn("вне разрешённых папок", text)
        text, err = c.call("import_mail", files={"a": 1})
        self.assertTrue(err)
        self.assertIn("files", text)

    def test_cli_files_argument(self):
        r = subprocess.run([sys.executable, "-B", str(ROOT / "lbz.py"), "--domains", str(self.tmp / "домены"), "--personal", PERSONAL,
                            "mail-import", "--attachments-dir", str(self.home / "attachments"), self.path],
                           capture_output=True, text=True, encoding="utf-8",
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", LBZ_SCOPE_FILE=str(self.tmp / "нет.json")))
        self.assertIn("Письма/2026-11-20 Закупка серверов.md", r.stdout, r.stderr)
        self.assertTrue(os.path.isfile(self.path))


# =====================================================================================================================
# Кодировка писем
# =====================================================================================================================
@unittest.skipUnless(msgfactory.AVAILABLE, "нет пакета extract_msg")
class EncodingTests(TmpCase):
    def build(self, name, **kw):
        p = self.tmp / name
        msgfactory.build_msg(p, **kw)
        return p

    def test_single_byte_mail_without_codepage_is_read_as_cp1251_by_default(self):
        p = self.build("а.msg", subject="Привет мир", body="Текст письма на русском", sender="Иванов Иван", ansi="cp1251")
        d = mail.read_msg(p)
        self.assertEqual(d["subject"], "Привет мир")
        self.assertEqual(d["plain"], "Текст письма на русском")
        self.assertIn("Иванов Иван", d["from"])

    def test_declared_wrong_codepage_is_overridden(self):
        p = self.build("б.msg", subject="Привет мир", body="Текст письма", ansi="cp1251", codepage=1252)
        self.assertEqual(mail.read_msg(p)["subject"], "Привет мир")
        self.assertNotEqual(mail.read_msg(p, encoding="auto")["subject"], "Привет мир")      # без переопределения – кракозябры

    def test_unicode_mail_is_not_broken_by_the_override(self):
        p = self.build("в.msg", subject="Привет мир", body="Текст письма")
        for enc in ("cp1251", "auto", "cp1252", ""):
            d = mail.read_msg(p, encoding=enc)
            self.assertEqual(d["subject"], "Привет мир", enc)
            self.assertEqual(d["plain"], "Текст письма", enc)

    def test_unknown_encoding_is_a_clear_error(self):
        p = self.build("г.msg", subject="Привет", body="Текст", ansi="cp1251")
        with self.assertRaisesRegex(mail.MailError, "неизвестная кодировка"):
            mail.read_msg(p, encoding="no-such-codec")

    def test_fingerprint_without_message_id_does_not_depend_on_encoding(self):
        p = self.build("д.msg", subject="Report Q4 Привет", body="Hello Мир, report 4", sender="Ivan Иванов", sender_addr="ivan@example.org", ansi="cp1251")
        good = mail.read_msg(p, encoding="cp1251")
        bad = mail.read_msg(p, encoding="auto")
        self.assertNotEqual(good["subject"], bad["subject"])
        self.assertEqual(good["message_id"], "")
        self.assertEqual(mail.mail_id(good), mail.mail_id(bad))
        self.assertTrue(mail.mail_id(good).startswith("fp2:"))
        other = dict(good, subject="Report Q5 Привет")
        self.assertNotEqual(mail.mail_id(good), mail.mail_id(other))

    def test_legacy_fingerprint_still_finds_old_duplicates(self):
        me = make_domain(self.tmp / "d", PERSONAL, {"Заметки/Идея.md": "Идея.\n"})
        doms = Domains(self.tmp / "d", PERSONAL)
        m = fake_mail("Без идентификатора", "")
        old_id = mail._legacy_mail_id(m)
        (me / "Письма").mkdir()
        (me / "Письма" / "2026-11-20 Старая.md").write_text("---\nтип: письмо\nmessage_id: %s\n---\n\nТекст.\n" % old_id, encoding="utf-8")
        inbox = me / "Входящие письма"
        inbox.mkdir()
        (inbox / "п.msg").write_bytes(b"x")
        r = mail.import_inbox(doms.personal_domain(), reader=lambda p: dict(m))
        self.assertEqual(r["created"], [])
        self.assertEqual(len(r["duplicates"]), 1)

    def test_import_report_shows_encoding_and_cli_flag(self):
        me = make_domain(self.tmp / "d", PERSONAL, {"Заметки/Идея.md": "Идея.\n"})
        inbox = me / "Входящие письма"
        inbox.mkdir()
        msgfactory.build_msg(inbox / "а.msg", subject="Привет мир", body="Текст письма на русском", sender="Иванов Иван",
                             headers="Message-ID: <e1@example.org>\r\nDate: Fri, 20 Nov 2026 12:30:00 +0300\r\n", ansi="cp1251")
        r = subprocess.run([sys.executable, "-B", str(ROOT / "lbz.py"), "--domains", str(self.tmp / "d"), "--personal", PERSONAL,
                            "mail-import", "--msg-encoding", "cp1251"], capture_output=True, text=True, encoding="utf-8",
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", LBZ_SCOPE_FILE=str(self.tmp / "нет.json")))
        self.assertIn("Кодировка однобайтных писем: cp1251", r.stdout, r.stderr)
        self.assertIn("Письма/2026-11-20 Привет мир.md", r.stdout)

    def test_mcp_msg_encoding_argument(self):
        me = make_domain(self.tmp / "d", PERSONAL, {"Заметки/Идея.md": "Идея.\n"})
        inbox = me / "Входящие письма"
        inbox.mkdir()
        msgfactory.build_msg(inbox / "а.msg", subject="Привет мир", body="Текст письма", ansi="cp1251",
                             headers="Message-ID: <e2@example.org>\r\nDate: Fri, 20 Nov 2026 12:30:00 +0300\r\n")
        c = Client(self.tmp / "d", extra=["--msg-encoding", "auto"])
        self.addCleanup(c.close)
        c.request("initialize", {"protocolVersion": "2025-11-25"})
        text, err = c.call("import_mail", dry_run=True)
        self.assertFalse(err, text)
        self.assertIn("Кодировка однобайтных писем: auto", text)
        self.assertNotIn("Привет мир", text)                               # «auto» верит письму, а оно без кодовой страницы


if __name__ == "__main__":
    unittest.main()
