"""Операции над доменами, общие для CLI (lbz.py) и MCP-сервера (lbz_mcp.py): поиск, обзор, изменения.

Ничего не печатает: возвращает данные. Только стандартная библиотека.
"""

from __future__ import annotations

import datetime as _dt

from . import iad as _iad
from . import scope as _scope
from . import search as _search
from . import fragments as _fragments
from .domain import Domains, LbzError, nfc

MAX_LIMIT = 20
MAX_SYNONYMS = 20


def publish_command(doms: Domains) -> str:
    """Готовая команда публикации для человека (с настоящими путями)."""
    import os
    import shlex
    lbz_py = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lbz.py")
    return "python3 %s --domains %s --personal %s publish \"комментарий\"" % (
        shlex.quote(lbz_py), shlex.quote(str(doms.dir)), shlex.quote(doms.personal))


def _scope_of(scope) -> "_scope.Scope":
    """None – всё разрешено (вызов без файла выбора, например из тестов); иначе проверенный Scope."""
    if scope is None:
        return _scope.Scope(set(_scope.SOURCES))
    scope.check()
    return scope


def _need_enabled(doms: Domains, scope, domain_name: str) -> None:
    """Домен выключенного источника не читается и не пишется, даже по явному имени."""
    sc = _scope_of(scope)
    src = doms.source_of(domain_name)
    if not sc.is_allowed(src):
        raise LbzError(_scope.disabled_message([src]))


def need_lbz(doms: Domains, scope) -> None:
    """Личный домен: чтение и запись агента закрыты, если источник lbz выключен пользователем."""
    sc = _scope_of(scope)
    if not sc.is_allowed("lbz"):
        raise LbzError(_scope.disabled_message(["lbz"]))


def domains_info(doms: Domains, scope=None) -> list:
    sc = _scope_of(scope)
    out = []
    for d in doms.all():
        src = doms.source_of(d.name)
        on = sc.is_allowed(src)
        title, desc = d.about()
        out.append({"domain": d.name, "source": src, "enabled": on, "title": title, "description": desc if on else "",
                    "access": "личный (чтение и запись)" if d.writable else "только чтение",
                    "cards": len(d.card_paths()) if on else None})
    return out


def sources_info(doms: Domains, scope=None) -> list:
    """Источники: имя, включён ли, домены."""
    sc = _scope_of(scope)
    by = doms.by_source()
    return [{"source": s, "title": _scope.SOURCE_TITLES[s], "enabled": sc.is_allowed(s),
             "domains": [d.name for d in by[s]]} for s in _scope.SOURCES]


def _norm_sources(value):
    if value is None or value == "" or value == []:
        return None
    return _scope.parse_sources(value) or None


PRESENT_MAX = 8            # столько файлов за один вызов принимает present в dsh (maxFiles по умолчанию)


def open_path(doms: Domains, domain: str, path: str) -> str:
    """Абсолютный путь файла КЗ: его модель отдаёт инструменту present, и dsh открывает файл в правой панели."""
    import os
    return os.path.abspath(os.path.join(str(doms.dir), nfc(domain), *str(path).split("/")))


def present_files(paths) -> list:
    """Первые PRESENT_MAX разных путей по порядку (лучшие первыми) – чтобы present не получал больше разрешённого."""
    out = []
    for p in paths:
        if p and p not in out:
            out.append(p)
        if len(out) >= PRESENT_MAX:
            break
    return out


def _hit_dict(i, h, doms=None) -> dict:
    d = {"n": i, "domain": h.owner, "path": h.card.path, "title": h.card.title, "category": h.card.category,
         "snippet": h.snippet}
    if doms is not None:
        d["open"] = open_path(doms, h.owner, h.card.path)
    if isinstance(h.card, _iad.IadCard):
        d.update({"source": "iad", "week": h.card.week_text, "post_date": h.card.post_date,
                  "decision": h.card.decision})
    return d


