"""publish: только человек в терминале; путь тетрадки на демо; очистка кэша входа. Нужен pty (macOS, Linux).

Сквозной тест на демо тетрадки включается переменной LBZ_MVP_KM (как в test_parity.py).
"""

from __future__ import annotations

import os
import re
import select
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

from helpers import ROOT, TmpCase, git, make_domain

from lbz.domain import Domains

MVP = os.environ.get("LBZ_MVP_KM", "")
PERSONAL = "personal_KB_DemoV"
ENV = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONWARNINGS="ignore")


def run_pty(cmd, answers=(), timeout=90, cwd=None, env=None):
    """Запуск в псевдотерминале; на каждый вопрос «(да/нет)» отправляется очередной ответ. (код, вывод)."""
    import pty
    try:
        master, slave = pty.openpty()
    except OSError as e:
        raise unittest.SkipTest("нет псевдотерминала (песочница?): %s" % e)
    
    p = subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=slave, close_fds=True, env=env or ENV, cwd=cwd)
    os.close(slave)
    out, queue, sent_at, deadline = b"", list(answers), 0, time.time() + timeout
    try:
        while time.time() < deadline:
            r, _, _ = select.select([master], [], [], 0.2)
            if r:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
                text = out.decode("utf-8", "replace")
                if queue and re.search(r"(\(да/нет\): |Имя автора: |E-mail автора: )$", text[sent_at:]):
                    os.write(master, (queue.pop(0) + "\n").encode("utf-8"))
                    sent_at = len(text)
            elif p.poll() is not None:
                break
        p.wait(timeout=10)
    finally:
        if p.poll() is None:
            p.kill()
        os.close(master)
    return p.returncode, out.decode("utf-8", "replace")


