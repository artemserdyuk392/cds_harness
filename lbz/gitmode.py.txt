"""Режим без тетрадки: получение, обновление и публикация домена через git. Только для человека, в терминале.

Логины и пароли не хранятся и не передаются:
- git спрашивает их сам при каждой сетевой операции (терминал обязателен);
- каждая команда идёт с ``-c credential.helper=`` (системные и пользовательские хелперы отключены);
- глобальный и репозиторный git config не меняются: автор коммита передаётся через ``-c``;
- ``--insecure-ssl`` добавляет ``-c http.sslVerify=false`` только к команде, где он указан.

Порядок публикации как в тетрадке (km): проверка → подтверждение → коммит с описанием по строкам изменений →
fetch → rebase на origin → push (до трёх попыток, если origin ушёл вперёд).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from .domain import GITKEEP, Domain, Domains, LbzError, ChangeSet, nfc, split_front

_URL_CREDS = re.compile(r"(://)[^/\s@]+@")
_REJECTED = re.compile(r"\[rejected\]|non-fast-forward|fetch first|updates were rejected", re.I)
TIMEOUT = 600


def mask(text: str) -> str:
    return _URL_CREDS.sub(r"\1***@", text or "")


def need_terminal(what: str) -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise LbzError("%s запускает человек в интерактивном терминале: git спросит логин и пароль сам. "
                       "Агент эту команду выполнить не может." % what)


def ask(prompt: str) -> str:
    return input(prompt).strip()


def ask_yes(prompt: str) -> bool:
    return ask(prompt).lower() in ("да", "д", "yes", "y")


class Remote:
    """git для сетевых и записывающих операций. Креды – только от самого git и только на эту операцию."""

    def __init__(self, workdir, insecure: bool = False, author=None, timeout: int = TIMEOUT):
        self.workdir = Path(workdir)
        self.insecure = insecure
        self.author = author                      # (имя, e-mail) или None
        self.timeout = timeout

    def base(self) -> list:
        args = ["git", "-c", "credential.helper=", "-c", "core.quotePath=false", "-c", "core.autocrlf=false",
                "-c", "core.precomposeUnicode=true", "-c", "commit.gpgsign=false", "-c", "advice.detachedHead=false"]
        if self.insecure:
            args += ["-c", "http.sslVerify=false"]
        if self.author:
            args += ["-c", "user.name=%s" % self.author[0], "-c", "user.email=%s" % self.author[1]]
        return args

    def env(self) -> dict:
        env = dict(os.environ)
        for k in ("GIT_ASKPASS", "SSH_ASKPASS", "GIT_TRACE", "GIT_TRACE_CURL", "GIT_CURL_VERBOSE"):
            env.pop(k, None)
        env["GIT_TERMINAL_PROMPT"] = "1"
        env["GIT_LITERAL_PATHSPECS"] = "1"
        return env

    def run(self, *args, check: bool = True, input: str = None, cwd=None):
        cmd = self.base() + list(args)
        try:
            proc = subprocess.run(cmd, cwd=str(cwd or self.workdir), capture_output=True, text=True, env=self.env(),
                                  timeout=self.timeout, input=input, encoding="utf-8", errors="replace")
        except FileNotFoundError:
            raise LbzError("git не найден → установите git или добавьте его в PATH.") from None
        except subprocess.TimeoutExpired:
            raise LbzError("git не ответил за %d с → повторите позже." % self.timeout) from None
        proc.stdout, proc.stderr = mask(proc.stdout), mask(proc.stderr)
        if check and proc.returncode != 0:
            raise classify(args[0], proc.stderr or proc.stdout)
        return proc

    def out(self, *args, **kw) -> str:
        return self.run(*args, **kw).stdout.strip()


class PushRejected(LbzError):
    pass


def classify(cmd: str, stderr: str) -> LbzError:
    text = mask(stderr).strip()
    low = text.lower()
    if _REJECTED.search(text):
        return PushRejected("Другой владелец уже сохранил изменения → выполните lbz.py pull и опубликуйте снова.")
    if "ssl" in low and ("certificate" in low or "verify" in low):
        return LbzError("Ошибка SSL при обращении к серверу → проверьте сертификат; если сервер внутренний и вы ему доверяете, "
                        "повторите команду с --insecure-ssl (отключает проверку только в этой команде).")
    if "authentication failed" in low or "http 401" in low or "invalid credentials" in low \
            or "could not read username" in low or "terminal prompts disabled" in low:
        return LbzError("Сервер не принял логин или пароль → повторите команду и введите их заново.")
    if re.search(r"\b(http )?403\b", low) or "not permitted" in low or "insufficient permissions" in low:
        return LbzError("Нет права записи в этом домене → права выдаёт администратор базы знаний.")
    last = text.splitlines()[-3:] if text else []
    return LbzError("Операция git не удалась (%s): %s" % (cmd, " ".join(last) or "нет описания"))


# ---------------------------------------------------------------------- получение
def default_name(url: str) -> str:
    seg = re.split(r"[/:]", url.strip().rstrip("/"))[-1]
    return nfc(re.sub(r"\.git$", "", seg))


def clone(doms: Domains, url: str, name: str = "", insecure: bool = False) -> str:
    """Скачать домен в папку доменов. Имя папки: --name, иначе по адресу (для личного и IAD – как в --personal и --iad)."""
    need_terminal("Получение домена")
    url = (url or "").strip()
    if not url:
        raise LbzError("Не задан адрес → lbz.py clone <адрес репозитория>.")
    if re.search(r"://[^/\s@:]+:[^/\s@]+@", url):
        raise LbzError("В адресе есть пароль → уберите его: git спросит логин и пароль сам.")
    dom = (name or "").strip() or default_name(url)
    for given in (doms.personal, doms.iad):
        if not name and given and dom.casefold() == given.casefold():
            dom = given
    if not dom or "/" in dom or dom.startswith(".") or dom in ("..",):
        raise LbzError("Недопустимое имя папки «%s» → задайте --name." % dom)
    dest = doms.dir / dom
    if dest.exists():
        raise LbzError("Папка «%s» уже есть → обновить её: lbz.py pull %s." % (dest, dom))
    Remote(doms.dir, insecure).run("clone", "-q", "--", url, str(dest))
    if not (dest / ".git").exists():
        raise LbzError("Домен не получен: нет .git в «%s»." % dest)
    return dom


def _branch(g: Remote) -> str:
    return g.out("symbolic-ref", "--short", "HEAD")


def _dirty(g: Remote) -> bool:
    return bool(g.out("status", "--porcelain", "--untracked-files=all"))


def _rebase_onto_origin(g: Remote, autostash: bool = False) -> int:
    """fetch + rebase на origin; сколько новых версий пришло. Конфликт: отмена и понятная ошибка."""
    g.run("fetch", "-q", "--prune", "origin")
    ref = "refs/remotes/origin/%s" % _branch(g)
    if g.run("rev-parse", "-q", "--verify", ref, check=False).returncode != 0:
        return 0
    before = g.out("rev-parse", "HEAD")
    p = g.run(*(["rebase", "-q"] + (["--autostash"] if autostash else []) + [ref]), check=False)
    if p.returncode != 0:
        files = [f for f in g.run("diff", "--name-only", "--diff-filter=U", check=False).stdout.split("\n") if f]
        g.run("rebase", "--abort", check=False)
        raise LbzError("Изменения не объединились с чужими: %s. Ничего не потеряно → поправьте эти КЗ и повторите."
                       % ", ".join(files[:5] or ["?"]))
    after = g.out("rev-parse", "HEAD")
    if before == after:
        return 0
    return int(g.out("rev-list", "--count", "%s..%s" % (before, after)) or 0)


def pull(doms: Domains, name: str = "", everything: bool = False, insecure: bool = False) -> list:
    """Обновить домены: по умолчанию личный и IAD, иначе названный или все. [(домен, сколько новых версий; None – нет origin; строка – пропущен)]."""
    need_terminal("Обновление домена")
    if name:
        targets = [doms.get(name)]
    elif everything:
        targets = doms.all()
    else:
        targets = []
        for n in (doms.personal, doms.iad):
            try:
                targets.append(doms.get(n)) if n else None
            except LbzError:
                pass
        if not targets:
            raise LbzError("Нечего обновлять: личного домена и домена IAD нет в папке доменов → lbz.py clone <адрес>.")
    out = []
    for d in targets:
        problem = d.own_git_problem()
        if problem and name:
            raise LbzError(problem)
        if problem:
            out.append((d.name, "нет своего git-репозитория, пропущен"))     # в общем списке не поднимаемся к чужому репозиторию
            continue
        g = Remote(d.root, insecure)
        if g.run("remote", "get-url", "origin", check=False).returncode != 0:
            out.append((d.name, None))               # без origin обновлять нечего
            continue
        out.append((d.name, _rebase_onto_origin(g, autostash=_dirty(g))))
    return out


# ---------------------------------------------------------------------- публикация
def commit_message(cs: ChangeSet, comment: str) -> str:
    """Как в тетради: строка-тема, строки изменений, затем «Комментарий: …»."""
    comment = (comment or "").strip()
    n = len([c for c in cs.items if c.kind in ("created", "content", "renamed", "moved", "withdrawn")])
    subject = comment or ("Изменено КЗ: %d" % n if n else "Изменены онтология или описание домена")
    tail = "\n\nКомментарий: %s" % comment if comment else ""
    return "%s\n\n%s%s\n" % (subject, "\n".join(c.line for c in cs.items), tail)


def _quote_title(title: str) -> str:
    if re.search(r'[:#\[\]{}&*!|>\'"%@`]', title) or title != title.strip():
        return '"%s"' % title.replace("\\", "\\\\").replace('"', '\\"')
    return title


def _fix_titles(domain: Domain, cs: ChangeSet) -> None:
    """Файл переименован: поле title в шапке (если оно есть) становится новым названием."""
    for old, new in cs.renames:
        title = nfc(Path(new).stem)
        if nfc(Path(old).stem) == title:
            continue
        p = domain.root / new
        try:
            text = p.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        lines = text.split("\n")
        front, _ = split_front(text)
        if front is None:
            continue
        for i in range(1, len(front) + 1):
            if re.match(r"^title\s*:", lines[i]):
                lines[i] = "title: " + _quote_title(title)
                p.write_text("\n".join(lines), encoding="utf-8")
                break


def _gitkeep(domain: Domain) -> None:
    """Пустые категории git не хранит: кладём .gitkeep."""
    for rel, dirs, files in domain._walk():
        if rel and not domain.is_service(rel) and not dirs and not files:
            (domain.root / rel / GITKEEP).write_text("", encoding="utf-8")


def _author(domain: Domain):
    """(имя, e-mail) из существующего git config; нет – спросить в терминале. В конфиг ничего не пишется."""
    g = Remote(domain.root)
    name = g.run("config", "--get", "user.name", check=False).stdout.strip()
    mail = g.run("config", "--get", "user.email", check=False).stdout.strip()
    if not name:
        name = ask("Имя автора: ")
    if not mail:
        mail = ask("E-mail автора: ")
    if not name or not mail:
        raise LbzError("Автор коммита не задан → введите имя и e-mail (в git config они не записываются).")
    return name, mail


def publish(doms: Domains, comment: str, insecure: bool = False) -> int:
    """Публикация личного домена через git, без km. 0 – опубликовано или нечего, 1 – отказ или ошибка."""
    need_terminal("Публикацию")
    if not doms.personal:
        raise LbzError("Личный домен не задан → укажите --personal personal_KB_…")
    comment = (comment or "").strip()
    if not comment:
        raise LbzError("Комментарий пустой → опишите изменения: lbz.py … publish \"комментарий\".")
    d = doms.personal_domain()
    d._need_git()
    if (d.root / "registry").is_dir():
        raise LbzError("В личном домене есть registry/: его пересобирает тетрадка → публикуйте через тетрадку (km), "
                       "а не через git.")
    if Remote(d.root).run("remote", "get-url", "origin", check=False).returncode != 0:
        raise LbzError("У домена «%s» нет origin → получите его командой lbz.py clone." % d.name)
    cs = d.changes()
    if not cs:
        print("Публиковать нечего.")
        return 0
    errors, warns = d.check(cs.paths)
    print("Изменения (%d):" % len(cs.items))
    for line in cs.lines():
        print("- " + line)
    for p, m in warns:
        print("Предупреждение: %s: %s" % (p, m))
    if errors:
        print("Публикация остановлена: ошибок %d." % len(errors))
        for p, m in errors:
            print("Ошибка: %s: %s" % (p, m))
        return 1
    withdrawn = [c for c in cs.items if c.kind == "withdrawn"]
    if withdrawn:
        listing = "\n".join("  - «%s» (%s)" % (c.title, c.path.rpartition("/")[0]) for c in withdrawn)
        if not ask_yes("Эти КЗ будут выведены из обращения:\n%s\nВывести из обращения? (да/нет): " % listing):
            print("Отменено: ничего не опубликовано.")
            return 1
    if not ask_yes("Опубликовать эти изменения комментарием «%s»? (да/нет): " % comment):
        print("Отменено: ничего не опубликовано.")
        return 1
    g = Remote(d.root, insecure, _author(d))
    _fix_titles(d, cs)
    _gitkeep(d)
    g.run("add", "-A")
    if not g.out("diff", "--cached", "--name-only"):
        print("Публиковать нечего.")
        return 0
    g.run("commit", "-q", "-F", "-", input=commit_message(cs, comment))
    for attempt in range(3):
        _rebase_onto_origin(g)
        try:
            g.run("push", "-q", "origin", "HEAD:refs/heads/%s" % _branch(g))
            break
        except PushRejected:
            if attempt == 2:
                raise
    print("Опубликовано: версия %s." % g.out("rev-parse", "--short", "HEAD"))
    return 0