def search_domains(doms: Domains, query: str, synonyms=(), domain: str = "all", category: str = "",
                   all_words: bool = False, limit: int = 8, sources=None, since: str = "", weeks=None,
                   scope=None, today=None, fragments: int = 0) -> dict:
    """Поиск как в тетрадке: all_words=False – km.ask (любое слово, BM25), True – km.find (все слова).

    sources – подмножество lbz, iad, domains (по умолчанию все разрешённые пользователем). Источник, выключенный в файле
    выбора, не ищется даже при явном sources. since/weeks ограничивают только IAD (по неделе в имени файла).
    """
    query = str(query or "").strip()
    if not query:
        raise LbzError("Пустой запрос → задайте слова для поиска.")
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        raise LbzError("limit должен быть числом → от 1 до %d." % MAX_LIMIT) from None
    limit = max(1, min(limit, MAX_LIMIT))
    syn = [str(s).strip()[:100] for s in (synonyms or []) if str(s).strip()][:MAX_SYNONYMS]
    sc = _scope_of(scope)
    asked = _norm_sources(sources)
    disabled = list(sc.disabled)
    notes = []
    if asked is not None:
        off = [s for s in asked if not sc.is_allowed(s)]
        if off:
            notes.append(_scope.disabled_message(off))
        wanted = [s for s in asked if sc.is_allowed(s)]
    else:
        wanted = list(sc.enabled)
    if domain not in ("", "all", None):
        d0 = doms.get(domain)
        s0 = doms.source_of(d0.name)
        if not sc.is_allowed(s0):
            raise LbzError(_scope.disabled_message([s0]))
        if s0 not in wanted:
            raise LbzError("Домен «%s» относится к источнику «%s», которого нет в sources → уберите domain или добавьте источник."
                           % (d0.name, s0))
        wanted = [s0]
        only = d0.name
    else:
        only = None
    by = doms.by_source()
    items, searched = [], []
    for s in wanted:
        ds = [d for d in by[s] if only is None or d.name == only]
        if s == "lbz" and not doms.personal:
            notes.append("lbz: личный домен не задан (--personal).")
        elif not ds and only is None:
            notes.append("%s: домена нет в папке доменов (%s)." % (s, doms.iad if s == "iad" else "—"))
        items += [(d.name, d) for d in ds]
        if ds:
            searched.append({"source": s, "domains": [d.name for d in ds]})
    if not items:
        if not wanted:
            raise LbzError(_scope.disabled_message(asked or list(_scope.SOURCES)))
        raise LbzError("Доменов для поиска нет → проверьте --domains. " + " ".join(notes))
    floor = None
    iad_names = {n for n, d in items if doms.source_of(n) == "iad"}
    period = ""
    if since or (weeks is not None and weeks != ""):
        if iad_names:
            iad_dom = next(d for n, d in items if n in iad_names)
            floor, period, latest = _iad.period_floor(iad_dom, str(since or ""), weeks, today or _dt.date.today())
            notes.append("Период (%s) применён только к iad; в остальных источниках КЗ не отфильтрованы по времени."
                         % period if len(items) > len(iad_names) else "Период: %s." % period)
        else:
            notes.append("Период (since/weeks) относится только к iad; в выбранных источниках фильтра нет, он не применён.")
    if floor is None:
        res = _search.search(items, query, require_all=bool(all_words), synonyms=syn,
                             category=(category or "").strip().strip("/") or None, limit=limit)
    else:
        res = _search_with_floor(items, iad_names, floor, query, bool(all_words), syn,
                                 (category or "").strip().strip("/") or None, limit)
    hits = [_hit_dict(i, h, doms) for i, h in enumerate(res.hits, 1)]
    if fragments:                              # отрывки тела для ответа модели: у лучших КЗ, по термам запроса (движок не трогаем)
        for hd, h in zip(hits[:int(fragments)], res.hits):
            hd["fragments"] = _fragments.pick(h.card.body, res.user_terms, res.synonym_terms, query=query)
    out = {"confident": bool(res.hits) and bool(res.confident), "terms": list(res.user_terms),
           "synonym_terms": list(res.synonym_terms), "total": res.total, "shown": len(hits), "hits": hits,
           "present_files": present_files(x["open"] for x in hits),
           "searched": searched, "disabled_by_user": disabled}
    if period:
        out["period"] = period
    if disabled and not any("выключен пользователем" in n for n in notes):
        notes.append("Выключены пользователем: %s. Если ответа нет среди найденного, скажи человеку, что эти источники "
                     "выключены." % ", ".join(disabled))
    if notes:
        out["notes"] = notes
    return out


