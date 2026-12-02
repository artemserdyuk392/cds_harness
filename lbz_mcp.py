#!/usr/bin/env python3
"""MCP-сервер личной базы знаний для агента. stdio, JSON-RPC 2.0, одно сообщение JSON на строку.

Только стандартная библиотека Python 3.9+ и git. Сеть не используется. В stdout – только протокол, логи – в stderr.
Пишет только в личный домен (--personal); остальные домены из --domains только читаются.

    python3 lbz_mcp.py --domains <папка доменов> --personal personal_KB_…
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True

from lbz import __version__, llm, ops, scope as scopes  # noqa: E402
from lbz.domain import Domains, LbzError, rel_posix  # noqa: E402
from lbz.fragments import TOP_HITS as FRAG_TOP    # noqa: E402

SUPPORTED = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_INSTRUCTIONS_BYTES = 3072

INSTRUCTIONS = """Личная база знаний (ЛБЗ): домены из КЗ (.md). Источники: lbz – личный домен, iad – новости IAD, domains – остальные; человек может выключить источник, обойти нельзя.
ПОИСК: ищи там, где указал человек.
1. «В моей базе», «в ЛБЗ» – search_my_kb. «В IAD», «в ai club», «в домене X» – search_domain (слово «домен» не обязательно, имя неточное, при ошибке список доменов). Место не названо – search_all. В synonyms 3–5 синонимов. Интернета нет: web_search не используй.
2. «Что нового», «за неделю» – recent(weeks). Тема за период – search_domain для IAD или search_all с weeks/since (только iad).
3. confident=false: скажи «Уверенного ответа нет», покажи ближайшие КЗ, не выдумывай.
4. Отвечай своими словами по fragments из поиска, а не списком названий; не хватает – read_card для 1–2 КЗ. IAD: название, неделя, решение команды, первоисточник. «Содержимое ссылок» (full=true) – по частям, если иначе не ответить.
5. ИСТОЧНИКИ: в конце вызови present: по карточке на каждую использованную КЗ (поле open, не больше 8), в тексте назови их как `путь` в обратных кавычках. Markdown-ссылки на файлы не работают.
6. Источник выключен человеком (disabled_by_user) – так и скажи.
ЗАПИСЬ
7. Писать можно только в личный домен и только этими инструментами.
8. Перед созданием КЗ сделай search_my_kb: похожая есть – предложи обновить (edit_card или save_card с overwrite=true).
9. Категорию бери из tree; новую (create_category=true) – только если ни одна не подходит, и сообщи. Одна КЗ – одно знание, название 3–8 слов, без шапки.
10. withdraw_card и move_card – только по просьбе. Публикуешь не ты: после изменений вызови changes, покажи команду publish.
11. Письма .msg: приложены к чату – import_mail(files=[пути из «saved at»]); во «Входящие письма» – import_mail без files. «КЗ из письма» – import_mail, не save_card. Сомневаешься – dry_run.
Ошибка инструмента: прочитай сообщение, исправь вызов."""


def _obj(props: dict, required=()) -> dict:
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


_S = {"type": "string"}
PRESENT_RULE = "В конце ответа вызови present по КЗ, на которые сослался (поле open, не больше 8 лучших), и назови их в тексте как `путь`."
ANSWER_NOTE = ("Результат: у лучших КЗ fragments – отрывки текста; ответь на вопрос СВОИМИ СЛОВАМИ по ним, а не списком названий; "
               "не хватает – read_card для 1–2 КЗ; затем present по каждой использованной КЗ (поле open, не больше 8) и пути `в обратных кавычках`.")
_SEARCH_COMMON = {
    "query": dict(_S, description="Вопрос или слова для поиска"),
    "synonyms": {"type": "array", "items": _S, "description": "3–5 синонимов и переформулировок"},
    "category": dict(_S, description="Ограничить категорией (с вложенными)"),
    "all_words": {"type": "boolean", "description": "true: все слова в одной КЗ; false: любое слово, ранжирование BM25"},
    "limit": {"type": "integer", "description": "Сколько КЗ вернуть, 1–20 (по умолчанию 5, у каждой есть fragments; в search_all по 3 на блок). Больше нужно, только если человек просит перечислить всё"}}
_PERIOD = {
    "since": dict(_S, description="Только IAD: с недели этой даты (ГГГГ-ММ-ДД)"),
    "weeks": {"type": "integer", "description": "Только IAD: последние N недель от самой свежей в базе"}}
TOOLS = [
    {"name": "domains", "description": "Локальные домены: имя, наименование, описание, личный или только чтение, число КЗ.",
     "inputSchema": _obj({}), "annotations": {"readOnlyHint": True}},
    {"name": "search_my_kb",
     "description": "Поиск ТОЛЬКО в личной базе знаний (ЛБЗ, личный домен человека). Вызывай, когда человек говорит «в моей базе», "
                    "«в ЛБЗ», «у меня в заметках», «что я записывал». Не ищет в IAD и других доменах (для них search_domain "
                    "или search_all). " + ANSWER_NOTE,
     "inputSchema": _obj(dict(_SEARCH_COMMON), ["query"]), "annotations": {"readOnlyHint": True}},
    {"name": "search_domain",
     "description": "Поиск в ОДНОМ домене по его имени; имя можно давать неточно («IAD», «новости», часть названия). Вызывай, когда "
                    "человек назвал конкретную базу или домен: «в базе IAD», «найди в домене X», «поищи в X». Не подошло имя или подошло несколько – "
                    "в ответе-ошибке перечень доменов: повтори вызов с точным именем. since и weeks – только для IAD. " + ANSWER_NOTE,
     "inputSchema": _obj(dict({"domain": dict(_S, description="Имя домена, можно неточное: IAD, knowledge_base_iad, часть названия")},
                              **_SEARCH_COMMON, **_PERIOD), ["domain", "query"]), "annotations": {"readOnlyHint": True}},
    {"name": "search_all",
     "description": "Поиск по ВСЕМ разрешённым источникам сразу, ответ блоками: lbz (личная база), iad (новости IAD), domains (остальные "
                    "домены). Вызывай, только когда человек не сказал, где искать: «что у нас есть про …», «найди везде». Место названо – "
                    "используй search_my_kb или search_domain. Ответ блоками, у каждого confident и hits. " + ANSWER_NOTE,
     "inputSchema": _obj(dict(_SEARCH_COMMON, **_PERIOD), ["query"]), "annotations": {"readOnlyHint": True}},
    {"name": "read_card",
     "description": "Текст КЗ по домену и пути из поиска или tree. Первая строка ответа – «Файл для present: …» (путь для present). "
                    "КЗ IAD: без раздела «Содержимое ссылок»; full=true добавляет его, читать по частям через max_chars и offset.",
     "inputSchema": _obj({"domain": _S, "path": dict(_S, description="Путь вида «категория/название.md»"),
                          "full": {"type": "boolean", "description": "IAD: включить «Содержимое ссылок»"},
                          "max_chars": {"type": "integer", "description": "Сколько символов вернуть (до 50000)"},
                          "offset": {"type": "integer", "description": "С какого символа читать"}},
                         ["domain", "path"]),
     "annotations": {"readOnlyHint": True}},
    {"name": "recent",
     "description": "IAD: список КЗ за последние N недель без запроса (название, неделя, дата поста, решение команды, "
                    "категория, путь, файл). Для вопросов «что нового / за неделю». " + PRESENT_RULE,
     "inputSchema": _obj({"weeks": {"type": "integer", "description": "Сколько последних недель, от самой свежей в базе (по умолчанию 1)"},
                          "category": dict(_S, description="Ограничить категорией"),
                          "decision": dict(_S, description="Решение команды: изучить, не принято, отсеяно, …"),
                          "limit": {"type": "integer", "description": "Сколько КЗ показать, 1–100 (по умолчанию 50)"}}),
     "annotations": {"readOnlyHint": True}},
    {"name": "tree", "description": "Категории домена с числом КЗ.",
     "inputSchema": _obj({"domain": _S}, ["domain"]), "annotations": {"readOnlyHint": True}},
    {"name": "save_card",
     "description": "Создать КЗ в личном домене (или обновить при overwrite=true; шапка файла сохраняется). "
                    "Имя файла строится из названия.",
     "inputSchema": _obj({
         "category": dict(_S, description="Категория из tree"),
         "title": dict(_S, description="Название: суть в 3–8 словах"),
         "text": dict(_S, description="Текст знания в Markdown, без шапки"),
         "overwrite": {"type": "boolean", "description": "Заменить существующую КЗ с таким названием"},
         "create_category": {"type": "boolean", "description": "Создать категорию, если её нет"}},
         ["category", "title", "text"])},
    {"name": "edit_card", "description": "Точная замена фрагмента в КЗ личного домена. old_text должен встречаться ровно один раз.",
     "inputSchema": _obj({"path": dict(_S, description="Путь вида «категория/название.md»"),
                          "old_text": _S, "new_text": _S}, ["path", "old_text", "new_text"])},
    {"name": "move_card", "description": "Перенести КЗ личного домена в другую категорию и/или переименовать.",
     "inputSchema": _obj({"path": _S, "category": dict(_S, description="Новая категория"),
                          "title": dict(_S, description="Новое название"),
                          "create_category": {"type": "boolean"}}, ["path"])},
    {"name": "withdraw_card", "description": "Вывести КЗ из обращения: удалить файл из личного домена. До публикации файл можно вернуть из git.",
     "inputSchema": _obj({"path": _S}, ["path"]), "annotations": {"destructiveHint": True}},
    {"name": "import_mail",
     "description": "Письма Outlook (.msg) → КЗ в категории «Письма» (текст собирает код): подписи и дисклеймеры убираются, цитата прошлой переписки остаётся "
                    "разделом «История переписки» (по умолчанию; keep_history=false срезает её), в пересланном письме остаётся весь текст оригинала; "
                    "мусор рассылок (кнопки, соцсети, отписка) убирает модель, только удалением целых блоков (clean=false отключает), дубли по "
                    "Message-ID пропускаются. Источники: письма, приложенные к сообщению чата (files = пути из «saved at …»), и/или папка "
                    "«Входящие письма» личного домена. «Сделай КЗ из этого письма» при приложенном .msg – это import_mail, не save_card. "
                    "Вложения чата не удаляются и не переносятся. Возвращает отчёт, у каждого письма указан источник текста (HTML, HTML из RTF, RTF, plain). "
                    "dry_run=true только показывает план. reimport=true пересобирает КЗ уже импортированных писем (из «Входящие письма/обработано» и files): "
                    "имена КЗ сохраняются, содержимое заменяется, КЗ, правленные руками, пропускаются; только по просьбе человека и всегда сначала dry_run=true.",
     "inputSchema": _obj({"files": {"type": "array", "items": _S,
                                    "description": "Письма для импорта: полный путь вложения чата (из «saved at …» в сообщении пользователя) или имя "
                                                   "файла из «Входящие письма». Любые другие пути запрещены. Не задан – читается папка «Входящие письма»"},
                          "include_inbox": {"type": "boolean", "description": "Читать ещё и папку «Входящие письма» (по умолчанию да, только если files не заданы)"},
                          "keep_history": {"type": "boolean", "description": "Оставлять цитату прошлой переписки разделом «История переписки» (по умолчанию да; false – срезать)"},
                          "clean": {"type": "boolean", "description": "Убирать мусор рассылок (кнопки, соцсети, отписка, служебные строки) моделью, только удалением целых блоков (по умолчанию да, если сервер запущен с --llm-url; false – не очищать)"},
                          "reimport": {"type": "boolean", "description": "Пересобрать КЗ писем, уже импортированных раньше (замена содержимого, имена сохраняются)"},
                          "dry_run": {"type": "boolean", "description": "Ничего не менять, только показать план"}})},
    {"name": "changes",
     "description": "Что изменилось в личном домене с последней опубликованной версии (в терминах МУЗ), ошибки и "
                    "предупреждения проверки и команда publish для человека.",
     "inputSchema": _obj({}), "annotations": {"readOnlyHint": True}},
]


WEB_NOTE = "Веб-поиска и загрузки страниц для этих вопросов не нужно: знания только в базах."


def build_tools(hints=()) -> list:
    """Список инструментов; в описание search_domain подставляются реальные домены (по подписям из ops.domain_hints) и примеры фраз без слова «домен»."""
    tools = json.loads(json.dumps(TOOLS, ensure_ascii=False))
    if not hints:
        return tools
    listing = "; ".join(hints)
    for t in tools:
        if t["name"] == "search_domain":
            t["description"] += (" Домены сейчас (имя можно писать как в списке или своими словами, слово «домен» не обязательно): %s. "
                                 "«Поищи в ai club …», «что в qa про …», «найди в IAD …» – это search_domain. %s" % (listing, WEB_NOTE))
            t["inputSchema"]["properties"]["domain"]["description"] += ". Домены: " + listing
        elif t["name"] in ("search_my_kb", "search_all"):
            t["description"] += " " + WEB_NOTE
    return tools


def log(*a) -> None:
    print("[lbz_mcp]", *a, file=sys.stderr, flush=True)


class Server:
    def __init__(self, domains_dir: str, personal: str, trace_file: str = "", iad: str = "knowledge_base_iad",
                 scope_file: str = "", tz: str = "", attachments_dir: str = "", msg_encoding: str = "", llm=None):
        self.args = (domains_dir, personal, iad)
        self.llm = llm
        self.tz = tz
        self.attachments_dir = attachments_dir or ops.default_attachments_dir()
        self.msg_encoding = msg_encoding
        self.scope_file = scope_file
        self.trace_file = trace_file
        doms = Domains(*self.args)                          # сразу видно неверный путь
        try:
            self.tools = build_tools(ops.domain_hints(doms))
        except Exception:                                   # noqa: BLE001 – описание без списка доменов лучше, чем сервер, который не стартовал
            self.tools = build_tools()
        self.handlers = {"domains": self.t_domains, "search_my_kb": self.t_search_my_kb, "search_domain": self.t_search_domain,
                         "search_all": self.t_search_all, "read_card": self.t_read,
                         "recent": self.t_recent, "tree": self.t_tree, "save_card": self.t_save,
                         "edit_card": self.t_edit, "move_card": self.t_move, "withdraw_card": self.t_withdraw,
                         "import_mail": self.t_import_mail, "changes": self.t_changes}

    # --- доступ к доменам: каждый вызов заново, индекс поиска живёт в памяти модуля search ---
    def doms(self) -> Domains:
        return Domains(*self.args)

    def scope(self):
        """Выбор источников читается при каждом вызове; агент его менять не может."""
        return scopes.read(self.scope_file or None)

    def me(self):
        doms = self.doms()
        ops.need_lbz(doms, self.scope())
        return doms.personal_domain()

    # --- инструменты -------------------------------------------------------------------
    def t_domains(self, a) -> str:
        doms, sc = self.doms(), self.scope()
        rows = ops.domains_info(doms, sc)
        if not rows:
            return "Доменов нет."
        out = ["Источники: " + "; ".join("%s – %s%s" % (r["source"], r["title"], "" if r["enabled"] else " (ВЫКЛЮЧЕН ПОЛЬЗОВАТЕЛЕМ)")
                                         for r in ops.sources_info(doms, sc))]
        for r in rows:
            if not r["enabled"]:
                out.append("%s | источник %s | выключен пользователем" % (r["domain"], r["source"]))
                continue
            out.append("%s | источник %s | %s | %s | КЗ: %d" % (r["domain"], r["source"], r["title"], r["access"], r["cards"]))
            if r["description"]:
                out.append("    " + r["description"])
        return "\n".join(out)

    def t_search_my_kb(self, a) -> str:
        res = ops.search_my_kb(self.doms(), _req(a, "query"), _syn(a), a.get("category") or "", bool(a.get("all_words", False)),
                               a.get("limit", FRAG_TOP), scope=self.scope(), fragments=FRAG_TOP)
        return json.dumps(ops.model_view(res), ensure_ascii=False)

    def t_search_domain(self, a) -> str:
        res = ops.search_domain(self.doms(), _req(a, "domain"), _req(a, "query"), _syn(a), a.get("category") or "",
                                bool(a.get("all_words", False)), a.get("limit", FRAG_TOP), since=a.get("since") or "",
                                weeks=a.get("weeks"), scope=self.scope(), fragments=FRAG_TOP)
        return json.dumps(ops.model_view(res), ensure_ascii=False)

    def t_search_all(self, a) -> str:
        res = ops.search_all(self.doms(), _req(a, "query"), _syn(a), a.get("category") or "", bool(a.get("all_words", False)),
                             a.get("limit", 3), since=a.get("since") or "", weeks=a.get("weeks"), scope=self.scope(),
                             fragments=FRAG_TOP)
        return json.dumps(ops.model_view(res), ensure_ascii=False)

    def t_read(self, a) -> str:
        doms = self.doms()
        text = ops.read_card(doms, _req(a, "domain"), _req(a, "path"), bool(a.get("full", False)),
                             a.get("max_chars"), a.get("offset") or 0, scope=self.scope())
        d = doms.get(_req(a, "domain"))
        return "Файл для present: %s\n\n%s" % (ops.open_path(doms, d.name, rel_posix(_req(a, "path"))), text)

    def t_recent(self, a) -> str:
        return ops.render_recent(ops.recent(self.doms(), a.get("weeks", 1), a.get("category") or "",
                                            a.get("decision") or "", a.get("limit", 50), scope=self.scope()))

    def t_tree(self, a) -> str:
        doms = self.doms()
        d = doms.get(_req(a, "domain"))
        ops._need_enabled(doms, self.scope(), d.name)
        rows = d.tree()
        if not rows:
            return "Категорий нет."
        return "\n".join("%s: %d%s" % (cat, direct, " (с вложенными %d)" % total if total != direct else "")
                         for cat, direct, total in rows)

    def t_save(self, a) -> str:
        r = self.me().save_card(_req(a, "category"), _req(a, "title"), _req(a, "text", allow_empty=True),
                                bool(a.get("overwrite", False)), bool(a.get("create_category", False)))
        out = ["%s: %s." % ("Создана КЗ" if r["created"] else "Обновлена КЗ", r["path"])]
        if r["category_created"]:
            out.append("Создана новая категория: сообщи об этом человеку.")
        out += ["Предупреждение: " + w for w in r["warnings"]]
        out.append("Дальше: changes покажет, что изменилось; публикует человек.")
        return "\n".join(out)

    def t_edit(self, a) -> str:
        r = self.me().edit_card(_req(a, "path"), _req(a, "old_text"), _req(a, "new_text", allow_empty=True))
        return "Изменена КЗ: %s." % r["path"]

    def t_move(self, a) -> str:
        r = self.me().move_card(_req(a, "path"), a.get("category") or "", a.get("title") or "",
                                bool(a.get("create_category", False)))
        out = ["КЗ перенесена: %s → %s." % (r["old_path"], r["path"])]
        if r["category_created"]:
            out.append("Создана новая категория: сообщи об этом человеку.")
        out += ["Предупреждение: " + w for w in r["warnings"]]
        return "\n".join(out)

    def t_withdraw(self, a) -> str:
        r = self.me().withdraw_card(_req(a, "path"))
        return ("КЗ выведена из обращения (файл удалён): %s. До публикации человек может вернуть файл из git "
                "(git checkout -- «путь»)." % r["path"])

    def t_import_mail(self, a) -> str:
        files = a.get("files")
        if files is not None and not isinstance(files, (list, str)):
            raise LbzError("files должен быть списком путей строками → например [\"/путь/из/saved at/письмо.msg\"].")
        inbox = a.get("include_inbox")
        clean = a.get("clean")
        return ops.import_mail(self.doms(), bool(a.get("keep_history", True)), bool(a.get("dry_run", False)), scope=self.scope(),
                               tz=self.tz, files=files, include_inbox=None if inbox is None else bool(inbox),
                               attachments_dir=self.attachments_dir, encoding=self.msg_encoding, reimport=bool(a.get("reimport", False)),
                               llm=self.llm, clean=None if clean is None else bool(clean))

    def t_changes(self, a) -> str:
        return ops.render_changes(ops.changes_report(self.doms(), self.scope()))

    # --- протокол ---------------------------------------------------------------------
    def call_tool(self, name: str, args) -> dict:
        fn = self.handlers.get(name)
        if fn is None:
            hint = (" Поиск теперь в трёх инструментах: search_my_kb (моя база), search_domain (один домен по имени), search_all (везде)."
                    if name == "search" else "")
            return _tool_result("Неизвестный инструмент «%s» → смотри tools/list.%s" % (name, hint), True)
        if not isinstance(args, dict):
            return _tool_result("Аргументы должны быть объектом → передай параметры по именам.", True)
        try:
            return _tool_result(fn(args), False)
        except LbzError as e:
            return _tool_result(str(e), True)
        except Exception as e:                                      # noqa: BLE001 – агенту только короткое сообщение
            log("ошибка в инструменте %s: %s" % (name, traceback.format_exc()))
            return _tool_result("Внутренняя ошибка (%s) → сообщи человеку, детали в логе сервера." % type(e).__name__,
                                True)

    def handle(self, msg):
        """Ответ (dict) или None для уведомлений."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")
        method, mid = msg.get("method"), msg.get("id")
        params = msg.get("params") or {}
        if method is None:                                          # ответ клиента на наш запрос: запросов у нас нет
            return None
        if mid is None:                                             # уведомление
            return None
        if method == "initialize":
            want = params.get("protocolVersion") if isinstance(params, dict) else None
            version = want if want in SUPPORTED else SUPPORTED[0]
            self._trace("initialize клиент=%s выбрано=%s" % (want, version))
            return _result(mid, {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                                 "serverInfo": {"name": "lbz", "version": __version__},
                                 "instructions": INSTRUCTIONS})
        if method == "ping":
            return _result(mid, {})
        if method == "tools/list":
            return _result(mid, {"tools": self.tools})
        if method == "tools/call":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return _error(mid, -32602, "Нужен params.name")
            return _result(mid, self.call_tool(params["name"], params.get("arguments") or {}))
        self._trace("метод без поддержки: %s" % method)
        return _error(mid, -32601, "Method not found: %s" % method)

    def _trace(self, text: str) -> None:
        log(text)
        if self.trace_file:
            try:
                with open(self.trace_file, "a", encoding="utf-8") as f:
                    f.write(text + "\n")
            except OSError:
                pass


