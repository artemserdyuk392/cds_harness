"""Импорт писем Outlook (.msg) в личную базу знаний: «Входящие письма» → КЗ в категории «Письма».

Два слоя:
1. ``read_msg`` читает .msg через extract_msg (пакет импортируется лениво, только здесь) и отдаёт обычный словарь из стандартных типов.
2. Остальное – очистка текста и сборка КЗ – только стандартная библиотека и работает на словаре: тесты не требуют extract_msg.

Текст КЗ собирает только этот код. Агент письма не пишет и не правит.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import hashlib
import json
import os
import re
import shutil
from pathlib import Path

from . import __version__, mailatt, mailbody, mailclean
from .domain import INBOX_DIR, Domain, LbzError, nfc, split_front, title_to_filename

CATEGORY = "Письма"
DONE_DIR = "обработано"
NO_SUBJECT = "(без темы)"
PACKAGE = "extract-msg"
PACKAGE_VERSION = "0.58.3"

# ---------------------------------------------------------------------------------------------------------------------
# Шаблоны очистки. Дополняйте здесь: каждая строка – отдельное регулярное выражение (без учёта регистра).
# ---------------------------------------------------------------------------------------------------------------------
# Корпоративные дисклеймеры и баннеры: абзац удаляется, если совпал (смотрятся только последние абзацы письма).
DISCLAIMER_PATTERNS = [
    r"^\s*(это|данное|настоящее)\s+(электронное\s+)?(письмо|сообщение)\b.{0,250}\b(конфиденциальн|предназначен)",
    r"информаци[яи],?\s+содержащ\w+\s+в\s+(данном|настоящем|этом)\s+(электронном\s+)?(письме|сообщении)",
    r"если\s+вы\s+(не\s+являетесь\s+(адресатом|получателем)|получили\s+(это|данное)\s+(письмо|сообщение)\s+по\s+ошибке)",
    r"прежде\s+чем\s+печатать\s+(это\s+)?(письмо|сообщение)",
    r"^\s*(this|the)\s+(e-?mail|message|communication)\b.{0,250}\b(confidential|intended\s+(solely|only)|privileged)",
    r"^\s*confidentiality\s+notice",
    r"if\s+you\s+(are\s+not\s+the\s+intended\s+recipient|have\s+received\s+this\s+(e-?mail|message)\s+in\s+error)",
    r"^\s*please\s+consider\s+the\s+environment\b",
    r"^\s*\[?\s*(внешн\w+\s+(письмо|отправитель)|external\s+(e-?mail|sender))\b[^\n]{0,160}$",
]
# Подпись: строка, с которой она начинается (режется только короткий блок в самом конце письма).
SIGNATURE_MARKERS = [
    r"^--\s?$",
    r"^(с\s+уважением|с\s+наилучшими\s+пожеланиями|best\s+regards|kind\s+regards|with\s+best\s+regards|regards|sincerely)\s*[,!.]?\s*$",
]
SIGNATURE_MAX_LINES = 8
SIGNATURE_MAX_CHARS = 600
# Заголовки блока цитаты Outlook (имя поля → смысл).
QUOTE_HEADER_KEYS = {
    "от": "from", "from": "from", "отправлено": "sent", "sent": "sent", "дата": "sent", "date": "sent",
    "кому": "to", "to": "to", "копия": "cc", "cc": "cc", "тема": "subject", "subject": "subject",
}
QUOTE_SEPARATORS = r"^\s*-{2,}\s*(original\s+message|исходное\s+сообщение)\s*-{2,}\s*$"
QUOTE_ATTRIBUTIONS = [
    r"^\s*on\s.{3,250}\bwrote\s*:\s*$",
    r"^\s*.{3,250}\s(написал|написала|написал\(а\)|пишет)\s*:\s*$",
]
DEFAULT_TZ = "Europe/Moscow"
DEFAULT_ENCODING = "cp1251"                   # кодировка однобайтных (не Юникод) писем; "auto" – верить кодовой странице письма
FIXED_TZ = dt.timezone(dt.timedelta(hours=3), "+03:00")      # если базы часовых поясов в системе нет
PREFIX_RE = re.compile(r"^\s*(?:re|fw|fwd|отв|ответ|пересл|переслано)\s*(?:\[\d+\])?\s*:\s*", re.I)


class MailError(LbzError):
    """Письмо не разобралось: причина для человека."""


# =====================================================================================================================
# Слой 1. Чтение .msg
# =====================================================================================================================
def missing_package_message() -> str:
    return ("Не установлен пакет %s (нужна версия %s): импорт писем недоступен, остальные инструменты работают → установите пакет "
            "тем python3, которым запущен MCP-сервер: pip install %s==%s." % (PACKAGE, PACKAGE_VERSION, PACKAGE, PACKAGE_VERSION))


def require_package() -> None:
    try:
        import extract_msg                      # noqa: F401
    except ImportError:
        raise MailError(missing_package_message()) from None


def _short(e: Exception) -> str:
    text = ("%s: %s" % (type(e).__name__, e)).replace("\n", " ")
    return text[:160]


def _g(obj, name, default=None):
    try:
        return getattr(obj, name)
    except Exception:                           # noqa: BLE001 – extract_msg бросает разные исключения на битых свойствах
        return default


_SMTP_RE = re.compile(r"^[^\s@<>/\\]+@[^\s@<>/\\]+$")
_ANGLE_RE = re.compile(r"^(.*?)\s*<([^<>]*)>\s*$", re.S)


def is_smtp(addr) -> bool:
    """Настоящий SMTP-адрес. Адрес Exchange вида /O=…/OU=…/CN=… (X500, legacyExchangeDN) – не SMTP."""
    a = (addr or "").strip()
    return bool(_SMTP_RE.match(a))


def _is_x500(text: str) -> bool:
    t = (text or "").strip().casefold()
    return t.startswith("/o=") or t.startswith("/cn=") or "/cn=" in t or "/ou=" in t


def clean_person(text) -> str:
    """Человек в КЗ: «Имя <smtp>» или просто «Имя». Адреса X500 и прочие не-SMTP не пишутся никогда; нет SMTP – остаётся имя."""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if not t:
        return ""
    m = _ANGLE_RE.match(t)
    if m:
        name, addr = m.group(1).strip().strip('"').strip(), m.group(2).strip()
        name = "" if _is_x500(name) else name
        return format_person(name, addr if is_smtp(addr) else "")
    if is_smtp(t):
        return t
    return "" if _is_x500(t) else t


def _split_people(text) -> list:
    out = []
    for p in re.split(r";\s*", str(text or "")):
        c = clean_person(p)
        if c:
            out.append(c)
    return out


def _header_get(header, key: str) -> str:
    try:
        v = header.get(key) if header is not None else None
    except Exception:                           # noqa: BLE001
        v = None
    return str(v).strip() if v else ""


def _recipients(msg, kind: int, header, hkey: str) -> list:
    """Получатели одного вида. Сначала таблица получателей: SMTP-адрес из PidTagSmtpAddress (0x39FE), иначе только имя.
    Строки extract_msg (to/cc/bcc) могут нести адрес Exchange (X500), поэтому берутся последними и тоже очищаются."""
    out = []
    for r in _g(msg, "recipients", None) or []:
        try:
            if int(getattr(r.type, "value", r.type)) != kind:
                continue
        except Exception:                       # noqa: BLE001
            continue
        name = str(_g(r, "name", "") or "").strip()
        addr = next((str(v).strip() for v in (_g(r, "smtpAddress", ""), _g(r, "email", "")) if is_smtp(v)), "")
        p = format_person("" if _is_x500(name) else name, addr)
        if p:
            out.append(p)
    if out:
        return out
    people = _split_people(_g(msg, {1: "to", 2: "cc", 3: "bcc"}[kind]))
    if people:
        return people
    raw = _header_get(header, hkey)
    return [p for p in (clean_person(format_person(n, a)) for n, a in email.utils.getaddresses([raw])) if p] if raw else []


def format_person(name: str, addr: str) -> str:
    name, addr = (name or "").strip(), (addr or "").strip()
    if name and addr and addr.casefold() not in name.casefold():
        return "%s <%s>" % (name, addr)
    return name or addr


def _stream(msg, name: str) -> str:
    try:
        return str(msg.getStringStream(name) or "").strip()
    except Exception:                                       # noqa: BLE001
        return ""


def _sender(msg, header) -> str:
    """Отправитель: имя и SMTP-адрес. Адрес: заголовок From, PidTagSenderSmtpAddress (0x5D01), PR_SENDER_EMAIL_ADDRESS (0x0C1F) только
    если он SMTP. Адрес Exchange (X500) не пишется: нет SMTP – остаётся имя."""
    name, addr = "", ""
    raw = _header_get(header, "From")
    if raw:
        n, a = email.utils.parseaddr(raw)
        name, addr = ("" if _is_x500(n) else n), (a if is_smtp(a) else "")
    cleaned = clean_person(_g(msg, "sender", "") or "")
    m = _ANGLE_RE.match(cleaned)
    c_name, c_addr = (m.group(1).strip(), m.group(2).strip()) if m else ("" if is_smtp(cleaned) else cleaned, cleaned if is_smtp(cleaned) else "")
    name = name or _stream(msg, "__substg1.0_0C1A") or c_name
    name = "" if _is_x500(name) else name
    if not addr:
        addr = next((a for a in (_stream(msg, "__substg1.0_5D01"), _stream(msg, "__substg1.0_0C1F"), c_addr) if is_smtp(a)), "")
    return format_person(name, addr)


def _aware(d: dt.datetime) -> dt.datetime:
    """Время свойств MAPI – UTC; без пояса считаем его UTC."""
    return d if d.tzinfo is not None else d.replace(tzinfo=dt.timezone.utc)


def _date(msg, header):
    """Дата письма с поясом (свойство письма или заголовок Date) или None. В нужный пояс её переводит import_inbox."""
    d = _g(msg, "date", None)
    if isinstance(d, dt.datetime):
        return _aware(d)
    for raw in (d, _header_get(header, "Date")):
        if raw:
            try:
                return _aware(email.utils.parsedate_to_datetime(str(raw)))
            except (TypeError, ValueError, IndexError):
                continue
    return None


def _open_msg(path, encoding: str):
    """Открыть .msg. Письма в Юникоде читаются как есть: переопределение кодировки сломало бы их строки (UTF-16).
    Однобайтные письма (Exchange без Юникода) в extract_msg читаются в кодировке из их кодовой страницы или, если её нет, в
    ISO-8859-15, отчего русский текст превращается в «Ïðèâåò»; для них задаётся encoding (по умолчанию cp1251)."""
    import extract_msg
    msg = extract_msg.openMsg(str(path))
    want = (encoding or "").strip()
    if not want or want.lower() in ("auto", "msg"):
        return msg
    try:
        unicode_msg = bool(msg.areStringsUnicode)
    except Exception:                           # noqa: BLE001
        unicode_msg = True                      # не смогли определить – не трогаем
    if unicode_msg:
        return msg
    try:
        msg.close()
    except Exception:                           # noqa: BLE001
        pass
    try:
        import codecs
        codecs.lookup(want)
    except LookupError:
        raise MailError("неизвестная кодировка «%s» → укажите --msg-encoding, например cp1251, или auto" % want) from None
    return extract_msg.openMsg(str(path), overrideEncoding=want)


OWN_HTML_STREAM = "__substg1.0_10130102"


def _bodies(msg, encoding: str) -> dict:
    """Все варианты тела письма как есть: plain, собственный HTML (поток 0x1013), HTML из RTF, RTF как текст. Выбор между ними – слой 2 (mailbody.choose)."""
    plain = _g(msg, "body", None)
    plain = plain if isinstance(plain, str) else mailbody.decode_html(plain)
    raw_html = None
    try:
        raw_html = msg.getStream(OWN_HTML_STREAM)
    except Exception:                           # noqa: BLE001
        raw_html = None
    html_own = mailbody.decode_html(raw_html) if isinstance(raw_html, (bytes, bytearray)) and raw_html.strip(b"\x00 \r\n") else ""
    html_rtf, rtf_text = "", ""
    rtf = _g(msg, "rtfBody", None)
    if isinstance(rtf, (bytes, bytearray)) and rtf:
        try:
            from extract_msg.enums import DeencapType
            h = msg.deencapsulateBody(rtf, DeencapType.HTML)
            if h:
                html_rtf = mailbody.decode_html(h, from_rtf=True)
            else:
                t = msg.deencapsulateBody(rtf, DeencapType.PLAIN)
                if isinstance(t, str) and t.strip():
                    rtf_text = t
        except Exception:                       # noqa: BLE001 – RTFDE не смог (кривой RTF): ниже запасной разбор
            html_rtf = ""
        if not html_rtf and not rtf_text:
            rtf_text = mailbody.rtf_to_text(bytes(rtf), encoding if (encoding or "").lower() not in ("", "auto", "msg") else "cp1251")
    return {"plain": plain or "", "html": html_own, "html_rtf": html_rtf, "rtf": rtf_text}


def extract_mail(msg, encoding: str = DEFAULT_ENCODING) -> dict:
    """Открытое письмо extract_msg → словарь слоя 1: subject, from, to, cc, bcc, date (datetime или None), message_id, in_reply_to, attachments,
    plain, html (собственный HTML), html_rtf (HTML из RTF), rtf (RTF как текст, если из него не вышло HTML)."""
    header = _g(msg, "header", None)
    mail = {
        "subject": str(_g(msg, "subject", "") or ""),
        "from": _sender(msg, header),
        "to": _recipients(msg, 1, header, "To"),
        "cc": _recipients(msg, 2, header, "Cc"),
        "bcc": _recipients(msg, 3, header, "Bcc"),
        "date": _date(msg, header),
        "message_id": str(_g(msg, "messageId", "") or _header_get(header, "Message-ID") or "").strip(),
        "in_reply_to": str(_header_get(header, "In-Reply-To") or _g(msg, "inReplyTo", "") or "").strip(),
        "attachments": mailatt.attachment_names(msg),
    }
    mail.update(_bodies(msg, encoding))
    return mail


def read_msg(path, encoding: str = DEFAULT_ENCODING) -> dict:
    """.msg → словарь слоя 1 (см. extract_mail). encoding – кодировка однобайтных писем (см. _open_msg); у писем в Юникоде не применяется."""
    require_package()
    try:
        msg = _open_msg(path, encoding)
    except MailError:
        raise
    except Exception as e:                      # noqa: BLE001
        raise MailError("файл не открывается как письмо Outlook (%s)" % _short(e)) from None
    try:
        return extract_mail(msg, encoding)
    except MailError:
        raise
    except Exception as e:                      # noqa: BLE001
        raise MailError("письмо не разобрано (%s)" % _short(e)) from None
    finally:
        try:
            msg.close()
        except Exception:                       # noqa: BLE001
            pass


# =====================================================================================================================
# Слой 2. Очистка и сборка КЗ (только стандартная библиотека)
# =====================================================================================================================
def html_to_text(html_: str) -> str:
    """HTML → Markdown (абзацы, списки, таблицы, ссылки «текст (url)»); подробности – в mailbody."""
    return mailbody.html_to_markdown(html_).text


_JUNK = re.compile("[​‌‍⁠﻿­]")


def normalize(text: str) -> str:
    """Переводы строк, невидимые символы, хвостовые пробелы, подряд идущие пустые строки."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    text = _JUNK.sub("", text)
    lines = [re.sub(r"[ \t]+$", "", l) for l in text.split("\n")]
    out, blank = [], 0
    for l in lines:
        if l.strip():
            out.append(l)
            blank = 0
        else:
            blank += 1
            if blank <= 1:
                out.append("")
    return "\n".join(out).strip("\n")


