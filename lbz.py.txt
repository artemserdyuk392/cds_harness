#!/usr/bin/env python3
"""lbz: личная база знаний для человека. domains, search, read, recent, tree, changes, scope, mail-import, llm-check, clone, pull, publish.

Агент работает через MCP-сервер (lbz_mcp.py). Здесь те же операции для человека и отладки, плюс publish,
который запускает только человек. Только стандартная библиотека Python 3.9+ и git; publish дополнительно
импортирует пакет km из MVP_KM (там есть requests и pyyaml).
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True

from lbz import llm, ops, scope as scopes     # noqa: E402
from lbz.domain import Domains, LbzError  # noqa: E402


def _print_search(res: dict) -> None:
    print("Искали: %s. Выключено пользователем: %s." % (
        "; ".join("%s (%s)" % (x["source"], ", ".join(x["domains"])) for x in res["searched"]) or "нигде",
        ", ".join(res["disabled_by_user"]) or "ничего"))
    for n in res.get("notes", []):
        print("Примечание: " + n)
    print("Уверенно: %s. Термы: %s. Синонимы: %s. Найдено: %d, показано: %d." % (
        "да" if res["confident"] else "нет", ", ".join(res["terms"]) or "–",
        ", ".join(res["synonym_terms"]) or "–", res["total"], res["shown"]))
    for h in res["hits"]:
        extra = " | %s · пост %s · решение: %s" % (h["week"], h["post_date"] or "—", h["decision"] or "—") if "week" in h else ""
        print("[%d] %s | %s | %s%s" % (h["n"], h["domain"], h["path"], h["title"], extra))
        print("    " + h["snippet"])
    if not res["hits"]:
        print("Ничего не найдено. Попробуйте другие слова или --synonyms.")


def _scope(a):
    return scopes.read(a.scope_file or None)


def cmd_domains(doms: Domains, a) -> int:
    sc = _scope(a)
    print("Источники: " + "; ".join("%s – %s" % (r["source"], "включён" if r["enabled"] else "ВЫКЛЮЧЕН")
                                    for r in ops.sources_info(doms, sc)))
    for d in ops.domains_info(doms, sc):
        if not d["enabled"]:
            print("%s | источник %s | выключен" % (d["domain"], d["source"]))
            continue
        print("%s | источник %s | %s | %s | КЗ: %d" % (d["domain"], d["source"], d["title"], d["access"], d["cards"]))
        if d["description"]:
            print("    " + d["description"])
    return 0


def cmd_search(doms: Domains, a) -> int:
    syn = [s.strip() for s in (a.synonyms or "").split(",") if s.strip()]
    _print_search(ops.search_domains(doms, a.query, syn, a.domain, a.category, a.all_words, a.limit,
                                     sources=a.sources, since=a.since, weeks=a.weeks, scope=_scope(a)))
    return 0


def cmd_read(doms: Domains, a) -> int:
    sys.stdout.write(ops.read_card(doms, a.domain, a.path, a.full, a.max_chars, a.offset, scope=_scope(a)))
    return 0


def cmd_recent(doms: Domains, a) -> int:
    print(ops.render_recent(ops.recent(doms, a.weeks, a.category, a.decision, a.limit, scope=_scope(a))))
    return 0


def cmd_scope(a) -> int:
    path = a.scope_file or None
    if a.sources is not None:
        sc = scopes.write(a.sources, path)
        if not a.json:
            print("Записано: %s" % sc.path)
    else:
        sc = scopes.read(path)
        if sc.error:
            print("Ошибка: " + sc.error, file=sys.stderr)
            return 1
        if not a.json:
            print("Файл выбора: %s%s" % (sc.path, "" if sc.exists else " (нет файла: разрешены все источники)"))
    if a.json:
        print(json.dumps({"file": str(sc.path), "sources": [{"source": s, "enabled": sc.is_allowed(s),
                                                              "title": scopes.SOURCE_TITLES[s]} for s in scopes.SOURCES]},
                         ensure_ascii=False))
        return 0
    for s in scopes.SOURCES:
        print("%-8s %-9s %s" % (s, "включён" if sc.is_allowed(s) else "выключен", scopes.SOURCE_TITLES[s]))
    return 0


def cmd_tree(doms: Domains, a) -> int:
    for cat, direct, total in doms.get(a.domain).tree():
        print("%s%s: %d%s" % ("  " * cat.count("/"), cat.rpartition("/")[2], direct,
                              " (с вложенными %d)" % total if total != direct else ""))
    return 0


def cmd_changes(doms: Domains, a) -> int:
    print(ops.render_changes(ops.changes_report(doms, _scope(a))))
    return 0


def cmd_publish(doms: Domains, a) -> int:
    from lbz import gitmode, publish
    use_git = a.git
    if not use_git and not a.demo:
        try:
            publish.find_mvp_km(doms.dir, a.mvp_km)
        except LbzError:
            print("Тетрадка MVP_KM рядом с доменами не найдена: публикую через git (без km).", file=sys.stderr)
            use_git = True
    if use_git:
        return gitmode.publish(doms, a.comment, a.insecure_ssl)
    return publish.run(doms, a)


def cmd_mail_import(doms: Domains, a) -> int:
    if a.show_removed and not a.dry_run:
        raise LbzError("--show-removed работает только с --dry-run: удаляемые блоки печатаются в терминал, ничего не записывая.")
    print(ops.import_mail(doms, not a.no_history, a.dry_run, scope=_scope(a), tz=a.tz, files=a.files or None,
                          include_inbox=True if a.with_inbox else None, attachments_dir=a.attachments_dir or ops.default_attachments_dir(),
                          encoding=a.msg_encoding, reimport=a.reimport, force=a.force, llm=llm.config_from_args(a),
                          clean=False if a.no_clean else None, show_removed=a.show_removed))
    return 0


def cmd_llm_check(a) -> int:
    from lbz import llmcheck
    return llmcheck.run(a)


def cmd_clone(doms: Domains, a) -> int:
    from lbz import gitmode
    name = gitmode.clone(doms, a.url, a.name, a.insecure_ssl)
    print("Получен домен «%s» в %s." % (name, doms.dir))
    return 0


def cmd_pull(doms: Domains, a) -> int:
    from lbz import gitmode
    for name, n in gitmode.pull(doms, a.domain, a.all, a.insecure_ssl):
        print("%s: %s" % (name, n if isinstance(n, str) else "нет origin, обновлять нечего" if n is None else
                          ("новых версий: %d" % n if n else "без изменений")))
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="lbz.py", description="Личная база знаний: команды для человека.")
    p.add_argument("--domains", default="", help="папка доменов (MVP_KM/домены или MVP_KM/демо/домены)")
    p.add_argument("--personal", default="", help="имя личного домена, например personal_KB_ФамилияИО")
    p.add_argument("--iad", default="knowledge_base_iad", help="имя домена новостей IAD (только чтение)")
    p.add_argument("--tz", default="Europe/Moscow", help="часовой пояс времени писем и дат в названиях КЗ при импорте (по умолчанию Europe/Moscow)")
    p.add_argument("--scope-file", default="", help="файл выбора источников (по умолчанию ~/.local/state/lbz/scope.json)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("domains", help="список доменов").set_defaults(fn=cmd_domains)
    s = sub.add_parser("search", help="поиск КЗ")
    s.add_argument("query")
    s.add_argument("--synonyms", default="", help="синонимы через запятую")
    s.add_argument("--domain", default="all")
    s.add_argument("--category", default="")
    s.add_argument("--all-words", action="store_true", help="все слова запроса (как km.find)")
    s.add_argument("--limit", type=int, default=8)
    s.add_argument("--sources", default="", help="источники через запятую: lbz,iad,domains (по умолчанию все разрешённые)")
    s.add_argument("--since", default="", help="только IAD: с недели этой даты (ГГГГ-ММ-ДД)")
    s.add_argument("--weeks", type=int, default=None, help="только IAD: последние N недель от самой свежей в базе")
    s.set_defaults(fn=cmd_search)
    s = sub.add_parser("read", help="текст КЗ")
    s.add_argument("domain")
    s.add_argument("path")
    s.add_argument("--full", action="store_true", help="IAD: включить «Содержимое ссылок»")
    s.add_argument("--max-chars", type=int, default=None)
    s.add_argument("--offset", type=int, default=0)
    s.set_defaults(fn=cmd_read)
    s = sub.add_parser("recent", help="IAD: КЗ за последние N недель")
    s.add_argument("--weeks", type=int, default=1)
    s.add_argument("--category", default="")
    s.add_argument("--decision", default="")
    s.add_argument("--limit", type=int, default=50)
    s.set_defaults(fn=cmd_recent)
    s = sub.add_parser("scope", help="показать или задать разрешённые источники: lbz.py scope [iad,lbz | all | none]")
    s.add_argument("sources", nargs="?", default=None)
    s.add_argument("--json", action="store_true", help="машинный вывод для плагина интерфейса")
    s.set_defaults(fn=None)
    s = sub.add_parser("tree", help="категории домена")
    s.add_argument("domain")
    s.set_defaults(fn=cmd_tree)
    sub.add_parser("changes", help="изменения личного домена").set_defaults(fn=cmd_changes)
    s = sub.add_parser("publish", help="опубликовать изменения (только человек, в терминале)")
    s.add_argument("comment")
    s.add_argument("--demo", action="store_true", help="демо: локальный «сервер» origin/ вместо Bitbucket")
    s.add_argument("--mvp-km", default="", help="папка MVP_KM (по умолчанию выводится из --domains)")
    s.add_argument("--git", action="store_true", help="публиковать через git, без тетрадки (если тетрадки нет, так и делается)")
    s.add_argument("--insecure-ssl", action="store_true", help="только для git-режима: не проверять сертификат сервера")
    s.set_defaults(fn=cmd_publish)
    s = sub.add_parser("mail-import", help="письма Outlook (.msg) из «Входящие письма» и/или указанные файлы → КЗ в категории «Письма»")
    s.add_argument("files", nargs="*", help="файлы .msg: имя из «Входящие письма» или полный путь вложения чата dsh; без них читается папка «Входящие письма»")
    s.add_argument("--with-inbox", action="store_true", help="вместе с файлами читать и папку «Входящие письма»")
    s.add_argument("--attachments-dir", default="", help="папка вложений чата dsh (по умолчанию $DSH_HOME/attachments)")
    s.add_argument("--msg-encoding", default="cp1251", help="кодировка однобайтных писем (по умолчанию cp1251; auto – по кодовой странице письма)")
    s.add_argument("--no-history", action="store_true", help="срезать цитату прошлой переписки (по умолчанию она остаётся разделом «История переписки»)")
    s.add_argument("--keep-history", action="store_true", help=argparse.SUPPRESS)   # с 1.4.2 так и есть по умолчанию; флаг оставлен для старых команд
    s.add_argument("--no-clean", action="store_true", help="не убирать мусор рассылок моделью, даже если задан --llm-url")
    s.add_argument("--show-removed", action="store_true", help="с --dry-run: напечатать в терминал блоки, которые удалила бы очистка (в КЗ и файлы они не попадают)")
    llm.add_arguments(s)
    s.add_argument("--dry-run", action="store_true", help="ничего не менять, только показать план")
    s.add_argument("--reimport", action="store_true", help="пересобрать КЗ писем, уже импортированных раньше (из «Входящие письма/обработано» и указанных файлов): содержимое заменяется, имена КЗ сохраняются")
    s.add_argument("--force", action="store_true", help="только с --reimport: заменять и КЗ, которые правили руками")
    s.set_defaults(fn=cmd_mail_import)
    s = sub.add_parser("llm-check", help="проверка моделей для очистки писем: синтетическое письмо с мусором и полезными короткими фразами, таблица по моделям")
    s.add_argument("--llm-url", required=True, help="эндпоинт (…/v1), например http://localhost:28000/v1")
    s.add_argument("--llm-model", action="append", required=True, help="модель; можно повторить, чтобы сравнить несколько")
    s.add_argument("--llm-timeout", type=float, default=llm.DEFAULT_TIMEOUT, help="секунд на один ответ модели (по умолчанию %d)" % llm.DEFAULT_TIMEOUT)
    s.add_argument("--clean-max-block", type=int, default=120, help="предел длины блока (по умолчанию 120)")
    s.add_argument("--verbose", action="store_true", help="показать, какие блоки поймала и задела каждая модель")
    s = sub.add_parser("mail-inspect", help="обезличенная диагностика писем .msg (структура, кодировки, источник текста; без текста, тем, адресов и имён файлов)")
    s.add_argument("paths", nargs="+", help="файлы .msg или папки с письмами")
    s.add_argument("--msg-encoding", default="cp1251", help="кодировка однобайтных писем (по умолчанию cp1251; auto – по кодовой странице письма)")
    s = sub.add_parser("clone", help="получить домен из репозитория (без тетрадки; только человек, в терминале)")
    s.add_argument("url")
    s.add_argument("--name", default="", help="имя папки домена (по умолчанию по адресу)")
    s.add_argument("--insecure-ssl", action="store_true", help="не проверять сертификат сервера (только эта команда)")
    s.set_defaults(fn=cmd_clone)
    s = sub.add_parser("pull", help="обновить домены (по умолчанию личный и IAD; только человек, в терминале)")
    s.add_argument("domain", nargs="?", default="")
    s.add_argument("--all", action="store_true", help="обновить все домены")
    s.add_argument("--insecure-ssl", action="store_true", help="не проверять сертификат сервера (только эта команда)")
    s.set_defaults(fn=cmd_pull)
    a = p.parse_args(argv)
    try:
        if a.cmd == "scope":
            return cmd_scope(a)
        if a.cmd == "llm-check":
            return cmd_llm_check(a)
        if a.cmd == "mail-inspect":
            from lbz import mailinspect
            return mailinspect.run(a.paths, a.msg_encoding)
        if not a.domains:
            raise LbzError("Не задана папка доменов → укажите --domains.")
        return a.fn(Domains(a.domains, a.personal, a.iad), a)
    except LbzError as e:
        print("Ошибка: %s" % e, file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    sys.exit(main())
