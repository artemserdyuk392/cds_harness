"""Ядро: чтение КЗ, изменения, проверка, запись только в личный домен."""

from __future__ import annotations

import os
import unittest

from helpers import TmpCase, git, make_domain

from lbz.domain import Domain, Domains, LbzError, card_from, title_to_filename

BASE = {
    "README.md": "# Мой домен\n\nПервый абзац описания.\n\nВторой.\n",
    "Заметки/Словарь.md": "---\ntags: [a, b]\ntitle: Словарь\n---\nAI – генеративный ИИ.\n",
    "Заметки/Идеи.md": "Идея про поиск.\n",
    "Источники/Список.md": "Источник один.\n",
    "registry/index.json": "{}\n",
}


class CardTests(TmpCase):
    def test_body_without_header_and_broken_header(self):
        root = make_domain(self.tmp, "d", {
            "К/a.md": "---\nkey: [битый yaml\n---\nТело A\n",
            "К/b.md": "---\nне закрыта\nТело B\n",
            "К/c.md": "﻿Тело C\r\nвторая\r\n"})
        self.assertEqual(card_from(root, "К/a.md").body, "Тело A\n")
        self.assertIn("не закрыта", card_from(root, "К/b.md").body)
        self.assertEqual(card_from(root, "К/c.md").body, "Тело C\nвторая\n")

    def test_not_utf8_is_error_not_crash(self):
        root = make_domain(self.tmp, "d", {"К/a.md": "x"})
        (root / "К/bad.md").write_bytes(b"\xff\xfe\x00bad")
        c = card_from(root, "К/bad.md")
        self.assertTrue(c.error)

    def test_service_dirs_are_not_categories(self):
        root = make_domain(self.tmp, "d", BASE)
        d = Domain(root)
        self.assertEqual(sorted(d.categories()), ["Заметки", "Источники"])
        self.assertEqual(len(d.card_paths()), 3)
        self.assertEqual(d.about(), ("Мой домен", "Первый абзац описания."))


class ChangesTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.root = make_domain(self.tmp, "p", BASE)
        self.d = Domain(self.root, writable=True)

    def kinds(self):
        return [c.kind for c in self.d.changes().items]

    def test_clean(self):
        self.assertEqual(self.kinds(), [])

    def test_all_kinds(self):
        (self.root / "Заметки/Новая.md").write_text("Новое знание.\n", encoding="utf-8")
        (self.root / "Заметки/Идеи.md").write_text("Идея про поиск и ещё много нового текста тут.\n", encoding="utf-8")
        os.rename(str(self.root / "Источники/Список.md"), str(self.root / "Источники/Список источников.md"))
        (self.root / "Заметки/Словарь.md").unlink()
        text = "\n".join(self.d.changes().lines())
        self.assertIn("Создана КЗ «Новая» в категории «Заметки»", text)
        self.assertIn("Изменено содержание КЗ «Идеи»", text)
        self.assertIn("Изменено название КЗ: «Список» → «Список источников»", text)
        self.assertIn("Выведена из обращения КЗ «Словарь»", text)

    def test_move_and_category_rename(self):
        os.rename(str(self.root / "Источники"), str(self.root / "Ссылки"))
        text = "\n".join(self.d.changes().lines())
        self.assertIn("Категория «Источники» переименована в «Ссылки»", text)
        self.assertIn("Изменена категория КЗ «Список»", text)

    def test_new_category(self):
        (self.root / "Новая").mkdir()
        (self.root / "Новая/к.md").write_text("текст\n", encoding="utf-8")
        self.assertIn("Создана категория «Новая»", "\n".join(self.d.changes().lines()))

    def test_working_index_untouched(self):
        (self.root / "Заметки/Новая.md").write_text("Новое.\n", encoding="utf-8")
        git(self.root, "status", "--porcelain")          # git обновляет кэш индекса сам: берём снимок после него
        index = self.root / ".git" / "index"
        before = index.read_bytes()
        st = os.stat(str(index))
        self.d.changes()
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual(os.stat(str(index)).st_mtime_ns, st.st_mtime_ns)
        self.assertEqual(git(self.root, "diff", "--cached", "--name-only"), "")
        self.assertTrue(git(self.root, "status", "--porcelain").startswith("??"))

    def test_not_a_repo(self):
        plain = self.tmp / "plain"
        (plain / "К").mkdir(parents=True)
        with self.assertRaises(LbzError):
            Domain(plain).changes()


class CheckTests(TmpCase):
    def test_check(self):
        root = make_domain(self.tmp, "p", BASE)
        (root / "Корневая.md").write_text("лежит в корне\n", encoding="utf-8")
        (root / "Заметки/Пустая.md").write_text("   \n", encoding="utf-8")
        (root / "Источники/Идеи.md").write_text("дубль названия\n", encoding="utf-8")
        d = Domain(root)
        cs = d.changes()
        errors, warns = d.check(cs.paths)
        texts = " ".join(m for _, m in errors)
        self.assertIn("лежит в корне домена", texts)
        self.assertIn("пустая", texts)
        self.assertTrue(any("Название повторяется" in m for _, m in warns))


@unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root читает любые файлы")
class UnreadableTests(TmpCase):
    def test_chmod_is_a_warning_and_changes_explains(self):
        from lbz.ops import changes_report
        root = make_domain(self.tmp / "d", "personal_KB_X", BASE)
        card = root / "Заметки/Идеи.md"
        d = Domain(root, writable=True)
        card.chmod(0)
        try:
            errors, warns = d.check(None)
            self.assertEqual(errors, [])
            self.assertTrue(any("нет прав на чтение" in m and p == "Заметки/Идеи.md" for p, m in warns))
            rep = changes_report(Domains(self.tmp / "d", "personal_KB_X"))
            self.assertTrue(rep["errors"] and "Изменения не посчитаны" in rep["errors"][0])
            self.assertTrue(any("нет прав на чтение" in w for w in rep["warnings"]))
            sub = root / "Источники"
            sub.chmod(0)
            self.assertTrue(any("нет прав на папку" in m for _, m in d.check(None)[1]))
        finally:
            (root / "Источники").chmod(0o755)
            card.chmod(0o644)


class WriteTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.root = make_domain(self.tmp, "p", BASE)
        self.d = Domain(self.root, writable=True)

    def test_save_new_in_existing_category(self):
        r = self.d.save_card("Заметки", "Как искать: быстро?", "Текст знания.")
        self.assertEqual(r["path"], "Заметки/Как искать быстро.md")
        self.assertTrue((self.root / r["path"]).read_text(encoding="utf-8").startswith("Текст знания."))

    def test_unknown_category_needs_flag(self):
        with self.assertRaises(LbzError) as cm:
            self.d.save_card("Новая", "Знание", "Текст")
        self.assertIn("create_category", str(cm.exception))
        r = self.d.save_card("Новая/Вложенная", "Знание", "Текст", create_category=True)
        self.assertTrue(r["category_created"])

    def test_rejections(self):
        for cat in ("", "/", "..", "../x", "registry", "Source documents/x", ".скрытая", "О домене знаний"):
            with self.assertRaises(LbzError, msg=cat):
                self.d.save_card(cat, "Знание", "Текст", create_category=True)
        with self.assertRaises(LbzError):
            self.d.save_card("Заметки", "Знание", "   \n")
        with self.assertRaises(LbzError):
            self.d.save_card("Заметки", "  ", "Текст")
        with self.assertRaises(LbzError):
            self.d.save_card("Заметки", "Знание", "\ud800 плохой суррогат")
        self.assertFalse((self.root / "Заметки/Знание.md").exists())

    def test_existing_needs_overwrite_and_keeps_header(self):
        with self.assertRaises(LbzError):
            self.d.save_card("Заметки", "Словарь", "Другой текст")
        r = self.d.save_card("Заметки", "словарь", "Новый текст.", overwrite=True)
        self.assertFalse(r["created"])
        raw = (self.root / "Заметки/Словарь.md").read_text(encoding="utf-8")
        self.assertTrue(raw.startswith("---\ntags: [a, b]\ntitle: Словарь\n---\n"))
        self.assertTrue(raw.endswith("Новый текст.\n"))
        r = self.d.save_card("Заметки", "Словарь", "---\nid: 1\n---\nЕщё текст", overwrite=True)
        self.assertTrue(any("шапк" in w for w in r["warnings"]))
        raw = (self.root / "Заметки/Словарь.md").read_text(encoding="utf-8")
        self.assertIn("tags: [a, b]", raw)
        self.assertNotIn("id: 1", raw)

    def test_duplicate_title_other_category_warns(self):
        r = self.d.save_card("Источники", "Идеи", "Другая идея")
        self.assertTrue(any("уже есть" in w for w in r["warnings"]))

    def test_edit(self):
        self.d.edit_card("Заметки/Идеи.md", "про поиск", "про хранение")
        self.assertIn("про хранение", (self.root / "Заметки/Идеи.md").read_text(encoding="utf-8"))
        self.d.save_card("Заметки", "Двойник", "аа бб аа")
        for old in ("аа", "нет такого", ""):
            with self.assertRaises(LbzError):
                self.d.edit_card("Заметки/Двойник.md", old, "x")
        with self.assertRaises(LbzError):
            self.d.edit_card("Заметки/Двойник.md", "аа бб аа", "  ")

    def test_move_and_withdraw(self):
        r = self.d.move_card("Заметки/Идеи.md", category="Источники", title="Идея про поиск")
        self.assertEqual(r["path"], "Источники/Идея про поиск.md")
        self.assertFalse((self.root / "Заметки/Идеи.md").exists())
        with self.assertRaises(LbzError):
            self.d.move_card("Источники/Идея про поиск.md")
        with self.assertRaises(LbzError):
            self.d.move_card("Источники/Идея про поиск.md", category="Нет такой")
        text = "\n".join(self.d.changes().lines())
        self.assertIn("«Идеи» → «Идея про поиск»", text)
        self.d.withdraw_card("Источники/Идея про поиск.md")
        self.assertFalse((self.root / "Источники/Идея про поиск.md").exists())

    def test_not_a_card_paths(self):
        for p in ("README.md", "registry/index.json", "Заметки", "../x.md", "/etc/passwd", "Заметки/нет.md"):
            with self.assertRaises(LbzError, msg=p):
                self.d.withdraw_card(p)

    def test_symlink_escape(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        os.symlink(str(outside), str(self.root / "Ссылка"))
        with self.assertRaises(LbzError):
            self.d.save_card("Ссылка", "Знание", "Текст")
        self.assertEqual(os.listdir(str(outside)), [])

    def test_readonly_domain_rejects_everything(self):
        ro = Domain(self.root, writable=False)
        for call in (lambda: ro.save_card("Заметки", "Новая", "т"),
                     lambda: ro.edit_card("Заметки/Идеи.md", "Идея", "x"),
                     lambda: ro.move_card("Заметки/Идеи.md", title="Другое"),
                     lambda: ro.withdraw_card("Заметки/Идеи.md")):
            with self.assertRaises(LbzError) as cm:
                call()
            self.assertIn("только для чтения", str(cm.exception))
        self.assertEqual(git(self.root, "status", "--porcelain"), "")


class DomainsTests(TmpCase):
    def test_personal_only_writable(self):
        make_domain(self.tmp, "personal_KB_X", BASE)
        make_domain(self.tmp, "other", BASE)
        (self.tmp / "plain").mkdir()                       # домен без .git: в контуре домены – обычные папки
        (self.tmp / ".hidden").mkdir()
        ds = Domains(self.tmp, "personal_KB_X")
        self.assertEqual(ds.names(), ["other", "personal_KB_X", "plain"])
        self.assertTrue(ds.get("personal_kb_x").writable)
        self.assertFalse(ds.get("other").writable)
        self.assertFalse(ds.get("plain").writable)
        with self.assertRaises(LbzError):
            ds.get(".hidden")
        with self.assertRaises(LbzError):
            Domains(self.tmp, "personal_KB_Y").personal_domain()

    def test_domain_without_git_is_readable_and_searchable(self):
        plain = self.tmp / "personal_KB_X"
        (plain / "Заметки").mkdir(parents=True)
        (plain / "Заметки" / "Поиск.md").write_text("Заметка про поиск по базе знаний.\n", encoding="utf-8")
        ds = Domains(self.tmp, "personal_KB_X")
        me = ds.personal_domain()
        self.assertEqual(me.card_paths(), ["Заметки/Поиск.md"])
        from lbz import ops
        self.assertEqual(ops.search_domains(ds, "поиск по базе знаний", sources=["lbz"])["hits"][0]["path"], "Заметки/Поиск.md")
        me.save_card("Заметки", "Новая", "Текст.")
        self.assertEqual(me.check(None)[0], [])

    def test_changes_refuses_a_folder_that_has_no_own_git_repository(self):
        """Копия шаблона без .git внутри общего репозитория: git поднимается к чужому репозиторию. Нельзя показывать его изменения."""
        parent = make_domain(self.tmp, "cds_harness", {"README.md": "общий репозиторий\n", "personal_kb_x/Заметки/А.md": "Текст.\n"})
        mine = parent / "personal_kb_x"
        git(parent, "rm", "-q", "--cached", "-r", "personal_kb_x")
        (mine / "Заметки" / "Б.md").write_text("Новая КЗ.\n", encoding="utf-8")
        me = Domains(parent, "personal_kb_x").personal_domain()
        for call in (me.changes, lambda: ops_changes(Domains(parent, "personal_kb_x"))):
            with self.assertRaises(LbzError) as cm:
                call()
            self.assertIn("нет своего git-репозитория", str(cm.exception))
            self.assertIn(str(parent), str(cm.exception))
        self.assertNotEqual(me.own_git_problem(), "")
        own = make_domain(self.tmp / "own", "personal_kb_y", {"Заметки/А.md": "Текст.\n"})
        self.assertEqual(Domains(self.tmp / "own", "personal_kb_y").personal_domain().own_git_problem(), "")
        bare = self.tmp / "nogit"
        (bare / "Заметки").mkdir(parents=True)
        (bare / "Заметки" / "А.md").write_text("Текст.\n", encoding="utf-8")
        self.assertIn("не git-репозиторий", Domain(bare, "nogit").own_git_problem())


def ops_changes(doms):
    from lbz import ops
    return ops.changes_report(doms)


    def test_title_to_filename(self):
        self.assertEqual(title_to_filename('  a/b:c*"d.  '), "a b c d.md".replace("d.md", "d.md"))
        self.assertTrue(title_to_filename("x" * 300).endswith(".md"))
        self.assertLessEqual(len(title_to_filename("x" * 300)), 123)


if __name__ == "__main__":
    unittest.main()
