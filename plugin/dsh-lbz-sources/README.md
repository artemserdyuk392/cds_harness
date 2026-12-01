# dsh-lbz-sources: команда «/источники» для dsh (разведка)

Плагин dsh 0.2.2-rc.1 (только для этой версии). Установка вручную, см. ниже и `INTEGRATION.md`: в меню «/» команда «Источники поиска», всплывающий выбор из трёх строк (личный домен, новости IAD, остальные домены) с отметкой «вкл»/«выкл».
Выбор строки переключает источник: клиент зовёт `POST /api/lbz/sources`, сервер плагина запускает `lbz.py scope …`, без модели. Файл выбора пишет только `lbz.py`.

Состав (150 строк, без сборки, без Typert и без репозитория dsh):

| Файл | Что |
|---|---|
| `package.json` | пакет; `dsh.bundle.patch` (строка в конфиге) и `dsh.client` (клиентская часть) |
| `cordis.patch.yml` | `- insert: id: lbz-sources, name: dsh-lbz-sources` |
| `lib/index.js` | серверная часть: маршрут `/api/lbz/sources` на `webServer`; доступ через `connection.requestRejection` (Host/Origin и cookie входа), как у встроенных маршрутов |
| `lib/client.js` | клиентская часть: `commandUi.register({ name: 'источники', ui: { kind: 'popupSelect', … } })`, формат `window.__ModuleLoader__.load` |

Сборка и установка (в КАП нужны Node 24.9+ и pnpm 11: `dsh plugin` вызывает pnpm):

```bash
npm pack --pack-destination /куда/положить
dsh plugin --profile lbz add /куда/положить/dsh-lbz-sources-0.2.0.tgz --offline
```

Затем в `profiles/lbz/cordis.patch.yml` строка с тем же `id` задаёт пути (патч заменяет `config` целиком):

```yaml
- id: lbz-sources
  name: dsh-lbz-sources
  config:
    python: /usr/bin/python3
    lbz: /путь/к/lbz-harness/lbz.py
    scopeFile: /путь/к/scope.json
```

`scopeFile` должен совпадать с `--scope-file` у `mcp-lbz`. Проверка: `dsh --profile lbz --dump-config | grep -A6 "id: lbz-sources"`, затем веб-интерфейс, в поле ввода `/ист`.
Сборка воспроизводима: два `npm pack` дают один и тот же sha256.

При обновлении dsh проверьте три внутренних интерфейса, на которые плагин опирается: `ctx.commandUi.register` (контракт в `packages/client/ui-commands/src/client/contract.ts`),
`ctx.webServer.register` и `connection.requestRejection` (`packages/host/webserver`, `packages/host/open-in-app` как образец), формат клиентского бандла
(`window.__ModuleLoader__.load`, `packages/client/modules`). Между 0.2.2-rc.1 и rc.5 в публичном репозитории не менялись `ui-commands/src/client/contract.ts` и `host/webserver/src/index.ts`; `packages/client/modules` менялся незначительно (несколько строк в `entries.ts`).
