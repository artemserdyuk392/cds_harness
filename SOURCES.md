# Что откуда скопировано из тетрадки MVP KM

Источник: архив `mvp_knowledge_mining-release-2.zip`, папка `MVP_KM/km/` (версия пакета km 1.0.0). Код тетрадки не менялся.

## Копии без изменений (сверка по sha256)

| Файл lbz-harness | Файл тетрадки | sha256 |
|---|---|---|
| `lbz/search.py` | `km/search.py` | `5fd79b1ac5bd2eb06b7b14a7378efb49ae997ea21defea17238a7ac7bede9b1e` |
| `lbz/stopwords.txt` | `km/stopwords.txt` | `d56b80c29f8d6a8eadb150f7b810a9110385c1577fe7b5a5e6147b63760a5303` |

Сверка при обновлении тетрадки:

    shasum -a 256 MVP_KM/km/search.py MVP_KM/km/stopwords.txt lbz/search.py lbz/stopwords.txt

Суммы в парах должны совпадать. Если сумма в тетрадке изменилась: скопировать файл, прогнать
`tests/test_parity.py` (см. README, раздел «Тесты»), обновить суммы выше.

## Переписано из тетрадки (логика та же, зависимостей нет)

| lbz/domain.py | Откуда | Что изменено |
|---|---|---|
| `nfc`, `rel_posix`, `safe_join`, `relative`, `title_to_filename`, `is_hidden` | `km/paths.py` | исключения `PathError`/`ValidationError` заменены на `LbzError` |
| `decode`, `split_front` | `km/frontmatter.py` (`decode`, `split`) | то же; yaml не используется: тело КЗ даёт только разбор строк `---` |
| `parse_about` | `km/kb.py` | без изменений |
| `Card`, `card_from` | `km/kb.py` (`Card`, `_card_from`) | без yaml |
| `Git` (только чтение) | `km/git.py` | оставлены флаги `core.quotePath`, `core.autocrlf`, `core.precomposeUnicode`, `GIT_LITERAL_PATHSPECS`; учётные данные, сеть, автор коммитов убраны |
| `Domain._walk/categories/card_paths/cards/read_card/root_cards/about` | `km/kb.py` (`KB`) | без изменений в логике |
| `Domain._head_dirs/_diff_entries/_kind_of/changes` | `km/kb.py` | формулировки МУЗ те же; временный индекс `GIT_INDEX_FILE` как в тетрадке; без `done`-строк для коммита |
| `Domain.check` | `km/kb.py` | то же; в предупреждении о не-.md убрана ссылка на `km.upload`; добавлены предупреждения о нечитаемых КЗ и папках (chmod), которых в тетрадке нет |

Не переносилось: сессия, вход, Bitbucket, модель ответов, отображение, загрузка документов, история и восстановление версий,
реестр (`registry`), `save` (публикацию делает `lbz.py publish` через сам `km`).

Новое (в тетрадке нет): `Domain.save_card/edit_card/move_card/withdraw_card`, `Domains`, `lbz/ops.py`, `lbz_mcp.py`.

Новое для источников (в тетрадке нет, из тетрадки ничего не копировалось): `lbz/iad.py` (домен IAD: название из шапки, неделя, решение команды, период; поиск получает от домена
только `title`, `category`, `body`, `path`), `lbz/scope.py` (файл выбора источников), `Domains.source_of/by_source/iad_domain`, `ops.recent`, `ops.sources_info`.
`lbz/search.py` и `lbz/stopwords.txt` по-прежнему копии без изменений (сверка sha256 выше). Для не-IAD доменов название КЗ – имя файла, как в тетрадке: сверка с `km.search`
(`tests/test_parity.py`) проходит без правок.

Не из тетрадки: набор вопросов с ключами КЗ IAD в репозиторий не входит (он описывает реальную базу; формат описан в `tools/bench_iad.py`), текст КЗ тоже не копировался; тесты на IAD используют синтетические КЗ.

Режим без тетрадки (`lbz/gitmode.py`): формат сообщения коммита и порядок fetch → rebase → push повторяют `km/kb.py` (`_commit_message`, `_rebase_onto_remote`, `save`) и `km/git.py` (без хелпера
учётных данных, без `-c http.sslVerify=false` по умолчанию, автор через `-c`). Пересборка `registry/` не переносилась: при `registry/` в личном домене публикация через git отказывает.

## Что индексируется в IAD (замер)

Решено замером на 30 вопросах по 144 КЗ (`tools/bench_iad.py <папка домена IAD> --questions <свой файл>`): индексируется тело без раздела «Содержимое ссылок»
(`lbz/iad.py: INDEX_LINKS = False`).

| Режим | Вариант | hit@1 | hit@5 | MRR | Индекс |
|---|---|---|---|---|---|
| ask, вопрос | без ссылок | 1,000 | 1,000 | 1,000 | 0,23 с |
| ask, вопрос | всё тело | 0,900 | 1,000 | 0,944 | 0,50 с |
| ask, ключевые слова | без ссылок | 0,933 | 1,000 | 0,967 | 0,21 с |
| ask, ключевые слова | всё тело | 0,900 | 1,000 | 0,950 | 0,50 с |
| find, ключевые слова | без ссылок | 0,900 | 0,900 | 0,900 | 0,22 с |
| find, ключевые слова | всё тело | 0,867 | 0,900 | 0,883 | 0,50 с |

Вопросы составлены по саммари КЗ, поэтому цифры – оценка сверху. Факт, который есть только в тексте ссылки, поиск не найдёт; такую КЗ читают целиком (`read_card` с `full=true`).

Импорт писем (`lbz/mail.py`): новый код, из тетрадки ничего не копировалось. Имя КЗ строится тем же `title_to_filename` (правила `km/paths.py`), запись идёт через `Domain.save_card`. Письма читает пакет `extract-msg` 0.58.3 (GPL-3, в репозиторий не входит и не копируется; импортируется лениво). Тестовые `.msg` собираются на лету (`tests/msgfactory.py`), настоящих писем и бинарных файлов в репозитории нет.
