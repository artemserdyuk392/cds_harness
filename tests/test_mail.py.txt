"""Импорт писем .msg: очистка и сборка КЗ (без extract_msg), папка входящих, дубли, MCP, и интеграция на синтетических .msg."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import msgfactory
from helpers import ROOT, TmpCase, git, make_domain

from lbz import mail, ops, scope as scopes, search
from lbz.domain import Domains, LbzError

PERSONAL = "personal_KB_TestUU"
MSK = dt.timezone(dt.timedelta(hours=3))


def M(**kw) -> dict:
    """Письмо в виде словаря слоя 1."""
    base = {"subject": "Тема", "from": "Иванов Иван <ivan@example.org>", "to": ["Петров Пётр <petrov@example.org>"], "cc": [], "bcc": [],
            "date": dt.datetime(2026, 11, 20, 12, 30, tzinfo=MSK), "message_id": "<m1@example.org>", "in_reply_to": "",
            "attachments": [], "plain": "Добрый день!\nОтчёт готов.", "html": "", "rtf": ""}
    base.update(kw)
    return base


RU_REPLY = ("Коллеги, согласовано.\n\nС уважением,\nИван Иванов\nОтдел анализа\n\n"
            "От: Петров Пётр\nОтправлено: 19 ноября 2026 г. 10:00\nКому: Иванов Иван\nТема: Отчёт\n\nПрошу согласовать отчёт за ноябрь.")
EN_REPLY = ("Agreed, thanks.\n\n-----Original Message-----\nFrom: Peter\nSent: Thursday, November 19, 2026 10:00 AM\nTo: Ivan\nSubject: Report\n\nPlease approve.")


class HtmlTests(unittest.TestCase):
    def test_paragraphs_lists_tables_links_and_junk(self):
        html = ("<html><head><style>p{color:red}</style><title>t</title></head><body><p>Привет, <b>мир</b>!</p><ul><li>раз</li><li>два</li></ul>"
                "<table><tr><td>Имя</td><td>Сумма</td></tr><tr><td>А</td><td>5&nbsp;000</td></tr></table>"
                "<p>См. <a href='https://example.org/x'>сайт</a> и <a href='https://example.org/y'>https://example.org/y</a></p>"
                "<img src='cid:img1'><script>alert(1)</script><!--[if mso]>Привет, мир<![endif]--></body></html>")
        text = mail.normalize(mail.html_to_text(html))
        self.assertIn("Привет, **мир**!", text)
        self.assertIn("- раз\n- два", text)
        self.assertIn("| Имя | Сумма |\n| --- | --- |\n| А | 5 000 |", text)       # таблица данных – таблица Markdown
        self.assertIn("сайт (https://example.org/x)", text)
        self.assertEqual(text.count("https://example.org/y"), 1)          # ссылка, совпадающая с текстом, не дублируется
        for junk in ("color:red", "alert", "cid:", "<"):
            self.assertNotIn(junk, text)
        self.assertEqual(text.count("Привет"), 1)                           # дубль из условного комментария отброшен

    def test_broken_html_does_not_raise(self):
        self.assertIn("текст", mail.html_to_text("<p>текст<b><i>"))


class QuoteTests(unittest.TestCase):
    def test_russian_outlook_header_block(self):
        main, history = mail.split_quote(RU_REPLY)
        self.assertIn("Коллеги, согласовано.", main)
        self.assertNotIn("Прошу согласовать", main)
        self.assertIn("Прошу согласовать отчёт за ноябрь.", history)
        self.assertTrue(history.startswith("От: Петров Пётр"))

    def test_english_original_message_and_header_block(self):
        main, history = mail.split_quote(EN_REPLY)
        self.assertEqual(main, "Agreed, thanks.")
        self.assertIn("Please approve.", history)
        main, history = mail.split_quote("Sure.\n\nFrom: Peter <p@x.org>\nSent: Monday\nTo: Ivan\nCc: A\nSubject: Re: Plan\n\nold text here")
        self.assertEqual(main, "Sure.")
        self.assertIn("old text here", history)

    def test_markers_original_russian_and_underscore_separator(self):
        main, history = mail.split_quote("Принято в работу, спасибо за информацию.\n\n-----Исходное сообщение-----\nОт: А\nКому: Б\n\nстарое")
        self.assertEqual(main, "Принято в работу, спасибо за информацию.")
        self.assertIn("старое", history)
        main, history = mail.split_quote("Принято в работу, спасибо за информацию.\n\n________________________________\nОт: А\nОтправлено: вчера\nКому: Б\nТема: В\n\nстарое")
        self.assertEqual(main, "Принято в работу, спасибо за информацию.")
        self.assertNotIn("____", main)

    def test_angle_bracket_lines_and_attribution(self):
        main, history = mail.split_quote("Ответ по существу и ещё пара слов.\n\nOn Thu, Nov 19, 2026 at 10:00, Peter wrote:\n> старый текст\n> ещё строка")
        self.assertEqual(main, "Ответ по существу и ещё пара слов.")
        self.assertIn("> старый текст", history)
        main, history = mail.split_quote("Ответ по существу и ещё пара слов.\n\n19.11.2026 10:00, Пётр Петров написал:\n> старый\n")
        self.assertEqual(main, "Ответ по существу и ещё пара слов.")
        main, history = mail.split_quote("Вот цитата из документа:\n> важная строка\nи мой вывод по ней, достаточно длинный.")
        self.assertNotIn("важная строка", main)
        self.assertIn("важная строка", history)

    def test_lookalike_line_is_not_a_quote(self):
        text = "Список:\nОт: Иванова просим материалы\nдо пятницы, спасибо."
        self.assertEqual(mail.split_quote(text)[0], text)

    def test_forward_without_comment_keeps_the_text(self):
        main, history = mail.split_quote("\n".join(["От: Петров Пётр", "Отправлено: 19 ноября", "Кому: Иванов", "Тема: Отчёт", "", "Весь текст пересылки."]))
        self.assertIn("Весь текст пересылки.", main)
        self.assertEqual(history, "")


class DisclaimerAndSignatureTests(unittest.TestCase):
    def test_disclaimers_ru_en_and_banner_removed_only_at_the_end(self):
        ru = "Добрый день.\n\nСпасибо за отчёт.\n\nЭто сообщение содержит конфиденциальную информацию и предназначено только для адресата."
        self.assertEqual(mail.strip_disclaimers(ru), "Добрый день.\n\nСпасибо за отчёт.")
        en = "Hello.\n\nThanks.\n\nThis e-mail and any attachments are confidential and intended solely for the addressee."
        self.assertEqual(mail.strip_disclaimers(en), "Hello.\n\nThanks.")
        banner = "[ВНЕШНЕЕ ПИСЬМО] Будьте осторожны со ссылками\n\nТекст письма."
        self.assertEqual(mail.strip_disclaimers("Начало.\n\nСередина.\n\nКонец.\n\nЕщё.\n\n" + banner), "Начало.\n\nСередина.\n\nКонец.\n\nЕщё.\n\nТекст письма.")
        mid = "Обсудим конфиденциальная информация клиентов не покидает контур.\n\nДалее по плану."
        self.assertEqual(mail.strip_disclaimers(mid), mid)

    def test_signature_cut_only_when_short_explicit_block_at_the_end(self):
        self.assertEqual(mail.strip_signature("Текст письма.\n\n--\nИван Иванов\nтел. 123"), "Текст письма.")
        self.assertEqual(mail.strip_signature("Текст письма.\n\nС уважением,\nИван Иванов\nОтдел X"), "Текст письма.")
        self.assertEqual(mail.strip_signature("Text.\n\nBest regards,\nIvan"), "Text.")
        long_tail = "Текст.\n\nС уважением,\n" + "\n".join("строка %d продолжения письма" % i for i in range(12))
        self.assertEqual(mail.strip_signature(long_tail), long_tail)            # длинный блок – это содержание
        self.assertEqual(mail.strip_signature("С уважением,\nИван"), "С уважением,\nИван")      # письмо целиком не подпись
        plain = "Всего доброго, обсудим завтра.\nИван"
        self.assertEqual(mail.strip_signature(plain), plain)


class SubjectAndNameTests(unittest.TestCase):
    def test_prefixes_and_empty_subject(self):
        self.assertEqual(mail.clean_subject("RE: Re: FW: Fwd: Отчёт за ноябрь"), "Отчёт за ноябрь")
        self.assertEqual(mail.clean_subject("Отв: Пересл: Re[2]: План"), "План")
        self.assertEqual(mail.clean_subject("   "), "(без темы)")
        self.assertEqual(mail.clean_subject("RE:"), "(без темы)")
        self.assertEqual(mail.clean_subject("Re:закупка"), "закупка")
        self.assertEqual(mail.clean_subject("Ответственность сторон"), "Ответственность сторон")

    def test_message_id_fallback_is_stable(self):
        a, b = M(message_id=""), M(message_id="")
        self.assertTrue(mail.mail_id(a).startswith("fp2:"))
        self.assertEqual(mail.mail_id(a), mail.mail_id(b))
        self.assertNotEqual(mail.mail_id(a), mail.mail_id(M(message_id="", subject="Другая")))


class BuildCardTests(unittest.TestCase):
    def test_header_search_line_body_and_cleaning(self):
        text, notes = mail.build_card(M(subject="RE: Отчёт: итоги", plain=RU_REPLY, cc=["Сидоров С."], attachments=["отчёт.xlsx"],
                                         in_reply_to="<prev@example.org>"), "Письмо 1.msg", keep_history=False)
        front, body = text.split("\n---\n\n", 1)
        lines = front.split("\n")
        self.assertEqual(lines[0], "---")
        self.assertIn("тип: письмо", lines)
        self.assertIn("message_id: <m1@example.org>", lines)
        self.assertIn("in_reply_to: <prev@example.org>", lines)
        self.assertIn("от: Иванов Иван <ivan@example.org>", lines)
        self.assertIn("кому: Петров Пётр <petrov@example.org>", lines)
        self.assertIn("копия: Сидоров С.", lines)
        self.assertIn("дата: 2026-11-20T12:30:00+03:00", lines)
        self.assertIn('тема: "RE: Отчёт: итоги"', lines)               # двоеточие внутри значения: в кавычках
        self.assertIn("вложения: отчёт.xlsx", lines)
        self.assertIn("исходный файл: Письмо 1.msg", lines)
        self.assertTrue(body.startswith("Письмо от Иванов Иван <ivan@example.org> · кому: Петров Пётр <petrov@example.org> · копия: Сидоров С. · дата: 20.11.2026 12:30 (+03:00)\n"
                                        "Тема: Отчёт: итоги\nВложения (без содержимого): отчёт.xlsx\n\nКоллеги, согласовано."))
        self.assertNotIn("Иван Иванов\nОтдел", body)                    # подпись
        self.assertNotIn("Прошу согласовать", body)                     # цитата
        self.assertTrue(any("цитата прошлой переписки срезана" in n for n in notes))
        self.assertTrue(text.endswith("\n"))
        from lbz.domain import split_front
        self.assertEqual(split_front(text)[0][0], "тип: письмо")        # шапку модуль разбирает без yaml

    def test_history_is_kept_by_default_and_cut_on_request(self):
        text, notes = mail.build_card(M(plain=RU_REPLY), "x.msg")
        self.assertIn("\n## История переписки\n\nОт: Петров Пётр", text)
        self.assertIn("Прошу согласовать отчёт за ноябрь.", text.split("## История переписки")[1])
        self.assertFalse(any("срезана" in n for n in notes))
        cut, notes = mail.build_card(M(plain=RU_REPLY), "x.msg", keep_history=False)
        self.assertNotIn("## История переписки", cut)
        self.assertNotIn("Прошу согласовать", cut)
        self.assertTrue(any("цитата прошлой переписки срезана" in n for n in notes))

    def test_html_only_rtf_only_and_empty(self):
        text, notes = mail.build_card(M(plain="", html="<p>Привет, <b>мир</b></p><ul><li>раз</li></ul>"), "h.msg")
        self.assertIn("Привет, **мир**\n\n- раз", text)
        self.assertTrue(any("HTML" in n for n in notes))
        self.assertIn("источник текста: html", text)
        text, notes = mail.build_card(M(plain="", html="", rtf="Текст из RTF"), "r.msg")
        self.assertIn("Текст из RTF", text)
        text, notes = mail.build_card(M(plain="", html="", rtf=""), "e.msg")
        self.assertIn("в письме нет текста", notes)
        self.assertIn("Тема: Тема", text)

    def test_forward_note_and_many_recipients(self):
        _, notes = mail.build_card(M(subject="Fw: План", plain="Смотри ниже, пожалуйста, это важно.\n\n" + EN_REPLY.split("\n\n", 1)[1]), "f.msg")
        self.assertTrue(any("пересланное письмо" in n for n in notes))
        text, _ = mail.build_card(M(to=["Адресат %d <a%d@x.org>" % (i, i) for i in range(12)]), "m.msg")
        self.assertIn("и ещё 4", text.split("\n---\n\n")[1].split("\n")[0])
        self.assertIn("Адресат 11", text.split("\n---\n\n")[0])      # в шапке получатели полностью

    def test_no_date_has_no_date_line(self):
        text, _ = mail.build_card(M(date=None), "n.msg")
        self.assertIn("дата: \"\"", text)


class Inbox(TmpCase):
    def setUp(self):
        super().setUp()
        self.me = make_domain(self.tmp, PERSONAL, {"Заметки/Идея.md": "Идея про поиск.\n"})
        self.doms = Domains(self.tmp, PERSONAL)
        self.inbox = self.me / "Входящие письма"
        self.mails = {}

    def put(self, name, data=b"fake", **kw):
        self.inbox.mkdir(exist_ok=True)
        (self.inbox / name).write_bytes(data)
        if kw is not None and "mail" in kw:
            self.mails[name] = kw["mail"]

    def reader(self, path):
        m = self.mails[path.name]
        if isinstance(m, Exception):
            raise m
        return dict(m)

    def run_import(self, **kw):
        return mail.import_inbox(self.doms.personal_domain(), reader=self.reader, **kw)


class ImportTests(Inbox):
    def test_first_call_creates_inbox_and_gitignore_and_reports_the_path(self):
        r = self.run_import()
        self.assertTrue(self.inbox.is_dir())
        self.assertTrue(r["inbox_created"])
        self.assertIn(str(self.inbox), mail.render_report(r))
        self.assertEqual((self.me / ".gitignore").read_text(encoding="utf-8"), "Входящие письма/\n")
        self.assertEqual(r["created"], [])

    def test_creates_cards_moves_files_and_reports(self):
        self.put("а.msg", mail=M())
        self.put("б.msg", mail=M(message_id="<m2@x>", subject="RE: Второе письмо", plain=RU_REPLY))
        self.put("брак.msg", mail=mail.MailError("файл не открывается как письмо Outlook (OSError: bad)"))
        self.put("заметка.txt", b"x")
        r = self.run_import()
        self.assertEqual([c["path"] for c in r["created"]], ["Письма/2026-11-20 Тема.md", "Письма/2026-11-20 Второе письмо.md"])
        self.assertEqual([f["file"] for f in r["failed"]], ["брак.msg"])
        self.assertEqual(r["not_msg"], ["заметка.txt"])
        self.assertTrue((self.me / "Письма" / "2026-11-20 Тема.md").is_file())
        self.assertEqual(sorted(p.name for p in (self.inbox / "обработано").iterdir()), ["а.msg", "б.msg"])
        self.assertTrue((self.inbox / "брак.msg").exists())               # неразобранное остаётся на месте
        report = mail.render_report(r)
        for part in ("Создано КЗ: 2", "Дубли (КЗ с таким Message-ID уже есть), пропущено: 0", "Не разобрались: 1", "брак.msg: файл не открывается",
                     "Пропущены файлы не .msg: заметка.txt", "/lbz-changes"):
            self.assertIn(part, report)

    def test_second_run_creates_nothing_and_duplicates_are_skipped(self):
        self.put("а.msg", mail=M())
        self.run_import()
        self.put("копия.msg", mail=M())                                     # то же письмо ещё раз
        self.put("ещё.msg", mail=M(message_id="<new@x>", subject="Новое"))
        r = self.run_import()
        self.assertEqual([d["file"] for d in r["duplicates"]], ["копия.msg"])
        self.assertEqual(r["duplicates"][0]["of"], "Письма/2026-11-20 Тема.md")
        self.assertEqual([c["title"] for c in r["created"]], ["2026-11-20 Новое"])
        self.assertEqual(len(list((self.me / "Письма").iterdir())), 2)
        self.assertTrue((self.inbox / "обработано" / "копия.msg").exists())
        r = self.run_import()
        self.assertEqual((r["created"], r["duplicates"], r["failed"]), ([], [], []))

    def test_duplicate_inside_one_batch(self):
        self.put("1.msg", mail=M())
        self.put("2.msg", mail=M())
        r = self.run_import()
        self.assertEqual(len(r["created"]), 1)
        self.assertEqual(len(r["duplicates"]), 1)

    def test_same_name_gets_time_then_seconds_then_number(self):
        mails = [M(message_id="<a%d@x>" % i, subject="Планёрка", date=dt.datetime(2026, 11, 20, 9, 30, i, tzinfo=MSK)) for i in range(3)]
        mails.append(M(message_id="<a9@x>", subject="Планёрка", date=dt.datetime(2026, 11, 20, 9, 30, 0, tzinfo=MSK)))
        for i, m in enumerate(mails):
            self.put("%d.msg" % i, mail=m)
        titles = [c["title"] for c in self.run_import()["created"]]
        self.assertEqual(titles[0], "2026-11-20 Планёрка")
        self.assertEqual(titles[1], "2026-11-20 Планёрка (09-30)")
        self.assertEqual(titles[2], "2026-11-20 Планёрка (09-30-02)")
        self.assertEqual(len(set(titles)), 4)
        self.assertEqual(len(list((self.me / "Письма").iterdir())), 4)

    def test_name_clash_with_an_existing_card_of_another_message(self):
        (self.me / "Письма").mkdir()
        (self.me / "Письма" / "2026-11-20 Тема.md").write_text("Моя заметка про тему.\n", encoding="utf-8")
        self.put("а.msg", mail=M())
        r = self.run_import()
        self.assertEqual(r["created"][0]["title"], "2026-11-20 Тема (12-30)")
        self.assertEqual((self.me / "Письма" / "2026-11-20 Тема.md").read_text(encoding="utf-8"), "Моя заметка про тему.\n")

    def test_empty_subject_prefixes_and_no_date(self):
        self.put("1.msg", mail=M(subject=""))
        self.put("2.msg", mail=M(message_id="<b@x>", subject="Fw: Отв: Закупка"))
        self.put("3.msg", mail=M(message_id="<c@x>", subject="Без даты", date=None))
        r = self.run_import(today=dt.date(2026, 12, 1))
        titles = [c["title"] for c in r["created"]]
        self.assertEqual(titles[0], "2026-11-20 (без темы)")
        self.assertEqual(titles[1], "2026-11-20 Закупка")
        self.assertTrue(titles[2].endswith(" Без даты"))
        self.assertTrue(any("дата письма не найдена" in n for n in r["notes"]))

    def test_dry_run_changes_nothing(self):
        self.put("а.msg", mail=M())
        before = git(self.me, "status", "--porcelain")
        r = self.run_import(dry_run=True)
        self.assertEqual([c["path"] for c in r["created"]], ["Письма/2026-11-20 Тема.md"])
        self.assertTrue((self.inbox / "а.msg").exists())
        self.assertFalse((self.me / "Письма").exists())
        self.assertFalse((self.me / ".gitignore").exists())
        self.assertFalse((self.inbox / "обработано").exists())
        self.assertIn("ПРОБНЫЙ ЗАПУСК", mail.render_report(r))
        self.assertEqual(git(self.me, "status", "--porcelain"), before)
        shutil.rmtree(str(self.inbox))
        r = mail.import_inbox(self.doms.personal_domain(), dry_run=True, reader=self.reader)
        self.assertFalse(self.inbox.exists())                                # в пробном запуске папка не создаётся
        self.assertIn("будет создана", mail.render_report(r))

    def test_gitignore_is_appended_once_and_keeps_existing_lines(self):
        (self.me / ".gitignore").write_text("*.tmp", encoding="utf-8")
        self.run_import()
        self.run_import()
        self.assertEqual((self.me / ".gitignore").read_text(encoding="utf-8"), "*.tmp\nВходящие письма/\n")

    def test_changes_check_search_and_categories_ignore_the_inbox(self):
        self.put("а.msg", b"x" * 100, mail=M(plain="Годовой бюджет утверждён."))
        self.run_import()
        self.put("новое.msg", b"y" * 100, mail=M())                           # лежит во входящих, не обработано
        me = self.doms.personal_domain()
        self.assertNotIn("Входящие письма", me.categories())
        self.assertEqual(me.card_paths(), ["Заметки/Идея.md", "Письма/2026-11-20 Тема.md"])
        errors, warns = me.check(None)
        self.assertEqual((errors, warns), ([], []))
        lines = me.changes().lines()
        self.assertEqual(sorted(lines), sorted(["Создана КЗ «2026-11-20 Тема» в категории «Письма»", "Создана категория «Письма»"]))
        self.assertEqual(git(self.me, "status", "--porcelain").count("Входящие"), 0)          # .msg не попадают в git
        with self.assertRaisesRegex(LbzError, "служебная папка"):
            me.save_card("Входящие письма", "x", "y", create_category=True)

    def test_search_finds_a_letter_by_sender_recipient_date_and_text(self):
        self.put("а.msg", mail=M(plain="Годовой бюджет утверждён.", cc=["Сидоров С."]))
        self.put("б.msg", mail=M(message_id="<b@x>", subject="Закупка серверов", **{"from": "Громов Пётр <gromov@example.org>"}, plain="Нужны два сервера."))
        self.run_import()
        for query, title in (("письмо от Иванов", "2026-11-20 Тема"), ("письмо от Громов", "2026-11-20 Закупка серверов"),
                             ("петров пётр кому", None), ("годовой бюджет", "2026-11-20 Тема"), ("сидоров копия", "2026-11-20 Тема"),
                             ("20.11.2026", None)):
            hits = ops.search_domains(self.doms, query, sources=["lbz"])["hits"]
            self.assertTrue(hits, query)
            if title:
                self.assertEqual(hits[0]["title"], title, query)
        self.assertEqual(ops.search_domains(self.doms, "письмо от Громов", sources=["lbz"])["hits"][0]["category"], "Письма")
        for name in ("а.msg", "б.msg"):
            self.assertEqual(search.search([(PERSONAL, self.doms.personal_domain())], name.replace(".msg", ""), limit=3).total, 0)

    def test_works_in_a_personal_domain_without_git(self):
        shutil.rmtree(str(self.me / ".git"))
        self.put("а.msg", mail=M())
        r = self.run_import()
        self.assertEqual(len(r["created"]), 1)
        self.assertTrue((self.me / "Письма" / "2026-11-20 Тема.md").is_file())
        with self.assertRaisesRegex(LbzError, "не git-репозиторий"):
            self.doms.personal_domain().changes()

    def test_write_failure_of_move_is_reported_and_self_heals(self):
        self.put("а.msg", mail=M())
        orig = mail._move_processed
        mail._move_processed = lambda *a, **k: (_ for _ in ()).throw(OSError("нет прав"))
        try:
            r = self.run_import()
        finally:
            mail._move_processed = orig
        self.assertTrue(any("файл не перенесён" in n for n in r["notes"]))
        r = self.run_import()
        self.assertEqual([d["file"] for d in r["duplicates"]], ["а.msg"])
        self.assertTrue((self.inbox / "обработано" / "а.msg").exists())

    def test_only_personal_domain_and_scope_are_respected(self):
        with self.assertRaisesRegex(LbzError, "Личный домен не задан"):
            ops.import_mail(Domains(self.tmp, ""), reader=self.reader)
        sc = scopes.write("iad,domains", self.tmp / ".scope.json")
        with self.assertRaisesRegex(LbzError, "выключен пользователем"):
            ops.import_mail(self.doms, scope=sc, reader=self.reader)
        text = ops.import_mail(self.doms, scope=scopes.write("all", self.tmp / ".scope.json"), reader=self.reader)
        self.assertIn("Импорт писем, личный домен", text)

    def test_keep_history_through_import(self):
        self.put("а.msg", mail=M(plain=RU_REPLY))
        self.run_import(keep_history=True)
        self.assertIn("## История переписки", (self.me / "Письма" / "2026-11-20 Тема.md").read_text(encoding="utf-8"))


X500 = "/O=EXCHANGELABS/OU=EXCHANGE ADMINISTRATIVE GROUP (FYDIBOHF23SPDLT)/CN=RECIPIENTS/CN=0a1b2c-ivanov"


def have_tzdata() -> bool:
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo("Europe/Moscow")
        ZoneInfo("Asia/Yekaterinburg")
        return True
    except Exception:                           # noqa: BLE001
        return False


class ExchangeAddressTests(unittest.TestCase):
    def test_smtp_and_x500_detection(self):
        for good in ("ivan@example.org", "a.b-c@mail.example.com", "user@localhost"):
            self.assertTrue(mail.is_smtp(good), good)
        for bad in (X500, "/o=First/cn=x", "Иванов Иван", "", None, "a b@c.d", "ivan@", "@example.org", "x@y/z"):
            self.assertFalse(mail.is_smtp(bad), repr(bad))

    def test_clean_person_never_keeps_x500(self):
        cases = {
            "Иванов Иван <ivan@example.org>": "Иванов Иван <ivan@example.org>",
            "Иванов Иван </O=EXCHANGELABS/CN=ivanov>": "Иванов Иван",
            "Иванов Иван <%s>" % X500: "Иванов Иван",
            X500: "",
            "</O=EXCHANGELABS/CN=ivanov>": "",
            "/O=EXCHANGELABS/CN=ivanov <>": "",
            '"Иванов, Иван" <ivan@example.org>': "Иванов, Иван <ivan@example.org>",
            "ivan@example.org": "ivan@example.org",
            "Просто Имя": "Просто Имя",
            "": "",
        }
        for src, want in cases.items():
            self.assertEqual(mail.clean_person(src), want, src)

    def test_card_has_no_x500_even_if_the_reader_leaked_it(self):
        text, _ = mail.build_card(M(**{"from": "Иванов Иван <%s>" % X500}, to=["Петров <%s>" % X500, X500, "Сидоров С. <s@example.org>"],
                                    cc=["Копия </O=X/CN=c>"], bcc=[X500]), "x.msg")
        self.assertNotIn("/O=", text)
        self.assertNotIn("EXCHANGELABS", text)
        self.assertNotIn("/CN=", text)
        self.assertIn("от: Иванов Иван\n", text)
        self.assertIn("кому: Петров; Сидоров С. <s@example.org>\n", text)
        self.assertIn("копия: Копия\n", text)
        self.assertNotIn("скрытая_копия", text)                          # у скрытой копии нет ни имени, ни SMTP: строки нет
        self.assertTrue(text.split("\n---\n\n")[1].startswith("Письмо от Иванов Иван · кому: Петров; Сидоров С. <s@example.org>"))


class TimezoneTests(Inbox):
    def setUp(self):
        super().setUp()
        if not have_tzdata():
            self.skipTest("в системе нет базы часовых поясов")

    def one(self, date, tz=None, **kw):
        self.put("п.msg", mail=M(date=date, subject="Ночное письмо"))
        args = {} if tz is None else {"tz": tz}
        r = self.run_import(**args, **kw)
        text = (self.me / r["created"][0]["path"]).read_text(encoding="utf-8")
        return r, text

    def test_default_is_moscow_title_date_and_header_follow_it(self):
        r, text = self.one(dt.datetime(2026, 11, 19, 22, 30, tzinfo=dt.timezone.utc))
        self.assertEqual(r["created"][0]["title"], "2026-11-20 Ночное письмо")        # в 01:30 по Москве уже 20 ноября
        self.assertIn("дата: 2026-11-20T01:30:00+03:00", text)
        self.assertIn("дата: 20.11.2026 01:30 (+03:00)", text)
        self.assertIn("Часовой пояс времени писем: Europe/Moscow", mail.render_report(r))

    def test_naive_date_is_utc(self):
        r, text = self.one(dt.datetime(2026, 11, 19, 22, 30))
        self.assertEqual(r["created"][0]["title"], "2026-11-20 Ночное письмо")
        self.assertIn("дата: 2026-11-20T01:30:00+03:00", text)

    def test_header_date_in_other_offset_is_converted_too(self):
        r, text = self.one(dt.datetime(2026, 11, 19, 20, 30, tzinfo=dt.timezone(dt.timedelta(hours=-5))))     # 01:30 UTC 20-го = 04:30 МСК
        self.assertEqual(r["created"][0]["title"], "2026-11-20 Ночное письмо")
        self.assertIn("дата: 2026-11-20T04:30:00+03:00", text)

    def test_other_zone_changes_the_day(self):
        moment = dt.datetime(2026, 11, 19, 19, 30, tzinfo=dt.timezone.utc)
        r, text = self.one(moment)                                                       # Москва: 22:30 19-го
        self.assertEqual(r["created"][0]["title"], "2026-11-19 Ночное письмо")
        shutil.rmtree(str(self.me / "Письма"))
        shutil.rmtree(str(self.inbox / "обработано"))
        r, text = self.one(moment, tz="Asia/Yekaterinburg")                              # Екатеринбург: 00:30 20-го
        self.assertEqual(r["created"][0]["title"], "2026-11-20 Ночное письмо")
        self.assertIn("дата: 2026-11-20T00:30:00+05:00", text)

    def test_utc_zone_needs_no_database(self):
        r, text = self.one(dt.datetime(2026, 11, 19, 22, 30, tzinfo=dt.timezone.utc), tz="UTC")
        self.assertEqual(r["created"][0]["title"], "2026-11-19 Ночное письмо")
        self.assertIn("дата: 2026-11-19T22:30:00+00:00", text)

    def test_no_timezone_database_falls_back_to_fixed_plus_three_with_a_note(self):
        with mock.patch("zoneinfo.ZoneInfo", side_effect=KeyError("нет базы")):
            r, text = self.one(dt.datetime(2026, 11, 19, 22, 30, tzinfo=dt.timezone.utc))
        self.assertIn("дата: 2026-11-20T01:30:00+03:00", text)
        self.assertEqual(r["created"][0]["title"], "2026-11-20 Ночное письмо")
        self.assertTrue(any("фиксированному +03:00" in n for n in r["notes"]))
        self.assertIn("фиксированному +03:00", mail.render_report(r))

    def test_unknown_zone_name_also_falls_back_with_a_note(self):
        r, _ = self.one(dt.datetime(2026, 11, 19, 22, 30, tzinfo=dt.timezone.utc), tz="Нет/Такого")
        self.assertTrue(any("«Нет/Такого» неизвестен" in n for n in r["notes"]))

    def test_fallback_message_id_does_not_depend_on_the_zone(self):
        a = M(message_id="", date=dt.datetime(2026, 11, 19, 22, 30, tzinfo=dt.timezone.utc))
        b = M(message_id="", date=dt.datetime(2026, 11, 20, 1, 30, tzinfo=MSK))
        self.assertEqual(mail.mail_id(a), mail.mail_id(b))


class PackageTests(TmpCase):
    def test_missing_extract_msg_gives_a_clear_error_in_process(self):
        saved = sys.modules.get("extract_msg", "absent")
        sys.modules["extract_msg"] = None                                  # import извлечёт ImportError
        try:
            with self.assertRaises(mail.MailError) as cm:
                mail.read_msg(self.tmp / "x.msg")
        finally:
            if saved == "absent":
                del sys.modules["extract_msg"]
            else:
                sys.modules["extract_msg"] = saved
        self.assertIn("extract-msg", str(cm.exception))
        self.assertIn("0.58.3", str(cm.exception))

    def test_mcp_server_works_without_the_package_and_import_mail_explains(self):
        from test_mcp import Client
        stub = self.tmp / "stub"
        stub.mkdir()
        (stub / "extract_msg.py").write_text("raise ImportError('нет пакета (заглушка теста)')\n", encoding="utf-8")
        me = make_domain(self.tmp / "d", PERSONAL, {"Заметки/Идея.md": "Идея про поиск.\n"})
        (me / "Входящие письма").mkdir()
        (me / "Входящие письма" / "а.msg").write_bytes(b"x")
        c = Client(self.tmp / "d", extra=[])
        c.p.kill()
        c.p.wait()
        for f in (c.p.stdin, c.p.stdout, c.p.stderr):
            f.close()
        c.p = subprocess.Popen([sys.executable, "-B", str(ROOT / "lbz_mcp.py"), "--domains", str(self.tmp / "d"), "--personal", PERSONAL],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env=dict(os.environ, PYTHONPATH=str(stub), LBZ_SCOPE_FILE=str(self.tmp / "no.json")))
        try:
            c.request("initialize", {"protocolVersion": "2025-11-25"})
            text, err = c.call("import_mail")
            self.assertTrue(err)
            self.assertIn("extract-msg", text)
            self.assertIn("остальные инструменты работают", text)
            self.assertFalse(c.call("domains")[1])
            self.assertFalse(c.call("search_my_kb", query="поиск")[1])
            self.assertTrue((me / "Входящие письма" / "а.msg").exists())          # файл не тронут
        finally:
            c.close()


@unittest.skipUnless(msgfactory.AVAILABLE, "нет пакета extract_msg")
class RealMsgTests(Inbox):
    """Настоящие .msg (синтетические, собраны OleWriter) через настоящий extract_msg."""

    def build(self, name, **kw):
        self.inbox.mkdir(exist_ok=True)
        msgfactory.build_msg(self.inbox / name, **kw)

    def real_import(self, **kw):
        return mail.import_inbox(self.doms.personal_domain(), **kw)

    def test_reads_headers_recipients_attachments_and_drops_inline_images(self):
        self.build("а.msg", subject="RE: Отчёт за ноябрь", body="Добрый день!\r\nОтчёт готов.\r\n",
                   headers="Message-ID: <abc123@example.org>\r\nIn-Reply-To: <prev@example.org>\r\nDate: Fri, 20 Nov 2026 12:30:00 +0300\r\n",
                   cc=(("Сидоров С.", "sidorov@example.org"),), bcc=(("Скрытов", "hid@example.org"),),
                   attachments=[("отчёт.xlsx", b"PK\x03\x04")], inline=[("image001.png", "img1@x", b"\x89PNG")])
        d = mail.read_msg(self.inbox / "а.msg")
        self.assertEqual(d["subject"], "RE: Отчёт за ноябрь")
        self.assertEqual(d["to"], ["Петров Пётр <petrov@example.org>"])
        self.assertEqual(d["cc"], ["Сидоров С. <sidorov@example.org>"])
        self.assertEqual(d["bcc"], ["Скрытов <hid@example.org>"])
        self.assertEqual((d["message_id"], d["in_reply_to"]), ("<abc123@example.org>", "<prev@example.org>"))
        self.assertEqual(d["attachments"], ["отчёт.xlsx"])
        self.assertEqual(d["date"].date(), dt.date(2026, 11, 20))
        self.assertIsNotNone(d["date"].tzinfo)
        self.assertIn("ivan@example.org", d["from"])

    def test_full_import_russian_reply_html_rtf_and_duplicates(self):
        stamp = "Message-ID: <%s@example.org>\r\nDate: Fri, 20 Nov 2026 12:30:00 +0300\r\n"
        self.build("ответ.msg", subject="RE: Отчёт", body=RU_REPLY.replace("\n", "\r\n"), headers=stamp % "r1")
        self.build("html.msg", subject="Fw: Таблица", html="<p>Смотрите <a href='https://example.org/t'>таблицу</a></p><ul><li>раз</li></ul>"
                   "<img src='cid:i1'>", headers=stamp % "h1")
        self.build("rtf.msg", subject="Только RTF", rtf_text="Привет из RTF.\nВторая строка.", headers=stamp % "t1")
        self.build("я-копия.msg", subject="RE: Отчёт", body="другой текст", headers=stamp % "r1")
        (self.inbox / "мусор.msg").write_bytes("это не письмо Outlook".encode("utf-8"))
        r = self.real_import()
        self.assertEqual(len(r["created"]), 3, mail.render_report(r))
        self.assertEqual([d["file"] for d in r["duplicates"]], ["я-копия.msg"])
        self.assertEqual([f["file"] for f in r["failed"]], ["мусор.msg"])
        self.assertIn("не открывается", r["failed"][0]["reason"])
        texts = {c["file"]: (self.me / c["path"]).read_text(encoding="utf-8") for c in r["created"]}
        self.assertIn("Коллеги, согласовано.", texts["ответ.msg"])
        self.assertIn("## История переписки", texts["ответ.msg"])                # по умолчанию история остаётся разделом
        self.assertIn("Прошу согласовать", texts["ответ.msg"].split("## История переписки")[1])
        self.assertNotIn("Отдел анализа", texts["ответ.msg"])
        self.assertIn("таблицу (https://example.org/t)", texts["html.msg"])
        self.assertIn("- раз", texts["html.msg"])
        self.assertNotIn("cid:", texts["html.msg"])
        self.assertIn("Привет из RTF.", texts["rtf.msg"])
        self.assertTrue((self.inbox / "мусор.msg").exists())
        again = self.real_import()
        self.assertEqual((again["created"], again["duplicates"]), ([], []))

    def test_exchange_internal_letter_has_smtp_only_and_never_x500(self):
        self.build("внутр.msg", subject="Внутреннее письмо", body="Текст внутреннего письма.", sender="Иванов Иван", sender_addr=None,
                   sender_x500=X500, sender_smtp="ivan@example.org",
                   to=(("Петров Пётр", "petrov@example.org", "/O=EXCHANGELABS/CN=petrov"), ("Без Адреса", None, "/O=EXCHANGELABS/CN=noaddr"),
                       ("Внешний Лиц", "ext@example.com")),
                   cc=(("Копия Копиев", None, "/O=EXCHANGELABS/CN=cc1"),), bcc=(("Скрытов", None, "/O=EXCHANGELABS/CN=hid"),))
        self.build("только-имя.msg", subject="Без SMTP", body="Текст.", sender="Сидоров", sender_addr=None, sender_x500=X500,
                   to=(("Только Имя", None, "/O=X/CN=y"),), when=dt.datetime(2026, 11, 20, 9, 31, tzinfo=msgfactory.UTC))
        d = mail.read_msg(self.inbox / "внутр.msg")
        self.assertEqual(d["from"], "Иванов Иван <ivan@example.org>")
        self.assertEqual(d["to"], ["Петров Пётр <petrov@example.org>", "Без Адреса", "Внешний Лиц <ext@example.com>"])
        self.assertEqual(d["cc"], ["Копия Копиев"])
        self.assertEqual(d["bcc"], ["Скрытов"])
        r = self.real_import()
        self.assertEqual(len(r["created"]), 2, mail.render_report(r))
        for c in r["created"]:
            text = (self.me / c["path"]).read_text(encoding="utf-8")
            for leak in ("/O=", "/o=", "EXCHANGELABS", "/CN=", "/OU="):
                self.assertNotIn(leak, text, c["file"])
        first = (self.me / r["created"][0]["path"]).read_text(encoding="utf-8")
        self.assertIn("от: Иванов Иван <ivan@example.org>", first)
        self.assertIn("кому: Петров Пётр <petrov@example.org>; Без Адреса; Внешний Лиц <ext@example.com>", first)
        second = (self.me / r["created"][1]["path"]).read_text(encoding="utf-8")
        self.assertIn("от: Сидоров\n", second)
        self.assertIn("кому: Только Имя\n", second)

    def test_title_date_does_not_depend_on_the_process_timezone(self):
        """Письмо в 01:30 по Москве без заголовка Date: в контейнере TZ процесса, скорее всего, UTC, дата в названии всё равно московская."""
        if not have_tzdata():
            self.skipTest("в системе нет базы часовых поясов")
        night = dt.datetime(2026, 11, 19, 22, 30, tzinfo=msgfactory.UTC)
        results = {}
        for tz in ("UTC", "America/Los_Angeles", "Pacific/Auckland"):
            shutil.rmtree(str(self.me / "Письма"), ignore_errors=True)
            shutil.rmtree(str(self.inbox), ignore_errors=True)
            self.build("ночь.msg", subject="Ночное письмо", body="Текст.", when=night)
            r = subprocess.run([sys.executable, "-B", str(ROOT / "lbz.py"), "--domains", str(self.tmp), "--personal", PERSONAL, "mail-import"],
                               capture_output=True, text=True, encoding="utf-8", env=dict(os.environ, TZ=tz, PYTHONDONTWRITEBYTECODE="1",
                                                                                         LBZ_SCOPE_FILE=str(self.tmp / "нет.json")))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("Письма/2026-11-20 Ночное письмо.md", r.stdout)
            results[tz] = (self.me / "Письма" / "2026-11-20 Ночное письмо.md").read_text(encoding="utf-8")
        for text in results.values():
            self.assertIn("дата: 2026-11-20T01:30:00+03:00", text)
        shutil.rmtree(str(self.me / "Письма"))
        shutil.rmtree(str(self.inbox))
        self.build("ночь.msg", subject="Ночное письмо", body="Текст.", when=night)
        r = subprocess.run([sys.executable, "-B", str(ROOT / "lbz.py"), "--domains", str(self.tmp), "--personal", PERSONAL, "--tz",
                            "Asia/Yekaterinburg", "mail-import"], capture_output=True, text=True, encoding="utf-8",
                           env=dict(os.environ, TZ="UTC", PYTHONDONTWRITEBYTECODE="1", LBZ_SCOPE_FILE=str(self.tmp / "нет.json")))
        self.assertIn("Письма/2026-11-20 Ночное письмо.md", r.stdout)
        self.assertIn("дата: 2026-11-20T03:30:00+05:00", (self.me / "Письма" / "2026-11-20 Ночное письмо.md").read_text(encoding="utf-8"))

    def test_mcp_server_tz_argument(self):
        if not have_tzdata():
            self.skipTest("в системе нет базы часовых поясов")
        from test_mcp import Client
        self.build("ночь.msg", subject="Ночное письмо", body="Текст.", when=dt.datetime(2026, 11, 19, 19, 30, tzinfo=msgfactory.UTC))
        c = Client(self.tmp, extra=["--tz", "Asia/Yekaterinburg"])
        self.addCleanup(c.close)
        c.request("initialize", {"protocolVersion": "2025-11-25"})
        text, err = c.call("import_mail")
        self.assertFalse(err, text)
        self.assertIn("Часовой пояс времени писем: Asia/Yekaterinburg", text)
        self.assertIn("Письма/2026-11-20 Ночное письмо.md", text)

    def test_end_to_end_through_mcp_and_search(self):
        from test_mcp import Client
        self.build("письмо.msg", subject="Закупка серверов", body="Нужны два сервера для проекта.", sender="Громов Пётр", sender_addr="gromov@example.org",
                   headers="Message-ID: <z1@example.org>\r\nFrom: Громов Пётр <gromov@example.org>\r\nDate: Fri, 20 Nov 2026 12:30:00 +0300\r\n")
        c = Client(self.tmp)
        self.addCleanup(c.close)
        c.request("initialize", {"protocolVersion": "2025-11-25"})
        self.assertIn("import_mail", [t["name"] for t in c.request("tools/list")["result"]["tools"]])
        plan, err = c.call("import_mail", dry_run=True)
        self.assertFalse(err, plan)
        self.assertIn("ПРОБНЫЙ ЗАПУСК", plan)
        self.assertTrue((self.inbox / "письмо.msg").exists())
        done, err = c.call("import_mail")
        self.assertFalse(err, done)
        self.assertIn("Создано КЗ: 1", done)
        hits = json.loads(c.call("search_my_kb", query="письмо от Громов")[0])["hits"]
        self.assertEqual(hits[0]["path"], "Письма/2026-11-20 Закупка серверов.md")
        self.assertIn("Нужны два сервера", c.call("read_card", domain=PERSONAL, path=hits[0]["path"])[0])
        changes, _ = c.call("changes")
        self.assertIn("Создана КЗ «2026-11-20 Закупка серверов» в категории «Письма»", changes)
        self.assertNotIn("Входящие письма", changes)


if __name__ == "__main__":
    unittest.main()
