#!/usr/bin/env bash
# Пресет агента dsh «standard» без встроенного веб-поиска (web_search) и загрузки страниц (web_fetch): в контуре интернета нет.
#
#   bash noweb-preset.sh <DSH_HOME> <КОРЕНЬ_DSH> [<cordis.patch.yml>]
#
# <КОРЕНЬ_DSH> – папка, где установлен dsh (над node_modules). Копирует поставляемый пресет standard в <DSH_HOME>/.agent-presets/standard-noweb,
# отключает в копии строку tool-web и (если указан патч) дописывает в патч выбор этого пресета по умолчанию.
# Патч – тот, где у вас лежит запись mcp-lbz: обычно <DSH_HOME>/profiles/<ПРОФИЛЬ>/cordis.patch.yml, у некоторых установок <DSH_HOME>/cordis.patch.yml.
# Почему так: tool-web подключается самим пресетом агента, патч cordis.patch.yml на его строки не действует, а поставляемые пресеты
# только для чтения; свой пресет в <DSH_HOME>/.agent-presets – штатный способ.
# Безопасно запускать при каждой генерации патча: копия обновляется из установленной версии dsh, запись в патч не дублируется.
# Нет пресета, нет строки tool-web или нет python3 – пишет «ПРОПУЩЕНО: причина», ничего не меняет и завершается с кодом 0
# (выбор несуществующего пресета по умолчанию ломает создание сессий, поэтому запись в патч делается только после успешной копии).
set -u
HOME_DSH="${1:-}"; ROOT="${2:-}"; PATCH="${3:-}"
skip() { echo "ПРОПУЩЕНО: $1"; exit 0; }
[ -n "$HOME_DSH" ] && [ -n "$ROOT" ] || { echo "Использование: noweb-preset.sh <DSH_HOME> <КОРЕНЬ_DSH> [<cordis.patch.yml>]" >&2; exit 2; }
SRC="$ROOT/node_modules/@deepseek-ai/dsh-agent-presets/presets/standard"
DST="$HOME_DSH/.agent-presets/standard-noweb"
[ -f "$SRC/agent.cordis.yml" ] || skip "нет пресета standard: $SRC/agent.cordis.yml"
command -v python3 >/dev/null 2>&1 || skip "нет python3"
grep -q "name: '@deepseek-ai/dsh-tool-web'" "$SRC/agent.cordis.yml" || skip "в пресете standard нет строки tool-web (веб-инструментов там уже нет)"
rm -rf "$DST"
mkdir -p "$HOME_DSH/.agent-presets"
cp -R "$SRC" "$DST" || skip "не удалось скопировать пресет"
python3 -I - "$DST/agent.cordis.yml" <<'PY' || { rm -rf "$DST"; skip "не удалось изменить копию пресета"; }
import re, sys
p = sys.argv[1]
text = open(p, encoding="utf-8").read()
new, n = re.subn(r"(?m)^(\s*name: '@deepseek-ai/dsh-tool-web'\s*)$", lambda m: m.group(1) + "\n  disabled: true", text, count=1)
if n != 1:
    sys.exit(1)
open(p, "w", encoding="utf-8").write(new)
PY
printf 'name: Стандартный режим (без веба)\ndescription: Как стандартный режим, но без web_search и web_fetch: в контуре нет интернета.\norder: 1\n' > "$DST/preset.yml"
echo "OK: пресет standard-noweb создан в $DST"
if [ -n "$PATCH" ]; then
  if grep -q "default: standard-noweb" "$PATCH" 2>/dev/null; then
    echo "OK: в $PATCH выбор пресета уже есть"
  else
    printf '\n- id: agent-presets\n  config:\n    default: standard-noweb\n' >> "$PATCH" && echo "OK: в $PATCH добавлен выбор пресета по умолчанию"
  fi
fi