def message_text(mail: dict):
    """(текст, откуда): источник выбирает mailbody.choose (html, html_rtf, rtf, plain)."""
    body = mailbody.choose(mail)
    return body.text, body.origin or "нет текста"


def _header_block_at(lines: list, i: int) -> bool:
    m = re.match(r"^\s*\**\s*([A-Za-zА-Яа-яЁё]+)\s*\**\s*:\s*\**\s*\S", lines[i])
    if not m or QUOTE_HEADER_KEYS.get(m.group(1).casefold()) != "from":
        return False
    kinds = set()
    for l in lines[i + 1:i + 9]:
        mm = re.match(r"^\s*\**\s*([A-Za-zА-Яа-яЁё]+)\s*\**\s*:", l)
        if mm and mm.group(1).casefold() in QUOTE_HEADER_KEYS:
            kinds.add(QUOTE_HEADER_KEYS[mm.group(1).casefold()])
    return len(kinds - {"from"}) >= 2


def split_quote(text: str):
    """(новое содержание, цитата прошлой переписки). Цитата: блок заголовков Outlook с любого места до конца, «Original Message»,
    «On … wrote:» перед строками с «>», строки с «>». Если после срезания ничего не осталось (пересылка без комментария), цитата не срезается."""
    lines = text.split("\n")
    cut = None
    for i, l in enumerate(lines):
        hit = bool(re.match(QUOTE_SEPARATORS, l, re.I)) or _header_block_at(lines, i)
        if not hit and any(re.match(a, l, re.I) for a in QUOTE_ATTRIBUTIONS):
            nxt = next((x for x in lines[i + 1:i + 6] if x.strip()), "")
            hit = nxt.lstrip().startswith(">")
        if hit:
            cut = i
            while cut > 0 and (not lines[cut - 1].strip() or re.match(r"^\s*[_\-=]{8,}\s*$", lines[cut - 1])):
                cut -= 1                      # разделитель и пустые строки перед блоком цитаты тоже её часть
            break
    main = lines if cut is None else lines[:cut]
    history = [] if cut is None else lines[cut:]
    kept, quoted = [], []
    for l in main:
        (quoted if l.lstrip().startswith(">") else kept).append(l)
    new, old = normalize("\n".join(kept)), normalize("\n".join(quoted + ([""] if quoted and history else []) + history))
    if not new and old:
        return normalize(text), ""             # письмо целиком из пересланного/цитируемого текста: ничего не режем
    return new, old


