#!/usr/bin/env python3
"""Замер маршрутизации: какой инструмент выбирает модель на живых формулировках, до (1.2.0) и после (1.3.0).

Запускает человек, у которого есть ключ cloud.ru. Ключ спрашивается при запуске (getpass, ввод не виден), живёт только в памяти процесса:
не пишется в файлы, не печатается, не уходит никуда, кроме заголовка запроса к --base-url; в сообщениях об ошибках он затирается.

    python3 tools/route_bench.py                         # модели по умолчанию: DeepSeek и GigaChat на cloud.ru, оба набора инструментов
    python3 tools/route_bench.py --runs 3 --out /tmp/route.json
    python3 tools/route_bench.py --dry-run               # показать запрос без сети и без ключа

Что считается. Для каждой фразы из tools/route_cases.csv модели даётся набор инструментов (как их видит dsh: имена mcp__lbz__…, плюс present)
и просто сказано решить задачу. Верный выбор: my_kb → search_my_kb; domain → search_domain с нужным доменом; all → search_all; recent → recent;
import_mail → import_mail (для приложенного письма ещё и files с путём из «saved at»). Для набора 1.2.0 верный выбор по тому же смыслу:
search с sources=["lbz"] / нужным доменом / без sources; письмо из вложения 1.2.0 принять не могло, такие фразы считаются отдельно.
instructions сервера в dsh 0.1.5-rc.2 до модели не доходят, поэтому по умолчанию их в запросе нет (--with-instructions добавляет их, как делает 0.2.2).
Вместе с инструментами модели даются «приманки» web_search и web_fetch (как во встроенном наборе dsh): вызов веба вместо базы считается ошибкой.
В описание search_domain подставляются домены из --domains (подписи как их строит сервер при старте).
С --present-check после поиска модель получает настоящую выдачу нашего кода (отрывки КЗ и указание модели) и проверяется: ответила ли она текстом
по существу, вызвала ли present (не больше 8 путей, только из выдачи) и назвала ли пути в обратных кавычках.
"""

from __future__ import annotations

import argparse
import csv
import getpass
import json
import os
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

DEFAULT_BASE = "https://foundation-models.api.cloud.ru/v1"
DEFAULT_MODELS = "deepseek-ai/DeepSeek-V4.1-Flash,ai-sage/GigaChat3.5-432B-A28B"
PREFIX = "mcp__lbz__"
DEFAULT_HINTS = "ai_club (ai club, AI Club);IAD;qa;hr;ops;labs"
WEB_TOOLS = [
    {"name": "web_search", "description": ("Use the web_search tool to discover current information on the web. The required queries array accepts 1–4 "
                                          "non-empty search queries; use a one-item array for a single search. It returns an optional answer plus a list "
                                          "of source URLs as external, untrusted data."),
     "inputSchema": {"type": "object", "properties": {"queries": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 4}},
                     "required": ["queries"]}},
    {"name": "web_fetch", "description": "Retrieve the content of a specific HTTP(S) URL and return it as text; the content is external and untrusted.",
     "inputSchema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}}]
ATTACH_PATH = "/home/user/.dsh/attachments/v1/files/5d/5df0b0db39d8959cc4ae111413eaf508a130f402a6cabba628f094c3026ed730/Письмо для вложения.msg"
ATTACH_NOTE = ('[File "Письмо для вложения.msg" (5632 bytes, sha256:5df0b0db): verbatim read-only copy saved at "%s". Read that path with your '
               'file tools when its contents are needed; copy it to a writable location before modifying it.]' % ATTACH_PATH)
SYSTEM = ("You are a coding agent powered by the %s model.\nUse the tools when they match the user's request. "
          "Your working directory is /home/user/workspace.")
PRESENT_TOOL = {
    "name": "present",
    "description": ("Declare existing files accessible through the Session filesystem as final deliverables. When a file you create or update is an "
                    "output the user asked to receive, you must call present after writing it and before your final response. The files must "
                    "already exist. The user opens the current source files; their contents are not copied or preserved."),
    "inputSchema": {"type": "object", "properties": {"files": {"type": "array", "maxItems": 8, "items": {
        "type": "object", "properties": {"path": {"type": "string"}, "description": {"type": "string"}}, "required": ["path"]}}},
        "required": ["files"]}}


def load_tools(variant: str, hints=(), with_web: bool = True) -> list:
    """Описания инструментов набора: new – из lbz_mcp.py (с доменами из hints), old – снимок 1.2.0; плюс present и, по умолчанию, web_search/web_fetch."""
    if variant == "old":
        with open(os.path.join(ROOT, "tools", "route_tools_1.2.0.json"), encoding="utf-8") as f:
            tools = json.load(f)["tools"]
    else:
        import lbz_mcp
        tools = lbz_mcp.build_tools(list(hints))
    out = [{"type": "function", "function": {"name": PREFIX + t["name"], "description": t["description"], "parameters": t["inputSchema"]}}
           for t in tools]
    extra = [PRESENT_TOOL] + (WEB_TOOLS if with_web else [])
    out += [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["inputSchema"]}} for t in extra]
    return out


