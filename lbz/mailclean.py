"""Очистка текста письма от мусора рассылок через LLM: только удаление целых блоков.

Протокол. Текст КЗ (Markdown после сборки) режется на пронумерованные блоки: каждая непустая строка (абзац, строка абзаца, пункт списка, строка таблицы)
– отдельный блок. Модель получает блоки с номерами и возвращает ТОЛЬКО JSON со списком номеров на удаление (и по желанию причиной на каждый). Текст от
модели в КЗ не попадает никогда: код удаляет названные блоки целиком, остальные строки остаются байт в байт. Формулировки и ссылки не меняются.

Ограничения живут в коде, а не в промпте:
- удалять можно только блоки короче MAX_BLOCK символов;
- нельзя удалять строки таблиц данных (в том числе заголовок), заголовки пересланных писем («От: … Отправлено: …»), «Письмо от …», «Тема: …»,
  заголовок раздела «История переписки» и блоки длиннее MAX_BLOCK; такие номера, если модель их назвала, отклоняются и попадают в отчёт;
- если модель просит удалить больше MAX_SHARE символов текста, очистка для письма не применяется (пометка в отчёте);
- невалидный JSON, таймаут, ошибка эндпоинта, исчерпанный бюджет времени – письмо сохраняется без очистки, причина в отчёте и в шапке КЗ.

Длинные письма идут окнами по блокам с перекрытием: модель видит контекст соседних блоков; решения по окнам объединяются.

Почему такие значения. MAX_BLOCK = 120: кнопка, навигация и подпись к иконке короче строки, а содержательная фраза («Срок сдачи отчёта – 15 декабря», пункт повестки) в абзац
из нескольких предложений обычно уже не укладывается; всё, что длиннее, лучше сохранить, чем рискнуть смыслом. MAX_SHARE = 0,15: в рассылках мусор – единицы процентов текста;
если модель хочет убрать больше, она, скорее всего, ошиблась (приняла содержание за мусор), и письмо надёжнее оставить как есть.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from . import llm

MAX_BLOCK = 120
MAX_SHARE = 0.15
WINDOW_CHARS = 5000                 # размер окна, символов (блоки показываются модели урезанными до SHOW_CHARS)
WINDOW_BLOCKS = 80
OVERLAP = 6                         # блоков перекрытия между окнами
SHOW_CHARS = 160
MAX_TOKENS = 1500

_HEADER_KEY = re.compile(r"^\s*\**\s*(от|from|отправлено|sent|дата|date|кому|to|копия|cc|тема|subject)\s*\**\s*:", re.I)
_LETTER_HEAD = re.compile(r"^(письмо от |тема: )", re.I)
_HISTORY_HEADING = re.compile(r"^##\s+история переписки\s*$", re.I)

SYSTEM_PROMPT = """Ты помогаешь очистить текст письма-рассылки от служебного мусора. Письмо разбито на пронумерованные блоки (строки). Найди блоки, которые являются мусором, \
и верни ТОЛЬКО JSON такого вида, без пояснений вокруг:
{"remove": [3, 7], "reasons": {"3": "кнопка", "7": "подпись к соцсетям"}}
Если мусора нет, верни {"remove": []}.

МУСОР – короткие блоки без содержания:
- кнопки и призывы: «Подробнее», «Читать далее», «Открыть в браузере», «Посмотреть онлайн», «Отписаться», «Перейти», «Узнать больше»;
- навигация и меню: «Главная · О нас · Контакты», «Назад к списку»;
- повторяющиеся заголовки-плашки рассылки (одно и то же название выпуска несколько раз подряд);
- подписи к соцсетям и иконкам: «Мы в соцсетях», «Telegram», «VK», «Поделиться»;
- служебные строки вёрстки: разделители «···», «---», пустые подписи, «Это письмо отправлено автоматически», номера страниц.