def strip_disclaimers(text: str) -> str:
    """Удаляет абзацы-дисклеймеры среди последних абзацев письма."""
    paras = re.split(r"\n\s*\n", text)
    start = max(0, len(paras) - 4)
    keep = [p for i, p in enumerate(paras) if not (i >= start and any(re.search(pat, p, re.I | re.S) for pat in DISCLAIMER_PATTERNS))]
    return normalize("\n\n".join(keep))


def strip_signature(text: str) -> str:
    """Режет подпись: короткий явный блок в самом конце после «--» или «С уважением,». Сомневаетесь – оставляем."""
    lines = text.split("\n")
    nonblank = [i for i, l in enumerate(lines) if l.strip()]
    if not nonblank:
        return text
    tail = nonblank[-SIGNATURE_MAX_LINES:]
    for i in tail:
        if i == nonblank[0]:
            continue                           # письмо не может целиком быть подписью
        if any(re.match(m, lines[i].strip(), re.I) for m in SIGNATURE_MARKERS):
            block = "\n".join(lines[i:])
            if len(block) <= SIGNATURE_MAX_CHARS and len([x for x in lines[i:] if x.strip()]) <= SIGNATURE_MAX_LINES:
                return normalize("\n".join(lines[:i]))
            break
    return text


def clean_subject(subject: str) -> str:
    s = re.sub(r"\s+", " ", subject or "").strip()
    while True:
        t = PREFIX_RE.sub("", s, count=1).strip()
        if t == s:
            break
        s = t
    return s or NO_SUBJECT


