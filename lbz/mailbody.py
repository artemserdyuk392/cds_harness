"""Текст письма: выбор источника, кодировки, HTML → Markdown. Только стандартная библиотека.

Источник текста (порядок): собственный HTML письма → HTML из RTF (Outlook кладёт HTML внутрь RTF: ``\\fromhtml1``) → RTF как текст → plain.
Меткам кодировки в письме верить нельзя (у писем Exchange они врут): HTML декодируется по своему charset, затем UTF-8, затем cp1251, а текст, похожий на
кракозябры («Ñòàòüÿ» вместо «Статья»), чинится перекодированием cp1252 → cp1251 или отбрасывается в пользу следующего источника.
Защита: если видимый текст HTML заметно короче plain (меньше половины), берётся plain: HTML письма обрезан или это одна картинка. Plain при этом
сравнивается без адресов ссылок (Outlook пишет «текст <https://длинный-трекинговый-адрес>» после каждой ссылки и [cid:…] на месте картинок): они раздувают
plain в разы, а в видимом тексте HTML их нет.
Условные комментарии Outlook (<!--[if mso]>…<![endif]-->, обычно дубли кнопок и VML) отбрасываются, только если такой же текст есть вне комментариев;
уникальный текст из них остаётся.

HTML → Markdown (``html_to_markdown``): абзацы, переносы, заголовки, списки, жирный; ссылки «текст (url)» (без mailto и без повторов текста);
таблицы данных превращаются в таблицы Markdown, таблицы вёрстки рассылок разворачиваются в обычный текст (эвристика – в ``classify_table``);
отбрасываются script, style, head, скрытые блоки (прехедеры), условные комментарии Outlook, пиксели 1×1.
Картинки отдаются обработчику (``mailimg``): в 1.4.0 это только осмысленный alt.
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from . import mailimg

CYR = re.compile(r"[А-Яа-яЁё]")
MOJI = re.compile(r"[À-ÿ]")                 # так выглядит cp1251, прочитанный как cp1252 или latin-1
LETTER = re.compile(r"[^\W\d_]")
MOJI_SHARE = 0.30                           # доля «À-ÿ» среди букв, с которой текст считается кракозябрами...
MOJI_MAX_CYR = 0.10                         # ...если кириллицы при этом меньше этой доли
SHORT_HTML_SHARE = 0.5                      # видимый текст HTML короче этой доли plain → берётся plain

ORIGIN_LABEL = {"html": "HTML", "html_rtf": "HTML из RTF", "rtf": "RTF", "plain": "plain", "": "нет текста"}


# =====================================================================================================================
# Кодировки и кракозябры
# =====================================================================================================================
def _ratio(rx, text: str) -> float:
    letters = len(LETTER.findall(text or ""))
    return len(rx.findall(text or "")) / letters if letters else 0.0


def is_mojibake(text: str) -> bool:
    if len(LETTER.findall(text or "")) < 8:
        return False
    return _ratio(MOJI, text) > MOJI_SHARE and _ratio(CYR, text) < MOJI_MAX_CYR


def repair_mojibake(text: str):
    """Исправленный текст (cp1251, прочитанный как cp1252, latin-1 или ISO-8859-15) или None, если починить не вышло."""
    for enc in ("cp1252", "latin-1", "iso-8859-15"):
        try:
            raw = text.encode(enc)
        except UnicodeEncodeError:
            continue
        fixed = raw.decode("cp1251", "replace")
        if _ratio(CYR, fixed) >= 0.5 and fixed.count("\ufffd") <= max(2, len(fixed) // 200):
            return fixed
    return None


_ANGLE_LINK = re.compile(r"<\s*(?:https?://|ftp://|mailto:|www\.)[^<>]*>", re.I)
_CID = re.compile(r"\[cid:[^\]]*\]", re.I)
_BARE_URL = re.compile(r"(?:https?://|ftp://|www\.)[^\s<>\[\]()]+", re.I)


def strip_link_noise(text: str) -> str:
    """Plain без того, чего нет в видимом тексте HTML: адресов ссылок в угловых скобках (<https://…>, <mailto:…>), [cid:…] и голых URL."""
    text = _ANGLE_LINK.sub(" ", text or "")
    text = _CID.sub(" ", text)
    return _BARE_URL.sub(" ", text)


def decode_html(raw, from_rtf: bool = False, info=None) -> str:
    """Байты HTML → текст. Собственный HTML письма: charset из самого HTML, потом UTF-8, потом cp1251. HTML, извлечённый из RTF (RTFDE отдаёт
    UTF-8, а charset в нём остаётся прежним и врёт): сначала UTF-8. Кракозябры после декодирования чинятся. info (словарь) получает
    declared, used и repaired – для диагностики (mail-inspect)."""
    info = info if info is not None else {}
    if isinstance(raw, str):
        return raw
    if not raw:
        return ""
    raw = bytes(raw)
    if raw.startswith(codecs.BOM_UTF8):
        info.update(declared=None, used="utf-8 (BOM)", repaired=False)
        return raw[3:].decode("utf-8", "replace")
    if raw[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
        info.update(declared=None, used="utf-16 (BOM)", repaired=False)
        return raw.decode("utf-16", "replace")
    head = raw[:4096].decode("ascii", "ignore")
    m = re.search(r"charset\s*=\s*[\"']?\s*([\w.:-]+)", head, re.I) or re.search(r"<\?xml[^>]*encoding\s*=\s*[\"']([\w.:-]+)", head, re.I)
    declared = m.group(1).lower() if m else None
    encs = ["utf-8", declared, "cp1251"] if from_rtf else [declared, "utf-8", "cp1251"]
    text, used = None, None
    for enc in encs:
        if not enc:
            continue
        try:
            codecs.lookup(enc)
            text = raw.decode(enc)
            used = enc
            break
        except (LookupError, UnicodeDecodeError):
            continue
    if text is None:
        text, used = raw.decode("cp1251", "replace"), "cp1251 (с заменами)"
    repaired = False
    if is_mojibake(text):
        fixed = repair_mojibake(text)
        if fixed:
            text, repaired = fixed, True
    info.update(declared=declared, used=used, repaired=repaired)
    return text


# =====================================================================================================================
# RTF → текст (запасной путь, когда RTFDE не смог вынуть HTML)
# =====================================================================================================================
_RTF_SKIP_DEST = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "header", "footer", "footnote", "themedata", "colorschememapping",
                  "latentstyles", "datastore", "rsidtbl", "listtable", "listoverridetable", "generator", "xmlnstbl", "filetbl", "revtbl",
                  "pgptbl", "mmathpr", "fldinst", "private"}
_RTF_BREAK_TAG = re.compile(r"(?i)<\s*/?\s*(br|p|div|tr|li|h[1-6]|table|blockquote)\b")
_RTF_WORD = re.compile(r"\\([a-zA-Z]+)(-?\d+)? ?")


def rtf_to_text(raw, default_cp: str = "cp1251") -> str:
    """Минимальный разбор RTF в текст: \\par, \\'xx в кодовой странице \\ansicpg (иначе default_cp), \\uN, пропуск служебных групп. У RTF с
    вложенным HTML (\\fromhtml) теги пропускаются, переносы строк берутся из тегов абзацев и строк таблиц."""
    s = raw.decode("latin-1") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
    m = re.search(r"\\ansicpg(\d+)", s[:4000])
    cp = "cp" + m.group(1) if m else default_cp
    try:
        codecs.lookup(cp)
    except LookupError:
        cp = default_cp
    out = []
    stack = []                              # (skip, htmlrtf, tag_capture) состояния внешних групп
    skip = False
    htmlrtf = False
    capture = None                          # текст группы {\*\htmltagN ...}: ищем в нём перенос строки
    i, n = 0, len(s)
    skip_fallback = 0
    group_start = False
    while i < n:
        c = s[i]
        if c == "{":
            stack.append((skip, htmlrtf, capture))
            group_start = True
            i += 1
            continue
        if c == "}":
            if capture is not None and _RTF_BREAK_TAG.search(capture) and not stack[-1][0] is True:
                out.append("\n")
            if stack:
                skip, htmlrtf, capture = stack.pop()
            i += 1
            group_start = False
            continue
        if c == "\\":
            if i + 1 >= n:
                break
            d = s[i + 1]
            if d == "'":
                hexv = s[i + 2:i + 4]
                i += 4
                if skip_fallback:
                    skip_fallback -= 1
                    continue
                if not skip and not htmlrtf and len(hexv) == 2:
                    try:
                        out.append(bytes([int(hexv, 16)]).decode(cp, "replace"))
                    except ValueError:
                        pass
                elif capture is not None and not htmlrtf:
                    capture += "?"
                continue
            if d in "\\{}":
                if not skip and not htmlrtf and not skip_fallback:
                    out.append(d)
                elif capture is not None:
                    capture += d
                if skip_fallback:
                    skip_fallback -= 1
                i += 2
                continue
            if d == "*":
                skip = True
                i += 2
                if s.startswith("\\htmltag", i):
                    capture = ""
                group_start = False
                continue
            mw = _RTF_WORD.match(s, i)
            if not mw:
                i += 2
                continue
            name, num = mw.group(1).lower(), mw.group(2)
            i = mw.end()
            if group_start and name in _RTF_SKIP_DEST:
                skip = True
            group_start = False
            if name == "htmlrtf":
                htmlrtf = num != "0"
            elif skip or htmlrtf:
                continue
            elif name in ("par", "line", "sect", "row"):
                out.append("\n")
            elif name in ("tab", "cell"):
                out.append(" ")
            elif name == "u" and num is not None:
                v = int(num)
                out.append(chr(v if v >= 0 else v + 65536))
                skip_fallback = 1
            elif name == "emdash":
                out.append("—")
            elif name == "endash":
                out.append("–")
            elif name == "bullet":
                out.append("•")
            continue
        if c in "\r\n":
            i += 1
            continue
        if capture is not None and skip:
            capture += c
        elif not skip and not htmlrtf:
            if skip_fallback:
                skip_fallback -= 1
            else:
                out.append(c)
        group_start = False
        i += 1
    text = "".join(out).replace("\u00a0", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# =====================================================================================================================
# HTML → дерево
# =====================================================================================================================
VOID = {"br", "img", "hr", "meta", "link", "input", "col", "area", "base", "wbr", "param", "source", "track", "embed"}
BLOCK = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "table", "tr", "td", "th", "thead", "tbody", "tfoot", "caption", "blockquote",
         "pre", "hr", "form", "fieldset", "section", "article", "header", "footer", "center", "address", "dl", "dt", "dd", "main", "nav", "aside",
         "figure", "figcaption", "body", "html"}
DROP = {"script", "style", "head", "title", "xml", "noscript", "template", "svg", "iframe", "object", "applet", "canvas", "audio", "video", "map"}
_CELL = {"td", "th"}
_ROWGROUP = {"thead", "tbody", "tfoot"}
_BOUNDARY = {"td", "th", "tr", "table", "li", "ul", "ol", "thead", "tbody", "tfoot", "caption"}


class Node:
    __slots__ = ("tag", "attrs", "kids", "parent")

    def __init__(self, tag: str, attrs=None, parent=None):
        self.tag = tag
        self.attrs = attrs or {}
        self.kids = []
        self.parent = parent


_COND = re.compile(r"^\s*\[if\b[^\]]*\]>(.*)<!\[endif\]\s*$", re.S | re.I)


class _TreeBuilder(HTMLParser):
    """Терпимый к кривому HTML (рассылки, Word) построитель дерева: неявное закрытие p, li, tr, td, th, отброс условных комментариев Outlook и
    «выдуманных» маркеров списков <![if !supportLists]>…<![endif]>."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root")
        self.stack = [self.root]
        self.skip_content = False

    @property
    def top(self) -> Node:
        return self.stack[-1]

    def _pop_to(self, tags, stop=()):
        """Закрыть открытые элементы до ближайшего из tags (включительно), не выходя за stop. True – нашли."""
        for idx in range(len(self.stack) - 1, 0, -1):
            t = self.stack[idx].tag
            if t in tags:
                del self.stack[idx:]
                return True
            if t in stop:
                return False
        return False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        a = {k.lower(): (v if v is not None else "") for k, v in attrs}
        if self.skip_content:
            return
        if tag in _CELL:
            self._pop_to(_CELL, stop={"tr", "table"})
        elif tag == "tr":
            self._pop_to({"tr"}, stop={"table"})
        elif tag in _ROWGROUP:
            self._pop_to(_ROWGROUP | {"tr"}, stop={"table"})
        elif tag == "li":
            self._pop_to({"li"}, stop={"ul", "ol"})
        elif tag in ("dt", "dd"):
            self._pop_to({"dt", "dd"}, stop={"dl"})
        if tag in BLOCK and tag not in ("li", "td", "th", "tr", "p"):
            self._close_open_p()
        elif tag == "p":
            self._close_open_p()
        node = Node(tag, a, self.top)
        self.top.kids.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def _close_open_p(self):
        """Блочный тег закрывает открытый <p>, если между ними только строчные элементы."""
        for idx in range(len(self.stack) - 1, 0, -1):
            t = self.stack[idx].tag
            if t == "p":
                del self.stack[idx:]
                return
            if t in BLOCK or t in _BOUNDARY:
                return

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        tag = tag.lower()
        if tag not in VOID and not self.skip_content:
            self._pop_to({tag}, stop=_BOUNDARY - {tag})

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self.skip_content or tag in VOID:
            return
        stop = set() if tag in _BOUNDARY else _BOUNDARY
        self._pop_to({tag}, stop=stop)

    def handle_data(self, data):
        if self.skip_content or not data:
            return
        self.top.kids.append(data)

    def handle_comment(self, data):
        """Условные комментарии Outlook <!--[if mso]>…<![endif]--> пропускаются целиком (это один комментарий). Маркеры Word <![if !supportLists]>…
        <![endif]> и <!--[if !supportLists]-->…<!--[endif]--> новые версии Python отдают как комментарии, старые – как unknown_decl."""
        d = (data or "").strip().lower()
        if d.startswith("[if") and "supportlists" in d and d.endswith("]") and "[endif]" not in d:
            self.skip_content = True
        elif d == "[endif]":
            self.skip_content = False
        else:
            m = _COND.match(data or "")
            if m and not self.skip_content:
                self.top.kids.append(Node("#cond", {"html": m.group(1)}, self.top))

    def unknown_decl(self, data):
        d = (data or "").strip().lower()
        if d.startswith("if") and "supportlists" in d:
            self.skip_content = True
        elif d.startswith("endif"):
            self.skip_content = False

    def handle_decl(self, decl):
        pass


def parse_html(html: str) -> Node:
    b = _TreeBuilder()
    try:
        b.feed(html or "")
        b.close()
    except Exception:                           # noqa: BLE001 – битый HTML: берём то, что успели разобрать
        pass
    return b.root


# =====================================================================================================================
# Видимость, текст узла
# =====================================================================================================================
def _style(node: Node) -> str:
    return re.sub(r"\s+", "", (node.attrs.get("style") or "").lower())


def is_hidden(node: Node) -> bool:
    """Скрытые блоки рассылок (прехедеры): display:none, visibility:hidden, mso-hide:all, max-height:0 с overflow:hidden, атрибут hidden."""
    if "hidden" in node.attrs and node.tag not in ("input",):
        return True
    st = _style(node)
    if not st:
        return False
    if "display:none" in st or "visibility:hidden" in st or "mso-hide:all" in st:
        return True
    if re.search(r"(?:^|;)max-height:0(?:px|pt)?(?:;|$)", st) and "overflow:hidden" in st:
        return True
    return False


def _is_dropped(node: Node) -> bool:
    return node.tag in DROP or is_hidden(node)


def visible_length(node: Node) -> int:
    """Число непробельных символов видимого текста (для сравнения HTML с plain)."""
    total = 0
    stack = [node]
    while stack:
        n = stack.pop()
        for k in n.kids:
            if isinstance(k, str):
                total += len(re.sub(r"\s+", "", k.replace("\u00a0", " ")))
            elif not _is_dropped(k):
                stack.append(k)
    return total


def _plain_text(node, parts=None) -> str:
    """Текст узла без разметки (для оценки таблиц): скрытое и служебное пропускается."""
    out = []
    stack = [node]
    while stack:
        n = stack.pop()
        if isinstance(n, str):
            out.append(n)
            continue
        if n is not node and _is_dropped(n):
            continue
        stack.extend(reversed(n.kids))
    return re.sub(r"\s+", " ", "".join(out).replace("\u00a0", " ")).strip()


def _find_all(node: Node, tags) -> list:
    out, stack = [], list(reversed(node.kids))
    while stack:
        n = stack.pop()
        if isinstance(n, str):
            continue
        if n.tag in tags:
            out.append(n)
        stack.extend(reversed(n.kids))
    return out


# =====================================================================================================================
# Таблицы
# =====================================================================================================================
def _table_rows(table: Node) -> list:
    rows = []
    for k in table.kids:
        if isinstance(k, str):
            continue
        if k.tag == "tr":
            rows.append([c for c in k.kids if not isinstance(c, str) and c.tag in _CELL])
        elif k.tag in _ROWGROUP:
            for r in k.kids:
                if not isinstance(r, str) and r.tag == "tr":
                    rows.append([c for c in r.kids if not isinstance(c, str) and c.tag in _CELL])
    return rows


def _span(cell: Node, name: str) -> int:
    try:
        return max(1, min(40, int(re.match(r"\s*(\d+)", cell.attrs.get(name) or "1").group(1))))
    except (AttributeError, ValueError):
        return 1


def classify_table(table: Node) -> str:
    """«data» (таблица данных) или «layout» (вёрстка). Таблица данных – все условия сразу:
    1) внутри ячеек нет вложенных таблиц; 2) нет role="presentation"/"none"; 3) не меньше двух непустых строк и двух колонок
    (с учётом colspan), колонок не больше 15; 4) не меньше 60 % непустых строк имеют самое частое число колонок;
    5) ячейки короткие: медиана текста не больше 120 символов, максимум не больше 300 (с заголовками <th> – 600);
    6) в ячейках нет блочной вёрстки (два и больше абзацев, div, списков, переносов подряд; с <th> это допускается).
    Остальное – вёрстка рассылки: её содержимое выводится как обычный текст по порядку."""
    if (table.attrs.get("role") or "").lower() in ("presentation", "none"):
        return "layout"
    rows = _table_rows(table)
    if not rows:
        return "layout"
    has_th = False
    widths, lengths, blocky = [], [], False
    for cells in rows:
        texts = []
        for c in cells:
            if _find_all(c, {"table"}):
                return "layout"
            if c.tag == "th":
                has_th = True
            t = _plain_text(c)
            texts.append(t)
            if t:
                lengths.append(len(t))
            blocks = [x for x in c.kids if not isinstance(x, str) and x.tag in ("p", "div", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre")]
            brs = [x for x in c.kids if not isinstance(x, str) and x.tag == "br"]
            if len(blocks) >= 2 or len(brs) >= 3 or any(_find_all(b, {"p", "div", "ul", "ol"}) for b in blocks):
                blocky = True
        if any(texts):
            widths.append(sum(_span(c, "colspan") for c in cells))
    if len(widths) < 2 or max(widths) < 2 or max(widths) > 15:
        return "layout"
    modal = max(set(widths), key=widths.count)
    if widths.count(modal) / len(widths) < 0.6:
        return "layout"
    if blocky and not has_th:
        return "layout"
    lengths.sort()
    median = lengths[len(lengths) // 2] if lengths else 0
    limit = 600 if has_th else 300
    if median > 120 or (lengths and lengths[-1] > limit):
        return "layout"
    return "data"


# =====================================================================================================================
# Рендер дерева в Markdown
# =====================================================================================================================
_LIST_CLASS = re.compile(r"(?i)msolist")
_WS = re.compile(r"[ \t\r\n\f]+")


def _collapse(text: str) -> str:
    return _WS.sub(" ", text)


def _useful_url(href: str) -> str:
    h = (href or "").strip()
    if not re.match(r"(?i)^(https?://|ftp://)", h):
        return ""
    return h


@dataclass
class Converted:
    text: str
    visible: int = 0
    tables_data: int = 0
    tables_layout: int = 0
    links: int = 0
    cond_count: int = 0                      # условных комментариев Outlook с текстом внутри
    cond_total: int = 0                      # символов (без пробелов) текста внутри них
    cond_unique: int = 0                     # из них такого, которого нет вне комментариев (он остаётся в тексте)


def _alnum(text: str) -> str:
    """Буквы и цифры в нижнем регистре: для сравнения текста независимо от разметки и пробелов."""
    return re.sub(r"[\W_]+", "", text or "").casefold()


class _Renderer:
    def __init__(self, images, outside: str = ""):
        self.images = images
        self.stats = Converted("")
        self._block_cache = {}
        self.outside = outside                # _alnum всего текста вне условных комментариев

    def cond_blocks(self, node: Node) -> list:
        """Содержимое условного комментария Outlook (<!--[if mso]>…<![endif]-->) как блоки. Блок, текст которого уже есть вне комментариев
        (дубль кнопки, VML-копия), отбрасывается; уникальный остаётся. Блоки без букв и цифр (мусор вроде «·») отбрасываются."""
        sub = parse_html(node.attrs.get("html") or "")
        keep = []
        saved = (self.stats.tables_data, self.stats.tables_layout, self.stats.links)
        rendered = self.container(sub)
        self.stats.tables_data, self.stats.tables_layout, self.stats.links = saved           # таблицы и ссылки внутри комментария в статистику не идут
        has_text = False
        for kind, text in rendered:
            norm = _alnum(text)
            if len(norm) < 3:
                continue
            has_text = True
            size = len(re.sub(r"\s+", "", text))
            self.stats.cond_total += size
            if norm in self.outside:
                continue
            self.stats.cond_unique += size
            self.outside += norm                  # повторы внутри самих комментариев тоже не дублируем
            keep.append((kind, text))
        if has_text:
            self.stats.cond_count += 1
        return keep

    # --- служебное -----------------------------------------------------------------------------------------------
    def has_block(self, node: Node) -> bool:
        key = id(node)
        if key not in self._block_cache:
            res = False
            for k in node.kids:
                if isinstance(k, str) or _is_dropped(k):
                    continue
                if k.tag in BLOCK or self.has_block(k):
                    res = True
                    break
            self._block_cache[key] = res
        return self._block_cache[key]

    def img(self, node: Node) -> str:
        if mailimg.is_pixel(node.attrs):
            return ""
        return self.images.render(node.attrs) or ""

    # --- строчное ------------------------------------------------------------------------------------------------
    def inline_children(self, node: Node) -> str:
        parts = []
        for k in node.kids:
            if isinstance(k, str):
                parts.append(_collapse(k))
                continue
            if _is_dropped(k):
                continue
            if k.tag == "#cond":
                parts.append("\n".join(t for _, t in self.cond_blocks(k)))
            elif k.tag == "br":
                parts.append("\n")
            elif k.tag == "img":
                parts.append(self.img(k))
            elif k.tag in BLOCK or self.has_block(k):
                parts.append("\n" + " ".join(b[1].replace("\n", " ") for b in self.container(k)) + "\n")
            else:
                parts.append(self.inline(k))
        return "".join(parts)

    def inline(self, node: Node) -> str:
        inner = self.inline_children(node)
        tag = node.tag
        if tag == "a":
            return self._link(node.attrs.get("href") or "", inner)
        if tag in ("b", "strong"):
            return self._bold(inner)
        return inner

    @staticmethod
    def _bold(inner: str) -> str:
        if not inner.strip():
            return inner
        out = []
        for line in inner.split("\n"):
            core = line.strip()
            if not core or (core.startswith("**") and core.endswith("**") and len(core) > 4):
                out.append(line)
                continue
            lead = line[:len(line) - len(line.lstrip())]
            trail = line[len(line.rstrip()):]
            out.append("%s**%s**%s" % (lead, core, trail))
        return "\n".join(out)

    def _link(self, href: str, inner: str) -> str:
        text = inner.strip()
        url = _useful_url(href)
        if not url:
            if href.strip().lower().startswith("mailto:") and not text:
                return href.strip()[7:].split("?")[0]
            return inner
        if not text:
            return url
        plain = text.replace("**", "")
        if url in plain or url.rstrip("/") in plain or plain.lstrip("<").rstrip(">") == url:
            return inner
        self.stats.links += 1
        lead = inner[:len(inner) - len(inner.lstrip())]
        trail = inner[len(inner.rstrip()):]
        return "%s%s (%s)%s" % (lead, text, url, trail)

    # --- блочное -------------------------------------------------------------------------------------------------
    def container(self, node: Node) -> list:
        """Содержимое узла как список блоков (вид, текст): вид «p» – абзац, «li» – пункт списка Word, «raw» – готовый блок."""
        blocks, buf = [], []

        def flush():
            text = "".join(buf)
            buf.clear()
            lines = [re.sub(r" {2,}", " ", l).strip() for l in text.replace("\u00a0", " ").split("\n")]
            while lines and not lines[0]:
                lines.pop(0)
            while lines and not lines[-1]:
                lines.pop()
            if lines:
                blocks.append(("p", "\n".join(lines)))

        for k in node.kids:
            if isinstance(k, str):
                buf.append(_collapse(k))
                continue
            if _is_dropped(k):
                continue
            tag = k.tag
            if tag == "#cond":
                flush()
                blocks.extend(self.cond_blocks(k))
            elif tag == "br":
                buf.append("\n")
            elif tag == "img":
                alt = self.img(k)
                if "\n" in alt:
                    flush()
                    blocks.append(("p", alt))
                else:
                    buf.append(alt)
            elif tag in BLOCK:
                flush()
                blocks.extend(self.block(k))
            elif self.has_block(k):                  # строчный тег с блоками внутри (<font><table>…, <a><div>…): прозрачный контейнер
                flush()
                inner = self.container(k)
                if k.tag == "a" and inner:
                    url = _useful_url(k.attrs.get("href") or "")
                    if url and url not in inner[-1][1]:
                        inner[-1] = (inner[-1][0], "%s (%s)" % (inner[-1][1], url))
                        self.stats.links += 1
                blocks.extend(inner)
            else:
                buf.append(self.inline(k))
        flush()
        return blocks

    def block(self, node: Node) -> list:
        tag = node.tag
        if _is_dropped(node):
            return []
        if tag == "hr":
            return []
        if tag == "table":
            return self.table(node)
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            text = " ".join(b[1].replace("\n", " ") for b in self.container(node)).strip()
            return [("p", "#" * min(int(tag[1]), 4) + " " + text)] if text else []
        if tag in ("ul", "ol"):
            return self.list_block(node)
        if tag == "li":
            return self.list_block(node, single=True)
        if tag == "blockquote":
            inner = self.container(node)
            text = "\n\n".join(b[1] for b in inner)
            if not text.strip():
                return []
            return [("raw", "\n".join(("> " + l if l.strip() else ">") for l in text.split("\n")))]
        if tag == "pre":
            raw = self._raw_text(node)
            raw = "\n".join(l.rstrip() for l in raw.split("\n")).strip("\n")
            return [("raw", raw)] if raw.strip() else []
        blocks = self.container(node)
        if tag == "p" and _LIST_CLASS.search(node.attrs.get("class") or "") and blocks:
            text = " ".join(b[1].replace("\n", " ") for b in blocks).strip()
            return [("li", "- " + text)] if text else []
        return blocks

    @staticmethod
    def _raw_text(node: Node) -> str:
        out, stack = [], [node]
        while stack:
            n = stack.pop()
            if isinstance(n, str):
                out.append(n)
            elif n is node or not _is_dropped(n):
                if n.tag == "br":
                    out.append("\n")
                stack.extend(reversed(n.kids))
        return "".join(out)

    def list_block(self, node: Node, single: bool = False) -> list:
        ordered = node.tag == "ol"
        items = [node] if single else [k for k in node.kids if not isinstance(k, str) and k.tag == "li"]
        extra = [] if single else [k for k in node.kids if isinstance(k, str) and k.strip()]
        lines, n = [], 0
        for text in extra:
            lines.append(text.strip())
        for li in items:
            if _is_dropped(li):
                continue
            n += 1
            inner = self.container(li)
            if not inner:
                continue
            marker = ("%d. " % n) if ordered else "- "
            first, rest = inner[0][1].split("\n"), inner[1:]
            lines.append(marker + first[0])
            pad = " " * len(marker)
            lines.extend(pad + l for l in first[1:])
            for _, text in rest:
                lines.extend((pad + l) if l.strip() else "" for l in text.split("\n"))
        # вложенные списки внутри li уже идут блоками «raw»/«li» – они вошли в rest
        return [("raw", "\n".join(lines))] if lines else []

    # --- таблицы -------------------------------------------------------------------------------------------------
    def table(self, node: Node) -> list:
        kind = classify_table(node)
        rows = _table_rows(node)
        caption = next((k for k in node.kids if not isinstance(k, str) and k.tag == "caption"), None)
        head = [("p", _plain_text(caption))] if caption is not None and _plain_text(caption) else []
        if kind == "data":
            md = self._data_table(rows)
            if md:
                self.stats.tables_data += 1
                return head + [("raw", md)]
        self.stats.tables_layout += 1
        blocks = list(head)
        for cells in rows:
            for c in cells:
                if not _is_dropped(c):
                    blocks.extend(self.container(c))
        return blocks

    def _cell_md(self, cell: Node) -> str:
        text = " ".join(b[1].replace("\n", " ") for b in self.container(cell))
        text = re.sub(r"\s+", " ", text).strip()
        return text.replace("|", "\\|")

    def _data_table(self, rows: list) -> str:
        grid, pending = [], {}
        for cells in rows:
            row, col = [], 0
            ci = 0
            while ci < len(cells) or col in pending:
                if col in pending:
                    left, _ = pending[col]
                    row.append("")
                    if left <= 1:
                        del pending[col]
                    else:
                        pending[col] = (left - 1, 1)
                    col += 1
                    continue
                c = cells[ci]
                ci += 1
                text = "" if _is_dropped(c) else self._cell_md(c)
                cs, rs = _span(c, "colspan"), _span(c, "rowspan")
                row.append(text)
                for extra in range(1, cs):
                    row.append("")
                    if rs > 1:
                        pending[col + extra] = (rs - 1, 1)
                if rs > 1:
                    pending[col] = (rs - 1, 1)
                col += cs
            if any(row):
                grid.append(row)
        if len(grid) < 2:
            return ""
        width = max(len(r) for r in grid)
        grid = [r + [""] * (width - len(r)) for r in grid]
        keep = [j for j in range(width) if any(r[j] for r in grid)]
        grid = [[r[j] for j in keep] for r in grid]
        if len(keep) < 2:
            return ""
        lines = ["| " + " | ".join(grid[0]) + " |", "| " + " | ".join("---" for _ in keep) + " |"]
        lines += ["| " + " | ".join(r) + " |" for r in grid[1:]]
        return "\n".join(lines)


def _join_blocks(blocks: list) -> str:
    out = []
    prev = None
    for kind, text in blocks:
        if not text.strip():
            continue
        if out:
            out.append("\n" if (kind == "li" and prev == "li") else "\n\n")
        out.append(text)
        prev = kind
    return "".join(out)


_JUNK = re.compile("[\u200b\u200c\u200d\u2060\ufeff\u00ad]")


def tidy(text: str) -> str:
    """Переводы строк, невидимые символы, хвостовые пробелы, не больше одной пустой строки подряд."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    text = _JUNK.sub("", text)
    out, blank = [], 0
    for line in text.split("\n"):
        line = re.sub(r"[ \t]+$", "", line)
        if line.strip():
            out.append(line)
            blank = 0
        else:
            blank += 1
            if blank <= 1:
                out.append("")
    return "\n".join(out).strip("\n")


