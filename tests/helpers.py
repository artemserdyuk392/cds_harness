"""Общие помощники тестов: временный домен-репозиторий."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True


def git(path, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t")
    return subprocess.run(["git", "-c", "commit.gpgsign=false"] + list(args), cwd=str(path), env=env,
                          capture_output=True, text=True, encoding="utf-8", check=True).stdout


def make_domain(parent, name, files, commit=True):
    """Папка домена с git-репозиторием; files: {путь: текст}."""
    root = Path(parent) / name
    root.mkdir(parents=True)
    git(root, "init", "-q")
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    if commit and files:
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "init")
    return root


class TmpCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)


IAD = "knowledge_base_iad"


def iad_text(title, week, num, post, decision, summary, links="Текст ссылки.", quote=False, with_front=True):
    """КЗ в формате IAD: шапка с «название», H1, строка недели, пять разделов. Данных настоящей базы здесь нет."""
    wk = week.split("-")[1]
    head = ('---\nназвание: "%s"\n---\n\n' % title.replace('"', '\\"')) if with_front and quote else \
           ("---\nназвание: %s\n---\n\n" % title) if with_front else ""
    return (head + "# %s\n\nНеделя: %s (00.00–00.00.2026) · Дата поста: %s · Решение команды: %s · Тема в боте: %s-%s\n\n"
            "## Саммари\n\n%s\n\n## Применимость для проекта\n\nПрименимость описана кратко.\n\n## Пост в IAD\n\nТекст поста.\n\n"
            "## Источники\n\n1. [https://t.me/chan](https://t.me/chan) — роль: CHANNEL_OR_SOCIAL; не загружалась\n"
            "2. [https://example.org/main](https://example.org/main) — роль: PRIMARY_CONTENT; загружено\n\n"
            "## Содержимое ссылок\n\n%s\n" % (title, week, post, decision, wk.lower(), num, summary, links))


IAD_CARDS = {
    "Агенты/2026-W44-14001_agent-git.md": dict(title="Агент заменил git: система контроля версий", week="2026-W44", num="14001",
                                                post="28.10.2026", decision="не принято", quote=True,
                                                summary="Компания построила замену системы контроля версий для агентной разработки.",
                                                links="Уникальное слово зеркалорыба встречается только в тексте ссылки."),
    "Безопасность/2026-W45-14010_fridges.md": dict(title="Взлом холодильников в магазинах", week="2026-W45", num="14010",
                                                    post="05.11.2026", decision="отсеяно",
                                                    summary="Хакеры удалённо включили разморозку холодильников в магазинах."),
    "Безопасность/2026-W46-14020_model-cyber.md": dict(title="Модель для поиска уязвимостей", week="2026-W46", num="14020",
                                                       post="12.11.2026", decision="изучить",
                                                       summary="Выпущена модель, которая находит уязвимости и готовит патчи."),
    "Индустрия/2026-W46-14021_market.md": dict(title="Обзор рынка труда в ИТ", week="2026-W46", num="14021",
                                               post="13.11.2026", decision="не принято", with_front=False,
                                               summary="Рынок труда в ИТ охладился: резюме на вакансию стало больше."),
}


def make_iad(parent, name=IAD, extra=None, commit=True):
    files = {rel: iad_text(**kw) for rel, kw in IAD_CARDS.items()}
    files["README.md"] = "# Новости IAD\n\nНовости об искусственном интеллекте из рабочего чата.\n"
    files["ontology.yaml"] = "domain:\n  название: Новости IAD\n"
    files.update(extra or {})
    return make_domain(parent, name, files, commit)