def _legacy_mail_id(mail: dict) -> str:
    """Отпечаток версии 1.2.0 (по тексту как есть): нужен, чтобы дубли КЗ, созданных 1.2.0, не пропали."""
    d = mail.get("date")
    stamp = d.astimezone(dt.timezone.utc).isoformat() if isinstance(d, dt.datetime) and d.tzinfo else (d.isoformat() if isinstance(d, dt.datetime) else "")
    base = "|".join([mail.get("from") or "", stamp, mail.get("subject") or "",
                     (mail.get("plain") or mail.get("html") or mail.get("rtf") or "")[:200]])
    return "sha1:" + hashlib.sha1(base.encode("utf-8")).hexdigest()


def _ascii_key(text: str) -> str:
    """Только латиница и цифры, нижний регистр: не зависит от того, как письмо декодировано (cp1251, cp1252, Юникод)."""
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def mail_id(mail: dict) -> str:
    """Message-ID письма; если его нет, стабильный отпечаток «fp2:…» от отправителя, даты (UTC), темы и начала текста.

    Отпечаток не зависит от кодировки, в которой прочитано письмо: берутся латиница и цифры и длины строк (в однобайтных
    кодировках один байт – один символ), а не сами русские буквы."""
    mid = (mail.get("message_id") or "").strip()
    if mid:
        return mid
    d = mail.get("date")
    stamp = d.astimezone(dt.timezone.utc).isoformat() if isinstance(d, dt.datetime) and d.tzinfo else (d.isoformat() if isinstance(d, dt.datetime) else "")
    sender = mail.get("from") or ""
    m = _ANGLE_RE.match(sender)
    addr = (m.group(2) if m else sender if is_smtp(sender) else "").strip().lower()
    text = mail.get("plain") or mail.get("html") or mail.get("html_rtf") or mail.get("rtf") or ""      # от сырого текста, а не от выбранного источника
    head = text[:200]
    subject = mail.get("subject") or ""
    base = "|".join([addr, _ascii_key(sender), str(len(sender)), stamp, _ascii_key(subject), str(len(subject)),
                     _ascii_key(head), str(len(head))])
    return "fp2:" + hashlib.sha1(base.encode("utf-8")).hexdigest()


def _scalar(value: str) -> str:
    """Значение строки шапки: обычный текст, а если в нём есть спецсимволы YAML – в двойных кавычках."""
    v = str(value)
    if v == "" or re.search(r"^[\s\-?\[\]{}&*!|>'\"%@`#,]|:\s|\s#|\s$|[\n\r]", v):
        return json.dumps(v, ensure_ascii=False)
    return v


def _people_line(people: list, limit: int = 8) -> str:
    if len(people) > limit:
        return "; ".join(people[:limit]) + " и ещё %d" % (len(people) - limit)
    return "; ".join(people)


def _date_text(d) -> str:
    if not isinstance(d, dt.datetime):
        return ""
    off = d.strftime("%z")
    return d.strftime("%d.%m.%Y %H:%M") + (" (%s:%s)" % (off[:3], off[3:]) if off else "")


def body_hash(body: str) -> str:
    """Отпечаток текста КЗ (всё после шапки): по нему переимпорт узнаёт КЗ, которую правили руками."""
    return hashlib.sha1((body or "").replace("\r\n", "\n").strip().encode("utf-8")).hexdigest()


_FWD_RE = re.compile(r"(?i)^\s*(?:(?:re|отв|ответ)\s*(?:\[\d+\])?\s*:\s*)*(?:fw|fwd|пересл|переслано)\s*(?:\[\d+\])?\s*:")


def is_forward(subject: str, text: str) -> bool:
    """Пересланное письмо: тема FW:, Fwd:, Пересл: (после возможных RE:) или блок «От: … Отправлено: …» в самом начале текста. Содержимое под таким блоком – основной
    текст письма (ради него и пересылают), а не «История переписки»."""
    if _FWD_RE.match(subject or ""):
        return True
    lines = (text or "").split("\n")
    first = next((i for i, l in enumerate(lines) if l.strip()), None)
    return first is not None and _header_block_at(lines, first)


def _clean_summary(res) -> dict:
    return {"status": res.status, "reason": res.reason, "removed": len(res.removed), "chars": res.removed_chars, "model": res.model,
            "rejected": len(res.rejected), "requested_chars": res.requested_chars, "total_chars": res.total_chars, "calls": res.calls,
            "line": res.header(), "blocks": [(b.text.strip(), why) for b, why in res.removed]}


