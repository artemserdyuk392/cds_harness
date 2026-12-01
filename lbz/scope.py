"""Выбор источников поиска: файл состояния вне репозитория и доменов, без секретов.

Источники: lbz – личный домен, iad – домен новостей IAD, domains – остальные скачанные домены.
Файл читается при каждом вызове инструмента. Меняет его только человек (lbz.py scope); у агента инструмента для записи нет,
а выключенный в файле источник нельзя включить параметром вызова. Нет файла – разрешены все источники;
файл повреждён – не разрешён ни один (безопаснее закрыть, чем открыть).
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from .domain import LbzError

SOURCES = ("lbz", "iad", "domains")
SOURCE_TITLES = {"lbz": "личный домен (ЛБЗ)", "iad": "новости IAD", "domains": "остальные домены"}
ENV_VAR = "LBZ_SCOPE_FILE"


def default_path() -> Path:
    env = os.environ.get(ENV_VAR)
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "state"
    return root / "lbz" / "scope.json"


@dataclass
class Scope:
    allowed: set = field(default_factory=lambda: set(SOURCES))
    path: Path = None
    exists: bool = False
    error: str = ""

    def check(self) -> None:
        if self.error:
            raise LbzError(self.error)

    def is_allowed(self, source: str) -> bool:
        return source in self.allowed

    @property
    def disabled(self) -> list:
        return [s for s in SOURCES if s not in self.allowed]

    @property
    def enabled(self) -> list:
        return [s for s in SOURCES if s in self.allowed]


def parse_sources(value) -> list:
    """«iad,lbz», «all», «none» или список → источники в каноническом порядке. Неизвестное имя – ошибка."""
    if value is None:
        return []
    if isinstance(value, str):
        raw = [p for p in value.replace(";", ",").replace(" ", ",").split(",") if p.strip()]
    elif isinstance(value, (list, tuple, set)):
        raw = [str(p) for p in value]
    else:
        raise LbzError("Источники задаются списком имён → допустимо: %s." % ", ".join(SOURCES))
    names = [p.strip().casefold() for p in raw if p.strip()]
    if "all" in names:
        return list(SOURCES)
    if names == ["none"]:
        return []
    bad = [n for n in names if n not in SOURCES]
    if bad:
        raise LbzError("Неизвестный источник «%s» → допустимо: %s (а также all и none для scope)."
                       % (", ".join(bad), ", ".join(SOURCES)))
    return [s for s in SOURCES if s in names]


def read(path=None) -> Scope:
    p = Path(path).expanduser() if path else default_path()
    if not p.exists():
        return Scope(set(SOURCES), p, False)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        names = data["sources"]
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ValueError("sources должен быть списком строк")
        bad = [n for n in names if n not in SOURCES]
        if bad:
            raise ValueError("неизвестный источник: %s" % ", ".join(bad))
    except (OSError, ValueError, KeyError, TypeError) as e:
        return Scope(set(), p, True, "Файл выбора источников «%s» не читается (%s) → все источники закрыты, пока человек "
                     "не исправит его командой lbz.py scope." % (p, e))
    return Scope(set(names), p, True)


def write(sources, path=None) -> Scope:
    p = Path(path).expanduser() if path else default_path()
    names = parse_sources(sources)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": 1, "sources": names, "updated": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    fd, tmp = tempfile.mkstemp(prefix=".scope-", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, str(p))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return read(p)


def disabled_message(sources) -> str:
    names = ", ".join(sources)
    return ("Источник «%s» выключен пользователем → не ищи в нём и не пытайся обойти: скажи человеку, что источник "
            "выключен, и что включить его может только он (команда lbz.py scope)." % names)
