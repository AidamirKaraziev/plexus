# Плексус

Плагин для Claude Code, Codex и DeepSeek Harness: человек утверждает задание, менеджер раздаёт задачи работникам, отчёты сходятся обратно. Плюс база знаний проекта и план работ.

## Поставить

| Хост | Установка (из терминала) | Вход |
|---|---|---|
| Claude Code | `claude plugin marketplace add AidamirKaraziev/plexus && claude plugin install plexus@plexus` | `/plexus:start` |
| Codex | `codex plugin marketplace add AidamirKaraziev/plexus && codex plugin add plexus@plexus` | `$plexus:start` |
| DeepSeek Harness | `dsh plugin --profile <профиль> add @plexus-dsh/plexus` (или в DSH Desktop: Plugins → Install `@plexus-dsh/plexus`) — с версии 2.11.0 | `/plexus-start` |

В сессии Claude Code то же самое: `/plugin marketplace add AidamirKaraziev/plexus`, затем `/plugin install plexus@plexus`. Шпаргалка — `/plexus:help`. Подробности по хостам — ниже.

## Codex

Установите плагин командами из таблицы. Вручную устанавливать Python не нужно. При настройке из исходников, первом запуске команды или разрешённого хука Плексус найдёт совместимый Python либо скачает и проверит отдельную копию для этой системы. Понадобится доступ к GitHub. Если вы скачали исходники релиза, можно установить плагин и настроить доверенный проект одной командой из каталога исходников.

```sh
./lib/python.cmd доставка/codex/setup.py "/путь/к/проекту" --source AidamirKaraziev/plexus
```

В PowerShell вместо `./lib/python.cmd` используйте `& .\lib\python.cmd`.

В доверенном проекте выполните `$plexus:start`. При первом входе выберите профиль, затем откройте новую сессию. Панель открывается справа автоматически. Плексус сам скачивает проверенную сборку своей версии для Windows x64, macOS Apple Silicon или Linux x64 при настройке и обновлении. При установке через маркетплейс это происходит на первом входе. Для отдельного просмотра есть `$plexus:start panel`. В ней видны этапы плана, агенты, контекст, доля кэша и результаты проверок. [Как связать сессии с планом](доставка/codex/README.md). Если нужен хук SessionStart, проверьте его и разрешите запуск через `/hooks`.

При первом `$plexus:start` после обновления подтвердите почту Git для этого проекта
или введите другую. Выбор сохраняется в локальном `.git/config` и применяется к
будущим коммитам. До следующей версии при той же почте вопрос не повторяется.
В панели можно искать автора по имени и почте. Старт предлагает только эпики,
которые вы первыми добавили в Git. Все этапы эпика остаются у его автора.
Для прежнего адреса можно выполнить `git config --local --add plexus.identityAlias "new@example.org old@example.org"`.

[Установка, обновление и замеры](доставка/codex/README.md) · [Инструкции ChatGPT](доставка/chatgpt/Плексус.md)

Для обновления используйте `$plexus:update`. При переходе с 2.12 выполните `codex plugin marketplace upgrade plexus` и откройте новую сессию. Рабочие дорожки используют git worktree add, для записи может потребоваться разрешение.

## DeepSeek Harness (DSH)

Плексус для DSH — npm-пакет `@plexus-dsh/plexus`: скиллы `/plexus-*` и работники plexus-programmer, plexus-analyst. Пакет в npm с версии 2.11.0.

Вход — `/plexus-start` (в DSH имя скилла только через дефис: `/plexus-end`, `/plexus-status`, …).

## Подключить в проект

Запись в `.claude/settings.json` репозитория (готовый файл — `templates/settings.json`) плагин **не скачивает**: `enabledPlugins` только включает его для тех, у кого он уже стоит. Каждый участник ставит Плексус один раз сам, из папки проекта:

```
claude plugin marketplace add AidamirKaraziev/plexus
claude plugin install plexus@plexus --scope project
```

Поставьте одну область, иначе в `claude plugin list` будет две записи (user и project), и обновлять придётся каждую. Для команды — `--scope project`.

Запись в проекте нужна, чтобы плагин был включён у всех и работал `autoUpdate`:

```json
{
  "extraKnownMarketplaces": {
    "plexus": {
      "source": { "source": "github", "repo": "AidamirKaraziev/plexus" },
      "autoUpdate": true
    }
  },
  "enabledPlugins": { "plexus@plexus": true }
}
```

Закоммитьте файл. Команда `claude plugin` этот файл не читает: сама она плагин по записи не поставит.

## Как приходят обновления

`autoUpdate: true` обновляет только уже **установленный** плагин, только в интерактивной сессии (после первого сообщения, с задержкой до 10 минут). Сессия остаётся на старой версии: появится подсказка `Plugin updated`, новая версия — после `/reload-plugins` или перезапуска. `claude -p` и команды `claude plugin` фоновое обновление не запускают.

Нужна версия сейчас — руками:

```
claude plugin marketplace update plexus
claude plugin update plexus@plexus --scope project
```

Первая команда обновляет только список, вторая — плагин. Если «already at the latest version» — новой версии ещё не выпущено: новые коммиты без поднятого `version` обновлением не считаются. Изменения — в `CHANGELOG.md`.

## Лицензия

MIT, см. `LICENSE`.