def html_to_markdown(html: str, images=None) -> Converted:
    """HTML → Markdown. images – обработчик картинок (по умолчанию только осмысленный alt)."""
    root = parse_html(html)
    r = _Renderer(images or mailimg.AltImages(), _alnum(_plain_text(root)))
    text = tidy(_join_blocks(r.container(root)))
    r.stats.text = text
    r.stats.visible = visible_length(root) + r.stats.cond_unique
    return r.stats


# =====================================================================================================================
# Выбор источника текста письма
# =====================================================================================================================
@dataclass
class Body:
    text: str = ""
    origin: str = ""                         # html | html_rtf | rtf | plain | "" (нет текста)
    notes: list = field(default_factory=list)
    visible: int = 0
    lens: dict = field(default_factory=dict)   # plain (с адресами ссылок), plain_clean (без них), html (видимый текст), символов без пробелов
    clean: object = None                       # итог очистки LLM (mailclean.CleanResult) или None

    @property
    def label(self) -> str:
        return ORIGIN_LABEL.get(self.origin, self.origin)


def _no_space_len(text: str) -> int:
    return len(re.sub(r"\s+", "", text or ""))


def _good(text: str):
    """(текст, примечание) или (None, причина), если текст – кракозябры, которые не удалось починить."""
    if not is_mojibake(text):
        return text, ""
    fixed = repair_mojibake(text)
    if fixed:
        return fixed, "кодировка исправлена"
    return None, "кракозябры"


