"""Домен новостей IAD (knowledge_base_iad): чтение со своими правилами. Только чтение, запись запрещена.

КЗ IAD: имя файла «<ГГГГ>-W<нн>-<номер поста>_<slug>.md» – ключ, а не название. Название – поле «название» в
YAML-шапке (иначе заголовок H1). В теле: строка «Неделя: … · Дата поста: … · Решение команды: … · Тема в боте: …»,
разделы «Саммари», «Применимость для проекта», «Пост в IAD», «Источники», «Содержимое ссылок». Последний раздел бывает
очень большим (десятки тысяч символов), поэтому в индекс и в краткое чтение он по умолчанию не входит (см. SOURCES.md, замер).

Для остальных доменов ничего не меняется: название – имя файла, тело – всё после шапки (как в тетрадке).
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from .domain import Card, Domain, LbzError, decode, nfc, split_front

DEFAULT_NAME = "knowledge_base_iad"
INDEX_LINKS = False                  # индексировать ли «Содержимое ссылок»: решено замером, tools/bench_iad.py

_KEY_RE = re.compile(r"^(\d{4})-W(\d{1,2})-(\d+)_")
_LINKS_RE = re.compile(r"^##[ \t]+Содержимое ссылок[ \t]*$", re.M)
_H2_RE = re.compile(r"^##[ \t]+\S", re.M)
_H1_RE = re.compile(r"^#[ \t]+(.+?)[ \t]*$", re.M)
_URL_RE = re.compile(r"https?://[^\s)\]>]+")
_SRC_LINE = re.compile(r"^\s*\d+\.\s*\[(?P<label>[^\]]*)\]\((?P<url>[^)]+)\)(?P<tail>.*)$")


def week_of_path(path: str):
    """(год, неделя ISO) из имени файла или None."""
    m = _KEY_RE.match(path.rpartition("/")[2])
    if not m:
        return None
    y, w = int(m.group(1)), int(m.group(2))
    try:
        dt.date.fromisocalendar(y, w, 1)
    except ValueError:
        return None
    return y, w


def week_monday(week) -> dt.date:
    return dt.date.fromisocalendar(week[0], week[1], 1)


def week_label(week) -> str:
    return "%04d-W%02d" % week


def parse_date(text: str) -> dt.date:
    """ГГГГ-ММ-ДД, ДД.ММ.ГГГГ или ГГГГ-Wнн (понедельник недели)."""
    s = str(text or "").strip()
    m = re.fullmatch(r"(\d{4})-W(\d{1,2})", s)
    try:
        if m:
            return dt.date.fromisocalendar(int(m.group(1)), int(m.group(2)), 1)
        m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
        if m:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", s)
        if m:
            return dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        pass
    raise LbzError("Дата «%s» не распознана → укажите ГГГГ-ММ-ДД (например 2026-10-05), ДД.ММ.ГГГГ или неделю ГГГГ-Wнн." % text)


def unquote(value: str) -> str:
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] == '"':
        return v[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1].replace("''", "'")
    return v


def front_field(front, name: str) -> str:
    """Значение поля верхнего уровня простой шапки «ключ: значение»; без yaml, многострочные значения не поддерживаются."""
    for line in front or []:
        k, sep, v = line.partition(":")
        if sep and k.strip().casefold() == name:
            return unquote(v)
    return ""


def split_links(body: str):
    """(тело без «Содержимого ссылок», текст раздела «Содержимое ссылок» вместе с заголовком)."""
    m = _LINKS_RE.search(body)
    if not m:
        return body, ""
    nxt = _H2_RE.search(body, m.end())
    end = nxt.start() if nxt else len(body)
    return body[:m.start()] + body[end:], body[m.start():end]


def parse_meta(body: str) -> dict:
    """Строка «Неделя: … · Дата поста: … · Решение команды: … · Тема в боте: …» → словарь (ключи по-русски)."""
    m = re.search(r"^Неделя:.*$", body, re.M)
    out = {"week_range": "", "post_date": "", "decision": "", "topic": ""}
    if not m:
        return out
    parts = [p.strip() for p in m.group(0).split("·")]
    for part in parts:
        k, sep, v = part.partition(":")
        k = k.strip().casefold()
        v = v.strip()
        if k == "неделя":
            mm = re.match(r"(\S+)\s*\((.*)\)", v)
            out["week_range"] = mm.group(2).strip() if mm else ""
        elif k == "дата поста":
            out["post_date"] = v
        elif k == "решение команды":
            out["decision"] = v
        elif k == "тема в боте":
            out["topic"] = v
    return out


def post_date_iso(text: str) -> str:
    try:
        return parse_date(text).isoformat()
    except LbzError:
        return ""


class IadCard(Card):
    """КЗ IAD: Card плюс неделя, дата поста и решение команды. body – то, что индексируется (по INDEX_LINKS)."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.week = None
        self.week_text = ""
        self.week_range = ""
        self.post_date = ""
        self.decision = ""
        self.topic = ""
        self.links_chars = 0
        self.brief = ""                # текст без шапки и без «Содержимого ссылок»

    @property
    def meta(self) -> dict:
        return {"week": self.week_text, "post_date": self.post_date, "decision": self.decision,
                "week_range": self.week_range}


