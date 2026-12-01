"""Сверка с тетрадкой: выдача lbz и km.search совпадает. Нужен MVP_KM с собранным демо и pyyaml/requests.

    LBZ_MVP_KM=/путь/к/MVP_KM  <python с pyyaml и requests> -m unittest discover -s tests

Без LBZ_MVP_KM тесты пропускаются: в контуре тетрадки может не быть.
"""

from __future__ import annotations

import csv
import os
import sys
import unittest
from pathlib import Path

from helpers import TmpCase, make_domain

from lbz.domain import Domain, Domains
from lbz.ops import search_domains

MVP = os.environ.get("LBZ_MVP_KM", "")
PERSONAL = "personal_KB_DemoV"
EXTRA = ["модель", "запрос", "безопасность", "данные"]


def _load_km():
    sys.path.insert(0, MVP)
    import km                                   # noqa: F401
    from km import api, kb as kmkb, search as ksearch
    from km.git import Git
    return km, api, kmkb, ksearch, Git


@unittest.skipUnless(MVP and (Path(MVP) / "km").is_dir(), "LBZ_MVP_KM не задан")
class ParityTests(TmpCase):
    @classmethod
    def setUpClass(cls):
        cls.km, cls.api, cls.kmkb, cls.ksearch, cls.Git = _load_km()
        cls.km.start(demo=True)
        s = cls.api.session()
        cls.names = s.downloaded()
        cls.items = [(n, s.kb(n)) for n in cls.names]
        cls.doms = Domains(Path(MVP) / "демо" / "домены", PERSONAL)
        with open(Path(MVP) / "демо" / "входящие" / "вопросы.csv", encoding="utf-8-sig", newline="") as f:
            cls.questions = [r["вопрос"] for r in csv.DictReader(f, delimiter=";")]

    def _same(self, query, **kw):
        require_all = kw.get("require_all", False)
        syn = kw.get("synonyms", [])
        cat = kw.get("category", "")
        old = self.ksearch.search(self.items, query, require_all=require_all, synonyms=syn,
                                  category=cat or None, limit=10)
        new = search_domains(self.doms, query, syn, "all", cat, require_all, limit=10)
        self.assertEqual([(h.owner, h.card.path) for h in old.hits], [(h["domain"], h["path"]) for h in new["hits"]],
                         "%r %r" % (query, kw))
        self.assertEqual(bool(old.hits) and old.confident, new["confident"], "confident %r %r" % (query, kw))
        self.assertEqual(old.total, new["total"])
        self.assertEqual(old.user_terms, new["terms"])
        self.assertEqual(old.synonym_terms, new["synonym_terms"])
        self.assertEqual([h.snippet for h in old.hits], [h["snippet"] for h in new["hits"]])

    def test_questions_both_modes(self):
        self.assertGreaterEqual(len(self.questions), 5)
        for q in self.questions:
            for mode in (False, True):
                self._same(q, require_all=mode)
                self._same(q, require_all=mode, synonyms=EXTRA)

    def test_category_and_unknown(self):
        self._same("запрос", category="Промпты")
        self._same("запрос", require_all=True, category="Промпты/Приёмы")
        self._same("абракадабра вообще нет такого слова")
        self._same("ИИ")

    def test_cards_equal_on_odd_files(self):
        root = make_domain(self.tmp, "odd", {
            "К/yaml.md": "---\nkey: [битый\n---\nТело ёж\n",
            "К/open.md": "---\nне закрыта\nТело\n",
            "К/crlf.md": "﻿Тело\r\nвторая\r\n",
            "К/empty.md": "---\na: 1\n---\n",
        })
        (root / "К/bad.md").write_bytes(b"\xff\xfe bad")
        kb = self.kmkb.KB(root, self.Git(root))
        d = Domain(root)
        self.assertEqual(kb.card_paths(), d.card_paths())
        for p in d.card_paths():
            a, b = kb.read_card(p), d.read_card(p)
            self.assertEqual((a.path, a.title, a.category, a.body, bool(a.error)),
                             (b.path, b.title, b.category, b.body, bool(b.error)), p)
        self.assertEqual(kb.changes().lines(), d.changes().lines())
        e1, w1 = kb.check(None)
        e2, w2 = d.check(None)
        self.assertEqual([p for p, _ in e1], [p for p, _ in e2])


if __name__ == "__main__":
    unittest.main()