def build_card_ex(mail: dict, source_name: str, keep_history: bool = True, cleaner=None):
    """(текст КЗ без названия, примечания, Body). Шапка в простом формате «ключ: значение», затем строка для поиска, затем текст.
    keep_history (по умолчанию да): цитата прошлой переписки остаётся разделом «История переписки»; False – срезается. Пересланное письмо цитатой не считается:
    его текст остаётся в основном теле. cleaner – mailclean.Cleaner: после сборки убирает мусор рассылок (только удаление блоков); в Body.clean – итог."""
    notes = []
    mail = dict(mail)
    mail["from"] = clean_person(mail.get("from"))
    for field in ("to", "cc", "bcc"):
        mail[field] = [p for p in (clean_person(x) for x in (mail.get(field) or [])) if p]
    chosen = mailbody.choose(mail)
    text, origin = chosen.text, chosen.origin
    notes += chosen.notes
    history = ""
    if text:
        if is_forward(mail.get("subject"), text):
            notes.append("пересланное письмо: текст оригинала оставлен в основном тексте")
        else:
            text, history = split_quote(text)
        text = strip_signature(strip_disclaimers(text))
    if not text:
        notes.append("в письме нет текста")
    elif origin != "plain":
        notes.append("текст взят из %s" % chosen.label)
    if history and not keep_history:
        notes.append("цитата прошлой переписки срезана (%d строк); по умолчанию она сохраняется" % len(history.split("\n")))
    d = mail.get("date")
    first = ["Письмо от %s" % (mail.get("from") or "неизвестно")]
    if mail.get("to"):
        first.append("кому: " + _people_line(mail["to"]))
    if mail.get("cc"):
        first.append("копия: " + _people_line(mail["cc"]))
    if mail.get("bcc"):
        first.append("скрытая копия: " + _people_line(mail["bcc"]))
    if _date_text(d):
        first.append("дата: " + _date_text(d))
    info = [" · ".join(first), "Тема: " + clean_subject(mail.get("subject") or "")]
    if mail.get("attachments"):
        info.append("Вложения (без содержимого): " + "; ".join(mail["attachments"]))
    content = text
    if keep_history and history:
        content = (content + "\n\n" if content else "") + "## История переписки\n\n" + history
    cleaned = None
    if cleaner is not None and content.strip():
        cleaned = cleaner.clean(content)
        content = cleaned.text
    chosen.clean = cleaned
    body = "\n".join(info) + ("\n\n" + content if content else "")
    head = ["тип: письмо", "message_id: " + _scalar(mail_id(mail))]
    if mail.get("in_reply_to"):
        head.append("in_reply_to: " + _scalar(mail["in_reply_to"]))
    head.append("от: " + _scalar(mail.get("from") or ""))
    head.append("кому: " + _scalar("; ".join(mail.get("to") or [])))
    for key, field in (("копия", "cc"), ("скрытая_копия", "bcc")):
        if mail.get(field):
            head.append("%s: %s" % (key, _scalar("; ".join(mail[field]))))
    head.append("дата: " + _scalar(d.isoformat(timespec="seconds") if isinstance(d, dt.datetime) else ""))
    head.append("тема: " + _scalar(re.sub(r"\s+", " ", mail.get("subject") or "").strip()))
    if mail.get("attachments"):
        head.append("вложения: " + _scalar("; ".join(mail["attachments"])))
    head.append("исходный файл: " + _scalar(source_name))
    head.append("источник текста: " + _scalar(chosen.label.lower()))
    if cleaned is not None:
        head.append("очистка: " + _scalar(cleaned.header()))
    head.append("импорт: " + _scalar("%s sha1:%s" % (__version__, body_hash(body))))
    return "---\n" + "\n".join(head) + "\n---\n\n" + body + "\n", notes, chosen


def build_card(mail: dict, source_name: str, keep_history: bool = True, cleaner=None):
    """(текст КЗ без названия, примечания)."""
    text, notes, _ = build_card_ex(mail, source_name, keep_history, cleaner)
    return text, notes


# =====================================================================================================================
# Импорт папки «Входящие письма»
# =====================================================================================================================
def resolve_tz(name: str = ""):
    """(пояс, примечание). Пояс – zoneinfo; нет базы часовых поясов в системе – фиксированный +03:00 и примечание для отчёта."""
    name = (name or DEFAULT_TZ).strip()
    if name.upper() in ("UTC", "Z", "ETC/UTC"):
        return dt.timezone.utc, ""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name), ""
    except Exception:                           # noqa: BLE001 – нет модуля, нет базы, неизвестное имя
        return FIXED_TZ, ("база часовых поясов не найдена или пояс «%s» неизвестен: время приведено к фиксированному +03:00" % name)


def to_tz(d, tz):
    return _aware(d).astimezone(tz) if isinstance(d, dt.datetime) else d


def _compose(date_part: str, subject: str, suffix: str) -> str:
    room = max(10, 110 - len(date_part) - len(suffix))
    return ("%s %s%s" % (date_part, subject[:room].rstrip(), suffix)).strip()


def _unique_title(mail: dict, fallback_date: dt.date, taken: set, folder_names: set) -> str:
    d = mail.get("date")
    date_part = (d.date() if isinstance(d, dt.datetime) else fallback_date).strftime("%Y-%m-%d")
    subject = clean_subject(mail.get("subject") or "")
    stamps = []
    if isinstance(d, dt.datetime):
        stamps = [d.strftime(" (%H-%M)"), d.strftime(" (%H-%M-%S)")]
    candidates = [""] + stamps
    n = 2
    while True:
        for suffix in candidates:
            title = _compose(date_part, subject, suffix)
            key = nfc(title_to_filename(title)).casefold()
            if key not in taken and key not in folder_names:
                return title
        candidates = [(stamps[-1] if stamps else "") + " %d" % n]
        n += 1


def existing_message_ids(domain: Domain) -> dict:
    """{message_id: путь КЗ} по КЗ категории «Письма» (поле message_id в шапке)."""
    found = {}
    for path in domain.card_paths():
        if not path.startswith(CATEGORY + "/"):
            continue
        card = domain.read_card(path)
        if card.error:
            continue
        front, _ = split_front(card.text)
        for line in front or []:
            k, sep, v = line.partition(":")
            if sep and k.strip() == "message_id":
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] == '"':
                    try:
                        v = json.loads(v)
                    except ValueError:
                        v = v[1:-1]
                found.setdefault(v, path)
    return found


