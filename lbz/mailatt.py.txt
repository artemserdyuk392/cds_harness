"""Вложения письма. В 1.4.0 – только список имён (без содержимого). Разбор содержимого вложений (docx, xlsx, pptx, pdf, вложенные письма,
картинки) добавляется в 1.4.1 в этом же модуле: ``attachment_names`` остаётся, рядом появляется разбор, который читает те же вложения
extract_msg (с их cid, типом и данными)."""

from __future__ import annotations


def _g(obj, name, default=None):
    try:
        return getattr(obj, name)
    except Exception:                           # noqa: BLE001 – extract_msg бросает разные исключения на битых свойствах
        return default


def attachment_names(msg) -> list:
    """Имена вложений письма, кроме встроенных картинок (cid:) и скрытых."""
    names = []
    for a in _g(msg, "attachments", None) or []:
        if _g(a, "cid", None) or _g(a, "hidden", False):
            continue
        n = _g(a, "longFilename", None) or _g(a, "shortFilename", None) or _g(a, "name", None) or _g(a, "displayName", None)
        if n:
            names.append(str(n))
    return names
