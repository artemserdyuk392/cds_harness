# Порядок релизов

Для владельца репозитория; в ветку `txt` (перенос во внутренний контур) этот файл не входит.

У репозитория два remote:

| Remote | Куда | Как публикуется |
|---|---|---|
| `origin` | основной репозиторий (GitVerse) | как раньше: полная история, обе ветки |
| `github` | `git@github-cds-harness:artemserdyuk392/cds_harness.git` | **новый коммит поверх** `master` и `txt` на GitHub, без истории `origin` |

Доступ к GitHub – отдельный deploy key (`~/.ssh/cds_harness_github`, право записи только в этот репозиторий) и свой алиас `github-cds-harness` в `~/.ssh/config`
(HostName github.com, User git, IdentitiesOnly yes). Другие ключи и записи `~/.ssh/config` для этого не нужны и не меняются. Проверка доступа: `ssh -T git@github-cds-harness`
(ответ «Hi artemserdyuk392/cds_harness!»).

## 1. Релиз в основной репозиторий (origin)

1. Правки, версия в `VERSION` и `lbz/__init__.py`, документация.
2. Тесты: Mac с Python 3.9 (`LBZ_MVP_KM=<папка тетрадки> python3 -m unittest`, нужен `extract-msg`) и sr-uva с Python 3.12; в обоих должно быть OK.
3. Коммит в `master`.
4. Ветка `txt`: `bash tools/make-txt-branch.sh`, затем `bash tools/check-txt-roundtrip.sh` (должно быть «КРУГОВОЙ ПЕРЕНОС: ОК»).
5. Пуш без force: `git push origin master txt`; сверить хэши: `git ls-remote origin refs/heads/master refs/heads/txt`.

## 2. Публикация на GitHub

Только после шага 1 (деревья `master` и `txt` на GitHub обязаны совпадать с `origin`, иначе релизы разойдутся). Историю `origin` на GitHub не отправляем никогда:
в публичную историю не должны попасть старые версии файлов, почта и имена из коммитов.

1. Проверка деревьев, **до** коммита: `python3 ~/.config/lbz-release/public_check.py --tree-only master txt`. Скрипт лежит вне репозитория (в его шаблонах
   внутренние имена, их нельзя публиковать). Он ищет секреты (токены, пароли, ключи), внутренние хосты и адреса, имена учёток, почты и пути контура,
   внутренние имена доменов и ключи реальных данных. Нужно «ИТОГО: чисто». Что-то найдено – вычистить в `master` (обычный коммит, пункт 1), не публиковать.
2. Забрать состояние GitHub: `git fetch github`.
3. Новый коммит поверх GitHub (автор и коммитер – `artemserdyuk392 <artemserdyuk392@users.noreply.github.com>`, без трейлеров `Co-Authored-By` и `Signed-off-by`);
   если дерево совпадает с текущим на GitHub, коммит не нужен:

   ```bash
   export GIT_AUTHOR_NAME=artemserdyuk392 GIT_AUTHOR_EMAIL=artemserdyuk392@users.noreply.github.com
   export GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL
   VER=$(sed -n 's/^version=//p' VERSION)
   git branch -f gh-master "$(printf 'lbz-harness %s\n' "$VER" | git commit-tree master^{tree} -p github/master)"
   git branch -f gh-txt "$(printf 'lbz-harness %s (txt)\n' "$VER" | git commit-tree txt^{tree} -p github/txt)"
   ```

4. Проверка новых коммитов (автор, сообщения, деревья ещё раз): `python3 ~/.config/lbz-release/public_check.py gh-master gh-txt`; нужно «чисто».
5. Показать себе итог: `git diff --stat github/master gh-master` и то же для `txt`; убедиться, что в списке нет лишнего.
6. Пуш без force, только ветками `gh-*` под именами `master` и `txt`:
   `git push github gh-master:master gh-txt:txt`. Никогда `git push github master` (это отправило бы историю `origin`) и никогда `--force`.
7. Сверка: `git ls-remote github` – хэши `master` и `txt` равны `git rev-parse gh-master gh-txt`; деревья равны локальным:
   `git rev-parse gh-master^{tree} master^{tree}` и `git rev-parse gh-txt^{tree} txt^{tree}` (в каждой паре одинаково).

Ветки `gh-master` и `gh-txt` только локальные и только для публикации; перед каждым релизом их пересоздаёт шаг 3 (`branch -f`).

## Если deploy key придётся заменить

Создать ключ (`ssh-keygen -t ed25519 -f ~/.ssh/<имя> -N ""`), добавить открытый ключ в Settings → Deploy keys репозитория с правом записи, поправить `IdentityFile`
в записи `github-cds-harness`, проверить `ssh -T`. Старый ключ удалить в GitHub и с диска. Закрытые ключи не копируются и не печатаются.
