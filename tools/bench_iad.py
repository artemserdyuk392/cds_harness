#!/usr/bin/env python3
"""Замер поиска по IAD: что индексировать – всё тело (с «Содержимым ссылок») или тело без него.

    python3 tools/bench_iad.py <папка домена IAD> --questions <свой_файл.csv>

Набор вопросов в репозиторий не входит (он описывает реальную базу): CSV с разделителем «;», первая строка – заголовок «ключ;вопрос;слова», дальше по строке на вопрос: ожидаемая КЗ (ключ «ГГГГ-Wнн-номер»), вопрос, короткий набор ключевых слов. Считаются hit@1,
hit@5 и MRR (место ожидаемой КЗ в выдаче, лимит 20): ask по вопросу, ask по ключевым словам, find (все слова) по ключевым
словам (длинный вопрос в find почти ничего не находит: нужны все слова сразу). Содержимого КЗ тут нет: тесты не хранят данных IAD.
"""

from __future__ import annotations

import argparse
import csv
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True

from lbz import iad, search                      # noqa: E402


def load_questions(path: Path) -> list:
    with open(str(path), encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f, delimiter=";"))
    return [(r[0].strip(), r[1].strip(), r[2].strip() if len(r) > 2 else r[1].strip()) for r in rows[1:]
            if len(r) >= 2 and r[0].strip()]


def evaluate(domain_dir: Path, questions: list, index_links: bool, require_all: bool, use_words: bool = False):
    dom = iad.IadDomain(domain_dir, "iad", index_links=index_links)
    search.drop(dom)
    t0 = time.perf_counter()
    search.index_for(dom)
    build = time.perf_counter() - t0
    ranks = []
    for key, q, words in questions:
        q = words if use_words else q
        res = search.search_one("iad", dom, q, require_all=require_all, limit=20)
        rank = next((i for i, h in enumerate(res.hits, 1) if h.card.path.rpartition("/")[2].startswith(key + "_")), 0)
        ranks.append(rank)
    n = len(ranks)
    return {"hit1": sum(1 for r in ranks if r == 1) / n, "hit5": sum(1 for r in ranks if 0 < r <= 5) / n,
            "mrr": sum(1 / r for r in ranks if r) / n, "found": sum(1 for r in ranks if r), "ranks": ranks,
            "build": build}


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("domain")
    p.add_argument("--questions", required=True, help="CSV «ключ;вопрос;слова» (в репозитории его нет)")
    p.add_argument("-v", action="store_true", help="показать места ожидаемых КЗ")
    a = p.parse_args()
    qs = load_questions(Path(a.questions))
    print("Вопросов: %d" % len(qs))
    for require_all, use_words, mode in ((False, False, "ask: вопрос"), (False, True, "ask: ключевые слова"),
                                         (True, True, "find: ключевые слова")):
        for links, name in ((False, "без «Содержимого ссылок»"), (True, "всё тело")):
            r = evaluate(Path(a.domain), qs, links, require_all, use_words)
            print("%-22s | %-26s | hit@1 %.3f | hit@5 %.3f | MRR %.3f | найдено %2d/%d | индекс %.2f с" % (
                mode, name, r["hit1"], r["hit5"], r["mrr"], r["found"], len(qs), r["build"]))
            if a.v:
                print("   места:", r["ranks"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