def _search_with_floor(items, iad_names, floor, query, require_all, syn, category, limit):
    """Поиск с фильтром периода по IAD: IAD ищется целиком и фильтруется по неделе, остальные – как обычно."""
    import time
    t0 = time.perf_counter()
    user = _search.query_terms(query)
    parts = []
    for owner, kb in items:
        if owner in iad_names:
            r = _search.search_one(owner, kb, query, require_all=require_all, synonyms=syn, category=category, limit=None)
            r.hits = [h for h in r.hits if _iad.passes(h.card.path, floor)]
            r.total = len(r.hits)
            r.confident = _search.confident(r.hits[0].index, r.hits[0], user, list(syn)) if r.hits else True
        else:
            r = _search.search_one(owner, kb, query, require_all=require_all, synonyms=syn, category=category, limit=limit)
        parts.append(r)
    hits = sorted((h for p in parts for h in p.hits), key=lambda h: (-h.score, h.card.title.casefold(), h.owner))[:limit]
    best = hits[0] if hits else None
    conf = bool(best) and all(p.confident for p in parts if any(best is h for h in p.hits))
    return _search.Result(hits, sum(p.total for p in parts), parts[0].user_terms if parts else [],
                          sorted({t for p in parts for t in p.synonym_terms}), conf, time.perf_counter() - t0,
                          [u for p in parts for u in p.updates])


def search_my_kb(doms: Domains, query: str, synonyms=(), category: str = "", all_words: bool = False, limit: int = 8,
                 scope=None, fragments: int = 0) -> dict:
    """Поиск только в личном домене (источник lbz)."""
    if not doms.personal:
        raise LbzError("Личный домен не задан → его указывает человек (--personal).")
    out = search_domains(doms, query, synonyms, "all", category, all_words, limit, sources=["lbz"], scope=scope,
                         fragments=fragments)
    out["domain"] = doms.personal
    return out


def _fold_name(text: str) -> str:
    import re
    return re.sub(r"[\s_\-.]+", " ", nfc(str(text or "")).casefold()).strip()


def resolve_domain(doms: Domains, name: str, scope=None):
    """Домен по нестрогому имени: точное, потом начало, часть имени, все слова имени, слова в названии домена.

    Один кандидат – он; несколько – ошибка со списком; ни одного – ошибка со списком доступных доменов."""
    sc = _scope_of(scope)
    key = _fold_name(name)
    if not key:
        raise LbzError("Не задан домен → передай имя домена (можно неточное): " + _domain_list(doms, sc))
    names = doms.names()
    folded = {n: _fold_name(n) for n in names}
    if key in ("iad", "иад") and doms.iad and any(doms.is_iad(n) for n in names):
        found = [n for n in names if doms.is_iad(n)]
    else:
        found = [n for n in names if folded[n] == key]
        if not found:
            found = [n for n in names if key in folded[n].split()]          # целое слово: «qa» → knowledge_base_qa
        if not found:
            found = [n for n in names if folded[n].startswith(key)]
        if not found:
            found = [n for n in names if key in folded[n]]
        if not found:
            words = key.split()
            found = [n for n in names if all(w in folded[n] for w in words)]
        if not found:
            words = key.split()
            for n in names:
                title, desc = doms.get(n).about()
                text = _fold_name("%s %s" % (title, desc))
                if all(w in text for w in words):
                    found.append(n)
    allowed = [n for n in found if sc.is_allowed(doms.source_of(n))]
    if found and not allowed:
        raise LbzError(_scope.disabled_message(sorted({doms.source_of(n) for n in found})))
    if len(allowed) == 1:
        return doms.get(allowed[0])
    if len(allowed) > 1:
        raise LbzError("Имени «%s» подходит несколько доменов: %s → повтори вызов с точным именем." % (name, ", ".join(allowed)))
    raise LbzError("Домена «%s» нет. Доступные домены: %s → повтори вызов с одним из этих имён." % (name, _domain_list(doms, sc)))


