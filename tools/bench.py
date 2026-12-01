"""Замер скорости на синтетическом домене: python3 tools/bench.py [число КЗ]. Не входит в unittest."""

from __future__ import annotations

import os
import random
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from helpers import git                          # noqa: E402

from lbz import search                           # noqa: E402
from lbz.domain import Domain, Domains           # noqa: E402
from lbz.ops import search_domains               # noqa: E402

N = int(sys.argv[1]) if len(sys.argv) > 1 else 3000
WORDS = ("модель запрос данные безопасность качество проверка ответ источник риск доступ процесс система требование "
         "решение метрика контекст промпт шаблон политика аудит инцидент отчёт интеграция сервис пользователь команда "
         "настройка окружение развёртывание мониторинг обучение выборка признак алгоритм задача ограничение").split()


def main() -> None:
    rnd = random.Random(7)
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name) / "dom"
    for i in range(N):
        cat = "Раздел %02d/Тема %d" % (i % 60, i % 7)
        title = "Знание %d %s %s" % (i, rnd.choice(WORDS), rnd.choice(WORDS))
        body = " ".join(rnd.choice(WORDS) for _ in range(rnd.randint(80, 300)))
        p = root / cat / (title + ".md")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("# %s\n\n%s\n" % (title, body), encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    doms = Domains(tmp.name, "dom")
    q = "проверка качества ответа модели"

    def timed(label, fn):
        t = time.perf_counter()
        r = fn()
        print("%-48s %7.0f мс" % (label, (time.perf_counter() - t) * 1000))
        return r

    print("КЗ: %d, размер: %.1f МБ" % (N, sum(f.stat().st_size for f in root.rglob("*.md")) / 1e6))
    timed("первый поиск (построение индекса)", lambda: search_domains(doms, q))
    timed("повторный поиск (индекс в памяти)", lambda: search_domains(doms, q))
    timed("повторный поиск, другие слова", lambda: search_domains(doms, "риск аудит инцидент"))
    f = next(root.rglob("*.md"))
    os.utime(str(f), None)
    f.write_text(f.read_text(encoding="utf-8") + "\nновая строка про мониторинг\n", encoding="utf-8")
    timed("поиск после правки одного файла", lambda: search_domains(doms, "мониторинг"))
    idx = search.index_for(doms.get("dom"), refresh=False)
    print("  читалось файлов при обновлении: %d (всего в индексе %d)" % (idx.last.read, idx.n))
    d = Domain(root, writable=True)
    timed("changes() (одна правка)", d.changes)
    timed("check()", d.check)


if __name__ == "__main__":
    main()
