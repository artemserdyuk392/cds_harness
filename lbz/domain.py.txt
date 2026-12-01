"""Домен знаний как папка: обход, чтение КЗ, проверка, изменения в терминах МУЗ, запись в личный домен.

Перенесено из MVP KM (km/kb.py, km/paths.py), см. SOURCES.md. Только стандартная библиотека Python 3.9+ и git CLI.
Сеть не используется: git вызывается только для чтения (rev-parse, ls-tree, read-tree во временный индекс, add во
временный индекс, diff). Рабочий индекс git не трогается.

Модель: домен – папка; КЗ – файл .md; категория – путь папки внутри домена; служебные папки (registry,
Source documents, О домене знаний) – не категории. Шапка (front matter) отделяется по строкам ``---`` в начале файла,
без yaml; существующая шапка сохраняется как есть.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
DESCRIPTION_FILE = "README.md"
ABOUT_DIR = "О домене знаний"
GITKEEP = ".gitkeep"
SERVICE_DIRS = ("registry", "Source documents", ABOUT_DIR)
INBOX_DIR = "Входящие письма"                # служебная папка личного домена: .msg для импорта, не категория
PERSONAL_SERVICE_DIRS = SERVICE_DIRS + (INBOX_DIR,)
MAX_FILE_NAME = 120
MAX_FOLDER_NAME = 128
GIT_TIMEOUT = 60

_FORBIDDEN_RE = re.compile(r'[/\\:*?"<>|\x00-\x1f]')
_FENCE = re.compile(r"^---[ \t]*$")
_RAW_HEADER = re.compile(r"\A\ufeff?---[ \t]*\r?\n(?:.*?\r?\n)?---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


class LbzError(Exception):
    """Ошибка для человека и агента: «что не так → что сделать». Без трейсбеков."""


# ======================================================================
# Пути и имена (km/paths.py)
# ======================================================================
def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def rel_posix(path) -> str:
    """Нормализовать относительный путь: «/», NFC, без краёв."""
    text = nfc(str(path)).replace("\\", "/").strip()
    return "/".join(p for p in text.split("/") if p not in ("", "."))


def safe_join(root: Path, rel) -> Path:
    """Путь внутри root. Абсолютные пути, «..» и выход по симлинкам – ошибка."""
    raw = nfc(str(rel)).replace("\\", "/").strip()
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw) or raw.startswith("~"):
        raise LbzError("Путь «%s» должен быть относительным → укажите путь внутри домена." % rel)
    clean = rel_posix(raw)
    if any(p == ".." for p in clean.split("/")):
        raise LbzError("Путь «%s» выходит за пределы домена → уберите «..»." % rel)
    root_real = Path(os.path.realpath(root))
    target = root_real / clean if clean else root_real
    real = Path(os.path.realpath(target))
    if real != root_real and root_real not in real.parents:
        raise LbzError("Путь «%s» выходит за пределы домена → укажите путь внутри домена." % rel)
    return target


def relative(root: Path, path: Path) -> str:
    root_real = Path(os.path.realpath(root))
    p = Path(os.path.realpath(path))
    return nfc(PurePosixPath(p.relative_to(root_real)).as_posix())


def title_to_filename(title: str) -> str:
    """Имя файла КЗ из названия: недопустимые символы → пробел (как в тетрадке)."""
    t = nfc(str(title)).strip()
    if not t:
        raise LbzError("Название КЗ пустое → задайте название: суть в 3–8 словах.")
    t = _FORBIDDEN_RE.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip(" .")
    t = t[:MAX_FILE_NAME].strip(" .")
    if not t:
        raise LbzError("Из названия «%s» не получается имя файла → задайте другое название." % title)
    return t + ".md"


def is_hidden(name: str) -> bool:
    return name.startswith(".")


# ======================================================================
# Шапка и текст (km/frontmatter.py без yaml)
# ======================================================================
def decode(data: bytes) -> str:
    """Текст файла; не UTF-8 – ValueError. Переводы строк приводятся к «\\n»."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("файл не в UTF-8") from None
    return text.replace("\r\n", "\n").replace("\r", "\n")


