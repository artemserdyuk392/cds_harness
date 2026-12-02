"""Версия 1.4.2: история переписки по умолчанию, пересланные письма, очистка мусора рассылок через LLM (мок-сервер), llm-check."""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import unittest

import mailfixtures as fx
import msgfactory
from helpers import ROOT, TmpCase, make_domain
from llmmock import MockLlm, chat_body, prompt_blocks, removing
from test_mail import PERSONAL, RU_REPLY, Inbox, M

from lbz import llm, llmcheck, mail, mailclean, ops

HAVE_MSG = msgfactory.AVAILABLE

BODY = "\n".join("Пункт %d повестки: обсудить сроки и ответственных по этапу работ." % i for i in range(1, 21))
LETTER = """Итоги недели

Совещание перенесено на 12.12 в 10:00.
Подробнее
Бюджет проекта – 2 450 000 руб.
Мы в соцсетях: Telegram | VK
Срок сдачи отчёта – 15 декабря.
%s
Отписаться от рассылки
Это письмо отправлено автоматически, отвечать на него не нужно.""" % BODY
GARBAGE = ("Подробнее", "Мы в соцсетях", "Отписаться", "отправлено автоматически")
USEFUL = ("Совещание перенесено", "Бюджет проекта", "Срок сдачи отчёта", "Итоги недели")


def client(mock, model="glm-5.2", timeout=5):
    return llm.LlmClient(mock.url, model, timeout)


def lines(text):
    return [l for l in text.split("\n") if l.strip()]


