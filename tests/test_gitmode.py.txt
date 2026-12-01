"""Режим без тетрадки: clone, pull, publish через git. Нужен pty (macOS, Linux). Сервер – локальный bare-репозиторий."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest

from helpers import ROOT, TmpCase, git, make_domain
from test_publish import run_pty

from lbz import gitmode
from lbz.domain import Domains

PERSONAL = "personal_KB_TestUU"
FILES = {"README.md": "# Мой домен\n\nОписание.\n", "Заметки/Идея.md": "Идея про поиск.\n", "Источники/Список.md": "Список.\n"}


class GitModeBase(TmpCase):
    def setUp(self):
        super().setUp()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.gitconfig = self.home / "gitconfig"
        self.gitconfig.write_text("[user]\n\tname = Тест Тестов\n\temail = test@example.org\n", encoding="utf-8")
        self.env = dict(os.environ, HOME=str(self.home), GIT_CONFIG_GLOBAL=str(self.gitconfig), GIT_CONFIG_NOSYSTEM="1",
                        PYTHONDONTWRITEBYTECODE="1", PYTHONWARNINGS="ignore")
        src = make_domain(self.tmp / "src", PERSONAL, FILES)
        self.origin = self.tmp / "origin" / "personal_kb_testuu.git"
        self.origin.parent.mkdir()
        subprocess.run(["git", "clone", "-q", "--bare", str(src), str(self.origin)], check=True, capture_output=True)
        self.domains = self.tmp / "домены"
        self.domains.mkdir()

    def lbz(self, *args, answers=(), env=None, cwd=None):
        cmd = [sys.executable, "-B", str(ROOT / "lbz.py"), "--domains", str(self.domains), "--personal", PERSONAL] + list(args)
        return run_pty(cmd, answers, env=env or self.env, cwd=cwd)

    def clone(self):
        code, out = self.lbz("clone", str(self.origin))
        self.assertEqual(code, 0, out)
        return self.domains / PERSONAL if (self.domains / PERSONAL).exists() else self.domains / "personal_kb_testuu"

    def head(self):
        return git(self.origin, "rev-parse", "HEAD").strip()

    def tree(self):
        return git(self.origin, "-c", "core.quotePath=false", "ls-tree", "-r", "--name-only", "HEAD")

    def other_clone(self, name="other"):
        d = self.tmp / name
        subprocess.run(["git", "clone", "-q", str(self.origin), str(d)], check=True, capture_output=True)
        return d


class CloneTests(GitModeBase):
    def test_clone_names_the_folder_after_personal_and_get_domains_sees_it(self):
        dest = self.clone()
        self.assertEqual(dest.name, PERSONAL)
        self.assertTrue((dest / ".git").exists())
        self.assertEqual(Domains(self.domains, PERSONAL).names(), [PERSONAL])
        code, out = self.lbz("clone", str(self.origin))
        self.assertEqual(code, 1)
        self.assertIn("уже есть", out)

    def test_clone_with_explicit_name_and_password_in_url_refused(self):
        code, out = self.lbz("clone", str(self.origin), "--name", "iad_copy")
        self.assertEqual(code, 0, out)
        self.assertTrue((self.domains / "iad_copy" / ".git").exists())
        code, out = self.lbz("clone", "https://user:secret@example.org/p/r.git")
        self.assertEqual(code, 1)
        self.assertIn("есть пароль", out)
        self.assertNotIn("secret@", out)

    def test_needs_terminal(self):
        r = subprocess.run([sys.executable, "-B", str(ROOT / "lbz.py"), "--domains", str(self.domains), "clone", str(self.origin)],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", env=self.env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("в интерактивном терминале", r.stderr)
        self.assertEqual(list(self.domains.iterdir()), [])

    def test_default_name_from_url(self):
        self.assertEqual(gitmode.default_name("https://bb.example/scm/KB/knowledge_base_iad.git"), "knowledge_base_iad")
        self.assertEqual(gitmode.default_name("git@bb.example:KB/knowledge_base_iad.git/"), "knowledge_base_iad")


class PullTests(GitModeBase):
    def test_pull_brings_new_versions_and_keeps_local_edits(self):
        dest = self.clone()
        other = self.other_clone()
        (other / "Заметки" / "Новая.md").write_text("Чужая КЗ.\n", encoding="utf-8")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "чужая")
        git(other, "push", "-q", "origin", "HEAD")
        (dest / "Заметки" / "Идея.md").write_text("Идея про поиск, правка.\n", encoding="utf-8")        # несохранённая правка
        code, out = self.lbz("pull")
        self.assertEqual(code, 0, out)
        self.assertIn("новых версий: 1", out)
        self.assertTrue((dest / "Заметки" / "Новая.md").exists())
        self.assertIn("правка", (dest / "Заметки" / "Идея.md").read_text(encoding="utf-8"))
        code, out = self.lbz("pull")
        self.assertIn("без изменений", out)

    def test_pull_conflict_is_aborted_without_loss(self):
        dest = self.clone()
        other = self.other_clone()
        (other / "Заметки" / "Идея.md").write_text("Версия другого человека.\n", encoding="utf-8")
        git(other, "commit", "-qam", "чужая")
        git(other, "push", "-q", "origin", "HEAD")
        (dest / "Заметки" / "Идея.md").write_text("Моя версия.\n", encoding="utf-8")
        git(dest, "commit", "-qam", "моя")
        code, out = self.lbz("pull")
        self.assertEqual(code, 1)
        self.assertIn("не объединились", out)
        self.assertEqual((dest / "Заметки" / "Идея.md").read_text(encoding="utf-8"), "Моя версия.\n")
        self.assertEqual(git(dest, "status", "--porcelain"), "")


class PublishTests(GitModeBase):
    def test_publish_pushes_commit_with_notebook_style_message(self):
        dest = self.clone()
        doms = Domains(self.domains, PERSONAL)
        me = doms.personal_domain()
        me.save_card("Заметки", "Запись про публикацию", "Текст.")
        me.withdraw_card("Источники/Список.md")
        before = self.head()
        code, out = self.lbz("publish", "Проверка git-режима", answers=["да", "да"])
        self.assertEqual(code, 0, out)
        self.assertNotIn("через git", out.replace("публикую через git (без km)", ""))
        self.assertNotEqual(self.head(), before)
        msg = git(self.origin, "log", "-1", "--format=%B")
        self.assertTrue(msg.startswith("Проверка git-режима\n\n"))
        self.assertIn("Создана КЗ «Запись про публикацию» в категории «Заметки»", msg)
        self.assertIn("Выведена из обращения КЗ «Список»", msg)
        self.assertTrue(msg.rstrip().endswith("Комментарий: Проверка git-режима"))
        self.assertEqual(git(self.origin, "log", "-1", "--format=%an <%ae>").strip(), "Тест Тестов <test@example.org>")
        self.assertEqual(me.changes().items, [])

    def test_declined_and_nothing_to_publish(self):
        dest = self.clone()
        code, out = self.lbz("publish", "Пусто")
        self.assertEqual(code, 0, out)
        self.assertIn("Публиковать нечего", out)
        Domains(self.domains, PERSONAL).personal_domain().save_card("Заметки", "Не уйдёт", "Текст.")
        before = self.head()
        code, out = self.lbz("publish", "Нет", answers=["нет"])
        self.assertEqual(code, 1, out)
        self.assertIn("ничего не опубликовано", out)
        self.assertEqual(self.head(), before)

    def test_check_errors_block_and_registry_refused(self):
        dest = self.clone()
        (dest / "Корень.md").write_text("лежит в корне\n", encoding="utf-8")
        before = self.head()
        code, out = self.lbz("publish", "Ошибка")
        self.assertEqual(code, 1, out)
        self.assertIn("в корне домена", out)
        self.assertEqual(self.head(), before)
        (dest / "Корень.md").unlink()
        (dest / "registry").mkdir()
        (dest / "registry" / "a.json").write_text("{}", encoding="utf-8")
        code, out = self.lbz("publish", "Реестр")
        self.assertEqual(code, 1)
        self.assertIn("registry/", out)

    def test_rebases_onto_other_owners_push(self):
        dest = self.clone()
        other = self.other_clone()
        (other / "Заметки" / "Чужая.md").write_text("Чужая КЗ.\n", encoding="utf-8")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "чужая")
        git(other, "push", "-q", "origin", "HEAD")
        Domains(self.domains, PERSONAL).personal_domain().save_card("Заметки", "Моя после чужой", "Текст.")
        code, out = self.lbz("publish", "Поверх чужой", answers=["да"])
        self.assertEqual(code, 0, out)
        names = self.tree()
        self.assertIn("Заметки/Чужая.md", names)
        self.assertIn("Заметки/Моя после чужой.md", names)

    def test_author_asked_when_git_config_empty_and_nothing_is_saved(self):
        dest = self.clone()
        empty = self.home / "empty-gitconfig"
        empty.write_text("", encoding="utf-8")
        env = dict(self.env, GIT_CONFIG_GLOBAL=str(empty))
        Domains(self.domains, PERSONAL).personal_domain().save_card("Заметки", "Без автора", "Текст.")
        repo_cfg = (dest / ".git" / "config").read_text(encoding="utf-8")
        code, out = self.lbz("publish", "Автор спросили", answers=["да", "Иван Иванов", "ivan@example.org"], env=env)
        self.assertEqual(code, 0, out)
        self.assertEqual(git(self.origin, "log", "-1", "--format=%an <%ae>").strip(), "Иван Иванов <ivan@example.org>")
        self.assertEqual(empty.read_text(encoding="utf-8"), "")
        self.assertEqual((dest / ".git" / "config").read_text(encoding="utf-8"), repo_cfg)

    def test_force_git_with_notebook_next_to_domains(self):
        """Тетрадка рядом, но --git просит git-режим."""
        mvp = self.tmp / "MVP_KM"
        (mvp / "km").mkdir(parents=True)
        (mvp / "km" / "__init__.py").write_text("raise SystemExit('km не должен импортироваться')\n", encoding="utf-8")
        doms = mvp / "домены"
        doms.mkdir()
        self.domains = doms
        dest = self.clone()
        Domains(doms, PERSONAL).personal_domain().save_card("Заметки", "Через --git", "Текст.")
        code, out = self.lbz("publish", "С флагом", "--git", answers=["да"])
        self.assertEqual(code, 0, out)
        self.assertIn("Через --git", self.tree())


class NoOwnRepoTests(GitModeBase):
    """ЛБЗ как копия шаблона без своего .git внутри общего репозитория: pull и publish не должны трогать чужой репозиторий."""

    def setUp(self):
        super().setUp()
        self.parent = make_domain(self.tmp, "cds_harness", {"README.md": "общий репозиторий\n"})
        self.domains = self.parent
        mine = self.parent / PERSONAL
        (mine / "Заметки").mkdir(parents=True)
        (mine / "Заметки" / "Идея.md").write_text("Идея про поиск.\n", encoding="utf-8")
        self.head_before = git(self.parent, "rev-parse", "HEAD").strip()

    def test_publish_explains_instead_of_touching_the_parent_repository(self):
        Domains(self.domains, PERSONAL).personal_domain().save_card("Заметки", "Новая", "Текст.")
        code, out = self.lbz("publish", "Не должно уйти", answers=["да"])
        self.assertEqual(code, 1, out)
        self.assertIn("нет своего git-репозитория", out)
        self.assertEqual(git(self.parent, "rev-parse", "HEAD").strip(), self.head_before)

    def test_pull_by_name_refuses_and_pull_of_the_list_skips(self):
        code, out = self.lbz("pull", PERSONAL)
        self.assertEqual(code, 1, out)
        self.assertIn("нет своего git-репозитория", out)
        code, out = self.lbz("pull")
        self.assertEqual(code, 0, out)
        self.assertIn("пропущен", out)
        self.assertEqual(git(self.parent, "rev-parse", "HEAD").strip(), self.head_before)


class FlagsTests(unittest.TestCase):
    def test_credentials_are_never_stored_and_insecure_is_per_command(self):
        g = gitmode.Remote("/tmp")
        self.assertEqual(g.base()[:3], ["git", "-c", "credential.helper="])
        self.assertNotIn("http.sslVerify=false", g.base())
        self.assertIn("http.sslVerify=false", gitmode.Remote("/tmp", insecure=True).base())
        self.assertEqual(g.env()["GIT_TERMINAL_PROMPT"], "1")
        with open(str(ROOT / "lbz" / "gitmode.py"), encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn('"config", "--global"', text)
        self.assertNotIn('"--global"', text)

    def test_ssl_and_auth_errors_have_advice(self):
        self.assertIn("--insecure-ssl", str(gitmode.classify("clone", "fatal: SSL certificate problem: unable to get local issuer certificate")))
        self.assertIn("логин", str(gitmode.classify("fetch", "fatal: Authentication failed for 'https://x/'")))
        self.assertIn("pull", str(gitmode.classify("push", " ! [rejected] main -> main (fetch first)")))
        self.assertNotIn("secret", str(gitmode.classify("clone", "fatal: unable to access 'https://user:secret@h/r.git/'")))


if __name__ == "__main__":
    unittest.main()