def ensure_gitignore(domain: Domain, dry_run: bool) -> bool:
    """Строка «Входящие письма/» в .gitignore личного домена (создать или дописать): .msg с вложениями не должны уйти в Bitbucket."""
    p = domain.root / ".gitignore"
    line = INBOX_DIR + "/"
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    except UnicodeDecodeError:
        raise LbzError(".gitignore в личном домене не в UTF-8 → пересохраните его в UTF-8.") from None
    present = {l.strip().lstrip("/").rstrip("/") for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")}
    if INBOX_DIR in present:
        return False
    if not dry_run:
        p.write_text(text + ("" if not text or text.endswith("\n") else "\n") + line + "\n", encoding="utf-8")
    return True


def _move_processed(src: Path, done_dir: Path) -> Path:
    done_dir.mkdir(parents=True, exist_ok=True)
    dst, n = done_dir / src.name, 2
    while dst.exists():
        dst = done_dir / ("%s (%d)%s" % (src.stem, n, src.suffix))
        n += 1
    shutil.move(str(src), str(dst))
    return dst


def _inside(real: Path, root: Path) -> bool:
    return real == root or root in real.parents


def resolve_sources(domain: Domain, files, attachments_dir: str = "") -> list:
    """Список файлов для импорта → [(Path, "inbox" | "chat")]. Читать можно только из «Входящие письма» личного домена и из папки
    вложений чата dsh; проверка по реальному пути (symlink раскрывается, «..» не помогает). Любой другой путь – ошибка всего вызова.
    Имя без папки – файл в «Входящие письма»."""
    inbox_real = (domain.root / INBOX_DIR).resolve()
    att_real = Path(attachments_dir).expanduser().resolve() if attachments_dir else None
    out, seen = [], set()
    for entry in files or []:
        raw = str(entry or "").strip().strip("\"'")
        if not raw:
            continue
        cand = Path(raw).expanduser()
        if not cand.is_absolute():
            if ".." in cand.parts:
                raise LbzError("Путь «%s» не разрешён → укажите имя файла из «%s» или полный путь вложения чата." % (raw, INBOX_DIR))
            cand = domain.root / INBOX_DIR / cand
        real = cand.resolve()
        if _inside(real, inbox_real):
            kind = "inbox"
        elif att_real is not None and _inside(real, att_real):
            kind = "chat"
        else:
            where = "«%s» личного домена" % INBOX_DIR + (" и папки вложений чата (%s)" % att_real if att_real else
                                                          " (папка вложений чата dsh не задана: --attachments-dir)")
            raise LbzError("Файл «%s» вне разрешённых папок: читать можно только из %s → приложите письмо к сообщению чата "
                           "или положите его во «%s»." % (raw, where, INBOX_DIR))
        if real in seen:
            continue
        seen.add(real)
        out.append((real if kind == "chat" else cand, kind))
    return out


def import_inbox(domain: Domain, keep_history: bool = True, dry_run: bool = False, reader=None, today: dt.date = None,
                 tz: str = DEFAULT_TZ, files=None, include_inbox=None, attachments_dir: str = "",
                 encoding: str = DEFAULT_ENCODING, cleaner=None, show_removed: bool = False) -> dict:
    """Письма → КЗ в «Письма». Источники: «Входящие письма» личного домена и/или указанные файлы (files): вложения чата dsh или имена
    из «Входящие письма». include_inbox: None – читать папку, только если files не заданы. Файлы вложений чата не перемещаются и не
    удаляются; обработанные файлы из «Входящие письма» уходят в «обработано». Отчёт – словарь; render_report делает из него текст.
    Время писем и дата в названии КЗ – в поясе tz (по умолчанию Europe/Moscow), а не в поясе процесса: у MCP-сервера он обычно UTC.
    encoding – кодировка однобайтных писем (по умолчанию cp1251; auto – верить кодовой странице письма).
    keep_history (по умолчанию да) – цитата прошлой переписки остаётся разделом КЗ. cleaner – mailclean.Cleaner (очистка мусора рассылок моделью) или None.
    show_removed – класть в отчёт удаляемые блоки (для пробного запуска; в КЗ они не попадают)."""
    domain._need_write()
    default_reader = reader is None
    reader = reader or (lambda p: read_msg(p, encoding))
    if cleaner is not None:
        cleaner.start()
    today = today or dt.date.today()
    zone, zone_note = resolve_tz(tz)
    inbox = domain.root / INBOX_DIR
    explicit = resolve_sources(domain, files, attachments_dir)
    use_inbox = (not explicit) if include_inbox is None else bool(include_inbox)
    report = {"domain": domain.name, "dry_run": bool(dry_run), "inbox": str(inbox), "inbox_created": False, "gitignore": False,
              "created": [], "duplicates": [], "failed": [], "not_msg": [], "notes": [], "tz": str(tz or DEFAULT_TZ),
              "encoding": encoding or "auto", "sources": {"inbox": use_inbox, "files": len(explicit)}, "show_removed": bool(show_removed),
              "clean": cleaner.client.model if cleaner is not None else ""}
    if zone_note:
        report["notes"].append(zone_note)
    report["gitignore"] = ensure_gitignore(domain, dry_run)
    sources, not_msg = [], []
    for p, kind in explicit:
        if not p.is_file():
            report["failed"].append({"file": p.name, "reason": "файл не найден"})
        elif p.suffix.lower() != ".msg":
            not_msg.append(p.name)
        else:
            sources.append((p, kind))
    if use_inbox:
        if not inbox.is_dir():
            report["inbox_created"] = True
            if not dry_run:
                inbox.mkdir(parents=True, exist_ok=True)
        else:
            have = {p.resolve() for p, _ in sources}
            files_ = sorted((p for p in inbox.iterdir() if p.is_file() and not p.name.startswith(("~$", "."))),
                            key=lambda p: p.name.casefold())
            not_msg += [p.name for p in files_ if p.suffix.lower() != ".msg"]
            sources += [(p, "inbox") for p in files_ if p.suffix.lower() == ".msg" and p.resolve() not in have]
    report["not_msg"] = not_msg
    if not sources:
        return report
    if default_reader:
        require_package()
    known = existing_message_ids(domain)
    folder = domain.root / CATEGORY
    folder_names = {nfc(f).casefold() for f in os.listdir(str(folder))} if folder.is_dir() else set()
    taken, seen = set(), {}
    done_dir = inbox / DONE_DIR
    for p, kind in sources:
        label = "вложение чата" if kind == "chat" else INBOX_DIR
        try:
            mail = reader(p)
            mail = dict(mail, date=to_tz(mail.get("date"), zone))
            mid = mail_id(mail)
        except LbzError as e:
            report["failed"].append({"file": p.name, "reason": str(e)})
            continue
        except Exception as e:                  # noqa: BLE001
            report["failed"].append({"file": p.name, "reason": "письмо не разобрано (%s)" % _short(e)})
            continue
        dup = known.get(mid) or seen.get(mid) or (None if mail.get("message_id") else known.get(_legacy_mail_id(mail)))
        if dup:
            report["duplicates"].append({"file": p.name, "of": dup, "from": label})
            if not dry_run and kind == "inbox":
                _move_processed(p, done_dir)
            continue
        try:
            text, notes, chosen = build_card_ex(mail, p.name, keep_history, cleaner)
            fallback = dt.date.fromtimestamp(p.stat().st_mtime) if not isinstance(mail.get("date"), dt.datetime) else today
            if not isinstance(mail.get("date"), dt.datetime):
                notes.append("дата письма не найдена, в названии дата файла")
            title = _unique_title(mail, fallback, taken, folder_names)
            filename = title_to_filename(title)
            taken.add(nfc(filename).casefold())
            path = "%s/%s" % (CATEGORY, filename)
            seen[mid] = path
            if not dry_run:
                domain.save_card(CATEGORY, title, text, overwrite=False, create_category=True)
                if kind == "inbox":
                    try:
                        _move_processed(p, done_dir)
                    except OSError as e:
                        notes.append("КЗ создана, но файл не перенесён в «%s» (%s): при следующем запуске он будет пропущен как дубль" % (DONE_DIR, e))
        except LbzError as e:
            report["failed"].append({"file": p.name, "reason": str(e)})
            continue
        report["created"].append({"file": p.name, "title": title, "path": path, "from": label, "source": chosen.label, "lens": chosen.lens,
                                  "clean": _clean_summary(chosen.clean) if chosen.clean is not None else None})
        for n in notes:
            report["notes"].append("%s: %s" % (p.name, n))
    return report


def _front_value(front, key: str) -> str:
    for line in front or []:
        k, sep, v = line.partition(":")
        if sep and k.strip() == key:
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] == '"':
                try:
                    return json.loads(v)
                except ValueError:
                    return v[1:-1]
            return v
    return ""


