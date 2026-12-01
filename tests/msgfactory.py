"""Синтетические .msg для интеграционных тестов: собираются на лету средствами extract_msg (OleWriter), в репозитории бинарных файлов нет.

Файлы не настоящие письма Outlook, а минимальные по структуре MS-OXMSG: свойства, получатели, вложения. Без пакета extract_msg
тесты, которым они нужны, пропускаются.
"""

from __future__ import annotations

import datetime as dt
import struct

try:
    from extract_msg.ole_writer import OleWriter
    AVAILABLE = True
except ImportError:                         # pragma: no cover
    OleWriter, AVAILABLE = None, False

UTC = dt.timezone.utc


def _u16(s: str) -> bytes:
    return s.encode("utf-16-le")


def _filetime(d: dt.datetime) -> int:
    return int((d - dt.datetime(1601, 1, 1, tzinfo=UTC)).total_seconds() * 10_000_000)


def _entry(tag: int, flags: int, value: bytes) -> bytes:
    return struct.pack("<II", tag, flags) + value.ljust(8, b"\0")


def compress_rtf_text(text: str) -> bytes:
    """Сжатый RTF с «упакованным» простым текстом (\\fromtext), как кладёт Outlook в письма без plain и HTML."""
    from compressed_rtf import compress
    body = text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\par\n")
    rtf = "{\\rtf1\\ansi\\ansicpg1251\\fromtext \\deff0{\\fonttbl{\\f0\\fswiss Arial;}}\n" + "".join(
        "\\u%d?" % (ord(c) if ord(c) < 32768 else ord(c) - 65536) if ord(c) > 127 else c for c in body) + "}"
    return compress(rtf.encode("ascii"))


def encapsulate_html(html: str, cp: str = "cp1251", fcharset=204) -> bytes:
    """HTML → RTF с вложенным HTML (\\fromhtml1), как кладёт Outlook в письма без собственного HTML-потока. Теги – в группах {\\*\\htmltag64 …}, текст
    – обычными символами RTF, кириллица – \\'xx в кодовой странице cp. fcharset – кодовая страница шрифта (204 – кириллица): RTFDE декодирует \\'xx
    по ней, а не по \\ansicpg; fcharset=None воспроизводит письмо, у которого её нет (на выходе кракозябры cp1252)."""
    import re

    def esc(text: str, tag: bool) -> str:
        out = []
        for c in text:
            if c in "\\{}":
                out.append("\\" + c)
            elif ord(c) < 128:
                out.append(c)
            else:
                try:
                    out.append("\\'%02x" % c.encode(cp)[0])
                except UnicodeEncodeError:
                    out.append("\\u%d?" % (ord(c) if ord(c) < 32768 else ord(c) - 65536))
        return "".join(out)

    parts = []
    for tok in re.split(r"(<[^>]*>)", html):
        if not tok:
            continue
        if tok.startswith("<") and tok.endswith(">"):
            parts.append("{\\*\\htmltag64 %s}" % esc(tok, True))
        else:
            parts.append(esc(re.sub(r"\s+", " ", tok), False))
    fc = "\\fcharset%d" % fcharset if fcharset is not None else ""
    head = "{\\rtf1\\ansi\\ansicpg%s\\fromhtml1 \\deff0{\\fonttbl{\\f0\\fswiss%s Arial;}}\n" % (cp[2:], fc)
    return (head + "".join(parts) + "}").encode("ascii")


def compress_rtf_bytes(rtf: bytes) -> bytes:
    from compressed_rtf import compress
    return compress(rtf)


def _person(entry):
    """(имя, smtp[, x500]) → (имя, smtp или None, x500 или None)."""
    name, smtp = entry[0], entry[1]
    return name, smtp, (entry[2] if len(entry) > 2 else None)