def _domain_list(doms: Domains, sc) -> str:
    parts, off = [], []
    for n in doms.names():
        if sc.is_allowed(doms.source_of(n)):
            title = doms.get(n).about()[0]
            parts.append("%s (%s)" % (n, title) if title and title != n else n)
        else:
            off.append(n)
    text = "; ".join(parts) or "нет"
    if off:
        text += ". Выключены пользователем (недоступны): " + ", ".join(off)
    return text


def search_domain(doms: Domains, domain: str, query: str, synonyms=(), category: str = "", all_words: bool = False,
                  limit: int = 8, since: str = "", weeks=None, scope=None, fragments: int = 0) -> dict:
    """Поиск в одном домене по нестрогому имени. since и weeks действуют только для домена IAD."""
    d = resolve_domain(doms, domain, scope)
    out = search_domains(doms, query, synonyms, d.name, category, all_words, limit, since=since, weeks=weeks, scope=scope,
                         fragments=fragments)
    out["domain"] = d.name
    if _fold_name(domain) != _fold_name(d.name):
        out.setdefault("notes", []).append("Имя «%s» понято как домен «%s»." % (domain, d.name))
    return out


def search_all(doms: Domains, query: str, synonyms=(), category: str = "", all_words: bool = False, limit: int = 4,
               since: str = "", weeks=None, scope=None, fragments: int = 0) -> dict:
    """Поиск по всем разрешённым источникам: отдельный блок результатов на каждый источник (lbz, iad, domains)."""
    sc = _scope_of(scope)
    if not sc.enabled:
        raise LbzError(_scope.disabled_message(list(_scope.SOURCES)))
    by = doms.by_source()
    blocks, notes, n = [], [], 0
    period_used = False
    for s in sc.enabled:
        ds = by[s]
        if not ds:
            notes.append("%s: домена нет в папке доменов." % s if s != "lbz" or doms.personal else "lbz: личный домен не задан.")
            continue
        use_period = s == "iad" and bool(since or (weeks is not None and weeks != ""))
        period_used = period_used or use_period
        r = search_domains(doms, query, synonyms, "all", category, all_words, limit, sources=[s],
                           since=since if use_period else "", weeks=weeks if use_period else None, scope=scope,
                           fragments=fragments)
        for h in r["hits"]:
            n += 1
            h["n"] = n
        block = {"source": s, "title": _scope.SOURCE_TITLES[s], "domains": [d.name for d in ds],
                 "confident": r["confident"], "total": r["total"], "hits": r["hits"]}
        if r.get("period"):
            block["period"] = r["period"]
        if not r["hits"]:
            block["note"] = "Совпадений нет."
        blocks.append(block)
    if (since or (weeks is not None and weeks != "")) and not period_used:
        notes.append("Период (since/weeks) относится только к iad; он выключен или домена нет, фильтр не применён.")
    elif period_used and len(blocks) > 1:
        notes.append("Период применён только к блоку iad; в остальных блоках КЗ не отфильтрованы по времени.")
    disabled = list(sc.disabled)
    if disabled:
        notes.append("Выключены пользователем: %s. Если ответа нет среди найденного, скажи человеку, что эти источники выключены."
                     % ", ".join(disabled))
    # present: лучшие КЗ по кругу из блоков, чтобы в выдачу попали все источники, не больше PRESENT_MAX
    queues = [[h["open"] for h in b["hits"]] for b in blocks]
    ordered = []
    for i in range(max((len(q) for q in queues), default=0)):
        ordered += [q[i] for q in queues if i < len(q)]
    out = {"confident": any(b["confident"] and b["hits"] for b in blocks), "blocks": blocks,
           "present_files": present_files(ordered), "disabled_by_user": disabled}
    if notes:
        out["notes"] = notes
    return out


