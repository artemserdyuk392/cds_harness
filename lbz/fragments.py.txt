"""Фрагменты тела КЗ для ответа модели: 2–3 самых подходящих абзаца, выбранных по тем же термам запроса, что и поиск.

Движок ранжирования (search.py) не трогаем: здесь только выбор текста внутри уже найденной КЗ. Термы – основы слов запроса
(search.query_terms: регистр, ё, стемминг, стоп-слова), синонимы с весом 0,5, как в поиске.

Лимиты (почему такие). Слабая модель путается в длинном ответе инструмента и пересказывает его начало вместо ответа:
- 800 символов на КЗ и не более 3 абзацев – хватает на определение, пример и вывод, но не на всю статью;
- фрагменты только у лучших 5 КЗ (то есть до 4000 символов, около 1,5 тыс. токенов); остальные найденные КЗ идут одной короткой строкой;
- весь ответ инструмента с метаданными остаётся в пределах 7–8 тыс. символов, около 3 тыс. токенов: это малая доля окна любой из моделей cloud.ru
  (262 тыс. и больше), но уже заметный кусок для слабой модели, поэтому больше не берём. Нужно глубже – read_card.
"""

from __future__ import annotations

import re

from . import search

MAX_CHARS = 800            # на одну КЗ, все фрагменты вместе
MAX_PARTS = 3              # не больше абзацев на КЗ
TOP_HITS = 5               # у скольких лучших КЗ есть фрагменты
CHUNK = 420                # длинные абзацы режутся на куски примерно такой длины

_PARA = re.compile(r"\n\s*\n")
_SENT = re.compile(r"(?<=[.!?…])\s+")
_META = re.compile(r"^(неделя|дата поста|решение команды|тема в боте)\s*:", re.I)


def _clean(text: str) -> str:
    text = re.sub(r"(^|\n)\s*#+[ \t]*", r"\1", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    return text


_SEP_ROW = re.compile(r"^\s*\|(?:\s*:?-{3,}:?\s*\|)+\s*$")


def _table_chunks(lines: list) -> list:
    """Абзац – таблица Markdown (строки «| … |» и разделитель «| --- |»): режем по строкам, к каждому куску добавляем шапку, чтобы в
    отрывок попали нужные строки и названия колонок, а не обрезок посреди ячейки."""
    if len(lines) < 3 or not lines[0].lstrip().startswith("|") or not _SEP_ROW.match(lines[1]):
        return []
    head = lines[0].strip() + "\n" + lines[1].strip()
    rows = [l.strip() for l in lines[2:] if l.strip()]
    out, cur = [], []
    for r in rows:
        if cur and len(head) + sum(len(x) + 1 for x in cur) + len(r) > CHUNK:
            out.append(head + "\n" + "\n".join(cur))
            cur = []
        cur.append(r)
    if cur:
        out.append(head + "\n" + "\n".join(cur))
    return out


def _chunks(body: str) -> list:
    """Абзацы тела без служебных строк; длинные режутся по предложениям на куски до CHUNK символов."""
    out = []
    for para in _PARA.split(body or ""):
        raw = para.strip()
        if not raw:
            continue
        lines = raw.split("\n")
        if len(lines) == 1 and re.match(r"^#+\s", lines[0]) and len(lines[0]) < 80:     # заголовок сам по себе
            continue
        if _META.match(raw):
            continue
        tbl = _table_chunks(lines)
        if tbl:
            out.extend(tbl)
            continue
        text = _clean(raw)
        if len(text) < 25:
            continue
        if len(text) <= CHUNK * 1.4:
            out.append(text)
            continue
        cur = ""
        for s in _SENT.split(text):
            if cur and len(cur) + len(s) + 1 > CHUNK:
                out.append(cur)
                cur = s
            else:
                cur = (cur + " " + s).strip() if cur else s
        if cur:
            out.append(cur)
    return out


def _score(chunk: str, weights: dict) -> float:
    toks = [t for t, _, _ in search.tokenize(chunk)]
    found = {t for t in toks if t in weights}
    if not found:
        return 0.0
    return sum(weights[t] for t in found) + 0.05 * sum(1 for t in toks if t in weights)


def _trim(text: str, width: int, weights: dict) -> str:
    """Текст не длиннее width: окно вокруг первого совпадения, обрезка по границе слова."""
    if len(text) <= width:
        return text
    start = 0
    for t, s, _ in search.tokenize(text):
        if t in weights:
            start = max(0, s - width // 4)
            break
    start = text.rfind(" ", 0, start) + 1 if start else 0
    piece = text[start:start + width]
    if start + width < len(text):
        cut = piece.rfind(" ")
        piece = (piece[:cut] if cut > width * 0.6 else piece).rstrip(" ,;:–-") + "…"
    return ("…" if start else "") + piece


def pick(body: str, user_terms, synonym_terms=(), max_chars: int = MAX_CHARS, max_parts: int = MAX_PARTS, query: str = "") -> list:
    """До max_parts самых подходящих кусков тела, вместе не длиннее max_chars, в порядке следования в тексте.
    Нет ни одного совпадения (КЗ нашлась по названию) – берутся первые абзацы."""
    weights = {t: 1.0 for t in user_terms}
    for num in re.findall(r"\d{2,}", query or ""):         # поиск не берёт числа из запроса в термы, а в таблицах номер строки и сумма – главное
        weights.setdefault(num, 1.0)
    for t in synonym_terms:
        weights.setdefault(t, 0.5)
    chunks = _chunks(body)
    if not chunks:
        return []
    scored = [(_score(c, weights), i, c) for i, c in enumerate(chunks)]
    ranked = sorted((x for x in scored if x[0] > 0), key=lambda x: (-x[0], x[1]))[:max_parts]
    if not ranked:
        ranked = scored[:max_parts]
    chosen, left = [], max_chars
    for k, (_, i, c) in enumerate(ranked):               # бюджет раздаётся по убыванию подходящести, показ – в порядке текста
        if chosen and left < 120:
            break
        rest = len(ranked) - k - 1
        share = left if rest == 0 else max(120, left - 120 * rest)
        piece = _trim(c, min(share, left), weights)
        chosen.append((i, piece))
        left -= len(piece) + 1
    chosen.sort()
    return [piece for _, piece in chosen]