class StubKmTests(TmpCase):
    """Поддельный km: проверяем только порядок вызовов и очистку кэша входа."""

    def make_km(self, fail_save=False):
        mvp = self.tmp / "MVP_KM"
        shutil.rmtree(str(mvp), ignore_errors=True)
        (mvp / "km").mkdir(parents=True)
        self.marker = self.tmp / "cleared.txt"
        (mvp / "km" / "api.py").write_text(
            "import os\n_S = None\n"
            "class Cache:\n    def clear(self):\n        open(%r, 'w').write('cleared')\n"
            "class Settings:\n    domains_dir = %r\n"
            "class Session:\n    cache = Cache()\n    s = Settings()\n"
            "def session():\n    return _S\n" % (str(self.marker), str(mvp / "домены")),
            encoding="utf-8")
        (mvp / "km" / "__init__.py").write_text(
            "from . import api\n"
            "class R:\n    def __init__(self, data): self.data = data\n    def __str__(self): return 'отчёт %%s' %% self.data\n"
            "def start(demo=False): api._S = api.Session()\n"
            "def open(d): return 'открыт ' + d\n"
            "def changes(domain=None): return R({'count': 1})\n"
            "def save(c, domain=None):\n    %s\n    return R({'status': 'saved'})\n"
            % ("raise RuntimeError('сервер недоступен')" if fail_save else "pass"), encoding="utf-8")
        make_domain(mvp / "домены", PERSONAL, {"К/а.md": "текст\n"})
        return mvp

    def cmd(self, mvp):
        return [sys.executable, "-B", str(ROOT / "lbz.py"), "--domains", str(mvp / "домены"), "--personal", PERSONAL,
                "publish", "комментарий", "--mvp-km", str(mvp)]

    def test_clears_login_after_success_and_after_failure(self):
        mvp = self.make_km()
        code, out = run_pty(self.cmd(mvp), ["да"])
        self.assertEqual(code, 0, out)
        self.assertTrue(self.marker.exists())
        self.marker.unlink()
        mvp = self.make_km(fail_save=True)
        code, out = run_pty(self.cmd(mvp), ["да"])
        self.assertNotEqual(code, 0)
        self.assertIn("сервер недоступен", out)
        self.assertNotIn("Traceback", out)
        self.assertTrue(self.marker.exists())

    def test_declined_publishes_nothing_but_still_forgets_login(self):
        mvp = self.make_km()
        code, out = run_pty(self.cmd(mvp), ["нет"])
        self.assertEqual(code, 1)
        self.assertIn("ничего не опубликовано", out)
        self.assertTrue(self.marker.exists())

    def test_refuses_without_terminal(self):
        mvp = self.make_km()
        r = subprocess.run(self.cmd(mvp), stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", env=ENV)
        self.assertEqual(r.returncode, 1)
        self.assertIn("в интерактивном терминале", r.stderr)
        self.assertFalse(self.marker.exists())

    def test_wrong_folder_and_empty_comment(self):
        mvp = self.make_km()
        cmd = self.cmd(mvp)
        cmd[cmd.index("комментарий")] = "  "
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", env=ENV)
        self.assertEqual(r.returncode, 1)
        code, out = run_pty(cmd, [])
        self.assertEqual(code, 1)
        self.assertIn("Комментарий пустой", out)


@unittest.skipUnless(MVP and (Path(MVP) / "km").is_dir(), "LBZ_MVP_KM не задан")
class DemoPublishTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.mvp = self.tmp / "MVP_KM"
        shutil.copytree(MVP, str(self.mvp), ignore=shutil.ignore_patterns("демо", "__pycache__", "*.pyc"))
        boot = ("import km; km.start(demo=True); km.open(%r)" % PERSONAL)
        r = subprocess.run([sys.executable, "-B", "-c", boot], cwd=str(self.mvp), env=ENV, capture_output=True, text=True,
                           encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.domains = self.mvp / "демо" / "домены"
        self.origin = self.mvp / "демо" / "origin" / "personal_kb_demov.git"
        self.doms = Domains(self.domains, PERSONAL)
        self.me = self.doms.personal_domain()

    def head(self):
        return subprocess.run(["git", "--git-dir", str(self.origin), "rev-parse", "HEAD"], capture_output=True,
                              text=True).stdout.strip()

    def publish(self, answers, comment="Проверка публикации"):
        cmd = [sys.executable, "-B", str(ROOT / "lbz.py"), "--domains", str(self.domains), "--personal", PERSONAL,
               "publish", comment, "--demo"]
        return run_pty(cmd, answers)

    def test_agent_changes_reach_demo_origin(self):
        old = self.me.card_paths()[0]
        self.me.save_card("Заметки", "Запись агента про публикацию", "Текст от агента.")
        self.me.withdraw_card(old)
        before = self.head()
        code, out = self.publish(["да", "да"])
        self.assertEqual(code, 0, out)
        self.assertNotEqual(self.head(), before)
        msg = subprocess.run(["git", "--git-dir", str(self.origin), "log", "-1", "--format=%B"], capture_output=True,
                             text=True, encoding="utf-8").stdout
        self.assertIn("Проверка публикации", msg)
        self.assertIn("Создана КЗ «Запись агента про публикацию»", msg)
        self.assertIn("Выведена из обращения", msg)
        self.assertEqual(self.me.changes().items, [])
        files = subprocess.run(["git", "-c", "core.quotePath=false", "--git-dir", str(self.origin), "ls-tree", "-r", "--name-only", "HEAD"], capture_output=True,
                               text=True, encoding="utf-8").stdout
        self.assertIn("Запись агента про публикацию.md", files)
        self.assertNotIn(Path(old).name, files)

    def test_declines_publish_nothing(self):
        self.me.save_card("Заметки", "Не публикуется", "Текст.")
        self.me.withdraw_card(self.me.card_paths()[0])
        before = self.head()
        code, out = self.publish(["да", "нет"])
        self.assertEqual(code, 1, out)
        self.assertEqual(self.head(), before)
        code, out = self.publish(["нет"])
        self.assertEqual(code, 1, out)
        self.assertEqual(self.head(), before)

    def test_blocked_by_check_errors(self):
        (self.domains / PERSONAL / "Корень.md").write_text("лежит в корне\n", encoding="utf-8")
        before = self.head()
        code, out = self.publish(["да"])
        self.assertEqual(code, 1, out)
        self.assertEqual(self.head(), before)

    def test_nothing_to_publish(self):
        code, out = self.publish([])
        self.assertEqual(code, 0, out)
        self.assertIn("Публиковать нечего", out)


if __name__ == "__main__":
    unittest.main()