ANSWER_RULE = ("Ответь на вопрос человека своими словами по fragments (это отрывки из КЗ); не заменяй ответ списком названий. "
               "Не хватает фактов – вызови read_card для 1–2 самых подходящих КЗ. Затем вызови present: по одной карточке на каждую КЗ, "
               "на которую опирался (поле open, не больше 8), и назови их в тексте как `путь` в обратных кавычках. "
               "confident=false – скажи «Уверенного ответа нет» и покажи ближайшие КЗ.")
NO_HITS_RULE = ("Совпадений нет. Так и скажи человеку, ответ не выдумывай, веб-поиска здесь нет; предложи другие слова или другой источник.")


def _pruned_hit(h: dict, with_fragments: bool, single_domain: bool) -> dict:
    """КЗ в выдаче для модели: название, отрывки (у лучших), путь для read_card и open для present. Остальное модели не нужно."""
    out = {"n": h["n"], "title": h["title"]}
    if not single_domain:
        out["domain"] = h["domain"]
    for k in ("week", "post_date", "decision"):
        if k in h:
            out[k] = h[k]
    if with_fragments and h.get("fragments"):
        out["fragments"] = h["fragments"]
    elif with_fragments and h.get("snippet"):
        out["snippet"] = h["snippet"]                       # у КЗ нет подходящих абзацев: хотя бы короткий фрагмент
    out["path"] = h["path"]
    out["open"] = h["open"]
    return out


def model_view(res: dict) -> dict:
    """Результат поиска в виде для модели: отрывки у лучших КЗ, без общего числа найденного (слабая модель повторяет его вместо ответа),
    без дублирующих списков; заканчивается прямым указанием, что делать дальше."""
    out = {"confident": res["confident"]}
    if "domain" in res:
        out["domain"] = res["domain"]
    if "blocks" in res:
        queues = [[h for h in b["hits"]] for b in res["blocks"]]
        keep, order = set(), []
        for i in range(max((len(q) for q in queues), default=0)):
            order += [q[i]["n"] for q in queues if i < len(q)]
        keep = set(order[:_fragments.TOP_HITS])
        blocks = []
        for b in res["blocks"]:
            nb = {"source": b["source"], "title": b["title"], "domains": b["domains"], "confident": b["confident"],
                  "hits": [_pruned_hit(h, h["n"] in keep, False) for h in b["hits"]]}
            for k in ("period", "note"):
                if b.get(k):
                    nb[k] = b[k]
            blocks.append(nb)
        out["blocks"] = blocks
        any_hits = any(b["hits"] for b in res["blocks"])
    else:
        out["hits"] = [_pruned_hit(h, i < _fragments.TOP_HITS, True) for i, h in enumerate(res["hits"])]
        any_hits = bool(res["hits"])
        if res.get("period"):
            out["period"] = res["period"]
        if res.get("searched"):
            out["searched"] = res["searched"]
    out["disabled_by_user"] = res.get("disabled_by_user", [])
    if res.get("notes"):
        out["notes"] = res["notes"]
    out["instruction"] = ANSWER_RULE if any_hits else NO_HITS_RULE
    return out


DEFAULT_FULL_CHARS = 20000
MAX_READ_CHARS = 50000


