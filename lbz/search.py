"""Поиск по КЗ: BM25 по настоящему инвертированному индексу (терм → документы).

Один движок на всё: ``km.find``, ``km.ask``, ``km.eval``.

Нормализация (регистр, ё = е, стемминг русского и английского, аббревиатуры), стоп-слова в файле ``stopwords.txt``,
веса полей, IDF по домену, синонимы с весом 0,5 и отсечкой по доле документов, бонус за близость слов, порог
уверенности. Индекс «терм → документы» живёт в памяти ядра и обновляется только по изменённым файлам.
Поля: название, категория (путь папки), содержание.

Индекс строится при первом поиске по домену; при каждом поиске (и после получения, обновления, сохранения)
проверяются размер и время изменения файлов, перечитываются только новые и изменённые.
"""

from __future__ import annotations

import math
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

# Веса полей: название ×3, путь и категория ×1,5, содержание ×1.
FIELD_W = {"title": 3.0, "category": 1.5, "text": 1.0}
FIELDS = tuple(FIELD_W)
K1, B = 1.2, 0.75
SNIPPET = 90
SYNONYM_WEIGHT = 0.5
SYNONYM_MAX_SHARE = 0.3          # синоним, который есть больше чем в 30 % документов, отбрасывается
CONFIDENT_SHARE = 0.5            # значимое слово вопроса: есть меньше чем в половине документов
CONFIDENT_MIN_DOCS = 20          # в маленьком домене все слова вопроса значимы: доля документов ничего не говорит
PROXIMITY_WINDOW = 6
PROXIMITY_BONUS = 1.15
RERANK_POOL = 60                 # у скольких лучших по BM25 считается бонус за близость слов

STOPWORDS_FILE = Path(__file__).resolve().parent / "stopwords.txt"
_TOKEN = re.compile(r"[0-9A-Za-zА-Яа-яЁё]+")
_LATIN = re.compile(r"[a-z0-9]+")
# Окончания русских слов — от длинных к коротким; основа не короче 4 букв.
_RU_ENDINGS = sorted("""иями ями ами иях ах ях ого его ому ему ыми ими ией ией иям ость ости остью ение ения ений
ению ением ениям ениях ование ования ировать ировал ует уют ает яет ают ешь ете ала али ило ный ная ное ные ных ным
ной ную ний ний ей ий ый ой ая яя ое ее ие ые ых их ым им ам ям ом ем ов ев ию ия ии ью а я о е и ы у ю ь й""".split(),
                     key=len, reverse=True)


def norm(text: str) -> str:
    return (text or "").lower().replace("ё", "е")


