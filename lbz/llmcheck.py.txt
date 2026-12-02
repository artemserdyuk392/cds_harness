"""lbz.py llm-check: сравнение моделей для очистки писем на синтетическом письме. Письмо собрано здесь же: мусор рассылки и короткие полезные фразы
вперемешку (в том числе похожие на мусор по виду). Для каждой модели считаем, сколько мусора поймано и сколько полезного задето, и сколько заняли ответы."""

from __future__ import annotations

import time

from . import llm, mailclean
from .domain import LbzError

# Мусор: строки, которые очистка должна убрать.
GARBAGE = [
    "Если письмо отображается некорректно, откройте его в браузере",
    "Просмотреть в браузере",
    "[Подробнее]",
    "Читать далее »",
    "Мы в соцсетях: Telegram | VK | YouTube | Дзен",
    "Скачайте приложение в App Store и Google Play",
    "Поделиться: Facebook Twitter LinkedIn",
    "Вы получили это письмо, потому что подписаны на рассылку «Новости отрасли»",
    "Отписаться от рассылки",
    "Управление подпиской | Политика конфиденциальности | Условия использования",
    "Это письмо отправлено автоматически, отвечать на него не нужно.",
    "© 2026 ООО «Пример-Медиа». Все права защищены.",
    "Не печатайте это письмо без необходимости – берегите природу",
]

# Полезное короткое: эти строки задевать нельзя (часть похожа на служебные).
USEFUL = [
    "Срок подачи заявок – до 15 марта.",
    "Стоимость участия: 12 000 руб., оплата по счёту.",
    "Начало в 10:00, регистрация с 9:30.",
    "Место: переговорная 5.12, здание Б.",
    "Важно: пароль к архиву придёт отдельным письмом.",
    "Ответить на приглашение нужно до пятницы.",
    "Отписаться от рассылки можно только через администратора домена – напишите ему.",
    "Контакт организатора: отдел закупок, внутренний 1234.",
    "Подробнее о правилах допуска – в приложенном регламенте.",
    "Не опаздывайте: вход по списку, при себе пропуск.",
    "Условия участия для подрядчиков отличаются – см. ниже.",
]

LONG = ("В рамках отраслевой встречи пройдут доклады о результатах прошлого года, обсуждение изменений в порядке закупок и закрытая сессия вопросов "
        "и ответов для подрядчиков; материалы будут доступны участникам после мероприятия.")

DATA_TABLE = ["| Секция | Время | Докладчик |", "| --- | --- | --- |", "| Закупки | 10:30 | Отдел закупок |", "| Договоры | 11:15 | Юридический отдел |"]


def build_sample() -> str:
    """Синтетическое письмо рассылки: непустые строки, мусор и полезное вперемешку."""
    g, u = GARBAGE, USEFUL
    lines = [g[0], g[1], "", "Приглашение на отраслевую встречу", "", LONG, "", u[0], u[1], g[2], "", u[2], u[3], g[3], "", u[4], u[5], "", "Программа:", ""] + DATA_TABLE
    lines += ["", u[6], u[7], g[4], g[5], "", u[8], u[9], u[10], "", g[6], g[7], g[8], g[9], g[10], g[11], g[12]]
    return "\n".join(lines)


def evaluate(client, text: str, max_block: int = mailclean.MAX_BLOCK) -> dict:
    """Прогон одной модели: словарь с итогами. Любой сбой – в поле error (письмо остаётся без очистки)."""
    cleaner = mailclean.Cleaner(client, max_block=max_block)
    start = time.monotonic()
    res = cleaner.clean(text, enforce_share=False)
    spent = time.monotonic() - start
    removed = [b.text.strip() for b, _ in res.removed]
    return {"model": client.model, "status": res.status, "error": res.reason if res.status == "skipped" else "", "seconds": spent,
            "garbage": [x for x in removed if x in GARBAGE], "useful": [x for x in removed if x in USEFUL],
            "other": [x for x in removed if x not in GARBAGE and x not in USEFUL], "rejected": len(res.rejected), "calls": res.calls}


def render_table(rows: list, verbose: bool = False) -> str:
    head = ["модель", "поймано мусора", "задето полезного", "отклонено кодом", "время, с", "итог"]
    data = []
    for r in rows:
        data.append([r["model"], "%d из %d" % (len(r["garbage"]), len(GARBAGE)), "%d из %d" % (len(r["useful"]), len(USEFUL)), str(r["rejected"]),
                     "%.1f" % r["seconds"], ("сбой: " + r["error"]) if r["error"] else "ок"])
    widths = [max(len(head[i]), *(len(row[i]) for row in data)) for i in range(len(head))]
    fmt = lambda row: "  ".join(c.ljust(widths[i]) for i, c in enumerate(row)).rstrip()   # noqa: E731
    out = [fmt(head), fmt(["-" * w for w in widths])] + [fmt(row) for row in data]
    if verbose:
        for r in rows:
            out.append("")
            out.append("%s:" % r["model"])
            out += ["  пропущен мусор: " + x for x in GARBAGE if x not in r["garbage"]] if not r["error"] else []
            out += ["  задето полезное: " + x for x in r["useful"]]
            out += ["  удалено прочее: " + x for x in r["other"]]
    out.append("")
    out.append("Лучше та модель, у которой мусора поймано больше, а полезного задето 0: полезное удалять нельзя. Письмо синтетическое, собрано в модуле llmcheck.")
    return "\n".join(out)


def run(a, client_factory=None) -> int:
    """a: разобранные аргументы (llm_url, llm_model – список, llm_timeout, clean_max_block, verbose). client_factory(url, model, timeout) – для тестов."""
    factory = client_factory or (lambda url, model, timeout: llm.LlmClient(url, model, timeout))
    text = build_sample()
    rows = []
    for model in a.llm_model:
        try:
            client = factory(a.llm_url, model, a.llm_timeout)
        except LbzError as e:
            raise LbzError(str(e)) from None
        rows.append(evaluate(client, text, a.clean_max_block))
    print(render_table(rows, getattr(a, "verbose", False)))
    return 0 if all(not r["error"] for r in rows) else 1