def choose(mail: dict, images=None) -> Body:
    """Текст письма из словаря слоя 1. Поля: html (собственный HTML), html_rtf (HTML из RTF), rtf (RTF как текст), plain. Порядок и
    защиты – в описании модуля. В notes – что произошло (для отчёта import_mail и mail-inspect)."""
    notes = []
    plain_raw = (mail.get("plain") or "")
    plain, why = _good(tidy(plain_raw)) if plain_raw.strip() else ("", "")
    if plain is None:
        plain = tidy(plain_raw)                  # plain тоже кракозябры и не чинится: берём как есть, если больше нечего
        plain_bad = True
    else:
        plain_bad = False
        if why:
            notes.append("plain: " + why)
    plain_len = _no_space_len(strip_link_noise(plain)) if not plain_bad else 0      # длина plain без адресов ссылок и [cid:…]: с ней сравниваем HTML
    lens = {"plain": _no_space_len(plain) if not plain_bad else 0, "plain_clean": plain_len, "html": 0}
    for origin in ("html", "html_rtf"):
        src = mail.get(origin) or ""
        if not src.strip():
            continue
        conv = html_to_markdown(src, images)
        text, why = _good(conv.text)
        if text is None:
            notes.append("%s пропущен: %s" % (ORIGIN_LABEL[origin], why))
            continue
        if not text.strip():
            continue
        if why:
            notes.append("%s: %s" % (ORIGIN_LABEL[origin], why))
        lens["html"] = conv.visible
        if plain_len and conv.visible < SHORT_HTML_SHARE * plain_len:
            notes.append("видимый текст %s (%d симв.) короче половины plain без адресов ссылок (%d; с адресами %d): взят plain" % (
                ORIGIN_LABEL[origin], conv.visible, plain_len, lens["plain"]))
            break
        return Body(text, origin, notes, conv.visible, lens)
    else:
        rtf_src = mail.get("rtf") or ""
        if rtf_src.strip():
            text, why = _good(tidy(rtf_src))
            if text is None:
                notes.append("RTF пропущен: %s" % why)
            elif text.strip():
                if why:
                    notes.append("RTF: " + why)
                lens["html"] = _no_space_len(text)
                if plain_len and lens["html"] < SHORT_HTML_SHARE * plain_len:
                    notes.append("текст RTF короче половины plain без адресов ссылок: взят plain")
                else:
                    return Body(text, "rtf", notes, lens["html"], lens)
    if plain.strip():
        return Body(plain, "plain", notes, plain_len, lens)
    return Body("", "", notes, 0, lens)