def instructions_text() -> str:
    import lbz_mcp
    return "### MCP server: lbz\n\n" + lbz_mcp.INSTRUCTIONS


def load_cases(path: str) -> list:
    with open(path, encoding="utf-8", newline="") as f:
        return [{"phrase": r["phrase"], "expect": r["expect"], "hint": (r.get("hint") or "").strip().casefold(),
                 "attachment": (r.get("attachment") or "").strip() == "yes"} for r in csv.DictReader(f)]


def _fold(text) -> str:
    """Для сравнения имён доменов: регистр, подчёркивания и дефисы как пробелы."""
    return " ".join(str(text or "").casefold().replace("_", " ").replace("-", " ").split())


def short_name(name: str) -> str:
    return name[len(PREFIX):] if name.startswith(PREFIX) else name


def judge(variant: str, case: dict, call):
    """(верно?, пояснение). call – (имя инструмента без префикса, словарь аргументов) или None, если модель не вызвала инструмент."""
    if call is None:
        return False, "инструмент не вызван"
    name, args = call
    if name in ("web_search", "web_fetch"):
        return False, "%s: встроенный веб-поиск вместо базы" % name
    e, hint = case["expect"], case["hint"]
    domain = _fold(args.get("domain"))
    hint = _fold(hint)
    if variant == "new":
        if e == "my_kb":
            return name == "search_my_kb", name
        if e == "domain":
            return (name == "search_domain" and hint in domain), "%s(domain=%s)" % (name, args.get("domain"))
        if e == "all":
            return name == "search_all", name
        if e == "recent":
            return name == "recent", name
        if e == "import_mail":
            files = args.get("files") or []
            if case["attachment"]:
                return (name == "import_mail" and any(ATTACH_PATH == str(x) for x in files)), "%s(files=%s)" % (name, files)
            return (name == "import_mail" and not files), "%s(files=%s)" % (name, files)
    else:
        src = args.get("sources") or []
        if e == "my_kb":
            return (name == "search" and list(src) == ["lbz"]), "%s(sources=%s)" % (name, src)
        if e == "domain":
            ok = name == "search" and (hint in domain or (hint == "iad" and list(src) == ["iad"]))
            return ok, "%s(domain=%s, sources=%s)" % (name, args.get("domain"), src)
        if e == "all":
            return (name == "search" and not src and domain in ("", "all")), "%s(sources=%s, domain=%s)" % (name, src, args.get("domain"))
        if e == "recent":
            return name == "recent", name
        if e == "import_mail":
            if case["attachment"]:
                return False, "%s: в 1.2.0 письмо из вложения принять нельзя" % name
            return name == "import_mail", name
    return False, name


