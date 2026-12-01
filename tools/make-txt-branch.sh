#!/usr/bin/env bash
# Собирает ветку txt из master: все файлы, кроме .md и .json, получают расширение .txt.
# Файлы из tools/txt-exclude.list (инструменты разработчика, SOURCES.md) в txt не попадают.
# Обратное преобразование (одна команда) – в README.md, раздел «Перенос во внутренний контур».
#
#   bash tools/make-txt-branch.sh [--source master] [--branch txt]
#
# Рабочая папка и индекс не трогаются: дерево собирается во временной папке, коммит создаётся командами git plumbing.
# Если дерево не изменилось с прошлой сборки, новый коммит не создаётся. Пуш делает человек.
set -eu
cd "$(dirname "${BASH_SOURCE[0]}")/.."
SRC=master; BR=txt
while [ "$#" -gt 0 ]; do
  case "$1" in
    --source) SRC="${2:-}"; shift 2 ;;
    --branch) BR="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    *) echo "ОШИБКА: неизвестный параметр: $1" >&2; exit 2 ;;
  esac
done
git rev-parse --verify -q "$SRC^{commit}" >/dev/null || { echo "ОШИБКА: нет ветки или коммита $SRC" >&2; exit 1; }
[ "$SRC" != "$BR" ] || { echo "ОШИБКА: источник и ветка совпадают" >&2; exit 1; }
HASH="$(git rev-parse --short "$SRC")"
WORK="$(mktemp -d)"; IDX="$(mktemp)"; rm -f "$IDX"
trap 'rm -rf "$WORK" "$IDX"' EXIT
mkdir -p "$WORK/in" "$WORK/out"
git archive "$SRC" | tar -x -C "$WORK/in"
export WORK
PYTHONDONTWRITEBYTECODE=1 python3 -I - "$SRC" <<'PYEOF'
import os, subprocess, sys
src = sys.argv[1]
work = os.environ["WORK"]
paths = []
out = subprocess.run(["git", "-c", "core.quotePath=false", "ls-tree", "-r", "-z", "--name-only", src], capture_output=True, check=True).stdout
for rec in out.split(b"\0"):
    if rec:
        paths.append(rec.decode("utf-8"))
exclude = []
with open(os.path.join(work, "in", "tools", "txt-exclude.list"), encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if line and not line.startswith("#"):
            exclude.append(line)
def excluded(path):
    return any(path == e or (e.endswith("/") and path.startswith(e)) for e in exclude)
paths = [p for p in paths if not excluded(p)]
for path in sorted(paths):
    data = open(os.path.join(work, "in", path), "rb").read()
    keep = path.endswith(".md") or path.endswith(".json")
    dst = os.path.join(work, "out", path if keep else path + ".txt")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst, "wb") as f:
        f.write(data)
    os.chmod(dst, 0o644)
print("файлов: %d" % len(paths))
PYEOF
export GIT_INDEX_FILE="$IDX"
git --work-tree="$WORK/out" add -A -f
TREE="$(git write-tree)"
PARENT=""; PARENT_ARGS=()
if git rev-parse --verify -q "refs/heads/$BR" >/dev/null; then
  PARENT="$(git rev-parse "refs/heads/$BR")"
  if [ "$(git rev-parse "$PARENT^{tree}")" = "$TREE" ]; then echo "Ветка $BR уже актуальна (дерево не изменилось)."; exit 0; fi
  PARENT_ARGS=(-p "$PARENT")
fi
if [ -z "$(git config user.name || true)" ]; then export GIT_AUTHOR_NAME="lbz-release" GIT_COMMITTER_NAME="lbz-release"; fi
if [ -z "$(git config user.email || true)" ]; then export GIT_AUTHOR_EMAIL="lbz-release@localhost" GIT_COMMITTER_EMAIL="lbz-release@localhost"; fi
COMMIT="$(printf 'txt: сборка из %s (%s)\n' "$SRC" "$HASH" | git commit-tree "$TREE" ${PARENT_ARGS[@]+"${PARENT_ARGS[@]}"})"
git update-ref "refs/heads/$BR" "$COMMIT"
echo "Ветка $BR обновлена: $(git rev-parse --short "$COMMIT") из $SRC $HASH."