def read_card(doms: Domains, domain: str, path: str, full: bool = False, max_chars=None, offset=0, scope=None) -> str:
    """Текст КЗ. IAD: по умолчанию без «Содержимого ссылок»; full=true добавляет его, читать можно по частям
    (max_chars, offset). Для остальных доменов max_chars и offset тоже работают, по умолчанию – весь текст."""
    from .domain import rel_posix, safe_join
    d = doms.get(domain)
    _need_enabled(doms, scope, d.name)
    rel = rel_posix(path)
    parts = rel.split("/")
    if len(parts) < 2 or not rel.lower().endswith(".md") or d.is_service(rel) or any(p.startswith(".") for p in parts):
        raise LbzError("«%s» – не КЗ → укажите путь вида «категория/название.md» из search или tree." % path)
    p = safe_join(d.root, rel)
    if not p.is_file():
        raise LbzError("КЗ «%s» в домене «%s» не найдена → проверьте путь через search или tree." % (rel, d.name))
    card = d.read_card(nfc(rel))
    if card.error:
        raise LbzError("КЗ «%s» не в UTF-8 → пересохраните её в UTF-8." % rel)
    try:
        offset = int(offset or 0)
        mc = None if max_chars in (None, "") else int(max_chars)
    except (TypeError, ValueError):
        raise LbzError("max_chars и offset должны быть числами.") from None
    if offset < 0 or (mc is not None and mc < 1):
        raise LbzError("offset должен быть ≥ 0, max_chars ≥ 1.")
    is_iad = isinstance(card, _iad.IadCard)
    note = ""
    if is_iad:
        if full:
            text = card.text
            if mc is None:
                mc = DEFAULT_FULL_CHARS
        else:
            text = _brief_text(card)
            if card.links_chars:
                note = ("[Раздел «Содержимое ссылок» (%d симв.) не показан. Целиком: read_card с full=true, читать по частям: "
                        "max_chars и offset.]" % card.links_chars)
    else:
        text = card.text
    if mc is not None:
        mc = min(mc, MAX_READ_CHARS)
    total = len(text)
    if offset >= total and total:
        raise LbzError("offset %d за концом текста (%d символов) → начните с 0 или меньше." % (offset, total))
    end = total if mc is None else min(total, offset + mc)
    chunk = text[offset:end]
    if end < total or offset:
        chunk += "\n[Показаны символы %d–%d из %d.%s]" % (offset, end, total,
                                                           " Продолжение: offset=%d." % end if end < total else "")
    if note and end >= total:
        chunk += "\n" + note
    return chunk


def _brief_text(card) -> str:
    """Весь текст КЗ IAD (с шапкой), но без раздела «Содержимое ссылок»."""
    m = _iad._LINKS_RE.search(card.text)
    if not m:
        return card.text
    nxt = _iad._H2_RE.search(card.text, m.end())
    return card.text[:m.start()] + (card.text[nxt.start():] if nxt else "")


def recent(doms: Domains, weeks=1, category: str = "", decision: str = "", limit: int = 50, scope=None, today=None) -> dict:
    """КЗ IAD за последние N недель без запроса: название, неделя, дата поста, решение команды, категория, путь."""
    sc = _scope_of(scope)
    if not sc.is_allowed("iad"):
        raise LbzError(_scope.disabled_message(["iad"]))
    d = doms.iad_domain()
    floor, period, latest = _iad.period_floor(d, "", 1 if weeks in (None, "") else weeks, today or _dt.date.today())
    try:
        limit = max(1, min(int(limit), 100))
    except (TypeError, ValueError):
        raise LbzError("limit должен быть числом от 1 до 100.") from None
    cat = (category or "").strip().strip("/")
    want = (decision or "").strip().casefold()
    rows, decisions = [], set()
    for path in d.card_paths():
        if not _iad.passes(path, floor):
            continue
        folder = path.rpartition("/")[0]
        if cat and not (folder == cat or folder.startswith(cat + "/")):
            continue
        c = d.read_card(path)
        if c.error:
            continue
        decisions.add(c.decision)
        if want and c.decision.casefold() != want:
            continue
        rows.append(c)
    rows.sort(key=lambda c: (c.week or (0, 0), _iad.post_date_iso(c.post_date), c.title.casefold()), reverse=True)
    shown = rows[:limit]
    return {"domain": d.name, "period": period, "latest": _iad.week_label(latest) if latest else "", "total": len(rows),
            "shown": len(shown), "decisions": sorted(x for x in decisions if x),
            "items": [{"title": c.title, "week": c.week_text, "post_date": c.post_date, "decision": c.decision,
                       "category": c.category, "path": c.path, "open": open_path(doms, d.name, c.path)} for c in shown]}