def reimport_cards(domain: Domain, dry_run: bool = False, force: bool = False, reader=None, tz: str = DEFAULT_TZ, files=None,
                   attachments_dir: str = "", encoding: str = DEFAULT_ENCODING, keep_history: bool = True, cleaner=None,
                   show_removed: bool = False) -> dict:
    """Пересобрать КЗ писем, уже лежащих в «Письма»: письма берутся из «Входящие письма/обработано» (и из files – вложения чата), КЗ
    ищется по message_id или отпечатку (в том числе «sha1:…» версии 1.2.0), файл КЗ заменяется целиком, имя сохраняется.
    КЗ версии 1.4+, которую правили руками (отпечаток текста в шапке не совпал), пропускается без force; у КЗ версий до 1.4 отпечатка нет, их заменяем.
    keep_history (по умолчанию да) и cleaner действуют так же, как при импорте: КЗ пересобирается заново, с историей переписки и очисткой (если модель задана).
    Сами .msg не двигаются и не удаляются. Отчёт – словарь; render_reimport делает из него текст."""
    domain._need_write()
    default_reader = reader is None
    reader = reader or (lambda p: read_msg(p, encoding))
    if cleaner is not None:
        cleaner.start()
    zone, zone_note = resolve_tz(tz)
    explicit = resolve_sources(domain, files, attachments_dir)
    done = domain.root / INBOX_DIR / DONE_DIR
    sources, seen_real = [], set()
    if done.is_dir():
        for p in sorted((x for x in done.iterdir() if x.is_file() and x.suffix.lower() == ".msg" and not x.name.startswith(("~$", "."))),
                        key=lambda x: x.name.casefold()):
            sources.append((p, "inbox"))
            seen_real.add(p.resolve())
    for p, kind in explicit:
        if p.resolve() not in seen_real and p.suffix.lower() == ".msg" and p.is_file():
            sources.append((p, kind))
            seen_real.add(p.resolve())
    report = {"domain": domain.name, "dry_run": bool(dry_run), "force": bool(force), "done_dir": str(done), "replaced": [], "unchanged": [],
              "edited": [], "missing": [], "failed": [], "notes": [], "total": len(sources), "encoding": encoding or "auto",
              "show_removed": bool(show_removed), "clean": cleaner.client.model if cleaner is not None else ""}
    if zone_note:
        report["notes"].append(zone_note)
    if not sources:
        return report
    if default_reader:
        require_package()
    known = existing_message_ids(domain)
    handled = {}
    for p, kind in sources:
        try:
            mail = reader(p)
            mail = dict(mail, date=to_tz(mail.get("date"), zone))
        except LbzError as e:
            report["failed"].append({"file": p.name, "reason": str(e)})
            continue
        except Exception as e:                  # noqa: BLE001
            report["failed"].append({"file": p.name, "reason": "письмо не разобрано (%s)" % _short(e)})
            continue
        ids = [mail_id(mail)] + ([] if mail.get("message_id") else [_legacy_mail_id(mail)])
        path = next((known[i] for i in ids if i in known), None)
        if not path:
            report["missing"].append({"file": p.name, "reason": "КЗ с таким message_id нет (удалена или письмо не импортировалось)"})
            continue
        if path in handled:
            report["unchanged"].append({"file": p.name, "path": path, "reason": "то же письмо уже учтено (%s)" % handled[path]})
            continue
        handled[path] = p.name
        try:
            old = (domain.root / path).read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as e:
            report["failed"].append({"file": p.name, "reason": "КЗ «%s» не читается (%s)" % (path, _short(e))})
            continue
        old = old.replace("\r\n", "\n")
        front, old_body = split_front(old)
        stored = _front_value(front, "импорт")
        m = re.search(r"sha1:([0-9a-f]{40})", stored)
        stored_hash = m.group(1) if m else ""
        if stored_hash and stored_hash != body_hash(old_body) and not force:
            report["edited"].append({"file": p.name, "path": path, "reason": "текст КЗ правили руками (отпечаток не совпал): пропущена; --force заменит"})
            continue
        source_name = _front_value(front, "исходный файл") or p.name
        try:
            text, notes, chosen = build_card_ex(mail, source_name, keep_history, cleaner)
        except LbzError as e:
            report["failed"].append({"file": p.name, "reason": str(e)})
            continue
        was = _front_value(front, "источник текста") or ("plain (до 1.4)" if not stored else "—")
        new_body = split_front(text)[1]
        entry = {"file": p.name, "path": path, "was": was, "source": chosen.label, "before": len(old_body.strip()), "after": len(new_body.strip()),
                 "from": "вложение чата" if kind == "chat" else INBOX_DIR + "/" + DONE_DIR if p.parent == done else INBOX_DIR,
                 "legacy": not stored, "notes": notes, "lens": chosen.lens,
                 "clean": _clean_summary(chosen.clean) if chosen.clean is not None else None}
        if text.strip() == old.strip():
            report["unchanged"].append(dict(entry, reason="текст не изменился"))
            continue
        if not dry_run:
            try:
                domain.replace_card_text(path, text)
            except LbzError as e:
                report["failed"].append({"file": p.name, "reason": str(e)})
                continue
        report["replaced"].append(entry)
    return report