def source_links(text: str, limit: int = 5) -> list:
    """Ссылки из раздела «Источники»: сначала основные (PRIMARY_CONTENT), потом остальные. [(url, пометка)]."""
    m = re.search(r"^##[ \t]+Источники[ \t]*$", text, re.M)
    if not m:
        return []
    nxt = _H2_RE.search(text, m.end())
    section = text[m.end():nxt.start() if nxt else len(text)]
    rows = []
    for line in section.split("\n"):
        mm = _SRC_LINE.match(line)
        if mm:
            tail = mm.group("tail")
            role = re.search(r"роль:\s*([A-Z_]+)", tail)
            rows.append((mm.group("url").strip(), role.group(1) if role else ""))
    rows.sort(key=lambda r: 0 if r[1] == "PRIMARY_CONTENT" else 1)
    return rows[:limit]


class IadDomain(Domain):
    """Домен IAD: только чтение, название из шапки, «Содержимое ссылок» вне индекса (если не INDEX_LINKS)."""

    def __init__(self, root: Path, name: str = "", index_links=None):
        super().__init__(root, name, writable=False)
        self.index_links = INDEX_LINKS if index_links is None else bool(index_links)

    def read_card(self, path: str) -> IadCard:
        folder, _, name = path.rpartition("/")
        fallback = nfc(name[:-3]) if name.lower().endswith(".md") else nfc(name)
        c = IadCard(path=path, title=fallback, category=folder)
        try:
            c.text = decode((Path(self.root) / path).read_bytes())
        except (ValueError, OSError):
            c.error = "файл не в UTF-8"
            return c
        front, body = split_front(c.text)
        c.title = nfc(front_field(front, "название") or (_H1_RE.search(body).group(1).strip() if _H1_RE.search(body)
                                                           else fallback))
        brief, links = split_links(body)
        c.brief = brief
        c.links_chars = len(links)
        c.body = body if self.index_links else brief
        meta = parse_meta(body)
        wk = week_of_path(path)
        c.week = wk
        c.week_text = week_label(wk) if wk else ""
        c.week_range = meta["week_range"]
        c.post_date = meta["post_date"]
        c.decision = meta["decision"]
        c.topic = meta["topic"]
        return c

    def cards(self) -> list:
        return [self.read_card(p) for p in self.card_paths()]

    def weeks(self) -> list:
        """Недели, по которым есть КЗ, по имени файла; без чтения файлов."""
        return sorted({w for w in (week_of_path(p) for p in self.card_paths()) if w})


def period_floor(domain: IadDomain, since: str = "", weeks=None, today=None):
    """(понедельник самой ранней разрешённой недели или None, пояснение, самая свежая неделя в базе).

    weeks=N – последние N календарных недель, считая от самой свежей недели в базе (не от сегодняшней даты:
    пайплайн обрабатывает прошлую неделю по понедельникам). since – с недели, в которую попадает дата.
    """
    floor = None
    notes = []
    known = domain.weeks()
    latest = known[-1] if known else None
    if weeks is not None and weeks != "":
        try:
            n = int(weeks)
        except (TypeError, ValueError):
            raise LbzError("weeks должен быть числом → например 1 или 4.") from None
        if n < 1 or n > 200:
            raise LbzError("weeks должен быть от 1 до 200 → например 1 или 4.")
        if latest is None:
            floor = dt.date.max
        else:
            floor = week_monday(latest) - dt.timedelta(days=7 * (n - 1))
            notes.append("последние %d нед. от самой свежей недели в базе %s" % (n, week_label(latest)))
    if since:
        d = parse_date(since)
        f = d - dt.timedelta(days=d.weekday())
        floor = f if floor is None or f > floor else floor
        notes.append("с недели %s" % week_label(tuple(f.isocalendar())[:2]))
    if floor is not None and latest is not None and today is not None:
        cur = tuple(today.isocalendar())[:2]
        if (week_monday(cur) - week_monday(latest)).days > 7:
            notes.append("база не обновлялась после %s, сегодня неделя %s" % (week_label(latest), week_label(cur)))
    return floor, "; ".join(notes), latest


def passes(path: str, floor) -> bool:
    if floor is None:
        return True
    wk = week_of_path(path)
    return bool(wk) and week_monday(wk) >= floor
