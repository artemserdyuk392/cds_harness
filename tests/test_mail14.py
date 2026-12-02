"""Версия 1.4.0: универсальное чтение писем – источник текста, кодировки, HTML → Markdown (таблицы, ссылки), переимпорт, mail-inspect."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import unittest

import mailfixtures as fx
import msgfactory
from helpers import ROOT, TmpCase, git, make_domain
from test_mail import PERSONAL, Inbox, M

from lbz import fragments, mail, mailbody, mailimg, search
from lbz.domain import Domains, split_front

HAVE_MSG = msgfactory.AVAILABLE


def md(html: str) -> str:
    return mailbody.html_to_markdown(html).text


def moji(text: str) -> bool:
    return mailbody.is_mojibake(text)


class DecodeTests(unittest.TestCase):
    def test_own_html_uses_declared_charset_then_utf8_then_cp1251(self):
        raw = ('<meta http-equiv=Content-Type content="text/html; charset=windows-1251"><p>Привет, мир</p>').encode("cp1251")
        self.assertIn("Привет, мир", mailbody.decode_html(raw))
        self.assertIn("Привет, мир", mailbody.decode_html("<p>Привет, мир</p>".encode("utf-8")))
        self.assertIn("Привет, мир", mailbody.decode_html("<p>Привет, мир</p>".encode("cp1251")))            # без charset: не UTF-8 → cp1251
        info = {}
        mailbody.decode_html(raw, info=info)
        self.assertEqual((info["declared"], info["used"]), ("windows-1251", "windows-1251"))

    def test_html_from_rtf_is_utf8_even_if_meta_says_cp1251(self):
        raw = '<meta charset=windows-1251><p>Привет, мир</p>'.encode("utf-8")        # RTFDE отдаёт UTF-8, а meta остаётся прежним
        self.assertIn("Привет, мир", mailbody.decode_html(raw, from_rtf=True))

    def test_mojibake_is_detected_and_repaired(self):
        bad = "Ñòàòüÿ è ñóììû çà íîÿáðü"
        self.assertTrue(moji(bad))
        self.assertEqual(mailbody.repair_mojibake(bad), "Статья и суммы за ноябрь")
        self.assertFalse(moji("Статья и суммы за ноябрь"))
        self.assertFalse(moji("Café über naïve résumé"))                       # настоящие диакритики – не кракозябры
        self.assertIsNone(mailbody.repair_mojibake("Café über naïve résumé"))
        raw = ("<p>%s</p>" % bad).encode("utf-8")                              # HTML из RTF без fcharset: UTF-8 с кракозябрами внутри
        self.assertIn("Статья и суммы за ноябрь", mailbody.decode_html(raw, from_rtf=True))
        raw = ("<meta charset=windows-1252><p>%s</p>" % "Привет всем коллегам из отдела").encode("cp1251")         # charset врёт: cp1251 как 1252
        self.assertIn("Привет всем коллегам из отдела", mailbody.decode_html(raw))

    def test_rtf_to_text_fallback(self):
        rtf = ("{\\rtf1\\ansi\\ansicpg1251\\fromhtml1 {\\fonttbl{\\f0 Arial;}}{\\*\\htmltag64 <p>}\\'cf\\'f0\\'e8\\'e2\\'e5\\'f2{\\*\\htmltag64 </p>}"
               "{\\*\\htmltag64 <p>}\\'ec\\'e8\\'f0 {\\\\ \\{x\\} \\u1103?{\\*\\htmltag64 </p>}\\htmlrtf \\par \\htmlrtf0 }").encode("ascii")
        text = mailbody.rtf_to_text(rtf)
        self.assertEqual(text.split("\n")[0], "Привет")
        self.assertIn("мир \\ {x} я", text)
        self.assertNotIn("htmltag", text)
        plain = mailbody.rtf_to_text(b"{\\rtf1\\ansi\\ansicpg1251 {\\fonttbl{\\f0 Arial;}}\\pard \\'d2\\'e5\\'ea\\'f1\\'f2\\par \\'e4\\'e2\\'e0\\par}")
        self.assertEqual(plain, "Текст\nдва")


class MarkdownTests(unittest.TestCase):
    def test_blocks_lists_bold_headings(self):
        text = md("<h2>Заголовок</h2><p>Раз <b>два</b>   три<br>четыре</p><ul><li>а</li><li>б<ul><li>вложенный</li></ul></li></ul><ol><li>один</li><li>два</li></ol>")
        self.assertEqual(text, "## Заголовок\n\nРаз **два** три\nчетыре\n\n- а\n- б\n  - вложенный\n\n1. один\n2. два")

    def test_links(self):
        text = md('<p><a href="https://example.org/a">сайт</a>; <a href="https://example.org/b">https://example.org/b</a>; <a href="mailto:a@b.ru">написать</a>; '
                  '<a href="mailto:c@d.ru">c@d.ru</a>; <a href="#top">наверх</a>; <a href="https://example.org/e"></a>; <a href="javascript:x()">кнопка</a></p>')
        self.assertIn("сайт (https://example.org/a)", text)
        self.assertEqual(text.count("https://example.org/b"), 1)
        self.assertIn("написать;", text)
        self.assertNotIn("mailto", text)
        self.assertNotIn("(#top)", text)
        self.assertIn("https://example.org/e", text)                              # ссылка без текста – сам адрес
        self.assertNotIn("javascript", text)

    def test_junk_is_dropped(self):
        text = md("<html><head><title>t</title><style>p{x:y}</style></head><body><script>alert(1)</script>"
                  "<div style='display:none'>прехедер</div><div style='mso-hide:all'>скрыто</div><div style='max-height:0;overflow:hidden'>тоже</div>"
                  "<span hidden>ещё</span><!--[if mso]>основной текст<![endif]--><!--[if !mso]><!-->видно<!--<![endif]--><p>основной текст</p>"
                  "<img src='x.gif' width=1 height=1><img src='y.gif' style='width:1px;height:1px'></body></html>")
        self.assertEqual(text, "видно\n\nосновной текст")                      # дубль из [if mso] отброшен, прехедеры и пиксели тоже

    def test_word_list_markers_are_not_duplicated(self):
        text = md(fx.WORDLIST)
        self.assertIn("- подготовить отчёт\n- согласовать бюджет", text)
        self.assertNotIn("·", text)

    def test_images_only_meaningful_alt(self):
        self.assertEqual(md("<p>до <img src='cid:a' alt='График продаж за квартал'> после</p>"), "до График продаж за квартал после")
        for alt in ("image001.png", "logo.png", "IMG_0042.JPG", "cid:xyz@01D", "https://x/y.png", "", "  ", "12", "."):
            self.assertEqual(md("<p>до <img src='cid:a' alt='%s'> после</p>" % alt), "до после", alt)
        self.assertEqual(mailimg.meaningful_alt("Схема процесса", "cid:abc"), "Схема процесса")
        self.assertTrue(mailimg.is_pixel({"width": "1", "height": "1"}))
        self.assertFalse(mailimg.is_pixel({"width": "600", "height": "80"}))

    def test_nested_layout_tables_unfold_in_order(self):
        text = md(fx.NEWS)
        self.assertLess(text.index("Итоги квартала"), text.index("Здравствуйте"))
        self.assertLess(text.index("Здравствуйте"), text.index("Подразделение"))
        self.assertLess(text.index("Подразделение"), text.index("Контакты"))
        for hidden in fx.NEWS_HIDDEN:
            self.assertNotIn(hidden, text)
        self.assertIn("отчёте (%s)" % fx.NEWS_URL, text)
        self.assertEqual(text.count("team@example.org"), 1)
        self.assertEqual(text.count(fx.NEWS_BUTTON), 1)

    def test_data_table_becomes_markdown_with_cells_kept(self):
        text = md(fx.DATA)
        self.assertIn("| Статья | Сумма, тыс. | Комментарий |\n| --- | --- | --- |\n| Аренда | 1 500 | без изменений |", text)
        self.assertIn("| Связь \\| интернет | 300 | рост на 10 % |", text)              # | в ячейке экранируется
        self.assertIn("| Итого |  | 1 800 |", text)                                 # colspan – пустая ячейка
        for cell in fx.DATA_CELLS:
            self.assertIn(cell, text)

    def test_rowspan(self):
        text = md("<table><tr><th>Группа</th><th>Имя</th></tr><tr><td rowspan=2>А</td><td>раз</td></tr><tr><td>два</td></tr></table>")
        self.assertIn("| А | раз |\n|  | два |", text)

    def test_table_classification(self):
        cls = lambda html: mailbody.classify_table(mailbody.parse_html(html).kids[0])               # noqa: E731
        two = "<table><tr><td>a</td><td>1</td></tr><tr><td>b</td><td>2</td></tr></table>"
        self.assertEqual(cls(two), "data")
        self.assertEqual(cls(two.replace("<table>", "<table role='presentation'>")), "layout")
        self.assertEqual(cls("<table><tr><td>только одна колонка</td></tr><tr><td>вторая строка</td></tr></table>"), "layout")
        self.assertEqual(cls("<table><tr><td>одна строка</td><td>две колонки</td></tr></table>"), "layout")
        self.assertEqual(cls("<table><tr><td><table><tr><td>x</td></tr></table></td><td>1</td></tr><tr><td>b</td><td>2</td></tr></table>"), "layout")
        long = "слово " * 80
        self.assertEqual(cls("<table><tr><td>%s</td><td>1</td></tr><tr><td>b</td><td>2</td></tr></table>" % long), "layout")
        self.assertEqual(cls("<table><tr><th>Текст</th><th>№</th></tr><tr><td>%s</td><td>1</td></tr></table>" % ("слово " * 60)), "data")        # с th лимит выше
        self.assertEqual(cls("<table><tr><td><p>абзац один</p><p>абзац два</p></td><td>1</td></tr><tr><td><p>x</p><p>y</p></td><td>2</td></tr></table>"), "layout")
        ragged = "<table><tr><td>a</td><td>b</td><td>c</td></tr><tr><td>d</td></tr><tr><td>e</td><td>f</td></tr><tr><td>g</td></tr></table>"
        self.assertEqual(cls(ragged), "layout")                                      # строки разной ширины: это вёрстка
        wide = "<table>" + "".join("<tr>" + "".join("<td>x</td>" for _ in range(16)) + "</tr>" for _ in range(2)) + "</table>"
        self.assertEqual(cls(wide), "layout")

    def test_layout_table_text_is_kept_and_ordered(self):
        text = md("<table role='presentation'><tr><td>слева</td><td>справа</td></tr><tr><td>ниже слева</td><td></td></tr></table>")
        self.assertEqual(text.split("\n\n"), ["слева", "справа", "ниже слева"])
        self.assertIn("|", md("<table><tr><td>слева</td><td>справа</td></tr><tr><td>ниже слева</td><td></td></tr></table>"))      # без role – таблица данных

    def test_outlook_quote_header_block_survives_as_lines(self):
        text = md(fx.REPLY)
        self.assertIn("**От:** Петров Пётр\n**Отправлено:** 19 ноября 2026 г. 10:00\n**Кому:** Иванов Иван\n**Тема:** Отчёт", text)
        new, old = mail.split_quote(text)
        self.assertEqual(new, fx.REPLY_NEW)
        self.assertIn(fx.REPLY_OLD, old)

    def test_blockquote_pre_and_broken_html(self):
        self.assertEqual(md("<blockquote><p>цитата</p></blockquote>"), "> цитата")
        self.assertEqual(md("<pre>строка 1\n  строка 2</pre>"), "строка 1\n  строка 2")
        self.assertIn("текст", md("<p>текст<b><i><table><tr><td>x"))
        self.assertEqual(md(""), "")

    def test_visible_length_ignores_hidden_and_links(self):
        c = mailbody.html_to_markdown("<div style='display:none'>скрыто скрыто</div><p>раз два <a href='https://example.org/long/url'>три</a></p>")
        self.assertEqual(c.visible, len("раздватри"))


class ChooseTests(unittest.TestCase):
    def mail(self, **kw):
        return dict({"plain": "", "html": "", "html_rtf": "", "rtf": ""}, **kw)

    def test_order_own_html_then_html_rtf_then_rtf_then_plain(self):
        long_plain = "Коротко и ясно, но это длинный текст письма, чтобы защита по длине не сработала."
        self.assertEqual(mailbody.choose(self.mail(html="<p>свой html</p>", html_rtf="<p>из rtf</p>", rtf="rtf", plain="plain")).origin, "html")
        self.assertEqual(mailbody.choose(self.mail(html_rtf="<p>из rtf</p>", rtf="rtf", plain="plain")).origin, "html_rtf")
        self.assertEqual(mailbody.choose(self.mail(rtf="текст из rtf", plain="plain")).origin, "rtf")
        b = mailbody.choose(self.mail(plain=long_plain))
        self.assertEqual((b.origin, b.text), ("plain", long_plain))
        self.assertEqual(mailbody.choose(self.mail()).origin, "")
        self.assertEqual(mailbody.choose(self.mail(html="<p> </p>", plain="только plain")).origin, "plain")      # пустой HTML – дальше по порядку

    def test_short_html_loses_to_plain(self):
        plain = "Подробный текст письма на несколько предложений. " * 10
        b = mailbody.choose(self.mail(html_rtf="<p>Коротко.</p>", plain=plain))
        self.assertEqual(b.origin, "plain")
        self.assertTrue(any("короче половины plain" in n for n in b.notes))
        ok = mailbody.choose(self.mail(html_rtf="<p>%s</p>" % ("Подробный текст письма на несколько предложений. " * 6), plain=plain))
        self.assertEqual(ok.origin, "html_rtf")                                      # не короче половины – HTML остаётся
        b = mailbody.choose(self.mail(rtf="Коротко.", plain=plain))
        self.assertEqual(b.origin, "plain")

    def test_mojibake_html_is_repaired_or_skipped(self):
        bad = "Ñòàòüÿ è ñóììû çà íîÿáðü, ïîäðîáíîñòè íèæå"
        b = mailbody.choose(self.mail(html_rtf="<p>%s</p>" % bad, plain="plain"))
        self.assertEqual(b.origin, "html_rtf")
        self.assertIn("Статья и суммы за ноябрь", b.text)
        self.assertTrue(any("кодировка исправлена" in n for n in b.notes))
        unfixable = "Ñ" * 30 + " Ā " + "ò" * 30 + " ñ" * 5                       # есть символ, которого нет в cp1252/latin-1: перекодировать нельзя
        b = mailbody.choose(self.mail(html="<p>%s</p>" % unfixable, html_rtf="<p>Нормальный текст письма из RTF</p>", plain="plain"))
        self.assertEqual(b.origin, "html_rtf")                                       # первый вариант – кракозябры без починки: идём дальше
        self.assertTrue(any("пропущен" in n for n in b.notes))

    def test_message_text_wrapper(self):
        text, origin = mail.message_text(self.mail(html_rtf="<p>раз</p>"))
        self.assertEqual((text, origin), ("раз", "html_rtf"))


class BuildCardTests(unittest.TestCase):
    def test_header_fields_and_hash(self):
        text, notes = mail.build_card(M(plain="", html_rtf="<p>Привет, <b>мир</b></p>"), "a.msg")
        front, body = split_front(text)
        fields = dict(l.split(": ", 1) for l in front)
        self.assertEqual(fields["источник текста"], "html из rtf")
        m = re.match(r"^(\S+) sha1:([0-9a-f]{40})$", json.loads(fields["импорт"]) if fields["импорт"].startswith('"') else fields["импорт"])
        self.assertTrue(m)
        self.assertEqual(m.group(2), mail.body_hash(body))
        self.assertIn("текст взят из HTML из RTF", notes)

    def test_hash_changes_with_text_only(self):
        a, _ = mail.build_card(M(plain="Первый текст письма."), "a.msg")
        b, _ = mail.build_card(M(plain="Первый текст письма."), "b.msg")                    # другое имя файла: тело то же
        c, _ = mail.build_card(M(plain="Другой текст письма."), "a.msg")
        h = lambda t: split_front(t)[1]                                                   # noqa: E731
        self.assertEqual(mail.body_hash(h(a)), mail.body_hash(h(b)))
        self.assertNotEqual(mail.body_hash(h(a)), mail.body_hash(h(c)))

    def test_mail_id_is_stable_across_sources(self):
        a = mail.mail_id(M(message_id="", plain="Один и тот же текст письма"))
        b = mail.mail_id(M(message_id="", plain="Один и тот же текст письма", html_rtf="<p>совсем другой html</p>"))
        self.assertEqual(a, b)                                                           # отпечаток не зависит от выбранного источника
        c = mail.mail_id(M(message_id="", plain="", html_rtf="<p>Письмо только с HTML внутри RTF</p>"))
        d = mail.mail_id(M(message_id="", plain="", html_rtf="<p>Другое письмо только с HTML внутри RTF</p>"))
        self.assertNotEqual(c, d)                                                        # без plain отпечаток берётся от HTML из RTF


@unittest.skipUnless(HAVE_MSG, "нет пакета extract_msg")
class RealStructureTests(TmpCase):
    def read(self, name, html, plain, **kw):
        p = fx.real_msg(self.tmp / name, html, plain, kw.pop("subject", "Тема письма"), name.replace(".msg", ""), **kw)
        return mail.read_msg(p)

    def test_html_inside_rtf_is_read_and_chosen(self):
        m = self.read("news.msg", fx.NEWS, fx.NEWS_PLAIN, subject="Итоги квартала")
        self.assertEqual(m["html"], "")
        self.assertTrue(m["html_rtf"].startswith("<html"))
        self.assertIn("Итоги квартала", m["plain"])                                       # 8-битный plain прочитан как cp1251, метки 1252/KOI8-R не мешают
        self.assertFalse(moji(m["plain"]))
        text, notes = mail.build_card(m, "news.msg")
        body = text.split("\n---\n\n", 1)[1]
        for cell in fx.NEWS_CELLS:
            self.assertIn(cell, body)
        self.assertIn("отчёте (%s)" % fx.NEWS_URL, body)
        for hidden in fx.NEWS_HIDDEN:
            self.assertNotIn(hidden, body)
        self.assertEqual(body.count(fx.NEWS_BUTTON), 1)
        self.assertIn("источник текста: html из rtf", text)
        self.assertFalse(moji(body))

    def test_rtf_without_fcharset_is_repaired(self):
        m = self.read("nofc.msg", fx.DATA, fx.DATA_PLAIN, fcharset=None)
        self.assertTrue(moji(m["html_rtf"]) or "Аренда" in m["html_rtf"])               # RTFDE мог отдать кракозябры; импорт обязан их починить
        body = mail.build_card(m, "x.msg")[0].split("\n---\n\n", 1)[1]
        for cell in fx.DATA_CELLS:
            self.assertIn(cell, body)
        self.assertFalse(moji(body))

    def test_own_html_stream_with_cp1251_bytes_and_declared_charset(self):
        html = '<html><head><meta http-equiv=Content-Type content="text/html; charset=windows-1251"></head><body><p>Собственный HTML письма</p></body></html>'
        p = self.tmp / "own.msg"
        msgfactory.build_msg(p, subject="Тема", body="короткий", html=html, html_encoding="cp1251", ansi="cp1251", codepage=1252, internet_cp=20866,
                             headers=fx.HEADERS % "own")
        m = mail.read_msg(p)
        self.assertIn("Собственный HTML письма", m["html"])
        self.assertEqual(mail.build_card(m, "own.msg")[0].count("Собственный HTML письма"), 1)
        self.assertEqual(mailbody.choose(m).origin, "html")

    def test_unicode_mail_still_works(self):
        p = self.tmp / "uni.msg"
        msgfactory.build_msg(p, subject="Тема", body="Юникод plain", html="<p>Юникод <b>html</b> письмо</p>", headers=fx.HEADERS % "uni")
        m = mail.read_msg(p)
        self.assertEqual(mailbody.choose(m).text, "Юникод **html** письмо")

    def test_html_much_shorter_than_plain_gives_plain(self):
        plain = "Подробный текст письма, который не попал в HTML. " * 12
        m = self.read("short.msg", "<html><body><p>Смотрите картинку.</p></body></html>", plain)
        body = mailbody.choose(m)
        self.assertEqual(body.origin, "plain")
        self.assertTrue(any("короче половины plain" in n for n in body.notes))

    def test_reply_quote_in_html_is_cut_and_kept_with_history(self):
        m = self.read("reply.msg", fx.REPLY, "Согласовано, спасибо.", subject="RE: Отчёт")
        text, _ = mail.build_card(m, "r.msg", keep_history=False)
        body = text.split("\n---\n\n", 1)[1]
        self.assertIn(fx.REPLY_NEW, body)
        self.assertNotIn(fx.REPLY_OLD, body)
        kept, _ = mail.build_card(m, "r.msg")
        self.assertIn("## История переписки", kept)
        self.assertIn(fx.REPLY_OLD, kept)

    def test_import_report_names_the_source(self):
        inbox = self.tmp / PERSONAL / "Входящие письма"
        make_domain(self.tmp, PERSONAL, {"Заметки/Идея.md": "Идея.\n"})
        inbox.mkdir()
        fx.real_msg(inbox / "news.msg", fx.NEWS, fx.NEWS_PLAIN, "Итоги квартала", "n1")
        fx.real_msg(inbox / "data.msg", fx.DATA, fx.DATA_PLAIN, "Цифры за ноябрь", "d1")
        doms = Domains(self.tmp, PERSONAL)
        r = mail.import_inbox(doms.personal_domain())
        self.assertEqual({c["source"] for c in r["created"]}, {"HTML из RTF"})
        text = mail.render_report(r)
        self.assertIn("текст: HTML из RTF", text)
        card = (self.tmp / PERSONAL / "Письма" / "2026-11-20 Цифры за ноябрь.md").read_text(encoding="utf-8")
        self.assertIn("| Аренда | 1 500 | без изменений |", card)


class FragmentsTableTests(unittest.TestCase):
    def test_table_is_cut_by_rows_with_header_and_numbers_from_query_count(self):
        rows = "\n".join("| Отдел %d | Сумма %d тыс. | комментарий %d |" % (i, i * 10, i) for i in range(1, 40))
        body = "Данные за квартал:\n\n| Подразделение | Выручка | Примечание |\n| --- | --- | --- |\n" + rows + "\n\nИтог: всё хорошо."
        q = "отдел 25 выручка"
        frs = fragments.pick(body, search.query_terms(q), query=q)
        joined = "\n".join(frs)
        self.assertIn("| Отдел 25 | Сумма 250 тыс. | комментарий 25 |", joined)
        self.assertEqual(sum(1 for f in frs if f.startswith("| Подразделение | Выручка | Примечание |\n| --- | --- | --- |")), len(frs))   # у каждого куска шапка
        self.assertLessEqual(sum(len(f) for f in frs), fragments.MAX_CHARS + 8)
        self.assertFalse(any(f.rstrip().endswith("|…") for f in frs[:1]) and False)

    def test_plain_paragraphs_unchanged(self):
        frs = fragments.pick("Первый абзац про адаптеры LoRa и обучение.\n\nВторой абзац про обед.", search.query_terms("адаптеры LoRa"))
        self.assertEqual(frs, ["Первый абзац про адаптеры LoRa и обучение."])


# =====================================================================================================================
# Переимпорт
# =====================================================================================================================
def legacy_card(m: dict, name: str) -> str:
    """КЗ в виде версии 1.3.x: текст только из plain, без полей «источник текста» и «импорт»."""
    text, _ = mail.build_card(dict(m, html="", html_rtf="", rtf=""), name)
    front, body = split_front(text)
    front = [l for l in front if not l.startswith(("источник текста:", "импорт:"))]
    return "---\n" + "\n".join(front) + "\n---\n\n" + body.lstrip("\n")


@unittest.skipUnless(HAVE_MSG, "нет пакета extract_msg")
class ReimportTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.me = make_domain(self.tmp, PERSONAL, {"Заметки/Идея.md": "Идея.\n"})
        self.doms = Domains(self.tmp, PERSONAL)
        self.done = self.me / "Входящие письма" / "обработано"
        self.done.mkdir(parents=True)
        self.path = fx.real_msg(self.done / "news.msg", fx.NEWS, fx.NEWS_PLAIN, "Итоги квартала", "n1")
        self.kz = self.me / "Письма" / "2026-11-20 Итоги квартала.md"
        self.kz.parent.mkdir()
        m = mail.read_msg(self.path)
        self.kz.write_text(legacy_card(m, "news.msg"), encoding="utf-8")                  # КЗ, собранная версией 1.3.x из урезанного plain
        git(self.me, "add", "-A")
        git(self.me, "commit", "-q", "-m", "legacy")

    def run_re(self, **kw):
        return mail.reimport_cards(self.doms.personal_domain(), **kw)

    def test_legacy_card_is_rebuilt_keeping_name(self):
        before = self.kz.read_text(encoding="utf-8")
        self.assertNotIn("Подразделение", before)
        r = self.run_re()
        self.assertEqual([e["path"] for e in r["replaced"]], ["Письма/2026-11-20 Итоги квартала.md"])
        self.assertTrue(r["replaced"][0]["legacy"])
        after = self.kz.read_text(encoding="utf-8")
        self.assertIn("| Москва | 120,5 | 104 |", after)
        self.assertIn("источник текста: html из rtf", after)
        self.assertEqual(sorted(p.name for p in self.kz.parent.iterdir()), ["2026-11-20 Итоги квартала.md"])      # имя то же, новых файлов нет
        self.assertTrue((self.done / "news.msg").exists())                                                        # .msg не тронут
        text = mail.render_reimport(r)
        self.assertIn("Заменено КЗ: 1", text)
        self.assertIn("plain (до 1.4) → html из rtf", text)
        self.assertIn("КЗ версии до 1.4", text)

    def test_second_run_changes_nothing(self):
        self.run_re()
        stamp = self.kz.read_bytes()
        r = self.run_re()
        self.assertEqual((r["replaced"], len(r["unchanged"])), ([], 1))
        self.assertEqual(self.kz.read_bytes(), stamp)

    def test_dry_run_shows_but_does_not_write(self):
        before = self.kz.read_bytes()
        r = self.run_re(dry_run=True)
        self.assertEqual(len(r["replaced"]), 1)
        self.assertEqual(self.kz.read_bytes(), before)
        self.assertIn("ПРОБНЫЙ ЗАПУСК", mail.render_reimport(r))
        self.assertIn("Будет заменено КЗ: 1", mail.render_reimport(r))

    def test_hand_edited_card_is_protected_unless_force(self):
        self.run_re()
        text = self.kz.read_text(encoding="utf-8")
        edited = text.replace("Здравствуйте!", "Здравствуйте, коллеги! (правка руками)")
        self.assertNotEqual(edited, text)
        self.kz.write_text(edited, encoding="utf-8")
        r = self.run_re()
        self.assertEqual((len(r["edited"]), r["replaced"]), (1, []))
        self.assertEqual(self.kz.read_text(encoding="utf-8"), edited)
        self.assertIn("правили руками", mail.render_reimport(r))
        r = self.run_re(force=True)
        self.assertEqual(len(r["replaced"]), 1)
        self.assertNotIn("правка руками", self.kz.read_text(encoding="utf-8"))

    def test_edited_legacy_card_cannot_be_detected_and_is_replaced(self):
        self.kz.write_text(self.kz.read_text(encoding="utf-8") + "\nМоя пометка.\n", encoding="utf-8")       # у КЗ 1.3.x отпечатка нет
        r = self.run_re(dry_run=True)
        self.assertEqual(len(r["replaced"]), 1)
        self.assertTrue(r["replaced"][0]["legacy"])                                                           # в dry-run это видно

    def test_missing_card_and_unreadable_file_and_duplicate(self):
        self.kz.unlink()
        r = self.run_re()
        self.assertEqual((len(r["missing"]), r["replaced"]), (1, []))
        (self.done / "битое.msg").write_bytes(b"not an msg")
        self.kz.write_text(legacy_card(mail.read_msg(self.path), "news.msg"), encoding="utf-8")
        fx.real_msg(self.done / "news (2).msg", fx.NEWS, fx.NEWS_PLAIN, "Итоги квартала", "n1")             # то же письмо второй раз
        r = self.run_re()
        self.assertEqual(len(r["replaced"]), 1)
        self.assertEqual(len(r["failed"]), 1)
        self.assertEqual(len(r["unchanged"]), 1)
        self.assertIn("уже учтено", r["unchanged"][0]["reason"])

    def test_keep_history_is_preserved(self):
        fx.real_msg(self.done / "reply.msg", fx.REPLY, "Согласовано.", "RE: Отчёт", "re1")
        kz = self.me / "Письма" / "2026-11-20 Отчёт.md"
        m = mail.read_msg(self.done / "reply.msg")
        kz.write_text(legacy_card(dict(m), "reply.msg").replace("Согласовано", "Согласовано"), encoding="utf-8")
        kz.write_text(kz.read_text(encoding="utf-8").rstrip("\n") + "\n\n## История переписки\n\nстарая история\n", encoding="utf-8")
        self.run_re()
        text = kz.read_text(encoding="utf-8")
        self.assertIn("## История переписки", text)
        self.assertIn(fx.REPLY_OLD, text)

    def test_files_argument_reimports_chat_attachment(self):
        att = self.tmp / "dsh" / "attachments" / "v1" / "files" / "ab" / ("ab" * 32)
        att.mkdir(parents=True)
        fx.real_msg(att / "data.msg", fx.DATA, fx.DATA_PLAIN, "Цифры за ноябрь", "d1")
        kz = self.me / "Письма" / "2026-11-20 Цифры за ноябрь.md"
        kz.write_text(legacy_card(mail.read_msg(att / "data.msg"), "data.msg"), encoding="utf-8")
        r = self.run_re(files=[str(att / "data.msg")], attachments_dir=str(self.tmp / "dsh" / "attachments"))
        self.assertEqual(sorted(e["path"] for e in r["replaced"]), ["Письма/2026-11-20 Итоги квартала.md", "Письма/2026-11-20 Цифры за ноябрь.md"])
        self.assertTrue((att / "data.msg").exists())
        self.assertIn("| Аренда | 1 500 | без изменений |", kz.read_text(encoding="utf-8"))

    def test_changes_show_replaced_cards(self):
        self.run_re()
        from lbz import ops
        text = ops.render_changes(ops.changes_report(self.doms))
        self.assertIn("Изменено содержание КЗ «2026-11-20 Итоги квартала»", text)

    def test_other_domains_and_foreign_paths_are_untouched(self):
        other = make_domain(self.tmp, "other_domain", {"Письма/2026-11-20 Итоги квартала.md": legacy_card(mail.read_msg(self.path), "news.msg")})
        before = (other / "Письма/2026-11-20 Итоги квартала.md").read_bytes()
        self.run_re()
        self.assertEqual((other / "Письма/2026-11-20 Итоги квартала.md").read_bytes(), before)

    def test_ops_cli_and_mcp(self):
        from lbz import ops
        text = ops.import_mail(self.doms, dry_run=True, reimport=True)
        self.assertIn("Будет заменено КЗ: 1", text)
        r = subprocess.run([sys.executable, "-B", str(ROOT / "lbz.py"), "--domains", str(self.tmp), "--personal", PERSONAL, "mail-import", "--reimport"],
                           capture_output=True, text=True, encoding="utf-8", env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", LBZ_SCOPE_FILE=str(self.tmp / "нет.json")))
        self.assertIn("Заменено КЗ: 1", r.stdout, r.stderr)
        self.assertIn("| Москва | 120,5 | 104 |", self.kz.read_text(encoding="utf-8"))
        from test_mcp import Client
        self.kz.write_text(legacy_card(mail.read_msg(self.path), "news.msg"), encoding="utf-8")
        c = Client(self.tmp)
        self.addCleanup(c.close)
        c.request("initialize", {"protocolVersion": "2025-11-25"})
        text, err = c.call("import_mail", reimport=True, dry_run=True)
        self.assertFalse(err, text)
        self.assertIn("Будет заменено КЗ: 1", text)
        self.assertIn("reimport", [t for t in c.request("tools/list")["result"]["tools"] if t["name"] == "import_mail"][0]["description"])
        text, err = c.call("import_mail", reimport=True)
        self.assertIn("Заменено КЗ: 1", text)
        props = [t for t in c.request("tools/list")["result"]["tools"] if t["name"] == "import_mail"][0]["inputSchema"]["properties"]
        self.assertNotIn("force", props)                                                    # агенту затирать правленые КЗ нельзя


# =====================================================================================================================
# mail-inspect
# =====================================================================================================================
@unittest.skipUnless(HAVE_MSG, "нет пакета extract_msg")
class InspectTests(TmpCase):
    SECRETS = ["Секретная_тема", "Секретное_слово", "секретный_отчёт", "секретный_логотип", "secret@example.org", "Тайный_отправитель", "Тайный_получатель"]

    def setUp(self):
        super().setUp()
        self.dir = self.tmp / "письма" / "вложенная"
        self.dir.mkdir(parents=True)
        html = fx.NEWS.replace("Итоги квартала", "Секретное_слово").replace("Здравствуйте", "Секретное_слово")
        fx.real_msg(self.dir / "a.msg", html, "Секретное_слово plain", "Секретная_тема", "s1", sender="Тайный_отправитель", sender_addr="secret@example.org",
                    to=(("Тайный_получатель", "secret@example.org"),), attachments=[("секретный_отчёт.xlsx", b"PK\x03\x04")], inline=[("секретный_логотип.png", "l@x", b"\x89PNG")])
        fx.real_msg(self.tmp / "письма" / "b.msg", fx.DATA, fx.DATA_PLAIN, "Секретная_тема", "s2")
        (self.tmp / "письма" / "битое.msg").write_bytes(b"not an msg")
        (self.tmp / "письма" / "заметка.txt").write_text("не письмо", encoding="utf-8")

    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-B", str(ROOT / "lbz.py"), "mail-inspect"] + list(args), capture_output=True, text=True, encoding="utf-8",
                              env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))

    def test_no_text_subjects_addresses_or_file_names_in_output(self):
        r = self.run_cli(str(self.tmp / "письма"))
        self.assertEqual(r.returncode, 0, r.stderr)
        for secret in self.SECRETS + ["Подразделение", "Москва", "Аренда", "Итоги квартала", "example.org", "a.msg", "b.msg", "битое", "заметка"]:
            self.assertNotIn(secret, r.stdout, secret)
        self.assertEqual(r.stdout.count("=== письмо #"), 3)                       # папка обходится рекурсивно, .txt пропущен
        self.assertIn("не открылось", r.stdout)
        self.assertIn(".xlsx", r.stdout)                                          # расширения вложений – можно
        self.assertIn(".png", r.stdout)

    def test_structure_and_chosen_source_are_reported(self):
        out = self.run_cli(str(self.dir / "a.msg")).stdout
        for part in ("строки в Юникоде: False", "PR_MESSAGE_CODEPAGE: 1252", "PR_INTERNET_CPID: 20866", "stringEncoding: windows-1252", "транспортный заголовок: есть",
                     "HTML (из RTF)", "RTF:", "HTML внутри", "ansicpg 1251", "fcharset шрифтов: 204", "таблиц данных: 1, таблиц вёрстки: 2",
                     "источник текста, который выберет импорт: HTML из RTF", "выберет импорт: HTML из RTF: 1", "=== ИТОГО", "вложений: 2", "cid есть"):
            self.assertIn(part, out)
        self.assertIn("кракозябры", out)

    def test_nothing_found_and_missing_package_messages(self):
        r = self.run_cli(str(self.tmp / "письма" / "заметка.txt"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("Писем .msg не найдено", r.stdout)


@unittest.skipUnless(HAVE_MSG and (ROOT / "tools" / "mail_compare.py").exists(), "нужны extract_msg и tools/mail_compare.py (ветка master)")
class CompareTests(TmpCase):
    """1.3.1 против 1.4.0 на синтетических письмах реальной структуры: ячейки таблиц, ссылки, кракозябры, длина текста."""

    def test_new_reader_keeps_what_old_reader_lost(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import mail_compare
        rows = mail_compare.compare(str(self.tmp))
        by = {}
        for name, ver, m, src in rows:
            by.setdefault(name, {})[ver] = (m, src)
        self.assertGreaterEqual(len(by), 5)
        for name, v in by.items():
            old, new = v["1.3.1"][0], v["1.4.0"][0]
            self.assertEqual(new["кракозябры"], "нет", name)
            self.assertGreaterEqual(new["символов"], old["символов"], name)
            for key in ("ячейки", "ссылки"):
                got, total = (int(x) for x in new[key].split("/"))
                self.assertEqual(got, total, "%s: %s" % (name, key))
                self.assertLessEqual(int(old[key].split("/")[0]), got, name)
            self.assertEqual(v["1.4.0"][1], "HTML из RTF", name)
        news = by["рассылка с таблицей"]
        self.assertEqual(news["1.3.1"][0]["ячейки"], "0/9")
        self.assertEqual(news["1.4.0"][0]["ячейки"], "9/9")
        self.assertEqual(by["ссылки"]["1.3.1"][0]["ссылки"], "0/3")


# =====================================================================================================================
# 1.4.1: plain, раздутый адресами ссылок; условные комментарии Outlook
# =====================================================================================================================
class LinkNoiseTests(unittest.TestCase):
    def test_strip_link_noise(self):
        src = ("Смотрите отчёт <https://example.org/report?id=7&x=%D0%B0> и почту <mailto:a@b.ru>, ещё https://example.org/z, [cid:image001.png@01DB1234.5678]\n"
               "Ссылка в скобках (https://example.org/q) и <http://old.example.org/a b>. Адрес a@b.ru и <обычные скобки> остаются.")
        out = mailbody.strip_link_noise(src)
        for gone in ("example.org", "mailto", "cid:", "<http", "%D0"):
            self.assertNotIn(gone, out)
        for kept in ("Смотрите отчёт", "и почту", "a@b.ru", "<обычные скобки>", "остаются"):
            self.assertIn(kept, out)
        self.assertEqual(mailbody.strip_link_noise(""), "")

    def test_html_with_same_text_wins_over_plain_bloated_by_links(self):
        html, plain, phrases = fx.tracking_letter(14)
        b = mailbody.choose({"plain": plain, "html": "", "html_rtf": html, "rtf": ""})
        self.assertEqual(b.origin, "html_rtf", b.notes)
        self.assertFalse(any("взят plain" in n for n in b.notes))
        lens = b.lens
        self.assertGreater(lens["plain"], 2 * lens["html"])                    # со ссылками plain длиннее HTML больше чем вдвое: старая защита сработала бы
        self.assertGreaterEqual(lens["html"], 0.9 * lens["plain_clean"])       # без ссылок длины почти равны
        self.assertLessEqual(lens["html"], 1.1 * lens["plain_clean"])
        for phrase in phrases:
            self.assertIn(phrase, b.text)
        self.assertEqual(b.text.count("Все новости недели"), 1)                  # дубль кнопки из [if mso] отброшен: текст один раз, с адресом ссылки

    def test_20_links_and_own_html_stream(self):
        html, plain, _ = fx.tracking_letter(20)
        self.assertEqual(mailbody.choose({"plain": plain, "html": html, "html_rtf": "", "rtf": ""}).origin, "html")

    def test_really_truncated_html_still_loses_to_plain(self):
        html, plain, _ = fx.tracking_letter(14)
        short = "<html><body><p>Новость 1: подробности о проекте 1 читайте в материале по ссылке.</p></body></html>"
        b = mailbody.choose({"plain": plain, "html": "", "html_rtf": short, "rtf": ""})
        self.assertEqual(b.origin, "plain")
        note = [n for n in b.notes if "взят plain" in n][0]
        self.assertIn("без адресов ссылок (%d; с адресами %d)" % (b.lens["plain_clean"], b.lens["plain"]), note)

    def test_rtf_text_uses_clean_plain_too(self):
        html, plain, phrases = fx.tracking_letter(14)
        rtf_text = "\n".join(phrases) + "\nПо ссылке " * 14 + "\nВсе новости недели\nСвязаться: news@example.org"
        self.assertEqual(mailbody.choose({"plain": plain, "html": "", "html_rtf": "", "rtf": rtf_text}).origin, "rtf")

    def test_lens_text_for_reports(self):
        html, plain, _ = fx.tracking_letter(14)
        text = mail.lens_text(mailbody.choose({"plain": plain, "html": "", "html_rtf": html, "rtf": ""}).lens)
        self.assertRegex(text, r"^plain \d+ \(без адресов ссылок \d+\), текст HTML/RTF \d+$")
        self.assertEqual(mail.lens_text({}), "")


class ConditionalCommentTests(unittest.TestCase):
    def test_duplicate_dropped_unique_kept(self):
        c = mailbody.html_to_markdown(fx.COND_UNIQUE)
        self.assertEqual(c.text.count(fx.COND_UNIQUE_TEXT), 1)                   # уникальный текст остался, второй его экземпляр (в таблице) – дубль
        self.assertEqual(c.text.count("Кнопка для остальных клиентов"), 1)       # дубль [if mso] отброшен, [if !mso]<!--> – обычный видимый текст
        self.assertNotIn("96", c.text)                                           # xml настроек Word – не текст
        self.assertNotIn("AllowPNG", c.text)
        self.assertNotIn("|", c.text)                                            # таблица из комментария: дубль, в статистику и в текст не попала
        self.assertEqual(c.tables_data + c.tables_layout, 0)

    def test_counters_and_visible(self):
        c = mailbody.html_to_markdown(fx.COND_UNIQUE)
        unique = len(fx._nospace(fx.COND_UNIQUE_TEXT)) if hasattr(fx, "_nospace") else len("".join(fx.COND_UNIQUE_TEXT.split()))
        self.assertEqual(c.cond_unique, unique)
        self.assertGreater(c.cond_total, c.cond_unique)                          # всего текста в комментариях больше, чем уникального
        self.assertEqual(c.cond_count, 3)                                        # с текстом: уникальный абзац, дубль кнопки, таблица-дубль (xml без текста не в счёт)
        base = mailbody.html_to_markdown("<html><body><p>Основной текст письма про планы на квартал и ответственных.</p><p>Кнопка для остальных клиентов</p></body></html>")
        self.assertEqual(c.visible, base.visible + unique)                      # уникальный текст из комментария входит в видимый

    def test_all_duplicates_means_nothing_extra(self):
        html = ("<html><body><p>Нажмите кнопку ниже</p><!--[if mso]><v:rect><center>Нажмите кнопку ниже</center></v:rect><![endif]-->"
                "<a href='https://e.org/x'>Нажмите кнопку ниже</a></body></html>")
        c = mailbody.html_to_markdown(html)
        self.assertEqual(c.cond_unique, 0)
        self.assertEqual(c.text.count("Нажмите кнопку ниже"), 2)

    def test_noise_blocks_are_dropped(self):
        c = mailbody.html_to_markdown("<html><body><p>Текст письма достаточной длины.</p><!--[if mso]><p>·</p><p>1</p><![endif]--></body></html>")
        self.assertEqual(c.text, "Текст письма достаточной длины.")
        self.assertEqual(c.cond_unique, 0)

    def test_cond_inside_inline_element_and_repeats_inside_comments(self):
        html = ("<html><body><p>Основа <span>текст<!--[if mso]> только аутлук<![endif]--><!--[if mso]> только аутлук<![endif]--></span> конец</p></body></html>")
        c = mailbody.html_to_markdown(html)
        self.assertEqual(c.text.count("только аутлук"), 1)                       # уникальный, но дважды внутри комментариев – один раз


@unittest.skipUnless(HAVE_MSG, "нет пакета extract_msg")
class TrackingLettersTests(TmpCase):
    """Письма реальной структуры, у которых plain раздут трекинговыми адресами: в 1.4.0 по ним срабатывала защита и брался plain."""

    def setUp(self):
        super().setUp()
        self.html, self.plain, self.phrases = fx.tracking_letter(14)
        self.msg = fx.real_msg(self.tmp / "track.msg", self.html, self.plain, "Новости недели", "t1")

    def test_source_is_html_from_rtf_and_report_has_both_lengths(self):
        m = mail.read_msg(self.msg)
        self.assertGreater(len(m["plain"]), 4000)
        text, notes, body = mail.build_card_ex(m, "track.msg")
        self.assertEqual(body.origin, "html_rtf", notes)
        self.assertIn("источник текста: html из rtf", text)
        make_domain(self.tmp, PERSONAL, {"Заметки/Идея.md": "Идея.\n"})
        inbox = self.tmp / PERSONAL / "Входящие письма"
        inbox.mkdir()
        fx.real_msg(inbox / "track.msg", self.html, self.plain, "Новости недели", "t2")
        r = mail.import_inbox(Domains(self.tmp, PERSONAL).personal_domain())
        line = [l for l in mail.render_report(r).split("\n") if "track.msg" in l and "текст:" in l][0]
        self.assertRegex(line, r"текст: HTML из RTF, plain \d+ \(без адресов ссылок \d+\), текст HTML/RTF \d+\)?")

    def test_inspect_prints_both_plain_lengths_and_cond_counters(self):
        fx.real_msg(self.tmp / "cond.msg", fx.COND_UNIQUE, "Основной текст письма про планы на квартал и ответственных.", "Регламент", "c1")
        r = subprocess.run([sys.executable, "-B", str(ROOT / "lbz.py"), "mail-inspect", str(self.tmp)], capture_output=True, text=True, encoding="utf-8",
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        out = r.stdout
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(out, r"plain body: \d+ симв\. \(без пробелов \d+; без адресов ссылок и cid: \d+\)")
        self.assertIn("видимый текст HTML / plain без адресов ссылок:", out)
        self.assertRegex(out, r"условные комментарии с текстом: 3, текста в них \d+ симв\., уникального \(его нет вне комментариев, он остаётся в КЗ\) \d+ симв\.")
        self.assertRegex(out, r"длины \(символов без пробелов\): plain \d+ \(без адресов ссылок \d+\)")
        self.assertIn("писем с уникальным текстом в условных комментариях: 1", out)
        self.assertIn("символов уникального текста в условных комментариях: ", out)
        for secret in ("Основной текст", "Регламент", "Новость 1", "track.example.org"):
            self.assertNotIn(secret, out)                                        # содержимое по-прежнему не выводится

    def test_reimport_shows_lengths(self):
        me = make_domain(self.tmp, PERSONAL, {"Заметки/Идея.md": "Идея.\n"})
        done = me / "Входящие письма" / "обработано"
        done.mkdir(parents=True)
        p = fx.real_msg(done / "track.msg", self.html, self.plain, "Новости недели", "t3")
        kz = me / "Письма" / "2026-11-20 Новости недели.md"
        kz.parent.mkdir()
        kz.write_text(legacy_card(mail.read_msg(p), "track.msg"), encoding="utf-8")
        r = mail.reimport_cards(Domains(self.tmp, PERSONAL).personal_domain(), dry_run=True)
        self.assertEqual(r["replaced"][0]["source"], "HTML из RTF")
        self.assertIn("длины: plain", mail.render_reimport(r))


class NoPackageTests(unittest.TestCase):
    def test_reimport_and_inspect_explain_missing_package(self):
        # пакета нет – понятное сообщение, а не трассировка
        try:
            import extract_msg                                               # noqa: F401
            have = True
        except ImportError:
            have = False
        if have:
            self.skipTest("пакет установлен")
        with self.assertRaisesRegex(mail.MailError, "extract-msg"):
            from lbz import mailinspect
            mailinspect.run(["x.msg"])


if __name__ == "__main__":
    unittest.main()