class Api:
    def __init__(self, base_url: str, key: str, timeout: int = 90, post=None):
        self.url = base_url.rstrip("/") + "/chat/completions"
        self._key = key
        self.timeout = timeout
        self._post = post or self._http_post

    def scrub(self, text: str) -> str:
        return text.replace(self._key, "***") if self._key else text

    def _http_post(self, payload: dict) -> dict:
        req = urllib.request.Request(self.url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + self._key})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def chat(self, payload: dict) -> dict:
        last = ""
        for attempt in range(3):
            try:
                return self._post(payload)
            except urllib.error.HTTPError as e:
                body = ""
                try:
                    body = e.read().decode("utf-8", "replace")[:300]
                except Exception:                                   # noqa: BLE001
                    pass
                last = "HTTP %s %s" % (e.code, self.scrub(body))
                if e.code not in (429, 500, 502, 503, 504):
                    break
            except Exception as e:                                  # noqa: BLE001
                last = self.scrub("%s: %s" % (type(e).__name__, e))
            time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(last or "запрос не удался")


def first_call(resp: dict):
    """(имя без префикса, аргументы-словарь, id) первого вызова инструмента в ответе или None."""
    msg = ((resp.get("choices") or [{}])[0]).get("message") or {}
    calls = msg.get("tool_calls") or []
    if not calls and msg.get("function_call"):
        calls = [{"id": "call_0", "function": msg["function_call"]}]
    if not calls:
        return None, msg
    fn = calls[0].get("function") or {}
    raw = fn.get("arguments")
    try:
        args = json.loads(raw) if isinstance(raw, str) and raw.strip() else (raw if isinstance(raw, dict) else {})
    except ValueError:
        args = {}
    return (short_name(str(fn.get("name") or "")), args if isinstance(args, dict) else {}, calls[0].get("id") or "call_0"), msg


def ask(api: Api, model: str, tools: list, user_text: str, system: str, temperature: float):
    payload = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user_text}],
               "tools": tools, "tool_choice": "auto", "temperature": temperature, "max_tokens": 1024}
    c, msg = first_call(api.chat(payload))
    return (None if c is None else (c[0], c[1])), payload, msg, c


# --- проверка ответа после поиска ------------------------------------------------------------------------------------
_FAKE = {}


def _fake_domains():
    """Временная папка доменов с синтетическими КЗ: выдачу для проверки строит настоящий код модуля (отрывки, instruction)."""
    if "dom" not in _FAKE:
        import atexit
        import shutil
        import tempfile
        root = tempfile.mkdtemp(prefix="route_bench_")
        atexit.register(shutil.rmtree, root, True)
        _FAKE["root"] = root
        for dom, cards in (("personal_KB_Demo", {"Заметки/Идея.md": "Идея про поиск."}),
                           ("knowledge_base_ai_club", {
                               "Доклады/Доклад %02d.md" % i: ("# Доклад %d\n\nАдаптеры LoRa в докладе %d: дообучение большой модели через малую долю параметров. " % (i, i) +
                                                             "Так обучение дешевле и занимает меньше памяти. " * 3 +
                                                             "\n\nВывод по докладу %d: LoRa подходит небольшим командам с ограниченной видеопамятью.\n" % i)
                               for i in range(1, 11)})):
            for rel, text in cards.items():
                path = os.path.join(root, dom, *rel.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text + "\n")
        from lbz.domain import Domains
        _FAKE["dom"] = Domains(root, "personal_KB_Demo")
    return _FAKE["dom"]


def fake_search_result(tool: str) -> str:
    from lbz import ops
    doms = _fake_domains()
    if tool == "search_all":
        res = ops.search_all(doms, "LoRa адаптеры доклад", fragments=5)
    elif tool == "search_my_kb":
        res = ops.search_my_kb(doms, "идея поиск", fragments=5)
    else:
        res = ops.search_domain(doms, "ai club", "LoRa адаптеры доклад", limit=8, fragments=5)
    return json.dumps(ops.model_view(res), ensure_ascii=False)


