"""Картинки в письме: что вставить на месте <img>.

В 1.4.0 картинки нигде не сохраняются и не распознаются: на месте картинки остаётся только осмысленный alt (имена файлов, «image001»,
адреса и пустые подписи отбрасываются). Обработчик – объект с методом ``render(attrs) -> str``; HTML → Markdown (mailbody) вызывает его для
каждой картинки, не пропущенной как пиксель. Распознавание текста на картинках (1.4.1) подключается своим обработчиком с тем же методом,
остальной код не меняется.
"""

from __future__ import annotations

import re

_FILELIKE = re.compile(r"^(?:img|image|picture|pic|photo|screenshot|logo|banner|spacer|pixel|снимок|изображение|рисунок|картинка)?[\s_\-.()\d]*"
                       r"(?:\.(?:png|jpe?g|gif|bmp|webp|svg|tiff?))?$", re.I)
MAX_ALT = 200


def meaningful_alt(alt, src: str = "") -> str:
    """Alt-текст, если он что-то сообщает читателю; иначе пустая строка."""
    text = re.sub(r"\s+", " ", str(alt or "")).strip()
    if len(text) < 3:
        return ""
    if len(re.findall(r"[^\W\d_]", text)) < 2:
        return ""
    if re.match(r"(?i)^(cid:|https?://|data:|file:)", text):
        return ""
    if _FILELIKE.match(text):
        return ""
    if re.search(r"(?i)\.(png|jpe?g|gif|bmp|webp|svg)$", text):          # имя файла как alt
        return ""
    s = (src or "").lower()
    if s and text.lower() in s:
        return ""
    return text[:MAX_ALT]


def _num(value) -> int:
    m = re.match(r"\s*(\d+(?:\.\d+)?)", str(value or ""))
    return int(float(m.group(1))) if m else -1


def is_pixel(attrs: dict) -> bool:
    """Картинка 1×1 или нулевого размера (трекеры и распорки)."""
    w, h = _num(attrs.get("width")), _num(attrs.get("height"))
    if 0 <= w <= 1 or 0 <= h <= 1:
        return True
    style = re.sub(r"\s+", "", (attrs.get("style") or "").lower())
    for key in ("width", "height"):
        m = re.search(r"(?:^|;)%s:(\d+(?:\.\d+)?)(?:px)?(?:;|$)" % key, style)
        if m and float(m.group(1)) <= 1:
            return True
    return False


class AltImages:
    """Обработчик по умолчанию: только осмысленный alt."""

    def render(self, attrs: dict) -> str:
        return meaningful_alt(attrs.get("alt"), attrs.get("src") or "")
