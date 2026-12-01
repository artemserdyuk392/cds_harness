#!/usr/bin/env bash
# Проверка кругового переноса: клон ветки txt → команда восстановления из README → сравнение с master без исключённых файлов
# (tools/txt-exclude.list) по содержимому и правам на исполнение → тесты в восстановленном дереве.
#
#   bash tools/check-txt-roundtrip.sh [--source master] [--branch txt]
set -eu
cd "$(dirname "${BASH_SOURCE[0]}")/.."
SRC=master; BR=txt
while [ "$#" -gt 0 ]; do
  case "$1" in --source) SRC="${2:-}"; shift 2 ;; --branch) BR="${2:-}"; shift 2 ;; *) echo "неизвестный параметр: $1" >&2; exit 2 ;; esac
done
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
git clone -q -b "$BR" . "$T/clone"
mkdir "$T/master"; git archive "$SRC" | tar -x -C "$T/master"
EXC="$(cat "$T/master/tools/txt-exclude.list")"     # список читаем до удаления: сам tools/ тоже исключён
printf '%s\n' "$EXC" | while IFS= read -r line; do
  case "$line" in ''|'#'*) continue ;; */) rm -rf "$T/master/${line%/}" ;; *) rm -f "$T/master/$line" ;; esac
done
(cd "$T/clone" && find . -path ./.git -prune -o -type f -name '*.txt' -exec sh -c 'for f; do mv -- "$f" "${f%.txt}"; done' sh {} + && chmod +x lbz.py lbz_mcp.py)
diff -r --exclude=.git "$T/master" "$T/clone" || { echo "РАСХОЖДЕНИЕ: восстановленное дерево не совпало с $SRC" >&2; exit 1; }
(cd "$T/master" && find . -type f -perm -u+x | sort) > "$T/m.x"
(cd "$T/clone" && find . -path ./.git -prune -o -type f -perm -u+x -print | sort) > "$T/c.x"
diff "$T/m.x" "$T/c.x" || { echo "РАСХОЖДЕНИЕ: права на исполнение" >&2; exit 1; }
(cd "$T/clone" && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest 2>&1 | tail -3)
echo "КРУГОВОЙ ПЕРЕНОС: ОК (файлов: $(cd "$T/clone" && find . -path ./.git -prune -o -type f -print | wc -l))"