def build_msg(path, subject="Тест", body=None, html=None, rtf_text=None, sender="Иванов Иван", sender_addr="ivan@example.org",
              sender_smtp=None, sender_x500=None, to=(("Петров Пётр", "petrov@example.org"),), cc=(), bcc=(), headers="",
              attachments=(), inline=(), when=dt.datetime(2026, 11, 20, 9, 30, tzinfo=UTC), ansi=None, codepage=None, rtf_html=None,
              fcharset=204, internet_cp=None, html_encoding="utf-8"):
    """Собрать .msg. attachments – [(имя, байты)], inline – [(имя, cid, байты)] (встроенные картинки).

    rtf_html – HTML, упакованный в сжатый RTF (\\fromhtml1, \\ansicpg1251, \\fcharset204; fcharset=None – без неё); internet_cp – PR_INTERNET_CPID (0x3FDE) у
    однобайтных писем (у реальных писем 20866, «KOI8-R», хотя текст в cp1251).
    ansi="cp1251": строки главного сообщения пишутся однобайтными (тип 0x1E, как у писем Exchange без Юникода); codepage – значение
    PR_MESSAGE_CODEPAGE (0x3FFD), по умолчанию его в файле нет, как у «безымянных» писем; internet codepage 0x3FDE тогда не пишется.
    Получатели – (имя, smtp[, x500]); smtp можно задать None. Внутренняя почта Exchange: sender_x500 кладётся в PR_SENDER_EMAIL_ADDRESS (0x0C1F)
    с типом адреса EX, SMTP-адрес отправителя – в 0x5D01 (sender_smtp); у получателя x500 – в PR_EMAIL_ADDRESS (0x3003), SMTP – в 0x39FE."""
    if not AVAILABLE:
        raise RuntimeError("нет extract_msg")
    w = OleWriter()
    props = []

    def s(pid, text, uni=False):
        if ansi and not uni:
            raw = text.encode(ansi, "replace")
            w.addEntry("__substg1.0_%04X001E" % pid, raw)
            props.append(_entry(pid << 16 | 0x1E, 6, struct.pack("<II", len(raw) + 1, 0)))
            return
        w.addEntry("__substg1.0_%04X001F" % pid, _u16(text))
        props.append(_entry(pid << 16 | 0x1F, 6, struct.pack("<II", len(_u16(text)) + 2, 0)))

    def b(pid, data):
        w.addEntry("__substg1.0_%04X0102" % pid, data)
        props.append(_entry(pid << 16 | 0x102, 6, struct.pack("<II", len(data), 0)))

    s(0x001A, "IPM.Note")
    s(0x0037, subject)
    s(0x0C1A, sender)
    if sender_x500:
        s(0x0C1E, "EX")
        s(0x0C1F, sender_x500)
    elif sender_addr:
        s(0x0C1E, "SMTP")
        s(0x0C1F, sender_addr)
    if sender_smtp:
        s(0x5D01, sender_smtp)
    if body is not None:
        s(0x1000, body)
    if html is not None:
        b(0x1013, html.encode(html_encoding, "replace"))
    if rtf_text is not None:
        b(0x1009, compress_rtf_text(rtf_text))
        props.append(_entry(0x0E1F << 16 | 0x0B, 6, struct.pack("<H", 1)))
    if rtf_html is not None:
        b(0x1009, compress_rtf_bytes(encapsulate_html(rtf_html, "cp1251", fcharset)))
        props.append(_entry(0x0E1F << 16 | 0x0B, 6, struct.pack("<H", 1)))
    if headers:
        s(0x007D, headers)
    props.append(_entry(0x0039 << 16 | 0x40, 6, struct.pack("<Q", _filetime(when))))
    if ansi:
        if codepage:
            props.append(_entry(0x3FFD << 16 | 0x03, 6, struct.pack("<II", codepage, 0)))
        if internet_cp:
            props.append(_entry(0x3FDE << 16 | 0x03, 6, struct.pack("<II", internet_cp, 0)))
    else:
        props.append(_entry(0x3FDE << 16 | 0x03, 6, struct.pack("<II", 65001, 0)))
    recips = [_person(p) + (1,) for p in to] + [_person(p) + (2,) for p in cc] + [_person(p) + (3,) for p in bcc]
    atts = [(n, None, d) for n, d in attachments] + [(n, cid, d) for n, cid, d in inline]
    w.addEntry("__nameid_version1.0", storage=True)
    for name in ("__substg1.0_00020102", "__substg1.0_00030102", "__substg1.0_00040102"):
        w.addEntry("__nameid_version1.0/" + name, b"")
    header = struct.pack("<8xIIII8x", len(recips), len(atts), len(recips), len(atts))
    w.addEntry("__properties_version1.0", header + b"".join(props))
    for i, (name, smtp, x500, kind) in enumerate(recips):
        d = "__recip_version1.0_#%08X" % i
        w.addEntry(d, storage=True)
        rprops = [_entry(0x0C15 << 16 | 0x03, 6, struct.pack("<II", kind, 0))]
        strings = [(0x3001, name), (0x3002, "EX" if x500 else "SMTP")]
        if x500 or smtp:
            strings.append((0x3003, x500 or smtp))
        if smtp:
            strings.append((0x39FE, smtp))
        for pid, text in strings:
            if ansi:
                raw = text.encode(ansi, "replace")
                w.addEntry(d + "/__substg1.0_%04X001E" % pid, raw)
                rprops.append(_entry(pid << 16 | 0x1E, 6, struct.pack("<II", len(raw) + 1, 0)))
                continue
            w.addEntry(d + "/__substg1.0_%04X001F" % pid, _u16(text))
            rprops.append(_entry(pid << 16 | 0x1F, 6, struct.pack("<II", len(_u16(text)) + 2, 0)))
        w.addEntry(d + "/__properties_version1.0", struct.pack("<8x") + b"".join(rprops))
    def astr(d, pid, text):
        """Строковое свойство вложения: однобайтное (001E) у ansi-писем, иначе Юникод (001F); возвращает запись для потока свойств."""
        if ansi:
            raw = text.encode(ansi, "replace")
            w.addEntry(d + "/__substg1.0_%04X001E" % pid, raw)
            return _entry(pid << 16 | 0x1E, 6, struct.pack("<II", len(raw) + 1, 0))
        w.addEntry(d + "/__substg1.0_%04X001F" % pid, _u16(text))
        return _entry(pid << 16 | 0x1F, 6, struct.pack("<II", len(_u16(text)) + 2, 0))

    for i, (name, cid, data) in enumerate(atts):
        d = "__attach_version1.0_#%08X" % i
        w.addEntry(d, storage=True)
        ap = [astr(d, 0x3001, name), astr(d, 0x3707, name)]
        w.addEntry(d + "/__substg1.0_37010102", data)
        ap += [_entry(0x3701 << 16 | 0x102, 6, struct.pack("<II", len(data), 0)), _entry(0x3705 << 16 | 0x03, 6, struct.pack("<II", 1, 0))]
        if cid:
            ap.append(astr(d, 0x3712, cid))
        w.addEntry(d + "/__properties_version1.0", struct.pack("<8x") + b"".join(ap))
    w.write(str(path))