def render_recent(rep: dict) -> str:
    lines = ["IAD (%s). Период: %s. Найдено КЗ: %d, показано: %d." % (rep["domain"], rep["period"] or "—", rep["total"],
                                                                      rep["shown"])]
    for i, r in enumerate(rep["items"], 1):
        lines.append("%d. [%s · пост %s · решение: %s] %s — %s — %s — файл: %s" % (
            i, r["week"], r["post_date"] or "—", r["decision"] or "—", r["title"], r["category"], r["path"], r["open"]))
    if not rep["items"]:
        lines.append("За этот период КЗ нет. Решения команды в базе: %s." % (", ".join(rep["decisions"]) or "—"))
    else:
        import json
        lines.append("Файлы (для present, до %d, самые свежие первыми): %s" % (
            PRESENT_MAX, json.dumps(present_files(r["open"] for r in rep["items"]), ensure_ascii=False)))
    return "\n".join(lines)


def default_attachments_dir() -> str:
    """Папка вложений чата dsh: $DSH_HOME/attachments, если переменная задана и папка есть; иначе пусто (вложения чата не читаются)."""
    import os
    home = os.environ.get("DSH_HOME")
    if home:
        p = os.path.join(os.path.expanduser(home), "attachments")
        if os.path.isdir(p):
            return p
    return ""


def domain_label(name: str, is_iad: bool = False, title: str = "") -> str:
    """Имя домена для описания инструмента с человекочитаемыми вариантами: «ai_club (ai club, AI Club)»."""
    import re
    if is_iad:
        return "IAD"
    short = re.sub(r"^(knowledge[_-]base|kb)[_-]", "", nfc(name), flags=re.I) or nfc(name)
    parts = [p for p in re.split(r"[_\-\s]+", short) if p]
    variants = []
    if len(parts) > 1:
        variants.append(" ".join(p.lower() for p in parts))
        variants.append(" ".join(p.upper() if len(p) <= 2 else p.capitalize() for p in parts))
    if title and len(title) <= 40:
        variants.append(title)
    seen, out = {short}, []
    for v in variants:
        if v not in seen:                       # «ai club» и «AI Club» – разные написания, оба полезны модели
            seen.add(v)
            out.append(v)
    return short + (" (%s)" % ", ".join(out) if out else "")


def domain_hints(doms: Domains, limit: int = 30) -> list:
    """Подписи доменов для search_domain: все, кроме личного (для него search_my_kb)."""
    out = []
    for n in doms.names():
        if doms.is_personal(n):
            continue
        try:
            title = doms.get(n).about()[0]
        except Exception:                      # noqa: BLE001
            title = ""
        out.append(domain_label(n, doms.is_iad(n), "" if title == n else title))
    if len(out) > limit:
        out = out[:limit] + ["ещё %d (список: domains)" % (len(out) - limit)]
    return out


def make_cleaner(llm):
    """mailclean.Cleaner по настройке (словарь из llm.config_from_args, либо готовый Cleaner) или None."""
    from . import llm as llm_mod, mailclean
    if not llm:
        return None
    if isinstance(llm, mailclean.Cleaner):
        return llm
    client = llm.get("client") or llm_mod.LlmClient(llm["url"], llm["model"], llm.get("timeout", llm_mod.DEFAULT_TIMEOUT))
    return mailclean.Cleaner(client, llm.get("max_block", mailclean.MAX_BLOCK), llm.get("max_share", mailclean.MAX_SHARE), llm.get("budget", 0))


