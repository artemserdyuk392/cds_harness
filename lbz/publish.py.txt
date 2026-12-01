"""Публикация изменений личного домена: запускает только человек, в интерактивном терминале.

Единственное место, где используется тетрадка: импортируется пакет km из MVP_KM (там есть requests и pyyaml).
Путь тетрадки: вход (логин и пароль спрашивает сам km) → открыть личный домен → показать изменения →
km.save(комментарий) с подтверждением вывода КЗ из обращения → очистить кэш учётных данных km.

Пароли и токены сюда не попадают: ни в аргументы, ни в файлы, ни в окружение; после публикации кэш входа очищается,
чтобы агент не мог им воспользоваться.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from .domain import LbzError


def _is_tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def find_mvp_km(domains_dir: Path, explicit: str = "") -> Path:
    """Папка MVP_KM: из --mvp-km или из пути доменов (MVP_KM/домены, MVP_KM/демо/домены)."""
    if explicit:
        p = Path(explicit).expanduser().resolve()
    else:
        d = Path(domains_dir).resolve()
        p = d.parent
        if d.name == "домены" and p.name == "демо":
            p = p.parent
    if not (p / "km" / "__init__.py").is_file():
        raise LbzError("Пакет km не найден в «%s» → укажите папку MVP_KM через --mvp-km." % p)
    return p


def _import_km(mvp: Path):
    sys.path.insert(0, str(mvp))
    try:
        import km                                           # noqa: F401
    except ImportError as e:
        raise LbzError("Не удалось импортировать km (%s) → установите requests и pyyaml для этого Python." % e) from None
    return km


def _ask(prompt: str) -> bool:
    return input(prompt).strip().lower() in ("да", "д", "yes", "y")


def run(doms, args) -> int:
    if not _is_tty():
        raise LbzError("Публикацию запускает человек в интерактивном терминале (stdin и stdout – терминал). "
                       "Агент её запустить не может.")
    personal = doms.personal
    if not personal:
        raise LbzError("Личный домен не задан → укажите --personal personal_KB_…")
    comment = (args.comment or "").strip()
    if not comment:
        raise LbzError("Комментарий пустой → опишите изменения: lbz.py … publish \"комментарий\".")
    mvp = find_mvp_km(doms.dir, args.mvp_km)
    km = _import_km(mvp)
    try:
        km.start(demo=bool(args.demo))
        from km import api
        s = api.session()
        if Path(os.path.realpath(str(s.s.domains_dir))) != Path(os.path.realpath(str(doms.dir))):
            raise LbzError("km работает с папкой «%s», а не «%s» → укажите --domains и --mvp-km одной тетрадки "
                           "(для демо добавьте --demo)." % (s.s.domains_dir, doms.dir))
        print(km.open(personal))
        report = km.changes(domain=personal)
        print(report)
        if not report.data.get("count"):
            print("Публиковать нечего.")
            return 0
        if not _ask("Опубликовать эти изменения комментарием «%s»? (да/нет): " % comment):
            print("Отменено: ничего не опубликовано.")
            return 1
        res = km.save(comment, domain=personal)
        print(res)
        status = (res.data or {}).get("status")
        return 0 if status == "saved" else 1
    except LbzError:
        raise
    except Exception as e:                                  # noqa: BLE001 – km отдаёт KmError с понятным текстом
        if os.environ.get("LBZ_DEBUG"):
            raise
        raise LbzError(str(e) or type(e).__name__) from None
    finally:
        _forget_login(km)


def _forget_login(km) -> None:
    """Очистить кэш учётных данных km, чтобы после публикации вход нельзя было использовать повторно."""
    try:
        from km import api
        s = getattr(api, "_S", None)
        cache = getattr(s, "cache", None)
        if cache is not None:
            cache.clear()
        api._S = None
    except Exception:                                       # noqa: BLE001
        pass