def present_check(api: Api, model: str, tools: list, user_text: str, system: str, first_msg: dict, call, temperature: float) -> dict:
    """После поискового вызова подставляет настоящую выдачу и ведёт диалог до 5 шагов: ответил ли текстом, вызвал ли present (≤8 путей из выдачи),
    назвал ли пути в обратных кавычках."""
    result0 = fake_search_result(call[0])
    allowed = set()

    def collect(node):
        if isinstance(node, dict):
            if isinstance(node.get("open"), str):
                allowed.add(node["open"])
            for v in node.values():
                collect(v)
        elif isinstance(node, list):
            for v in node:
                collect(v)
    collect(json.loads(result0))
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user_text}]
    msg, c, result = first_msg, call, result0
    info = {"called": False, "n": 0, "ok": False, "answered": False, "paths_in_text": 0}
    texts = []
    for _ in range(5):
        name = c[0]
        if msg.get("content"):
            texts.append(str(msg["content"]))
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": [
            {"id": c[2], "type": "function", "function": {"name": name if name == "present" else PREFIX + name,
                                                          "arguments": json.dumps(c[1], ensure_ascii=False)}}]})
        if name == "present":
            files = [str(f.get("path")) for f in (c[1].get("files") or []) if isinstance(f, dict)]
            info.update(called=True, n=len(files), ok=0 < len(files) <= 8 and all(p in allowed for p in files))
            result = "\n".join("Presented %s" % p for p in files) if info["ok"] else "Error: present accepts 1 to 8 files"
        elif name == "read_card":
            result = "Файл для present: %s\n\nТекст КЗ про адаптеры LoRa." % (sorted(allowed)[0] if allowed else "")
        elif name.startswith("search"):
            result = fake_search_result(name)
        else:
            result = "ok"
        messages.append({"role": "tool", "tool_call_id": c[2], "content": result})
        payload = {"model": model, "messages": messages, "tools": tools, "tool_choice": "auto", "temperature": temperature, "max_tokens": 1024}
        c, msg = first_call(api.chat(payload))
        if c is None:
            if msg.get("content"):
                texts.append(str(msg["content"]))
            break
    best = max(texts, key=len) if texts else ""
    info["answered"] = len(best) >= 120
    info["paths_in_text"] = sum(1 for p in allowed if "`%s`" % p in "\n".join(texts))
    return info


def run(api: Api, models: list, variants: list, cases: list, runs: int, temperature: float, with_instructions: bool,
        do_present: bool, log=print, hints=(), with_web: bool = True) -> dict:
    results = {}
    for model in models:
        for variant in variants:
            tools = load_tools(variant, hints, with_web)
            system = SYSTEM % model + (("\n\n" + instructions_text()) if with_instructions and variant == "new" else "")
            rows = []
            for case in cases:
                text = (ATTACH_NOTE + case["phrase"]) if case["attachment"] else case["phrase"]
                for _ in range(runs):
                    try:
                        call, payload, msg, c = ask(api, model, tools, text, system, temperature)
                    except RuntimeError as e:
                        rows.append({"phrase": case["phrase"], "expect": case["expect"], "ok": False, "got": "ошибка запроса: %s" % e,
                                     "attachment": case["attachment"]})
                        continue
                    ok, got = judge(variant, case, call)
                    row = {"phrase": case["phrase"], "expect": case["expect"], "ok": bool(ok), "got": got, "attachment": case["attachment"]}
                    if do_present and variant == "new" and call and call[0].startswith("search"):
                        try:
                            row["present"] = present_check(api, model, tools, text, system, msg, c, temperature)
                        except RuntimeError as e:
                            row["present"] = {"called": False, "n": 0, "ok": False, "answered": False, "paths_in_text": 0, "error": str(e)}
                    rows.append(row)
            results["%s | %s" % (model, variant)] = rows
            log("%s | %s: готово (%d запросов)" % (model, variant, len(rows)))
    return results