НЕ МУСОР – всё, в чём есть содержание, даже если фраза короткая:
- даты и время («Совещание 12.12 в 10:00»), суммы и числа («Бюджет – 2 450 000 руб.»);
- имена, должности, названия проектов и документов;
- пункты повестки и списков, поручения, вопросы, сроки, адреса, телефоны;
- заголовки разделов, за которыми идёт содержание.
Сомневаешься – не удаляй. Блоки не меняй и не пересказывай: нужны только номера. Строки с пометкой «(удалять нельзя)» не называй."""

USER_TEMPLATE = "Блоки письма:\n{blocks}\n\nВерни только JSON: {{\"remove\": [номера блоков-мусора]}}."


@dataclass
class Block:
    n: int                        # номер для модели (с 1)
    line: int                     # индекс строки в тексте
    text: str                     # строка как есть
    protected: str = ""           # причина, по которой удалять нельзя ("" – можно)


@dataclass
class CleanResult:
    text: str                                     # итог (при неприменённой очистке – исходный текст без изменений)
    status: str = "off"                           # applied | nothing | skipped
    reason: str = ""                              # для skipped: почему
    removed: list = field(default_factory=list)   # [(Block, причина)] – что удалено
    rejected: list = field(default_factory=list)  # [(номер, причина отказа)] – что просила модель, но код не позволил
    requested_chars: int = 0
    total_chars: int = 0
    calls: int = 0
    model: str = ""

    @property
    def removed_chars(self) -> int:
        return sum(len(b.text.strip()) for b, _ in self.removed)

    def header(self) -> str:
        """Строка для шапки КЗ: «glm-5.2, удалено блоков N, символов M» или «не применена (причина)»."""
        if self.status == "applied":
            return "%s, удалено блоков %d, символов %d" % (self.model, len(self.removed), self.removed_chars)
        if self.status == "nothing":
            return "%s, удалено блоков 0, символов 0" % self.model
        return "не применена (%s)" % (self.reason or "причина не указана")


def split_blocks(text: str, max_block: int = MAX_BLOCK) -> list:
    """Блоки текста: каждая непустая строка. Защита от удаления определяется здесь, в коде."""
    blocks = []
    for i, line in enumerate((text or "").split("\n")):
        s = line.strip()
        if not s:
            continue
        reason = ""
        if s.startswith("|"):
            reason = "строка таблицы"
        elif _HEADER_KEY.match(s):
            reason = "заголовок пересланного письма"
        elif _LETTER_HEAD.match(s):
            reason = "шапка письма"
        elif _HISTORY_HEADING.match(s):
            reason = "заголовок раздела истории"
        elif len(s) >= max_block:
            reason = "длинный блок (≥ %d симв.)" % max_block
        blocks.append(Block(len(blocks) + 1, i, line, reason))
    return blocks


def apply_removal(text: str, blocks: list, numbers) -> tuple:
    """(новый текст, [удалённые блоки]). Удаляются строки целиком; остальные строки не меняются ни на символ; подряд идущие пустые строки,
    оставшиеся на месте удалённых, сводятся к одной (пустые строки, между которыми ничего не удаляли, не трогаются). Защищённые блоки и
    несуществующие номера пропускаются: проверка тут, а не в промпте."""
    by_n = {b.n: b for b in blocks}
    drop = {}
    for n in numbers:
        b = by_n.get(n)
        if b is not None and not b.protected:
            drop[b.line] = b
    if not drop:
        return text, []
    lines = text.split("\n")
    dropped_before = [0] * (len(lines) + 1)               # сколько удалено строк среди первых i
    for i in range(len(lines)):
        dropped_before[i + 1] = dropped_before[i] + (1 if i in drop else 0)

    def dropped_between(a: int, b: int) -> bool:           # были ли удаления в строках a+1 … b-1
        return dropped_before[b] - dropped_before[a + 1] > 0

    kept = []
    for i, line in enumerate(lines):
        if i in drop:
            continue
        if not line.strip() and kept and not kept[-1][1].strip() and dropped_between(kept[-1][0], i):
            continue
        kept.append((i, line))
    while kept and not kept[0][1].strip() and dropped_before[kept[0][0]] > 0:
        kept.pop(0)
    while kept and not kept[-1][1].strip() and dropped_before[len(lines)] - dropped_before[kept[-1][0] + 1] > 0:
        kept.pop()
    return "\n".join(line for _, line in kept), [drop[k] for k in sorted(drop)]


def parse_removal(text: str) -> tuple:
    """(номера, {номер: причина}) из ответа модели. Допустимо: {"remove": [1, 2], "reasons": {"1": "кнопка"}}, {"remove": [{"n": 1, "reason": "…"}]},
    просто массив чисел. Подходящее значение берётся из текста устойчиво (рассуждения, блок ```json, лишний текст)."""
    def is_list(v):
        return isinstance(v, list) and all(isinstance(x, int) and not isinstance(x, bool) for x in v)
    # объект {"remove": […]} берём откуда угодно в ответе; голый массив чисел – только если им является весь ответ (или целый блок ```…```):
    # иначе «[1]» из прозы («см. блок [1]») сошло бы за решение удалить блок
    cands = [v for v in llm.json_candidates(text) if isinstance(v, dict) and isinstance(v.get("remove"), list)]
    cands += [v for v in llm.top_level_candidates(text) if is_list(v)]
    if not cands:
        raise llm.LlmError("ответ модели не содержит JSON со списком remove")
    obj = next((v for v in reversed(cands) if isinstance(v, dict)), None)
    if obj is None:
        return list(cands[-1]), {}
    numbers, reasons = [], {}
    for item in obj["remove"]:
        if isinstance(item, bool):
            continue
        if isinstance(item, int):
            numbers.append(item)
        elif isinstance(item, str) and item.strip().isdigit():
            numbers.append(int(item.strip()))
        elif isinstance(item, dict):
            n = next((item[k] for k in ("n", "id", "block", "number", "номер") if k in item), None)
            if isinstance(n, str) and n.strip().isdigit():
                n = int(n.strip())
            if isinstance(n, int) and not isinstance(n, bool):
                numbers.append(n)
                why = next((item[k] for k in ("reason", "why", "причина") if isinstance(item.get(k), str)), "")
                if why:
                    reasons[n] = why.strip()[:120]
    raw_reasons = obj.get("reasons")
    if isinstance(raw_reasons, dict):
        for k, v in raw_reasons.items():
            if str(k).strip().isdigit() and isinstance(v, str):
                reasons.setdefault(int(str(k).strip()), v.strip()[:120])
    return numbers, reasons


def windows(blocks: list) -> list:
    """Окна по блокам: [(начало, конец)) – индексы в списке блоков]; соседние окна перекрываются на OVERLAP блоков."""
    out, start, n = [], 0, len(blocks)
    while start < n:
        end, chars = start, 0
        while end < n and end - start < WINDOW_BLOCKS and (chars < WINDOW_CHARS or end == start):
            chars += min(len(blocks[end].text.strip()), SHOW_CHARS) + 8
            end += 1
        out.append((start, end))
        if end >= n:
            break
        start = max(end - OVERLAP, start + 1)
    return out


def render_window(blocks: list, a: int, b: int) -> str:
    lines = []
    for blk in blocks[a:b]:
        s = blk.text.strip()
        if len(s) > SHOW_CHARS:
            s = s[:SHOW_CHARS].rstrip() + "…"
        lines.append("[%d] %s%s" % (blk.n, s, " (удалять нельзя)" if blk.protected else ""))
    return "\n".join(lines)


class Cleaner:
    """Очистка текста письма моделью. client – llm.LlmClient (или объект с chat(messages, max_tokens, temperature, timeout) и атрибутом model)."""

    def __init__(self, client, max_block: int = MAX_BLOCK, max_share: float = MAX_SHARE, budget: float = 0.0, clock=time.monotonic):
        self.client = client
        self.max_block = int(max_block)
        self.max_share = float(max_share)
        self.budget = float(budget or 0)             # секунд на весь импорт (один вызов import_mail из чата); 0 – без ограничения (CLI)
        self._clock = clock
        self._deadline = None

    def start(self) -> None:
        """Начало одного импорта: запускает отсчёт бюджета времени."""
        self._deadline = self._clock() + self.budget if self.budget > 0 else None

    def _left(self):
        return None if self._deadline is None else self._deadline - self._clock()

    def clean(self, text: str, enforce_share: bool = True) -> CleanResult:
        """Очистить текст. Любой сбой – CleanResult(status="skipped") с исходным текстом и причиной. enforce_share=False – для llm-check (посмотреть
        решение модели без порога доли)."""
        model = getattr(self.client, "model", "")
        res = CleanResult(text=text, model=model, total_chars=len((text or "").strip()))
        blocks = split_blocks(text, self.max_block)
        if not any(not b.protected for b in blocks):
            res.status, res.reason = "nothing", ""
            return res
        wanted, reasons, rejected = {}, {}, []
        for a, b in windows(blocks):
            left = self._left()
            if left is not None and left <= 1:
                res.status, res.reason = "skipped", "бюджет времени на очистку исчерпан"
                return res
            msgs = [{"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": USER_TEMPLATE.format(blocks=render_window(blocks, a, b))}]
            try:
                timeout = self.client.timeout if left is None else max(1.0, min(self.client.timeout, left))
                answer = self.client.chat(msgs, max_tokens=MAX_TOKENS, temperature=0.0, timeout=timeout)
                res.calls += 1
                numbers, why = parse_removal(answer)
            except llm.LlmError as e:
                res.status, res.reason = "skipped", str(e)
                return res
            in_window = {blk.n for blk in blocks[a:b]}
            for n in numbers:
                if n not in in_window:
                    rejected.append((n, "номера нет в этой части письма"))
                    continue
                wanted[n] = True
                if n in why:
                    reasons[n] = why[n]
        by_n = {b.n: b for b in blocks}
        ok_numbers = []
        for n in sorted(wanted):
            blk = by_n[n]
            if blk.protected:
                rejected.append((n, blk.protected))
            else:
                ok_numbers.append(n)
        res.rejected = rejected
        res.requested_chars = sum(len(by_n[n].text.strip()) for n in ok_numbers)
        if enforce_share and res.total_chars and res.requested_chars > self.max_share * res.total_chars:
            res.status = "skipped"
            res.reason = "модель просит удалить %d%% текста (порог %d%%)" % (round(100 * res.requested_chars / res.total_chars), round(100 * self.max_share))
            return res
        new_text, removed = apply_removal(text, blocks, ok_numbers)
        res.text = new_text
        res.removed = [(b, reasons.get(b.n, "")) for b in removed]
        res.status = "applied" if removed else "nothing"
        return res