def _syn(a: dict) -> list:
    syn = a.get("synonyms") or []
    if isinstance(syn, str):
        syn = syn.split(",")
    return syn


def _req(a: dict, name: str, allow_empty: bool = False) -> str:
    v = a.get(name)
    if v is None or not isinstance(v, str) or (not allow_empty and not v.strip()):
        raise LbzError("Не задан параметр «%s» → передай его строкой." % name)
    return v


def _tool_result(text: str, is_error: bool) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}


def _result(mid, result) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def _send(obj) -> None:
    line = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    sys.stdout.buffer.write(line.encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def serve(server: Server) -> None:
    for raw in sys.stdin.buffer:
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            _send(_error(None, -32700, "Parse error"))
            continue
        try:
            reply = server.handle(msg)
        except Exception:                                           # noqa: BLE001
            log(traceback.format_exc())
            reply = _error(msg.get("id") if isinstance(msg, dict) else None, -32603, "Internal error")
        if reply is not None:
            _send(reply)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="MCP-сервер личной базы знаний (stdio).")
    p.add_argument("--domains", required=True, help="папка доменов")
    p.add_argument("--personal", default="", help="имя личного домена; запись только в него")
    p.add_argument("--iad", default="knowledge_base_iad", help="имя домена новостей IAD (только чтение)")
    p.add_argument("--scope-file", default="", help="файл выбора источников (по умолчанию ~/.local/state/lbz/scope.json)")
    p.add_argument("--tz", default="Europe/Moscow", help="часовой пояс времени писем и дат в названиях КЗ при импорте (по умолчанию Europe/Moscow)")
    p.add_argument("--attachments-dir", default="", help="папка вложений чата dsh (по умолчанию $DSH_HOME/attachments): оттуда import_mail читает приложенные .msg")
    p.add_argument("--msg-encoding", default="cp1251", help="кодировка однобайтных писем .msg (по умолчанию cp1251; auto – по кодовой странице письма); письма в Юникоде не затрагиваются")
    p.add_argument("--trace-file", default="", help="дописывать сюда версию протокола и неизвестные методы")
    llm.add_arguments(p, budget_default=180.0)
    a = p.parse_args(argv)
    try:
        server = Server(a.domains, a.personal, a.trace_file, a.iad, a.scope_file, a.tz, a.attachments_dir, a.msg_encoding, llm.config_from_args(a))
    except LbzError as e:
        print("Ошибка: %s" % e, file=sys.stderr)
        return 2
    log("запущен: домены=%s личный=%s" % (a.domains, a.personal or "—"))
    serve(server)
    return 0


if __name__ == "__main__":
    sys.exit(main())