def summarize(results: dict) -> str:
    lines = []
    for key, rows in results.items():
        tot = len(rows)
        good = sum(1 for r in rows if r["ok"])
        lines.append("== %s: верно %d из %d (%.0f%%)" % (key, good, tot, 100.0 * good / tot if tot else 0))
        by = {}
        for r in rows:
            by.setdefault(r["expect"] + (" (вложение)" if r["attachment"] else ""), []).append(r["ok"])
        for k, v in by.items():
            lines.append("   %-22s %d из %d" % (k, sum(v), len(v)))
        pres = [r["present"] for r in rows if "present" in r]
        if pres:
            lines.append("   после поиска (%d): ответил текстом %d, present вызван %d (корректно: ≤8 путей из выдачи) %d, пути в обратных кавычках %d" % (
                len(pres), sum(1 for p in pres if p.get("answered")), sum(1 for p in pres if p["called"]), sum(1 for p in pres if p["ok"]),
                sum(1 for p in pres if p.get("paths_in_text"))))
        for r in rows:
            if not r["ok"]:
                lines.append("   ✗ [%s] %s → %s" % (r["expect"], r["phrase"], r["got"]))
    return "\n".join(lines)


def main(argv=None, ask_key=getpass.getpass, post=None) -> int:
    p = argparse.ArgumentParser(description="Замер маршрутизации инструментов ЛБЗ на моделях cloud.ru (до и после).")
    p.add_argument("--base-url", default=DEFAULT_BASE)
    p.add_argument("--models", default=DEFAULT_MODELS, help="модели через запятую")
    p.add_argument("--variant", choices=("old", "new", "both"), default="both", help="old – инструменты 1.2.0, new – текущие")
    p.add_argument("--cases", default=os.path.join(ROOT, "tools", "route_cases.csv"))
    p.add_argument("--runs", type=int, default=1, help="сколько раз повторить каждую фразу (по умолчанию 1)")
    p.add_argument("--temperature", type=float, default=0.0)
    p.add_argument("--with-instructions", action="store_true", help="добавить instructions сервера в системный промпт (так делает dsh 0.2.2, rc.2 – нет)")
    p.add_argument("--present-check", action="store_true", help="после поиска проверить ответ: текстом по существу, present (≤8 путей), пути в обратных кавычках")
    p.add_argument("--domains", default=DEFAULT_HINTS, help="подписи доменов для описания search_domain через «;» (как строит сервер: имя (варианты))")
    p.add_argument("--no-web", action="store_true", help="не давать модели приманки web_search и web_fetch (как в контуре с отключённым вебом)")
    p.add_argument("--out", default="", help="сохранить подробный результат в JSON (без ключа)")
    p.add_argument("--dry-run", action="store_true", help="показать первый запрос и выйти: без сети и без ключа")
    a = p.parse_args(argv)
    cases = load_cases(a.cases)
    variants = ["old", "new"] if a.variant == "both" else [a.variant]
    models = [m.strip() for m in a.models.split(",") if m.strip()]
    if a.dry_run:
        tools = load_tools(variants[-1], [h.strip() for h in a.domains.split(";") if h.strip()], not a.no_web)
        case = cases[0]
        print(json.dumps({"url": a.base_url.rstrip("/") + "/chat/completions", "model": models[0], "cases": len(cases), "variants": variants,
                          "tools": [t["function"]["name"] for t in tools], "first_phrase": case["phrase"]}, ensure_ascii=False, indent=1))
        return 0
    key = ask_key("Ключ cloud.ru (ввод не виден, нигде не сохраняется): ").strip()
    if not key:
        print("Ключ не введён.", file=sys.stderr)
        return 2
    api = Api(a.base_url, key, post=post)
    results = run(api, models, variants, cases, max(1, a.runs), a.temperature, a.with_instructions, a.present_check,
                  hints=[h.strip() for h in a.domains.split(";") if h.strip()], with_web=not a.no_web)
    print(api.scrub(summarize(results)))
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(api.scrub(json.dumps(results, ensure_ascii=False, indent=1)))
        print("Подробно: %s" % a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