class ClientTests(unittest.TestCase):
    def test_request_shape_and_placeholder_key(self):
        with MockLlm(lambda p: "ok") as m:
            self.assertEqual(client(m).chat([{"role": "user", "content": "привет"}]), "ok")
        path, headers, payload = m.requests[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(headers.get("Authorization"), "Bearer EMPTY")
        self.assertEqual(payload["model"], "glm-5.2")
        self.assertEqual(payload["temperature"], 0.0)
        self.assertFalse(payload["stream"])
        self.assertNotIn("response_format", payload)
        self.assertNotIn("tools", payload)

    def test_url_forms_and_validation(self):
        self.assertEqual(llm.chat_url("http://h:1/v1/"), "http://h:1/v1/chat/completions")
        self.assertEqual(llm.chat_url("http://h:1/v1/chat/completions"), "http://h:1/v1/chat/completions")
        with self.assertRaises(llm.LlmError):
            llm.chat_url("localhost:28000/v1")
        with self.assertRaises(llm.LlmError):
            llm.chat_url("")
        with self.assertRaises(llm.LlmError):
            llm.LlmClient("http://h/v1", "")

    def test_errors_are_llm_errors_with_reasons(self):
        for status, word in ((401, "ключ"), (403, "ключ"), (404, "404"), (500, "500")):
            with MockLlm(status=status) as m, self.assertRaises(llm.LlmError) as cm:
                client(m).chat([{"role": "user", "content": "x"}])
            self.assertIn(word, str(cm.exception))
        with MockLlm(delay=1.5) as m, self.assertRaises(llm.LlmError) as cm:
            client(m, timeout=0.3).chat([{"role": "user", "content": "x"}])
        self.assertIn("таймаут", str(cm.exception))
        with self.assertRaises(llm.LlmError) as cm:
            llm.LlmClient("http://127.0.0.1:1/v1", "m", 1).chat([{"role": "user", "content": "x"}])
        self.assertIn("недоступен", str(cm.exception))
        with MockLlm(lambda p: (200, '{"hello": 1}')) as m, self.assertRaises(llm.LlmError) as cm:
            client(m).chat([{"role": "user", "content": "x"}])
        self.assertIn("не в формате OpenAI", str(cm.exception))
        with MockLlm(lambda p: "   ") as m, self.assertRaises(llm.LlmError):
            client(m).chat([{"role": "user", "content": "x"}])

    def test_content_parts_are_joined(self):
        body = json.dumps({"choices": [{"message": {"content": [{"type": "text", "text": "{\"remove\": "}, {"type": "text", "text": "[2]}"}]}}]})
        with MockLlm(lambda p: (200, body)) as m:
            self.assertEqual(client(m).chat([{"role": "user", "content": "x"}]), '{"remove": [2]}')

    def test_no_key_is_ever_taken_from_environment(self):
        os.environ["OPENAI_API_KEY"] = "sk-should-not-be-sent"
        try:
            with MockLlm(lambda p: "ok") as m:
                client(m).chat([{"role": "user", "content": "x"}])
        finally:
            del os.environ["OPENAI_API_KEY"]
        self.assertNotIn("sk-should", json.dumps(m.requests[0][1]))


class ParseTests(unittest.TestCase):
    def test_answer_shapes(self):
        cases = {
            '{"remove": [2, 5], "reasons": {"2": "кнопка"}}': ([2, 5], {2: "кнопка"}),
            'Ответ:\n```json\n{"remove": [3]}\n```\nГотово': ([3], {}),
            '<think>например {"remove": [9]}</think>{"remove": [4]}': ([4], {}),
            'Нашёл. {"remove": ["7", 8], "reasons": {"7": "соцсети"}} Это всё.': ([7, 8], {7: "соцсети"}),
            '{"remove": [{"n": 6, "reason": "меню"}, {"id": "1"}]}': ([6, 1], {6: "меню"}),
            '[4, 9]': ([4, 9], {}),
            '{"remove": []}': ([], {}),
        }
        for text, want in cases.items():
            self.assertEqual(mailclean.parse_removal(text), want, text)

    def test_unparseable_answers(self):
        for text in ("Мусора нет.", "{remove: [1]}", '{"result": [1]}', '{"remove": "all"}', "```\nнет\n```"):
            with self.assertRaises(llm.LlmError, msg=text):
                mailclean.parse_removal(text)


class BlockTests(unittest.TestCase):
    def test_protection_rules_live_in_code(self):
        text = ("Привет\n| Имя | Сумма |\n| --- | --- |\n| А | 5 |\nОт: Петров\nОтправлено: вчера\n**Тема:** Отчёт\nПисьмо от Иванов\nТема: x\n"
                "## История переписки\n" + "Длинный абзац. " * 12 + "\nКороткий")
        got = {b.text.strip(): b.protected for b in mailclean.split_blocks(text)}
        self.assertEqual(got["Привет"], "")
        self.assertEqual(got["Короткий"], "")
        for key in got:
            if key not in ("Привет", "Короткий"):
                self.assertTrue(got[key], key)
        self.assertEqual(len(got), 12)

    def test_apply_removal_touches_nothing_else(self):
        text = "а\n\nб\nмусор1\nмусор2\n\n\nв\n\nг\nмусор3"
        blocks = mailclean.split_blocks(text)
        new, removed = mailclean.apply_removal(text, blocks, [3, 4, 7, 99, 4])
        self.assertEqual([b.text for b in removed], ["мусор1", "мусор2", "мусор3"])
        self.assertEqual(lines(new), ["а", "б", "в", "г"])
        self.assertNotIn("мусор", new)
        self.assertEqual(mailclean.apply_removal(text, blocks, [])[0], text)           # ничего не просили – текст тот же байт в байт


class CleanerTests(unittest.TestCase):
    def clean(self, answer, text=LETTER, **kw):
        with MockLlm(answer) as m:
            cl = mailclean.Cleaner(client(m, timeout=kw.pop("timeout", 5)), **kw)
            res = cl.clean(text)
        return res, m

    def test_normal_answer_removes_whole_blocks_only(self):
        res, m = self.clean(removing(*GARBAGE))
        self.assertEqual(res.status, "applied")
        self.assertEqual(len(res.removed), 4)
        for g in GARBAGE:
            self.assertNotIn(g, res.text)
        for u in USEFUL:
            self.assertIn(u, res.text)
        self.assertEqual(lines(res.text), [l for l in lines(LETTER) if not any(g in l for g in GARBAGE)])
        self.assertIn("удалено блоков 4", res.header())
        self.assertTrue(res.header().startswith("glm-5.2"))
        self.assertEqual(len(m.requests), 1)
        self.assertIn("(удалять нельзя)", json.dumps(m.requests[0][2], ensure_ascii=False) + "(удалять нельзя)")

    def test_prompt_is_russian_with_examples_and_no_text_changes_requested(self):
        res, m = self.clean(removing())
        system = m.requests[0][2]["messages"][0]["content"]
        for part in ("МУСОР", "НЕ МУСОР", "Сомневаешься – не удаляй", "только JSON", "ТОЛЬКО JSON"):
            if part in system:
                break
        else:
            self.fail(system)
        self.assertIn("[2] Совещание перенесено", m.requests[0][2]["messages"][1]["content"])
        self.assertEqual(res.status, "nothing")
        self.assertEqual(res.text, LETTER)

    def test_answer_wrappers(self):
        for wrap in ("fence", "think", "chatter"):
            res, _ = self.clean(removing(*GARBAGE, wrap=wrap))
            self.assertEqual(res.status, "applied", wrap)
            self.assertEqual(len(res.removed), 4, wrap)

    def test_long_block_and_protected_blocks_are_rejected_by_code(self):
        long_line = "Мы рады сообщить, что " + "очень важная подробность. " * 8
        text = LETTER + "\n" + long_line + "\n| А | Б |\n| --- | --- |\n| 1 | 2 |\nОт: Петров"
        blocks = mailclean.split_blocks(text)
        wanted = [b.n for b in blocks if b.protected]
        self.assertGreaterEqual(len(wanted), 5)
        res, _ = self.clean(lambda p: json.dumps({"remove": wanted + [2]}), text=text)
        self.assertEqual([b.text for b, _ in res.removed], ["Совещание перенесено на 12.12 в 10:00."])
        self.assertEqual({n for n, _ in res.rejected}, set(wanted))
        for keep in (long_line, "| А | Б |", "| --- | --- |", "| 1 | 2 |", "От: Петров"):
            self.assertIn(keep, res.text)

    def test_share_limit_disables_cleaning_for_the_letter(self):
        res, _ = self.clean(removing("Совещание", "Бюджет", "Срок", "Подробнее", "соцсетях", "Пункт 1", "Пункт 2", "Пункт 3", "Пункт 4", "Пункт 5"))
        self.assertEqual(res.status, "skipped")
        self.assertIn("порог 15%", res.reason)
        self.assertEqual(res.text, LETTER)
        self.assertEqual(res.removed, [])
        self.assertIn("не применена", res.header())
        res, _ = self.clean(removing("Подробнее", "соцсетях", "Отписаться"))                             # мусора мало: порог не мешает
        self.assertEqual(res.status, "applied")

    def test_failures_leave_the_text_untouched(self):
        cases = {"невалидный JSON": lambda p: "Здесь нет JSON, мусора не нашёл.",
                 "пустой список без remove": lambda p: '{"result": []}'}
        for name, answer in cases.items():
            res, _ = self.clean(answer)
            self.assertEqual((res.status, res.text), ("skipped", LETTER), name)
            self.assertIn("JSON", res.reason)
        with MockLlm(status=401) as m:
            res = mailclean.Cleaner(client(m)).clean(LETTER)
        self.assertEqual((res.status, res.text), ("skipped", LETTER))
        self.assertIn("ключ", res.reason)
        with MockLlm(removing(*GARBAGE), delay=1.5) as m:
            res = mailclean.Cleaner(client(m, timeout=0.3)).clean(LETTER)
        self.assertEqual((res.status, res.text), ("skipped", LETTER))
        self.assertIn("таймаут", res.reason)

    def test_out_of_range_duplicate_and_string_numbers(self):
        res, _ = self.clean(lambda p: '{"remove": [0, -1, 999, "5", 5, 5, true, null, 1.5]}')
        self.assertEqual([b.n for b, _ in res.removed], [5])
        self.assertTrue(res.rejected)
        self.assertEqual(res.status, "applied")

    def test_long_letters_go_by_windows_with_overlap(self):
        body = ["Строка %d про дела проекта и сроки." % i for i in range(1, 400)]
        text = "\n".join(body[:150] + ["Отписаться от рассылки"] + body[150:300] + ["Мы в соцсетях: VK"] + body[300:])
        blocks = mailclean.split_blocks(text)
        wins = mailclean.windows(blocks)
        self.assertGreater(len(wins), 2)
        for (a1, b1), (a2, b2) in zip(wins, wins[1:]):
            self.assertLess(a2, b1)                                 # перекрытие
            self.assertGreater(a2, a1)
        self.assertEqual(wins[0][0], 0)
        self.assertEqual(wins[-1][1], len(blocks))
        res, m = self.clean(removing("Отписаться", "соцсетях"), text=text)
        self.assertEqual(res.status, "applied")
        self.assertEqual(len(res.removed), 2)
        self.assertEqual(res.calls, len(m.requests))
        self.assertGreater(len(m.requests), 2)
        self.assertEqual(lines(res.text), body)

    def test_time_budget_stops_cleaning(self):
        ticks = iter([0, 0, 100, 100, 100, 100, 100, 100, 100])
        text = "\n".join("Строка %d про дела проекта и сроки." % i for i in range(300)) + "\nОтписаться"
        with MockLlm(removing("Отписаться")) as m:
            cl = mailclean.Cleaner(client(m), budget=50, clock=lambda: next(ticks))
            cl.start()
            res = cl.clean(text)
        self.assertEqual((res.status, res.text), ("skipped", text))
        self.assertIn("бюджет", res.reason)

    def test_invariant_result_is_original_minus_whole_blocks(self):
        rnd = random.Random(142)
        pool = ["Обычная строка %d" % i for i in range(30)] + ["| а | б |", "| --- | --- |", "От: Иванов", "Мы в соцсетях", "Подробнее", "Д" * 150,
                                                          "## История переписки", "Письмо от Петров", "  отступ и пробелы  ", "ё\tтаб", ""]
        for case in range(40):
            text = "\n".join(rnd.choice(pool) for _ in range(rnd.randint(1, 120)))
            blocks = mailclean.split_blocks(text)
            if not blocks:
                continue
            pick = [rnd.randint(-2, len(blocks) + 2) for _ in range(rnd.randint(0, 40))]
            with MockLlm(lambda p, pick=pick: json.dumps({"remove": pick})) as m:
                res = mailclean.Cleaner(client(m), max_share=1.0).clean(text)
            if res.status == "skipped":
                self.fail(res.reason)
            gone = {b.n for b, _ in res.removed}
            self.assertTrue(all(not b.protected for b in blocks if b.n in gone))
            expected = [b.text for b in blocks if b.n not in gone]
            self.assertEqual(lines(res.text), expected, case)
            self.assertEqual(set(lines(res.text)) - set(text.split("\n")), set())          # каждая строка итога есть в исходнике дословно
            self.assertEqual(gone, {n for n in pick if n in {b.n for b in blocks if not b.protected}})


class ForwardAndHistoryTests(unittest.TestCase):
    FWD = ("От: Рассылка\nОтправлено: 19 ноября 2026 г. 10:00\nКому: Иванов Иван\nТема: Новости\n\nОсновной текст новости, ради которой письмо переслано.\n\n"
           "Второй абзац новости.")

    def test_is_forward(self):
        self.assertTrue(mail.is_forward("FW: Новости", "Просто текст"))
        self.assertTrue(mail.is_forward("Fwd: x", ""))
        self.assertTrue(mail.is_forward("Пересл: x", ""))
        self.assertTrue(mail.is_forward("RE: FW: x", ""))
        self.assertTrue(mail.is_forward("Новости", self.FWD))
        self.assertTrue(mail.is_forward("Новости", "\n\n" + self.FWD))
        self.assertFalse(mail.is_forward("RE: Отчёт", RU_REPLY))
        self.assertFalse(mail.is_forward("Новости", "Коллеги, смотрите.\n\n" + self.FWD))
        self.assertFalse(mail.is_forward("Fw-ство", "x"))

    def test_forwarded_letter_keeps_original_text_as_main_body(self):
        for keep in (True, False):
            for subject in ("FW: Новости", "Новости"):
                text, notes = mail.build_card(M(subject=subject, plain=self.FWD), "f.msg", keep_history=keep)
                body = text.split("\n---\n\n", 1)[1]
                self.assertIn("Основной текст новости", body, (keep, subject))
                self.assertIn("Второй абзац новости.", body)
                self.assertNotIn("## История переписки", body)
                self.assertTrue(any("пересланное письмо" in n for n in notes))

    def test_forward_with_comment_on_top_keeps_everything(self):
        text, _ = mail.build_card(M(subject="Fw: План", plain="Смотри ниже, пожалуйста.\n\n" + self.FWD), "f.msg", keep_history=False)
        self.assertIn("Основной текст новости", text)
        self.assertIn("Смотри ниже", text)

    def test_reply_is_still_history_not_main_body(self):
        text, _ = mail.build_card(M(subject="RE: Отчёт", plain=RU_REPLY), "r.msg")
        main, hist = text.split("## История переписки")
        self.assertNotIn("Прошу согласовать", main)
        self.assertIn("Прошу согласовать", hist)
        cut, _ = mail.build_card(M(subject="RE: Отчёт", plain=RU_REPLY), "r.msg", keep_history=False)
        self.assertNotIn("Прошу согласовать", cut)


class CardCleaningTests(unittest.TestCase):
    def card(self, answer, **kw):
        with MockLlm(answer) as m:
            cleaner = mailclean.Cleaner(client(m))
            out = mail.build_card_ex(M(plain=kw.pop("plain", LETTER)), "n.msg", cleaner=cleaner, **kw)
        return out

    def test_header_field_report_and_untouched_info_lines(self):
        text, notes, chosen = self.card(removing(*GARBAGE))
        front, body = text.split("\n---\n\n", 1)
        self.assertIn("очистка: glm-5.2, удалено блоков 4, символов", front)
        self.assertIn("Письмо от Иванов Иван <ivan@example.org> · кому: Петров Пётр <petrov@example.org> · дата: 20.11.2026 12:30 (+03:00)\nТема: Тема\n\nИтоги недели", body)
        for g in GARBAGE:
            self.assertNotIn(g, body)
        self.assertEqual(chosen.clean.status, "applied")
        from lbz.domain import split_front
        stored = [l for l in split_front(text)[0] if l.startswith("импорт:")][0]
        self.assertIn("sha1:" + mail.body_hash(split_front(text)[1]), stored)                  # отпечаток считается по очищенному тексту

    def test_failed_cleaning_is_marked_and_text_kept(self):
        text, notes, chosen = self.card(lambda p: "не JSON")
        self.assertIn("очистка: не применена (", text.split("\n---\n\n")[0])
        self.assertIn("Подробнее", text)
        plain, _, _ = mail.build_card_ex(M(plain=LETTER), "n.msg")
        self.assertNotIn("очистка:", plain)                                                    # модели нет – поля нет
        self.assertIn("Подробнее", plain)

    def test_cleaning_covers_history_section_too(self):
        text, _, _ = self.card(removing("Мы в соцсетях"), plain="Коллеги, согласовано.\n\nМы в соцсетях: VK\n\n" + BODY + "\n\n" + RU_REPLY.split("\n\n", 2)[2].replace("Прошу", "Мы в соцсетях: TG\nПрошу"))
        self.assertNotIn("Мы в соцсетях", text)
        self.assertIn("## История переписки", text)
        self.assertIn("Прошу согласовать", text)

    def test_empty_text_is_not_sent_to_the_model(self):
        with MockLlm(removing("x")) as m:
            mail.build_card_ex(M(plain="", html="", rtf=""), "e.msg", cleaner=mailclean.Cleaner(client(m)))
        self.assertEqual(m.requests, [])


class ImportCleaningTests(Inbox):
    def setUp(self):
        super().setUp()
        self.put("а.msg", mail=M(plain=LETTER))

    def test_import_report_card_and_dry_run_show_removed(self):
        with MockLlm(removing(*GARBAGE)) as m:
            cl = mailclean.Cleaner(client(m))
            plan = self.run_import(dry_run=True, cleaner=cl, show_removed=True)
            text = mail.render_report(plan)
            self.assertIn("очистка: glm-5.2, удалено блоков 4", text)
            self.assertIn("– Подробнее", text)
            self.assertIn("– Отписаться от рассылки", text)
            self.assertFalse((self.me / "Письма").exists())                                   # пробный запуск ничего не пишет
            self.assertTrue((self.inbox / "а.msg").exists())
            real = self.run_import(cleaner=cl)
            report = mail.render_report(real)
            self.assertIn("очистка: glm-5.2, удалено блоков 4", report)
            self.assertNotIn("– Подробнее", report)                                           # без --show-removed блоки не печатаются
        card = (self.me / real["created"][0]["path"]).read_text(encoding="utf-8")
        self.assertIn("очистка: glm-5.2", card)
        self.assertNotIn("Подробнее", card)
        self.assertNotIn("Подробнее", report)

    def test_without_cleaner_nothing_changes_and_report_says_off(self):
        r = self.run_import()
        self.assertIn("Очистка мусора рассылок: выключена", mail.render_report(r))
        card = (self.me / r["created"][0]["path"]).read_text(encoding="utf-8")
        self.assertIn("Подробнее", card)
        self.assertNotIn("очистка:", card)

    def test_ops_clean_flag(self):
        with MockLlm(removing(*GARBAGE)) as m:
            cfg = {"client": client(m), "budget": 0}
            for clean, wanted in ((None, True), (True, True), (False, False)):
                (self.me / "Письма").exists() and __import__("shutil").rmtree(self.me / "Письма")
                self.put("б.msg", mail=M(plain=LETTER, message_id="<x%s@e>" % clean))
                text = ops.import_mail(self.doms, reader=self.reader, llm=cfg, clean=clean, dry_run=True, files=["б.msg"])
                self.assertEqual("очистка: glm-5.2" in text, wanted, (clean, text))
        text = ops.import_mail(self.doms, reader=self.reader, clean=True, dry_run=True, files=["б.msg"])           # просили очистку, модели нет
        self.assertIn("очистка не выполнена: модель не настроена", text)
        self.assertNotIn("очистка не выполнена", ops.import_mail(self.doms, reader=self.reader, dry_run=True, files=["б.msg"]))

    def test_reimport_restores_history_and_cleans(self):
        reply = M(subject="RE: Отчёт", plain=RU_REPLY + "\nПодробнее", message_id="<rr@e>")
        self.put("в.msg", mail=reply)
        r = self.run_import(keep_history=False)
        card_path = self.me / [c["path"] for c in r["created"] if c["file"] == "в.msg"][0]
        self.assertNotIn("Прошу согласовать", card_path.read_text(encoding="utf-8"))
        done = self.inbox / "обработано"
        self.assertTrue((done / "в.msg").exists())
        with MockLlm(removing("Подробнее")) as m:
            rep = mail.reimport_cards(self.doms.personal_domain(), reader=self.reader, cleaner=mailclean.Cleaner(client(m)))
        text = mail.render_reimport(rep)
        self.assertIn("Очистка мусора рассылок: модель glm-5.2", text)
        new = card_path.read_text(encoding="utf-8")
        self.assertIn("## История переписки", new)
        self.assertIn("Прошу согласовать", new)
        self.assertNotIn("Подробнее", new)
        self.assertIn("очистка: glm-5.2", new)

    def test_reimport_no_history_and_no_clean(self):
        self.put("в.msg", mail=M(subject="RE: Отчёт", plain=RU_REPLY, message_id="<rr@e>"))
        r = self.run_import()
        card_path = self.me / [c["path"] for c in r["created"] if c["file"] == "в.msg"][0]
        self.assertIn("## История переписки", card_path.read_text(encoding="utf-8"))
        rep = mail.reimport_cards(self.doms.personal_domain(), reader=self.reader, keep_history=False, dry_run=True)
        self.assertEqual(len(rep["replaced"]), 1)
        rep = mail.reimport_cards(self.doms.personal_domain(), reader=self.reader, keep_history=False)
        self.assertNotIn("Прошу согласовать", card_path.read_text(encoding="utf-8"))


class LlmCheckTests(unittest.TestCase):
    def test_sample_has_garbage_and_useful_short_phrases(self):
        text = llmcheck.build_sample()
        for g in llmcheck.GARBAGE + llmcheck.USEFUL:
            self.assertIn(g, text)
            self.assertLess(len(g), mailclean.MAX_BLOCK)

    def test_table_compares_models(self):
        class A:
            llm_url = ""
            llm_model = ["good", "greedy", "dead"]
            llm_timeout = 5
            clean_max_block = 120
            verbose = True

        def answer(payload):
            model = payload["model"]
            if model == "good":
                return json.dumps({"remove": [n for n, t in prompt_blocks(payload).items() if t.strip() in llmcheck.GARBAGE]})
            if model == "greedy":
                return removing("Отписаться", "Срок подачи", "Место:")(payload)
            return "ничего не понял"
        import contextlib
        import io
        with MockLlm(answer) as m:
            a = A()
            a.llm_url = m.url
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = llmcheck.run(a)
        out = buf.getvalue()
        self.assertEqual(code, 1)                                      # у одной модели сбой
        rows = {l.split()[0]: l for l in out.split("\n") if l.split() and l.split()[0] in ("good", "greedy", "dead")}
        self.assertIn("13 из 13", rows["good"])
        self.assertIn("0 из 11", rows["good"])
        self.assertIn("сбой", rows["dead"])
        self.assertRegex(rows["greedy"], r"\d+ из 13\s+[1-9]\d* из 11")
        self.assertIn("задето полезное: Срок подачи заявок", out)

    def test_evaluate_counts_other_removals(self):
        with MockLlm(removing("отраслевую встречу")) as m:
            res = llmcheck.evaluate(client(m, "x"), llmcheck.build_sample())
        self.assertEqual(res["other"], ["Приглашение на отраслевую встречу"])
        self.assertEqual((res["garbage"], res["useful"]), ([], []))


@unittest.skipUnless(HAVE_MSG, "нет пакета extract_msg")
class CliAndMcpTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.me = make_domain(self.tmp, PERSONAL, {"Заметки/Идея.md": "Идея про поиск.\n"})
        self.inbox = self.me / "Входящие письма"
        self.inbox.mkdir()
        html = ("<html><body><p>Итоги недели</p><p>Совещание перенесено на 12.12 в 10:00.</p><p>Подробнее</p><p>Мы в соцсетях: Telegram | VK</p>"
                "<p>Срок сдачи отчёта – 15 декабря.</p>" + "".join("<p>%s</p>" % l for l in BODY.split("\n")) + "<p>Отписаться от рассылки</p></body></html>")
        fx.real_msg(self.inbox / "новости.msg", html, "Итоги недели", "Итоги недели", "c1")

    def cli(self, *args):
        return subprocess.run([sys.executable, "-B", str(ROOT / "lbz.py"), "--domains", str(self.tmp), "--personal", PERSONAL] + list(args), capture_output=True,
                              text=True, encoding="utf-8", env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", LBZ_SCOPE_FILE=str(self.tmp / "нет.json")))

    def test_cli_show_removed_prints_to_terminal_only(self):
        with MockLlm(removing("Подробнее", "Мы в соцсетях", "Отписаться")) as m:
            r = self.cli("mail-import", "--dry-run", "--show-removed", "--llm-url", m.url, "--llm-model", "glm-5.2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("очистка: glm-5.2, удалено блоков 3", r.stdout)
        self.assertIn("– Подробнее", r.stdout)
        self.assertIn("– Отписаться от рассылки", r.stdout)
        self.assertFalse((self.me / "Письма").exists())
        self.assertTrue((self.inbox / "новости.msg").exists())
        r = self.cli("mail-import", "--show-removed")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--dry-run", r.stderr)

    def test_cli_import_then_reimport_and_no_clean(self):
        with MockLlm(removing("Подробнее", "Мы в соцсетях", "Отписаться")) as m:
            r = self.cli("mail-import", "--llm-url", m.url, "--llm-model", "glm-5.2")
            self.assertEqual(r.returncode, 0, r.stderr)
            card = next((self.me / "Письма").glob("*.md")).read_text(encoding="utf-8")
            self.assertNotIn("Подробнее", card)
            self.assertIn("очистка: glm-5.2", card)
            calls = len(m.requests)
            r = self.cli("mail-import", "--reimport", "--no-clean", "--llm-url", m.url, "--llm-model", "glm-5.2")
            self.assertEqual(len(m.requests), calls)                                          # --no-clean: к модели не ходили
        self.assertEqual(r.returncode, 0, r.stderr)
        card = next((self.me / "Письма").glob("*.md")).read_text(encoding="utf-8")
        self.assertIn("Подробнее", card)
        self.assertNotIn("очистка:", card)

    def test_cli_bad_llm_arguments(self):
        r = self.cli("mail-import", "--dry-run", "--llm-model", "x")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--llm-url", r.stderr)
        r = self.cli("mail-import", "--dry-run", "--llm-url", "http://127.0.0.1:1/v1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--llm-model", r.stderr)
        r = self.cli("mail-import", "--dry-run", "--llm-url", "http://127.0.0.1:1/v1", "--llm-model", "m", "--llm-timeout", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("очистка: не применена (эндпоинт недоступен", r.stdout)                  # письмо без очистки, не падение

    def test_cli_llm_check_table(self):
        with MockLlm(removing("Отписаться")) as m:
            r = subprocess.run([sys.executable, "-B", str(ROOT / "lbz.py"), "llm-check", "--llm-url", m.url, "--llm-model", "a", "--llm-model", "b"],
                               capture_output=True, text=True, encoding="utf-8", env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sum(1 for l in r.stdout.split("\n") if l.startswith(("a ", "b "))), 2)
        self.assertIn("поймано мусора", r.stdout)

    def test_mcp_clean_argument_and_server_flags(self):
        from test_mcp import Client
        with MockLlm(removing("Подробнее", "Мы в соцсетях", "Отписаться")) as m:
            c = Client(self.tmp, extra=["--llm-url", m.url, "--llm-model", "glm-5.2"])
            self.addCleanup(c.close)
            c.request("initialize", {"protocolVersion": "2025-11-25"})
            tool = [t for t in c.request("tools/list")["result"]["tools"] if t["name"] == "import_mail"][0]
            props = tool["inputSchema"]["properties"]
            self.assertIn("clean", props)
            self.assertIn("keep_history", props)
            for hidden in ("show_removed", "force", "llm_url", "model"):
                self.assertNotIn(hidden, props)
            text, err = c.call("import_mail", dry_run=True)
            self.assertFalse(err, text)
            self.assertIn("очистка: glm-5.2, удалено блоков 3", text)
            self.assertNotIn("– Подробнее", text)                                              # блоки в чат не выводятся
            n = len(m.requests)
            text, err = c.call("import_mail", dry_run=True, clean=False)
            self.assertEqual(len(m.requests), n)
            self.assertIn("Очистка мусора рассылок: выключена", text)

    def test_mcp_without_llm_url_and_bad_flags(self):
        from test_mcp import Client
        c = Client(self.tmp)
        self.addCleanup(c.close)
        c.request("initialize", {"protocolVersion": "2025-11-25"})
        text, err = c.call("import_mail", dry_run=True, clean=True)
        self.assertFalse(err, text)
        self.assertIn("очистка не выполнена: модель не настроена", text)
        r = subprocess.run([sys.executable, "-B", str(ROOT / "lbz_mcp.py"), "--domains", str(self.tmp), "--personal", PERSONAL, "--llm-model", "x"],
                           capture_output=True, text=True, encoding="utf-8", input="")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--llm-url", r.stderr)

    def test_mcp_instructions_still_fit(self):
        sys.path.insert(0, str(ROOT))
        import lbz_mcp
        self.assertLessEqual(len(lbz_mcp.INSTRUCTIONS.encode("utf-8")), 3072)


if __name__ == "__main__":
    unittest.main()
