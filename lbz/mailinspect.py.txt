"""Обезличенная диагностика писем Outlook (.msg): ``lbz.py mail-inspect <файл|папка> [...]``.

Печатает только структуру письма: какие есть тела (plain, HTML, RTF), их кодировки и размеры, сколько таблиц (данных и вёрстки), картинок и ссылок,
какие вложения (тип и расширение) и **какой источник текста выберет импорт**. Текст писем, темы, адреса, имена и имена файлов НЕ выводятся:
отчёт можно отдавать разработчику. Папки обходятся рекурсивно (*.msg). Тот же выбор источника, что и при импорте (mailbody.choose).
"""

from __future__ import annotations

import collections
import hashlib
import os
import re
from html.parser import HTMLParser

from . import mail, mailbody

CYR = mailbody.CYR
MOJI = mailbody.MOJI
LETTER = mailbody.LETTER


def ratio(rx, text) -> float:
    letters = len(LETTER.findall(text or ""))
    return round(len(rx.findall(text or "")) / letters, 2) if letters else 0.0


def safe(fn, default=None):
    try:
        return fn()
    except Exception as e:                      # noqa: BLE001 – диагностика не должна падать
        return default if default is not None else "ошибка: " + type(e).__name__


class HtmlStats(HTMLParser):
    """Счётчики по HTML: таблицы, картинки, ссылки, скрытое. Тексты не сохраняются."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.c = collections.Counter()
        self.depth = 0
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        style = (a.get("style") or "").replace(" ", "").lower()
        if tag in ("script", "style", "head", "title"):
            self.skip += 1
        if "display:none" in style or "mso-hide:all" in style:
            self.c["скрытых элементов"] += 1
        if tag == "table":
            self.depth += 1
            self.c["таблиц"] += 1
            if self.depth > 1:
                self.c["вложенных таблиц"] += 1
            self.c["макс. вложенность таблиц"] = max(self.c["макс. вложенность таблиц"], self.depth)
        elif tag == "th":
            self.c["ячеек-заголовков th"] += 1
        elif tag == "tr":
            self.c["строк таблиц"] += 1
        elif tag == "img":
            src = (a.get("src") or "").strip().lower()
            kind = ("cid" if src.startswith("cid:") else "http" if src.startswith("http")
                    else "data" if src.startswith("data:") else "file" if src.startswith("file:") else "другое")
            self.c["картинок (%s)" % kind] += 1
            if a.get("width") in ("1", "0") or a.get("height") in ("1", "0"):
                self.c["картинок 1x1 (пиксели)"] += 1
        elif tag == "a" and (a.get("href") or "").lower().startswith(("http", "mailto")):
            self.c["ссылок"] += 1
        elif tag in ("ul", "ol"):
            self.c["списков"] += 1
        elif tag in ("h1", "h2", "h3", "h4"):
            self.c["заголовков h1–h4"] += 1

    def handle_endtag(self, tag):
        if tag == "table":
            self.depth = max(0, self.depth - 1)
        if tag in ("script", "style", "head", "title"):
            self.skip = max(0, self.skip - 1)

    def handle_comment(self, data):
        if data.strip().lower().startswith("[if"):
            self.c["условных комментариев Outlook"] += 1


def _prop(msg, *names):
    for n in names:
        v = safe(lambda: msg.getPropertyVal(n), "нет")
        if v not in (None, "нет") and not str(v).startswith("ошибка"):
            return v
    return None


def _ext(name) -> str:
    name = (name or "").strip("\x00 ")
    e = os.path.splitext(name)[1].lower()
    return e if e and len(e) <= 6 else "(без расширения)"


def inspect(msg, total, encoding: str, ind: str = "", mail_dict=None) -> list:
    """Строки отчёта по одному открытому письму (extract_msg). total – общий Counter. mail_dict – письмо, прочитанное так же, как при импорте
    (с переопределением кодировки однобайтных писем); у вложенных писем читается из открытого письма."""
    import extract_msg
    out = []

    def p(*s):
        out.append(ind + " ".join(str(x) for x in s))

    p("класс:", type(msg).__name__, "| messageClass:", safe(lambda: msg.classType))
    uni = safe(lambda: msg.areStringsUnicode)
    enc = safe(lambda: msg.stringEncoding)
    p("строки в Юникоде:", uni, "| stringEncoding:", enc, "| PR_MESSAGE_CODEPAGE:", _prop(msg, "3FFD0003"), "| PR_INTERNET_CPID:", _prop(msg, "3FDE0003"))
    total["строки в Юникоде=%s" % uni] += 1
    raw_hdr = None
    for sid in ("__substg1.0_007D001F", "__substg1.0_007D001E"):
        v = safe(lambda: msg.getStream(sid), None)
        if isinstance(v, bytes) and v.strip(b"\x00 "):
            raw_hdr = v
    has_date = bool(raw_hdr and re.search(rb"^\x00?D\x00?a\x00?t\x00?e\x00?:", raw_hdr, re.M))
    p("транспортный заголовок:", "есть" if raw_hdr else "нет", "| Date в заголовке:", "есть" if has_date else "нет")
    total["транспортный заголовок: %s" % ("есть" if raw_hdr else "нет")] += 1

    body = safe(lambda: msg.body, "")
    body = body if isinstance(body, str) else ""
    fixed = ""
    if uni is False and body:
        fixed = safe(lambda: body.encode(enc or "cp1252", "strict").decode("cp1251"), "")
    clean = mailbody.strip_link_noise(body)
    p("plain body: %d симв. (без пробелов %d; без адресов ссылок и cid: %d) | кириллица %s | кракозябры %s" % (
        len(body), len(re.sub(r"\s+", "", body)), len(re.sub(r"\s+", "", clean)), ratio(CYR, body), ratio(MOJI, body))
      + (" | после cp1251: кириллица %s" % ratio(CYR, fixed) if fixed and not fixed.startswith("ошибка") else ""))

    raw_html = safe(lambda: msg.getStream(mail.OWN_HTML_STREAM), None)
    raw_html = raw_html if isinstance(raw_html, bytes) and raw_html.strip(b"\x00 \r\n") else None
    rtf = safe(lambda: msg.rtfBody, None)
    rtf = rtf if isinstance(rtf, bytes) else None
    html, html_src = raw_html, ("собственный поток" if raw_html else None)
    if not html and rtf:
        html = safe(lambda: msg.deencapsulateBody(rtf, extract_msg.enums.DeencapType.HTML), None)
        html = html if isinstance(html, bytes) and html else None
        html_src = "из RTF" if html else None
    total["HTML: %s" % (html_src or "нет")] += 1
    if html:
        info = {}
        text = mailbody.decode_html(html, from_rtf=(html_src == "из RTF"), info=info)
        st = HtmlStats()
        safe(lambda: (st.feed(text), st.close()))
        conv = mailbody.html_to_markdown(text)
        p("HTML (%s): %d байт | charset в HTML: %s | декодирован как: %s%s | видимый текст %d симв., кириллица %s, кракозябры %s" % (
            html_src, len(html), info.get("declared"), info.get("used"), " (кракозябры исправлены)" if info.get("repaired") else "",
            conv.visible, ratio(CYR, conv.text), ratio(MOJI, conv.text)))
        if body:
            p("  видимый текст HTML / plain без адресов ссылок: %s (порог импорта %s)" % (
                round(conv.visible / max(1, len(re.sub(r"\s+", "", clean))), 2), mailbody.SHORT_HTML_SHARE))
        p("  условные комментарии с текстом: %d, текста в них %d симв., уникального (его нет вне комментариев, он остаётся в КЗ) %d симв." % (
            conv.cond_count, conv.cond_total, conv.cond_unique))
        total["символов текста в условных комментариях"] += conv.cond_total
        total["символов уникального текста в условных комментариях"] += conv.cond_unique
        if conv.cond_unique:
            total["писем с уникальным текстом в условных комментариях"] += 1
        p("  " + (", ".join("%s: %s" % (k, v) for k, v in sorted(st.c.items())) or "разметки нет"))
        p("  таблиц данных: %d, таблиц вёрстки: %d (по правилам импорта)" % (conv.tables_data, conv.tables_layout))
        if st.c["таблиц"]:
            total["писем с таблицами"] += 1
        if conv.tables_data:
            total["писем с таблицами данных"] += 1
        if any(k.startswith("картинок (") for k in st.c):
            total["писем с картинками в HTML"] += 1
        if st.c["ссылок"]:
            total["писем со ссылками"] += 1
    else:
        p("HTML: нет")
    if rtf:
        head = rtf[:3000].decode("latin-1", "ignore")
        cpg = re.search(r"\\ansicpg(\d+)", head)
        kind = "HTML внутри" if "\\fromhtml" in head else "текст внутри" if "\\fromtext" in head else "обычный RTF"
        fonts = sorted(set(re.findall(r"\\fcharset(\d+)", head)))
        p("RTF: %d байт | %s | ansicpg %s | fcharset шрифтов: %s" % (len(rtf), kind, cpg.group(1) if cpg else "—", ", ".join(fonts) or "нет"))
        total["RTF: %s" % kind] += 1

    try:
        chosen = mailbody.choose(mail_dict if mail_dict is not None else mail.extract_mail(msg, encoding))
        p("источник текста, который выберет импорт: %s%s" % (chosen.label, ("; " + "; ".join(chosen.notes)) if chosen.notes else ""))
        if mail.lens_text(chosen.lens):
            p("длины (символов без пробелов): " + mail.lens_text(chosen.lens))
        total["выберет импорт: %s" % chosen.label] += 1
    except Exception as e:                      # noqa: BLE001
        p("источник текста, который выберет импорт: не определён (%s)" % type(e).__name__)
        total["выберет импорт: не определён"] += 1

    atts = safe(lambda: msg.attachments, [])
    atts = atts if isinstance(atts, list) else []
    p("вложений: %d" % len(atts))
    for a in atts:
        typ = safe(lambda: a.type.name)
        cid = safe(lambda: a.cid, None)
        hidden = _prop(a, "7FFE000B")
        data = safe(lambda: a.data, None)
        size = len(data) if isinstance(data, (bytes, bytearray)) else None
        e = _ext(safe(lambda: a.longFilename, None) or safe(lambda: a.shortFilename, None))
        p("  - тип %s | %s | mime %s | %s КБ | cid %s | скрытое %s" % (
            typ, e, safe(lambda: a.mimetype), round(size / 1024, 1) if size is not None else "—", "есть" if cid else "нет", hidden))
        total["вложения %s %s" % (typ, e)] += 1
        if typ in ("MSG", "SIGNED_EMBEDDED") and data is not None and not isinstance(data, (bytes, bytearray)):
            p("    вложенное письмо:")
            out.extend(inspect(data, total, encoding, ind + "      "))
    return out


def find_files(args):
    for a in args:
        if os.path.isdir(a):
            for root, _, names in os.walk(a):
                for n in sorted(names):
                    if n.lower().endswith(".msg"):
                        yield os.path.join(root, n)
        elif a.lower().endswith(".msg"):
            yield a


def run(paths, encoding: str = mail.DEFAULT_ENCODING, write=print) -> int:
    """Отчёт по письмам. Возвращает 0, или 2, если писем не нашлось."""
    mail.require_package()
    import extract_msg
    import logging
    logging.disable(logging.CRITICAL)
    files = list(find_files(paths))
    if not files:
        write("Писем .msg не найдено: укажите файл .msg или папку с письмами.")
        return 2
    total = collections.Counter()
    write("extract_msg %s, писем: %d, кодировка однобайтных писем: %s\n" % (extract_msg.__version__, len(files), encoding or "auto"))
    for i, path in enumerate(files, 1):
        with open(path, "rb") as f:
            raw = f.read()
        write("=== письмо #%d (sha %s, %d КБ)" % (i, hashlib.sha256(raw).hexdigest()[:8], round(len(raw) / 1024)))
        try:
            msg = extract_msg.openMsg(path)
        except Exception as e:                  # noqa: BLE001
            write("не открылось: %s\n" % type(e).__name__)
            total["не открылось"] += 1
            continue
        try:
            md = safe(lambda: mail.read_msg(path, encoding), False)
            write("\n".join(inspect(msg, total, encoding, mail_dict=md if isinstance(md, dict) else None)))
        finally:
            safe(msg.close)
        write("")
    write("=== ИТОГО")
    for k, v in sorted(total.items()):
        write("%s: %s" % (k, v))
    return 0