def split_front(text: str):
    """(строки шапки или None, тело). Шапка: первая строка «---» и следующая такая же; незакрытая – нет шапки."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not lines or not _FENCE.match(lines[0]):
        return None, "\n".join(lines)
    for i in range(1, len(lines)):
        if _FENCE.match(lines[i]):
            return lines[1:i], "\n".join(lines[i + 1:])
    return None, "\n".join(lines)


def parse_about(text: str):
    """(заголовок, первый абзац) описания домена."""
    title = ""
    para = []
    for line in (text or "").split("\n"):
        s = line.strip()
        if s.startswith("#"):
            if not title:
                title = s.lstrip("#").strip()
                continue
            if para:
                break
            continue
        if s:
            para.append(s)
        elif para:
            break
    return title, " ".join(para)[:300]


# ======================================================================
# КЗ
# ======================================================================
@dataclass
class Card:
    path: str                      # относительный путь внутри домена, posix, NFC
    title: str                     # название = имя файла без .md
    category: str                  # путь папки внутри домена ("" – корень)
    text: str = ""                 # весь текст файла
    body: str = ""                 # содержание: текст без шапки
    error: object = None           # файл не читается как текст UTF-8

    @property
    def empty(self) -> bool:
        return not self.error and not self.body.strip()

    @property
    def chars(self) -> int:
        return len(self.body.strip())


def card_from(root: Path, rel: str) -> Card:
    folder, _, name = rel.rpartition("/")
    c = Card(path=rel, title=nfc(name[:-3]) if name.lower().endswith(".md") else nfc(name), category=folder)
    try:
        c.text = decode((Path(root) / rel).read_bytes())
    except (ValueError, OSError):
        c.error = "файл не в UTF-8"
        return c
    c.body = split_front(c.text)[1]
    return c


# ======================================================================
# Git (только чтение)
# ======================================================================
class Git:
    def __init__(self, workdir: Path):
        self.workdir = Path(workdir)
        self.extra_env = {}

    def run(self, *args, check: bool = True):
        cmd = ["git", "-c", "core.quotePath=false", "-c", "core.autocrlf=false",
               "-c", "core.precomposeUnicode=true"] + list(args)
        env = dict(os.environ)
        for k in ("GIT_ASKPASS", "SSH_ASKPASS", "GIT_TRACE", "GIT_TRACE_CURL", "GIT_CURL_VERBOSE"):
            env.pop(k, None)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_LITERAL_PATHSPECS"] = "1"
        env.update(self.extra_env)
        try:
            proc = subprocess.run(cmd, cwd=str(self.workdir), capture_output=True, text=True, env=env,
                                  timeout=GIT_TIMEOUT, encoding="utf-8", errors="replace")
        except FileNotFoundError:
            raise LbzError("git не найден → установите git или добавьте его в PATH.") from None
        except subprocess.TimeoutExpired:
            raise LbzError("git не ответил за %d с → повторите позже." % GIT_TIMEOUT) from None
        if check and proc.returncode != 0:
            raise LbzError("git %s: %s" % (args[0], (proc.stderr or proc.stdout).strip()[:300]))
        return proc

    def has_commits(self) -> bool:
        return self.run("rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0


# ======================================================================
# Изменения в терминах МУЗ (km/kb.py)
# ======================================================================
@dataclass
class Change:
    kind: str          # created | content | renamed | moved | withdrawn | category | description | service
    line: str
    path: str = ""
    title: str = ""
    old: str = ""


@dataclass
class ChangeSet:
    items: list = field(default_factory=list)
    paths: set = field(default_factory=set)
    renames: list = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.items)

    def lines(self) -> list:
        return [c.line for c in self.items]


class Domain:
    """Папка домена знаний. writable=True только у личного домена."""

    def __init__(self, root: Path, name: str = "", writable: bool = False, service_dirs=SERVICE_DIRS):
        self.root = Path(root)
        self.name = name or self.root.name
        self.writable = writable
        self.git = Git(self.root)
        self.service = {nfc(d).casefold() for d in service_dirs}

    # ------------------------------------------------------------------ обход
    def is_service(self, rel: str) -> bool:
        return nfc(rel.split("/")[0]).casefold() in self.service

    def _walk(self):
        for dirpath, dirnames, filenames in os.walk(str(self.root)):
            rel = relative(self.root, Path(dirpath))
            rel = "" if rel == "." else rel
            dirnames[:] = sorted(d for d in dirnames if not is_hidden(d))
            yield rel, [nfc(d) for d in dirnames], sorted(nfc(f) for f in filenames if not is_hidden(f))

    def categories(self) -> list:
        """Категории: папки вне служебных, любой глубины, включая пустые."""
        return [rel for rel, _, _ in self._walk() if rel and not self.is_service(rel)]

    def card_paths(self) -> list:
        out = []
        for rel, _, files in self._walk():
            if not rel or self.is_service(rel):
                continue
            out += ["%s/%s" % (rel, f) for f in files if f.lower().endswith(".md")]
        return out

    def cards(self) -> list:
        return [card_from(self.root, p) for p in self.card_paths()]

    def read_card(self, path: str) -> Card:
        return card_from(self.root, path)

    def root_cards(self) -> list:
        """КЗ в корне домена – ошибка. README.md корня – описание, не КЗ."""
        return [f for rel, _, files in self._walk() if not rel for f in files
                if f.lower().endswith(".md") and f != DESCRIPTION_FILE]

    def description_text(self) -> str:
        for rel in (DESCRIPTION_FILE, "%s/%s" % (ABOUT_DIR, DESCRIPTION_FILE)):
            p = self.root / rel
            if p.is_file():
                try:
                    return split_front(decode(p.read_bytes()))[1].strip()
                except (ValueError, OSError):
                    return ""
        return ""

    def about(self):
        """(наименование, первый абзац описания)."""
        title, desc = parse_about(self.description_text())
        return title or self.name, desc

    def tree(self) -> list:
        """[(категория, число КЗ прямо в ней, число КЗ с вложенными)] по возрастанию пути."""
        direct = {}
        for p in self.card_paths():
            cat = p.rpartition("/")[0]
            direct[cat] = direct.get(cat, 0) + 1
        out = []
        for cat in sorted(self.categories()):
            total = sum(n for c, n in direct.items() if c == cat or c.startswith(cat + "/"))
            out.append((cat, direct.get(cat, 0), total))
        return out

    # ------------------------------------------------------------------ изменения
    def own_git_problem(self) -> str:
        """Пустая строка, если у домена свой git-репозиторий, иначе объяснение. Если у папки нет своего .git, git поднимается
        к общему репозиторию выше (например, cds_harness) и показал бы чужие изменения или поменял бы чужую историю."""
        r = self.git.run("rev-parse", "--show-toplevel", check=False)
        top = r.stdout.strip() if r.returncode == 0 else ""
        if not top:
            return "«%s» не git-репозиторий → получите домен тетрадкой (km.open) или командой lbz.py clone." % self.name
        if os.path.realpath(top) != os.path.realpath(str(self.root)):
            return ("У ЛБЗ «%s» нет своего git-репозитория: git поднимается к «%s». Получите ЛБЗ клоном из Bitbucket "
                    "(lbz.py clone или km.open) вместо копии папки без .git." % (self.name, top))
        return ""

    def _need_git(self) -> None:
        problem = self.own_git_problem()
        if problem:
            raise LbzError(problem)

    def _head_dirs(self) -> set:
        if not self.git.has_commits():
            return set()
        out = self.git.run("ls-tree", "-r", "-z", "--name-only", "HEAD").stdout
        dirs = set()
        for path in out.split("\0"):
            parts = path.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                d = "/".join(parts[:i])
                if d and not self.is_service(d) and not any(is_hidden(x) for x in d.split("/")):
                    dirs.add(nfc(d))
        return dirs

    def _diff_entries(self) -> list:
        """(статус, старый путь, новый путь, сходство) между последней версией и папкой – через временный индекс."""
        with tempfile.TemporaryDirectory() as tmp:
            old_env = self.git.extra_env
            self.git.extra_env = dict(old_env, GIT_INDEX_FILE=str(Path(tmp) / "index"))
            try:
                base = "HEAD" if self.git.has_commits() else EMPTY_TREE
                if self.git.has_commits():
                    self.git.run("read-tree", "HEAD")
                self.git.run("add", "-A")
                out = self.git.run("diff", "--cached", "-M50%", "--name-status", "-z", base).stdout
            finally:
                self.git.extra_env = old_env
        tok = out.split("\0")
        i, res = 0, []
        while i < len(tok) and tok[i]:
            st = tok[i]
            if st[0] in "RC":
                res.append((st[0], nfc(tok[i + 1]), nfc(tok[i + 2]), int(st[1:] or 100)))
                i += 3
            else:
                path = nfc(tok[i + 1])
                res.append((st[0], path, path, 100))
                i += 2
        return res

    def _kind_of(self, path: str) -> str:
        """card | description | service | root | other | hidden"""
        parts = path.split("/")
        if any(is_hidden(x) for x in parts):
            return "hidden"
        if len(parts) == 1:
            if parts[0] == DESCRIPTION_FILE:
                return "description"
            return "root" if parts[0].lower().endswith(".md") else "other"
        if self.is_service(path):
            return "description" if path == "%s/%s" % (ABOUT_DIR, DESCRIPTION_FILE) else "service"
        return "card" if path.lower().endswith(".md") else "other"

    def changes(self) -> ChangeSet:
        self._need_git()
        cs = ChangeSet()
        entries = self._diff_entries()
        service_n = 0
        pairs = set()
        for st, old, new, sim in entries:
            ko, kn = self._kind_of(old), self._kind_of(new)
            if "hidden" in (ko, kn) and ko == kn:
                continue
            cs.paths.update({old, new})
            if st == "R" and ko in ("card", "root") and kn in ("card", "root"):
                t_old, t_new = nfc(Path(old).stem), nfc(Path(new).stem)
                c_old, c_new = old.rpartition("/")[0], new.rpartition("/")[0]
                cs.renames.append((old, new))
                if t_old != t_new:
                    cs.items.append(Change("renamed", "Изменено название КЗ: «%s» → «%s»" % (t_old, t_new),
                                           new, t_new, old))
                if c_old != c_new:
                    cs.items.append(Change("moved", "Изменена категория КЗ «%s»: «%s» → «%s»"
                                           % (t_new, c_old or "корень", c_new or "корень"), new, t_new, old))
                    pairs.add((c_old, c_new))
                if sim < 100:
                    cs.items.append(Change("content", "Изменено содержание КЗ «%s»" % t_new, new, t_new, old))
                continue
            if st == "R":
                variants = (("D", old, ko), ("A", new, kn))
            elif st == "D":
                variants = (("D", old, ko),)
            else:
                variants = ((st, new, kn),)
            for state, path, kind in variants:
                title = nfc(Path(path).stem)
                cat = path.rpartition("/")[0]
                if kind in ("card", "root"):
                    where = ("в категории «%s»" % cat if cat else "в корне домена (перенесите её в категорию)")
                    if state == "A":
                        cs.items.append(Change("created", "Создана КЗ «%s» %s" % (title, where), path, title))
                    elif state == "D":
                        cs.items.append(Change("withdrawn", "Выведена из обращения КЗ «%s» (категория «%s»)"
                                               % (title, cat), path, title, path))
                    else:
                        cs.items.append(Change("content", "Изменено содержание КЗ «%s»" % title, path, title, path))
                elif kind == "description":
                    if not any(c.kind == "description" for c in cs.items):
                        cs.items.append(Change("description", "Изменено описание домена", path, "", path))
                elif kind in ("service", "other"):
                    service_n += 1
        # онтология
        disk = set(self.categories())
        head = self._head_dirs()
        new_cats, gone = disk - head, head - disk
        paired = set()
        for o, n in pairs:
            a, b = (o.split("/") if o else []), (n.split("/") if n else [])
            s = 0
            while s < min(len(a), len(b)) and a[-1 - s] == b[-1 - s]:
                s += 1
            for t in range(s + 1):
                oo, nn = "/".join(a[:len(a) - t]), "/".join(b[:len(b) - t])
                if oo and nn and oo != nn and oo in gone and nn in new_cats:
                    paired.add((oo, nn))
        paired = {(oo, nn) for oo, nn in paired
                  if (oo.rpartition("/")[0], nn.rpartition("/")[0]) not in paired}
        for oo, nn in sorted(paired):
            same_parent = oo.rpartition("/")[0] == nn.rpartition("/")[0]
            verb = "переименована" if same_parent else ("перенесена" if oo.rpartition("/")[2] == nn.rpartition("/")[2]
                                                        else "перенесена и переименована")
            cs.items.append(Change("category", "Категория «%s» %s в «%s»" % (oo, verb, nn), nn))
        done_new = {n for _, n in paired}
        done_old = {o for o, _ in paired}
        for c in sorted(new_cats - done_new):
            cs.items.append(Change("category", "Создана категория «%s»" % c, c))
        for c in sorted(gone - done_old):
            cs.items.append(Change("category", "Удалена категория «%s»" % c, c))
        if service_n:
            cs.items.append(Change("service", "Изменены служебные файлы и файлы не в формате КЗ: %d" % service_n))
        order = {"created": 0, "content": 1, "renamed": 2, "moved": 3, "withdrawn": 4, "category": 5,
                 "description": 6, "service": 7}
        cs.items.sort(key=lambda c: (order[c.kind], c.line))
        return cs

    # ------------------------------------------------------------------ проверка
    def check(self, changed=None):
        """(ошибки, предупреждения). Ошибки – только в изменённых файлах: старое – предупреждение."""
        errors, warns = [], []

        def put(path: str, msg: str, hard: bool) -> None:
            (errors if hard and (changed is None or path in changed) else warns).append((path, msg))

        for f in self.root_cards():
            put(f, "КЗ «%s» лежит в корне домена. Перенесите её в категорию." % nfc(Path(f).stem), True)
        cards = self.cards()
        for c in cards:
            if c.error and not os.access(str(self.root / c.path), os.R_OK):
                put(c.path, "КЗ «%s» нечитаема: нет прав на чтение (chmod). Верните права: chmod 644 «%s»; "
                    "поиск эту КЗ не видит." % (c.title, c.path), False)
            elif c.error:
                put(c.path, "КЗ «%s»: файл не в UTF-8. Сохраните его в кодировке UTF-8." % c.title, True)
            elif c.empty:
                put(c.path, "КЗ «%s» пустая. Добавьте содержание или удалите файл." % c.title, True)
        by_title = {}
        for c in cards:
            by_title.setdefault(c.title.casefold(), []).append(c.path)
        for paths in by_title.values():
            if len(paths) > 1:
                for p in paths:
                    put(p, "Название повторяется в домене: " + "; ".join(x for x in paths if x != p)
                        + ". Переименуйте одну из КЗ.", False)
        for rel, _, files in self._walk():
            if rel and not self.is_service(rel):
                for f in files:
                    if not f.lower().endswith(".md") and f != GITKEEP:
                        put("%s/%s" % (rel, f), "Файл не в формате Markdown (.md): поиск его не видит. "
                            "Преобразуйте в .md или удалите.", False)
        for rel, dirs, _ in self._walk():            # недоступную папку os.walk не открывает: видно её только в списке родителя
            for dn in dirs:
                cat = "%s/%s" % (rel, dn) if rel else dn
                if not self.is_service(cat) and not os.access(str(self.root / cat), os.R_OK | os.X_OK):
                    put(cat + "/", "Категория «%s» недоступна: нет прав на папку (chmod). Верните права: chmod 755 «%s»; "
                        "КЗ в ней не видны поиску." % (cat, cat), False)
        counts = {c: 0 for c in self.categories()}
        for c in cards:
            parts = c.category.split("/")
            for i in range(1, len(parts) + 1):
                counts["/".join(parts[:i])] = counts.get("/".join(parts[:i]), 0) + 1
        for cat, n in sorted(counts.items()):
            if n == 0:
                put(cat + "/", "Категория «%s» пуста. Добавьте КЗ или удалите папку." % cat, False)
        return errors, warns

    # ------------------------------------------------------------------ запись (только личный домен)
    def _need_write(self) -> None:
        if not self.writable:
            raise LbzError("Домен «%s» только для чтения → записывать можно только в личный домен." % self.name)

    def _check_category(self, category: str, create: bool):
        """Нормализованная категория и признак «будет создана»."""
        raw = str(category).replace("\\", "/").strip()
        if raw.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", raw):
            raise LbzError("Категория «%s» должна быть относительной → выберите её из tree." % category)
        cat = rel_posix(category)
        if not cat:
            raise LbzError("КЗ не может лежать в корне домена → укажите категорию (список: tree).")
        parts = cat.split("/")
        for p in parts:
            if p == ".." or is_hidden(p) or _FORBIDDEN_RE.search(p) or len(p) > MAX_FOLDER_NAME:
                raise LbzError("Недопустимая категория «%s» → используйте обычные имена папок без «.», «..» "
                               "и символов \\ : * ? \" < > |." % category)
        if self.is_service(cat):
            raise LbzError("«%s» – служебная папка, не категория → выберите категорию из tree." % parts[0])
        target = safe_join(self.root, cat)
        if target.is_dir():
            return cat, False
        if target.exists():
            raise LbzError("«%s» – не папка → выберите другую категорию." % cat)
        if not create:
            raise LbzError("Категории «%s» нет → выберите из tree или передайте create_category=true, "
                           "если ни одна не подходит." % cat)
        return cat, True

    def _card_file(self, path: str) -> Path:
        """Файл существующей КЗ по пути; не КЗ (служебная папка, корень, не .md) – ошибка."""
        rel = rel_posix(path)
        parts = rel.split("/")
        if len(parts) < 2 or not rel.lower().endswith(".md") or self.is_service(rel) \
                or any(is_hidden(p) for p in parts):
            raise LbzError("«%s» – не КЗ → укажите путь вида «категория/название.md» из search или tree." % path)
        p = safe_join(self.root, rel)
        if not p.is_file():
            raise LbzError("КЗ «%s» не найдена → проверьте путь через search или tree." % rel)
        return p

    @staticmethod
    def _write(path: Path, data: str) -> None:
        try:
            raw = data.encode("utf-8")
        except UnicodeEncodeError:
            raise LbzError("Текст не в UTF-8 → уберите непечатаемые символы.") from None
        tmp = path.with_name(".lbz-%d.tmp" % os.getpid())
        try:
            tmp.write_bytes(raw)
            os.replace(str(tmp), str(path))
        finally:
            if tmp.exists():
                tmp.unlink()

    def _same_name(self, folder: Path, filename: str):
        """Существующий файл с таким же именем без учёта регистра и формы Unicode."""
        if not folder.is_dir():
            return None
        key = nfc(filename).casefold()
        for f in os.listdir(str(folder)):
            if nfc(f).casefold() == key:
                return f
        return None

    def _title_warnings(self, title: str, own_path: str) -> list:
        key = nfc(title).casefold()
        return ["Название «%s» уже есть в «%s» → если это то же знание, обновите ту КЗ (overwrite)."
                % (title, p.rpartition("/")[0]) for p in self.card_paths()
                if p != own_path and nfc(Path(p).stem).casefold() == key]

    def save_card(self, category: str, title: str, text: str, overwrite: bool = False,
                  create_category: bool = False) -> dict:
        self._need_write()
        text = str(text if text is not None else "")
        cat, will_create = self._check_category(category, create_category)
        filename = title_to_filename(title)
        new_front, new_body = split_front(text)
        if not new_body.strip():
            raise LbzError("Текст КЗ пустой → добавьте содержание.")
        folder = safe_join(self.root, cat)
        existing = self._same_name(folder, filename)
        warnings = []
        if existing is not None:
            if not overwrite:
                raise LbzError("КЗ «%s/%s» уже есть → обновите её (overwrite=true) или дайте другое название."
                               % (cat, existing))
            target = folder / existing
            if not target.is_file():
                raise LbzError("«%s/%s» – не файл → дайте другое название." % (cat, existing))
            try:
                old_raw = target.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                raise LbzError("Старая КЗ не в UTF-8 → пересохраните её в UTF-8 или дайте другое название.") from None
            m = _RAW_HEADER.match(old_raw)
            header = m.group(0) if m else ""
            if header and not header.endswith("\n"):
                header += "\n"
            if header and new_front is not None:
                warnings.append("В тексте есть шапка (---): сохранена шапка файла, новая отброшена.")
            body = new_body if (header and new_front is not None) else text
            data = header + body
            rel = "%s/%s" % (cat, existing)
        else:
            if will_create:
                folder.mkdir(parents=True, exist_ok=True)
            data = text
            rel = "%s/%s" % (cat, filename)
            target = folder / filename
        if not data.endswith("\n"):
            data += "\n"
        self._write(target, data)
        warnings += self._title_warnings(Path(rel).stem, rel)
        return {"path": nfc(rel), "created": existing is None, "category_created": will_create, "warnings": warnings}

    def edit_card(self, path: str, old_text: str, new_text: str) -> dict:
        self._need_write()
        target = self._card_file(path)
        if not old_text:
            raise LbzError("old_text пустой → передайте точный фрагмент, который нужно заменить.")
        try:
            raw = target.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise LbzError("КЗ не в UTF-8 → пересохраните её в UTF-8.") from None
        old, new = str(old_text), str(new_text if new_text is not None else "")
        if "\r\n" in raw and "\r" not in old:
            old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
        n = raw.count(old)
        if n == 0:
            raise LbzError("Фрагмент не найден → прочитайте КЗ (read_card) и скопируйте фрагмент точно.")
        if n > 1:
            raise LbzError("Фрагмент встречается %d раз → добавьте окружающий текст, чтобы он был один." % n)
        result = raw.replace(old, new, 1)
        if not split_front(result)[1].strip():
            raise LbzError("После замены КЗ стала бы пустой → оставьте содержание или выведите КЗ из обращения.")
        self._write(target, result)
        return {"path": rel_posix(path)}

    def replace_card_text(self, path: str, text: str) -> dict:
        """Заменить файл КЗ целиком, вместе с шапкой (для переимпорта писем: шапка КЗ машинная, её тоже пересобирают). Имя файла не меняется."""
        self._need_write()
        target = self._card_file(path)
        text = str(text if text is not None else "")
        if not split_front(text)[1].strip():
            raise LbzError("Новый текст КЗ пустой → КЗ не заменена.")
        self._write(target, text if text.endswith("\n") else text + "\n")
        return {"path": rel_posix(path)}

    def move_card(self, path: str, category: str = "", title: str = "", create_category: bool = False) -> dict:
        self._need_write()
        src = self._card_file(path)
        rel = rel_posix(path)
        old_cat, _, old_name = rel.rpartition("/")
        if not rel_posix(category) and not str(title or "").strip():
            raise LbzError("Нечего менять → укажите новую категорию и/или новое название.")
        cat, will_create = (old_cat, False)
        if rel_posix(category):
            cat, will_create = self._check_category(category, create_category)
        name = title_to_filename(title) if str(title or "").strip() else old_name
        if cat == old_cat and name == old_name:
            raise LbzError("КЗ уже там и с таким названием → укажите другую категорию или название.")
        folder = safe_join(self.root, cat)
        clash = self._same_name(folder, name)
        if clash is not None and not (cat == old_cat and nfc(clash) == nfc(old_name)):
            raise LbzError("В «%s» уже есть «%s» → дайте другое название или категорию." % (cat, clash))
        if will_create:
            folder.mkdir(parents=True, exist_ok=True)
        dst = folder / name
        os.rename(str(src), str(dst))
        new_rel = nfc("%s/%s" % (cat, name))
        return {"path": new_rel, "old_path": rel, "category_created": will_create,
                "warnings": self._title_warnings(Path(new_rel).stem, new_rel)}

    def withdraw_card(self, path: str) -> dict:
        self._need_write()
        target = self._card_file(path)
        rel = rel_posix(path)
        target.unlink()
        return {"path": rel}


# ======================================================================
# Набор доменов
# ======================================================================
class Domains:
    """Папка доменов (формат тетрадки): любая не скрытая подпапка (в контуре .git у домена может не быть). Источники: lbz – личный домен (чтение и запись),
    iad – домен новостей IAD (только чтение, своё чтение КЗ), domains – остальные (только чтение)."""

    def __init__(self, domains_dir, personal: str = "", iad: str = "knowledge_base_iad"):
        self.dir = Path(domains_dir)
        self.personal = nfc(personal or "")
        self.iad = nfc(iad or "")
        if not self.dir.is_dir():
            raise LbzError("Папка доменов «%s» не найдена → проверьте --domains." % domains_dir)
        if self.personal and self.iad and self.personal.casefold() == self.iad.casefold():
            raise LbzError("Личный домен и домен IAD совпадают («%s») → укажите разные --personal и --iad." % self.iad)

    def names(self) -> list:
        return sorted(nfc(p.name) for p in self.dir.iterdir() if p.is_dir() and not is_hidden(p.name))

    def is_personal(self, name: str) -> bool:
        return bool(self.personal) and nfc(name).casefold() == self.personal.casefold()

    def is_iad(self, name: str) -> bool:
        return bool(self.iad) and nfc(name).casefold() == self.iad.casefold()

    def source_of(self, name: str) -> str:
        return "lbz" if self.is_personal(name) else "iad" if self.is_iad(name) else "domains"

    def get(self, name: str) -> Domain:
        key = nfc(str(name)).casefold()
        for n in self.names():
            if n.casefold() == key:
                if self.is_iad(n):
                    from .iad import IadDomain
                    return IadDomain(self.dir / n, n)
                personal = self.is_personal(n)
                return Domain(self.dir / n, n, writable=personal, service_dirs=PERSONAL_SERVICE_DIRS if personal else SERVICE_DIRS)
        raise LbzError("Домена «%s» нет → список: domains." % name)

    def personal_domain(self) -> Domain:
        if not self.personal:
            raise LbzError("Личный домен не задан → укажите --personal personal_KB_…")
        try:
            return self.get(self.personal)
        except LbzError:
            raise LbzError("Личного домена «%s» нет в папке доменов → получите его тетрадкой (km.open)."
                           % self.personal) from None

    def iad_domain(self) -> Domain:
        try:
            return self.get(self.iad)
        except LbzError:
            raise LbzError("Домена IAD «%s» нет в папке доменов → получите его тетрадкой (km.open) или задайте "
                           "--iad." % self.iad) from None

    def all(self) -> list:
        return [self.get(n) for n in self.names()]

    def by_source(self) -> dict:
        out = {"lbz": [], "iad": [], "domains": []}
        for d in self.all():
            out[self.source_of(d.name)].append(d)
        return out

    def scope(self, domain: str = "all") -> list:
        """[(имя, Domain)] для поиска."""
        if domain in ("", "all", None):
            return [(d.name, d) for d in self.all()]
        d = self.get(domain)
        return [(d.name, d)]