def load_stopwords(path: Path = STOPWORDS_FILE) -> set[str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    return {norm(l.strip()) for l in lines if l.strip() and not l.lstrip().startswith("#")}


STOP = load_stopwords()


def stem(word: str) -> str:
    """Основа слова: у английских – без ing, ed, s; у русских – без окончания (основа не короче 4 букв)."""
    if word.isdigit():
        return word
    if _LATIN.fullmatch(word):
        if word.endswith("s") and not word.endswith("ss") and len(word) - 1 >= 4:      # prompts → prompt
            word = word[:-1]
        for suffix in ("ing", "ed"):
            if word.endswith(suffix) and len(word) - len(suffix) >= 4:
                return word[:-len(suffix)]
        return word
    for ending in _RU_ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            return word[:-len(ending)]
    return word


def tokenize(text: str, query: bool = False) -> list[tuple[str, int, int]]:
    """[(терм, начало, конец)]. Стоп-слова – прочь. Двухбуквенные слова остаются в тексте; в запросе – только
    аббревиатуры, набранные заглавными (ИИ, ДС, ML)."""
    out = []
    for m in _TOKEN.finditer(text or ""):
        raw = m.group()
        w = norm(raw)
        if w in STOP:
            continue
        if len(w) < 3:
            if len(w) < 2 or (query and not raw.isupper()):
                continue
            term = w
        else:
            term = stem(w)
        if term in STOP:
            continue
        out.append((term, m.start(), m.end()))
    return out


def query_terms(text: str) -> list[str]:
    return list(dict.fromkeys(t for t, _, _ in tokenize(text, query=True)))


def words(text: str) -> list[str]:
    """Слова текста в нижнем регистре без ё (без основ и стоп-слов)."""
    return [norm(m.group()) for m in _TOKEN.finditer(text or "")]


# ======================================================================
# Индекс
# ======================================================================
@dataclass
class Doc:
    card: object                       # kb.Card
    sig: tuple[int, int]               # (время изменения в нс, размер): по нему видно, что файл менялся
    dl: float                          # взвешенная длина: Σ вес поля × число термов поля
    terms: tuple[str, ...]


@dataclass
class Update:
    """Что сделало обновление индекса: тесты и замеры проверяют, что читались только изменённые файлы."""
    added: int = 0
    changed: int = 0
    removed: int = 0
    read: int = 0
    seconds: float = 0.0

    @property
    def touched(self) -> int:
        return self.added + self.changed + self.removed


class Index:
    """Инвертированный индекс одного домена : терм → {путь: (тф в названии, в категории, в содержании)}."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.docs: dict[str, Doc] = {}
        self.unreadable: dict[str, tuple[int, int]] = {}      # файлы не в UTF-8: помним версию, но не ищем
        self.postings: dict[str, dict[str, tuple[int, int, int]]] = {}
        self.total_dl = 0.0
        self.last = Update()

    # --- состав ---------------------------------------------------------------
    @property
    def n(self) -> int:
        return len(self.docs)

    @property
    def avgdl(self) -> float:
        return (self.total_dl / len(self.docs)) if self.docs else 1.0

    def df(self, term: str) -> int:
        return len(self.postings.get(term, ()))

    def _remove(self, path: str) -> None:
        self.unreadable.pop(path, None)
        doc = self.docs.pop(path, None)
        if doc is None:
            return
        self.total_dl -= doc.dl
        for t in doc.terms:
            plist = self.postings.get(t)
            if plist is not None:
                plist.pop(path, None)
                if not plist:
                    del self.postings[t]

    def _add(self, card, sig: tuple[int, int]) -> None:
        tf = {f: Counter(t for t, _, _ in tokenize(text)) for f, text in (
            ("title", card.title), ("category", card.category.replace("/", " ").replace("_", " ").replace("-", " ")),
            ("text", card.body))}
        lens = {f: sum(c.values()) for f, c in tf.items()}
        terms = set().union(*tf.values())
        for t in terms:
            self.postings.setdefault(t, {})[card.path] = (tf["title"][t], tf["category"][t], tf["text"][t])
        dl = sum(FIELD_W[f] * n for f, n in lens.items())
        self.docs[card.path] = Doc(card, sig, dl, tuple(terms))
        self.total_dl += dl

    def refresh(self, kb) -> Update:
        """Привести индекс в соответствие с папкой: перечитать только новые и изменённые файлы."""
        t0 = time.perf_counter()
        up = Update()
        seen: set[str] = set()
        for path in kb.card_paths():
            seen.add(path)
            try:
                st = (self.root / path).stat()
            except OSError:
                continue
            sig = (st.st_mtime_ns, st.st_size)
            old = self.docs.get(path)
            if (old is not None and old.sig == sig) or self.unreadable.get(path) == sig:
                continue
            card = kb.read_card(path)
            up.read += 1
            if old is not None or path in self.unreadable:
                self._remove(path)
                up.changed += 1
            else:
                up.added += 1
            if card.error:
                self.unreadable[path] = sig
            else:
                self._add(card, sig)
        for path in [p for p in (*self.docs, *self.unreadable) if p not in seen]:
            self._remove(path)
            up.removed += 1
        up.seconds = time.perf_counter() - t0
        self.last = up
        return up


_INDEXES: dict[str, Index] = {}


def index_for(kb, refresh: bool = True) -> Index:
    """Индекс папки: при первом обращении строится, дальше живёт в памяти ядра."""
    key = str(Path(kb.root).resolve())
    idx = _INDEXES.get(key)
    if idx is None:
        idx = _INDEXES[key] = Index(kb.root)
        refresh = True
    if refresh:
        idx.refresh(kb)
    return idx


def update_if_built(kb) -> Update | None:
    """После получения, обновления и сохранения: если индекс уже есть – обновить его по изменённым файлам."""
    idx = _INDEXES.get(str(Path(kb.root).resolve()))
    return idx.refresh(kb) if idx is not None else None


def drop(kb) -> None:
    _INDEXES.pop(str(Path(kb.root).resolve()), None)


# ======================================================================
# Поиск
# ======================================================================
@dataclass
class Hit:
    owner: str                  # домен, в котором найдена КЗ
    card: object                # kb.Card
    score: float
    matched: dict[str, list[str]] = field(default_factory=dict)      # поле → найденные термы
    snippet: str = ""
    terms: frozenset = frozenset()                                    # какие термы запроса есть в документе
    index: Index | None = None


@dataclass
class Result:
    hits: list[Hit]
    total: int                              # сколько всего нашлось (hits — только первые limit)
    user_terms: list[str]
    synonym_terms: list[str]
    confident: bool = True
    seconds: float = 0.0
    updates: list[Update] = field(default_factory=list)

    def __iter__(self):
        return iter(self.hits)

    def __len__(self) -> int:
        return len(self.hits)

    def __getitem__(self, i):
        return self.hits[i]

    def __bool__(self) -> bool:
        return bool(self.hits)


def idf(idx: Index, term: str) -> float:
    # Термы из половины документов и чаще почти ничего не весят: «данн» в домене о данных не тащит всё подряд.
    df = idx.df(term)
    return max(0.01, math.log((idx.n - df + 0.5) / (df + 0.5))) if df else 0.0


def _query_weights(idx: Index, user: list[str], synonyms) -> dict[str, float]:
    qterms = {t: 1.0 for t in user}
    # Синоним-мостик (у слова пользователя нет совпадений в домене) по частоте не отсекаем: «коммьюнити» → «сообщество».
    bridge = any(idx.df(t) == 0 for t in user)
    for t in query_terms(" ".join(synonyms or [])):
        if t not in qterms and idx.n and (bridge or idx.df(t) < SYNONYM_MAX_SHARE * idx.n):
            qterms[t] = SYNONYM_WEIGHT
    return qterms


def _proximity(body_tokens: list[tuple[str, int, int]], qterms) -> float:
    """Бонус, если разные термы запроса стоят в тексте рядом."""
    pos = [(i, t) for i, (t, _, _) in enumerate(body_tokens) if t in qterms]
    for (i, a), (j, b) in zip(pos, pos[1:]):
        if a != b and j - i <= PROXIMITY_WINDOW:
            return PROXIMITY_BONUS
    return 1.0


def make_snippet(body: str, body_tokens, qterms, width: int = SNIPPET) -> str:
    """Фрагмент вокруг самого плотного места с совпадениями."""
    hits = [(s, qterms[t]) for t, s, _ in body_tokens if t in qterms]
    flat_len = len(body)
    if not hits:
        a, b = 0, min(flat_len, width * 2)
    else:
        size = width * 2
        best = max(hits, key=lambda h: (sum(w for s, w in hits if h[0] - size // 4 <= s < h[0] - size // 4 + size), -h[0]))
        a = max(0, best[0] - size // 4)
        b = min(flat_len, a + size)
    text = re.sub(r"(^|\n)#+[ \t]*", r"\1", body[a:b])
    text = re.sub(r"\s+", " ", text).strip()
    return ("…" if a > 0 else "") + text + ("…" if b < flat_len else "")


def _in_category(card, category: str) -> bool:
    return not category or card.category == category or card.category.startswith(category + "/")


def _score(idx: Index, qterms: dict[str, float], user: list[str], require_all: bool, category: str):
    """{путь: (балл, найденные термы)} – только по спискам документов нужных термов."""
    lists = {t: idx.postings[t] for t in qterms if t in idx.postings}
    if not lists:
        return {}
    if require_all:
        if any(t not in lists for t in user):
            return {}
        first = min((lists[t] for t in user), key=len)
        candidates = [p for p in first if all(p in lists[t] for t in user)]
    else:
        candidates = set()
        for plist in lists.values():
            candidates.update(plist)
    avgdl = idx.avgdl
    weights = {t: qterms[t] * idf(idx, t) for t in lists}
    out = {}
    for path in candidates:
        doc = idx.docs[path]
        if not _in_category(doc.card, category):
            continue
        norm_len = K1 * (1 - B + B * doc.dl / avgdl)
        score, found = 0.0, set()
        for t, plist in lists.items():
            tfs = plist.get(path)
            if tfs is None:
                continue
            tf = FIELD_W["title"] * tfs[0] + FIELD_W["category"] * tfs[1] + FIELD_W["text"] * tfs[2]
            score += weights[t] * tf * (K1 + 1) / (tf + norm_len)
            found.add(t)
        out[path] = (score, found)
    return out


def _matched_fields(idx: Index, path: str, found: set[str]) -> dict[str, list[str]]:
    matched: dict[str, list[str]] = {}
    for t in sorted(found):
        tfs = idx.postings[t][path]
        for f, n in zip(FIELDS, tfs):
            if n:
                matched.setdefault(f, []).append(t)
    return matched


def confident(idx: Index, hit: Hit, user: list[str], synonyms: list[str]) -> bool:
    """Уверенно, если в лучшем документе есть хотя бы половина значимых слов вопроса (синоним засчитывается)."""
    significant = user
    if idx.n >= CONFIDENT_MIN_DOCS:
        significant = [t for t in user if idx.df(t) < CONFIDENT_SHARE * idx.n] or user
    found = set(hit.terms)
    if not significant:
        return bool(found)
    covered = len(set(significant) & found) + len((set(query_terms(" ".join(synonyms))) - set(user)) & found)
    return min(covered, len(significant)) * 2 >= len(significant)


def search_one(owner: str, kb, query: str, *, require_all: bool = True, synonyms=(), category: str | None = None,
               limit: int | None = None, refresh: bool = True) -> Result:
    """Поиск в одной папке (домен). require_all – все слова запроса в одной КЗ (find);
    иначе – любое слово, ранжирование по BM25 (ask). synonyms – слова с весом 0,5."""
    t0 = time.perf_counter()
    user = query_terms(query)
    idx = index_for(kb, refresh=refresh)
    up = [idx.last]
    if not user and not synonyms:
        return Result([], 0, user, [], seconds=time.perf_counter() - t0, updates=up)
    qterms = _query_weights(idx, user, synonyms)
    syn_terms = [t for t, w in qterms.items() if w < 1.0]
    scored = _score(idx, qterms, user, require_all and bool(user), (category or "").strip("/"))
    ranked = sorted(scored.items(), key=lambda kv: (-kv[1][0], idx.docs[kv[0]].card.title.casefold(), kv[0]))
    total = len(ranked)
    pool = ranked[:max(RERANK_POOL, (limit or 0) * 3)]
    boosted = []
    for path, (score, found) in pool:
        card = idx.docs[path].card
        toks = tokenize(card.body)
        boosted.append((score * _proximity(toks, qterms), path, found, toks))
    boosted.sort(key=lambda x: (-x[0], idx.docs[x[1]].card.title.casefold(), x[1]))
    tail = [(s, p, f, None) for p, (s, f) in ranked[len(pool):]]
    hits: list[Hit] = []
    for score, path, found, toks in (boosted + tail)[:limit] if limit else (boosted + tail):
        card = idx.docs[path].card
        toks = toks if toks is not None else tokenize(card.body)
        hits.append(Hit(owner, card, score, _matched_fields(idx, path, found), make_snippet(card.body, toks, qterms),
                        frozenset(found), idx))
    res = Result(hits, total, [t for t in user if t in qterms], syn_terms, seconds=0.0, updates=up)
    if hits:
        res.confident = confident(idx, hits[0], user, list(synonyms))
    res.seconds = time.perf_counter() - t0
    return res


def search(items, query: str, *, require_all: bool = True, synonyms=(), category: str | None = None,
           limit: int | None = None) -> Result:
    """items – пары (домен, KB). Результаты доменов объединяются по баллу (IDF считается по каждому домену)."""
    t0 = time.perf_counter()
    parts = [search_one(owner, kb, query, require_all=require_all, synonyms=synonyms, category=category, limit=limit)
             for owner, kb in items]
    if len(parts) == 1:
        res = parts[0]
        res.seconds = time.perf_counter() - t0
        return res
    hits = sorted((h for p in parts for h in p.hits), key=lambda h: (-h.score, h.card.title.casefold(), h.owner))
    if limit:
        hits = hits[:limit]
    best = hits[0] if hits else None
    conf = bool(best) and all(p.confident for p in parts if any(best is h for h in p.hits))
    return Result(hits, sum(p.total for p in parts), parts[0].user_terms if parts else [],
                  sorted({t for p in parts for t in p.synonym_terms}), conf, time.perf_counter() - t0,
                  [u for p in parts for u in p.updates])