def import_mail(doms: Domains, keep_history: bool = True, dry_run: bool = False, scope=None, reader=None, tz: str = "",
                files=None, include_inbox=None, attachments_dir: str = "", encoding: str = "", reimport: bool = False, force: bool = False,
                llm=None, clean=None, show_removed: bool = False) -> str:
    """Импорт писем .msg в КЗ категории «Письма». Источники: «Входящие письма» личного домена и/или files (вложения чата dsh или имена
    из «Входящие письма»). Возвращает текст отчёта. От git не зависит.
    keep_history (по умолчанию да): цитата прошлой переписки остаётся разделом КЗ. llm – настройка модели для очистки мусора рассылок (None – очистки нет);
    clean: None – очищать, если модель задана; False – не очищать; True без модели – письма без очистки и пометка в отчёте."""
    from . import mail
    need_lbz(doms, scope)
    if isinstance(files, str):
        files = [files]
    domain = doms.personal_domain()
    cleaner = make_cleaner(llm) if clean is not False else None
    missing = bool(clean) and cleaner is None
    if reimport:
        rep = mail.reimport_cards(domain, dry_run, force, reader=reader, tz=tz or mail.DEFAULT_TZ, files=files, attachments_dir=attachments_dir or "",
                                  encoding=encoding or mail.DEFAULT_ENCODING, keep_history=keep_history, cleaner=cleaner, show_removed=show_removed)
        if missing:
            rep["notes"].append("очистка не выполнена: модель не настроена (запустите с --llm-url и --llm-model)")
        return mail.render_reimport(rep)
    report = mail.import_inbox(domain, keep_history, dry_run, reader=reader, tz=tz or mail.DEFAULT_TZ, files=files,
                               include_inbox=include_inbox, attachments_dir=attachments_dir or "",
                               encoding=encoding or mail.DEFAULT_ENCODING, cleaner=cleaner, show_removed=show_removed)
    if missing:
        report["notes"].append("очистка не выполнена: модель не настроена (запустите с --llm-url и --llm-model)")
    for c in report["created"]:
        c["open"] = open_path(doms, domain.name, c["path"])
    return mail.render_report(report)


def changes_report(doms: Domains, scope=None) -> dict:
    """Изменения личного домена с последней опубликованной версии + проверка."""
    need_lbz(doms, scope)
    d = doms.personal_domain()
    try:
        cs = d.changes()
    except LbzError as e:
        if "Permission denied" not in str(e):
            raise
        # chmod на КЗ или папке: git не может прочитать файл. Показываем причину и предупреждения check().
        _, warns = d.check(None)
        return {"domain": d.name, "publish": publish_command(doms), "items": [], "withdrawn": [],
                "errors": ["Изменения не посчитаны: git не может прочитать файл → верните права (см. предупреждения ниже)."],
                "warnings": ["%s: %s" % w for w in warns]}
    errors, warns = d.check(cs.paths)
    return {"domain": d.name, "publish": publish_command(doms), "items": cs.lines(), "errors": ["%s: %s" % e for e in errors],
            "warnings": ["%s: %s" % w for w in warns], "withdrawn": [c.title for c in cs.items if c.kind == "withdrawn"]}


def render_changes(rep: dict) -> str:
    lines = ["Личный домен «%s»." % rep["domain"]]
    if rep["items"]:
        lines.append("Изменения с последней опубликованной версии (%d):" % len(rep["items"]))
        lines += ["- " + x for x in rep["items"]]
    else:
        lines.append("Неопубликованных изменений нет.")
    if rep["errors"]:
        lines.append("Ошибки (остановят публикацию):")
        lines += ["- " + x for x in rep["errors"]]
    if rep["warnings"]:
        lines.append("Предупреждения:")
        lines += ["- " + x for x in rep["warnings"]]
    if rep["items"]:
        lines.append("Публикует человек, не агент. Команда: " + rep["publish"])
    return "\n".join(lines)
