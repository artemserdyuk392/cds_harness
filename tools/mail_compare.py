#!/usr/bin/env python3
"""Сравнение чтения писем 1.3.1 и 1.4.0 на синтетических письмах реальной структуры (tests/mailfixtures.py): что сохранилось из таблиц, ссылок,
нет ли кракозябр, какова длина текста. Версия 1.3.x брала plain, если он не пуст (урезанная копия без таблиц и ссылок); 1.4.0 выбирает источник
(собственный HTML → HTML из RTF → RTF → plain).

    python3 tools/mail_compare.py            # таблица в стандартный вывод (нужен extract-msg)
"""

from __future__ import annotations

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.dont_write_bytecode = True


def letters():
    """[(имя, html, plain, ожидаемые ячейки, ожидаемые адреса, fcharset)] – набор писем для сравнения."""
    import mailfixtures as fx
    links = ('<html><body><p>Материалы: <a href="https://example.org/a">доклад</a>, <a href="https://example.org/b">презентация</a> и '
             '<a href="https://example.org/c">запись встречи</a>.</p></body></html>')
    return [("рассылка с таблицей", fx.NEWS, fx.NEWS_PLAIN, fx.NEWS_CELLS, [fx.NEWS_URL], 204),
            ("таблица данных", fx.DATA, fx.DATA_PLAIN, fx.DATA_CELLS, [], 204),
            ("таблица данных, RTF без fcharset", fx.DATA, fx.DATA_PLAIN, fx.DATA_CELLS, [], None),
            ("ссылки", links, "Материалы: доклад, презентация и запись встречи.", [], ["https://example.org/a", "https://example.org/b", "https://example.org/c"], 204),
            ("список Word", fx.WORDLIST, "План на неделю:\r\nподготовить отчёт\r\nсогласовать бюджет\r\nСпасибо!", ["подготовить отчёт", "согласовать бюджет"], [], 204)]


def measure(text: str, cells, urls) -> dict:
    from lbz import mailbody
    return {"ячейки": "%d/%d" % (sum(1 for c in cells if c in text), len(cells)), "ссылки": "%d/%d" % (sum(1 for u in urls if u in text), len(urls)),
            "кракозябры": "да" if mailbody.is_mojibake(text) else "нет", "символов": len(text)}


def compare(workdir: str) -> list:
    """Строки сравнения: (письмо, версия, метрики, источник)."""
    import mailfixtures as fx
    from lbz import mail, mailbody
    rows = []
    for i, (name, html, plain, cells, urls, fcharset) in enumerate(letters()):
        path = os.path.join(workdir, "l%d.msg" % i)
        fx.real_msg(path, html, plain, "Тема", "c%d" % i, fcharset=fcharset)
        m = mail.read_msg(path)
        old = mail.normalize(m["plain"])                                   # 1.3.1: plain, если он не пуст
        body = mailbody.choose(m)
        rows.append((name, "1.3.1", measure(old, cells, urls), "plain"))
        rows.append((name, "1.4.0", measure(body.text, cells, urls), body.label))
    return rows


def main() -> int:
    from lbz import mail
    mail.require_package()
    import logging
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory() as d:
        rows = compare(d)
    print("%-36s %-6s %-8s %-8s %-11s %-9s %s" % ("письмо", "версия", "ячейки", "ссылки", "кракозябры", "символов", "источник"))
    for name, ver, m, src in rows:
        print("%-36s %-6s %-8s %-8s %-11s %-9s %s" % (name, ver, m["ячейки"], m["ссылки"], m["кракозябры"], m["символов"], src))
    return 0


if __name__ == "__main__":
    sys.exit(main())