def render_reimport(r: dict) -> str:
    plan = r["dry_run"]
    lines = ["Переимпорт писем, личный домен «%s»%s." % (r["domain"], ": ПРОБНЫЙ ЗАПУСК, ничего не изменено" if plan else "")]
    lines.append("Письма: «%s/%s» и указанные файлы, найдено .msg: %d. Кодировка однобайтных писем: %s" % (INBOX_DIR, DONE_DIR, r["total"], r.get("encoding", DEFAULT_ENCODING)))
    lines.append("Очистка мусора рассылок: %s" % (("модель " + r["clean"]) if r.get("clean") else "выключена"))
    lines.append("%s КЗ: %d" % ("Будет заменено" if plan else "Заменено", len(r["replaced"])))
    for e in r["replaced"]:
        lines.append("  - %s ← %s: текст %s → %s, %d → %d симв.%s" % (
            e["path"], e["file"], e["was"], e["source"].lower(), e["before"], e["after"], " (КЗ версии до 1.4)" if e["legacy"] else ""))
        if lens_text(e.get("lens")):
            lines.append("      длины: " + lens_text(e["lens"]))
        if e.get("clean"):
            lines.append("      " + clean_line(e["clean"]))
            if r.get("show_removed"):
                lines += removed_lines(e["clean"], "        ")
        lines += ["      примечание: " + n for n in e["notes"]]
    lines.append("Без изменений: %d" % len(r["unchanged"]))
    lines += ["  - %s: %s" % (e["path"], e["reason"]) for e in r["unchanged"]]
    lines.append("Пропущено, КЗ правили руками: %d" % len(r["edited"]))
    lines += ["  - %s ← %s: %s" % (e["path"], e["file"], e["reason"]) for e in r["edited"]]
    lines.append("КЗ не найдена: %d" % len(r["missing"]))
    lines += ["  - %s: %s" % (e["file"], e["reason"]) for e in r["missing"]]
    lines.append("Не разобрались: %d" % len(r["failed"]))
    lines += ["  - %s: %s" % (e["file"], e["reason"]) for e in r["failed"]]
    if r["notes"]:
        lines += ["Примечание: " + n for n in r["notes"]]
    if r["replaced"] and not plan:
        lines.append("Дальше: /lbz-changes покажет изменённые КЗ; публикует человек.")
    if plan and (r["replaced"] or r["edited"]):
        lines.append("Выполнить: тот же вызов без dry_run.")
    return "\n".join(lines)


def removed_lines(clean, indent: str) -> list:
    """Удаляемые блоки для --show-removed: только в отчёт (терминал), в КЗ они не попадают."""
    out = []
    for text, why in (clean or {}).get("blocks") or []:
        shown = text if len(text) <= mailclean.SHOW_CHARS else text[:mailclean.SHOW_CHARS] + "…"
        out.append("%s– %s%s" % (indent, shown.replace("\n", " "), " [%s]" % why if why else ""))
    return out


def clean_line(clean) -> str:
    return ("очистка: " + clean["line"]) if clean else ""


def lens_text(lens) -> str:
    """Длины для отчёта (символов без пробелов): plain с адресами ссылок и без них, видимый текст HTML. Пусто, если сравнивать нечего."""
    if not lens or not (lens.get("plain") or lens.get("html")):
        return ""
    return "plain %d (без адресов ссылок %d), текст HTML/RTF %d" % (lens.get("plain", 0), lens.get("plain_clean", 0), lens.get("html", 0))


def render_report(r: dict) -> str:
    plan = r["dry_run"]
    src = r.get("sources") or {"inbox": True, "files": 0}
    lines = ["Импорт писем, личный домен «%s»%s." % (r["domain"], ": ПРОБНЫЙ ЗАПУСК, ничего не изменено" if plan else "")]
    lines.append("Часовой пояс времени писем: %s. Кодировка однобайтных писем: %s" % (r.get("tz", DEFAULT_TZ), r.get("encoding", DEFAULT_ENCODING)))
    parts = []
    if src["files"]:
        parts.append("указанные файлы (%d)" % src["files"])
    if src["inbox"]:
        parts.append("папка «%s»" % INBOX_DIR)
    lines.append("Источники: %s" % ", ".join(parts or ["—"]))
    if src["inbox"]:
        lines.append("Папка входящих: %s%s" % (r["inbox"], (" (%s)" % ("будет создана" if plan else "создана сейчас: положите туда .msg и запустите импорт снова"))
                                             if r["inbox_created"] else ""))
    if r["gitignore"]:
        lines.append(".gitignore: %s «%s/» (письма с вложениями не попадут в публикацию)" % ("будет добавлено" if plan else "добавлено", INBOX_DIR))
    lines.append("Очистка мусора рассылок: %s" % (("модель " + r["clean"]) if r.get("clean") else "выключена"))
    lines.append("%s КЗ: %d" % ("Будет создано" if plan else "Создано", len(r["created"])))
    for c in r["created"]:
        lines.append("  - %s ← %s (%s%s)" % (c["path"], c["file"], c.get("from", INBOX_DIR),
                                           "; текст: " + c["source"] + (", " + lens_text(c.get("lens")) if lens_text(c.get("lens")) else "") if c.get("source") else ""))
        if c.get("clean"):
            lines.append("      " + clean_line(c["clean"]))
            if r.get("show_removed"):
                lines += removed_lines(c["clean"], "        ")
    lines.append("Дубли (КЗ с таким Message-ID уже есть), пропущено: %d" % len(r["duplicates"]))
    lines += ["  - %s ← уже есть %s" % (d["file"], d["of"]) for d in r["duplicates"]]
    lines.append("Не разобрались: %d" % len(r["failed"]))
    lines += ["  - %s: %s" % (f["file"], f["reason"]) for f in r["failed"]]
    if r["not_msg"]:
        lines.append("Пропущены файлы не .msg: " + ", ".join(r["not_msg"]))
    if r["notes"]:
        lines.append("Примечания:")
        lines += ["  - " + n for n in r["notes"]]
    if src["files"]:
        lines.append("Вложения чата не перемещены и не удалены: они остаются в папке вложений dsh.")
    if r["created"] and not plan:
        import json
        lines.append("Файлы новых КЗ (для present, до 8): " + json.dumps(
            [c["open"] for c in r["created"] if c.get("open")][:8], ensure_ascii=False))
        lines.append("Дальше: /lbz-changes покажет новые КЗ; публикует человек.")
    return "\n".join(lines)
