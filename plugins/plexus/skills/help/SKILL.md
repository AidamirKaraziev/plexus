---
name: help
description: Cheat sheet for the user's own skills — what each command does, when to call it and in what order. Use when the user invokes /plexus:help, or says «какие у меня команды», «что делает каждый скилл», «напомни список команд», «шпаргалка по скиллам», "list my commands", "what skills do I have".
version: 1.8.0
---

Перед записью файлов выполни правила из `<корень Плексуса>/lib/запись.md`. Для режимов чтения это не даёт права на запись.

# Cheat sheet for my own commands

Корень Плексуса — `${CLAUDE_PLUGIN_ROOT}`; в Codex и OpenCode не раскрывается — бери путь из строки контекста «корень Плексуса: …», а если её нет — папку на два уровня выше этого SKILL.md.

Read the version from `${CLAUDE_PLUGIN_ROOT}/.claude-plugin/plugin.json` (field
`version`) — one read, the only tool call allowed. The source comes from the
`${CLAUDE_PLUGIN_ROOT}` path itself, no tool call: path contains
`/plugins/cache/plexus-beta/` → «бета»; `/plugins/cache/plexus/` → «релиз»;
any other path (no `plugins/cache`) → «черновик». Then print the block below
**verbatim**, with «Плексус <версия> · <источник>» as its first line, and stop.
No other files, no line of prose before or after it — one message, one screen.
The version is never written in this text: it is always read from `plugin.json`.
В OpenCode версия — из `package.json` у корня Плексуса (поле `version`, путь — из строки контекста «корень Плексуса: …»); источник — по суффиксу `-beta.` в версии: есть суффикс → «бета», нет → «релиз».

```
Плексус <версия> · <источник>

МОИ КОМАНДЫ

ХОД РАБОТЫ   /plexus:start → работу делают работники → /plexus:end забирает и коммитит
             служебные команды вызываются автоматически

СЕССИЯ    /plexus:start   вход: состояние проекта, один вопрос вариантами, передача работы;
                          плана нет — подготовит, открытый круг предложит для выбора
          /plexus:end     выход: проверки по файлу круга, итог с расходом, знание,
                          перенос принятого, коммит, уборка, сохранение итога даже без круга
          /plexus:commit-message  текст коммита отдельно, посреди работы; сам не коммитит

КРУГ      /plexus:task    собрать задание: вопросы до 100 %, файл в круги/ базы
                          с задачами «готово, когда» и командой проверки;
                          после «утверждаю» раздаёт задачи работникам и ведёт экран
          /plexus:analyst разбор сессий на паттерны, предложения правок скиллам

ФУНДАМЕНТ /plexus:architect  аудит по областям параллельно, баллы, спорное по одному;
                             в vault аудит и ADR, AGENTS.md по папкам, эпик «Фундамент»

ПЛАН      /plexus:roadmap        создать план, нарезать эпик на этапы
          /plexus:roadmap sync   свести план с ledger и git
          /plexus:status         что в работе, что дальше, расход по областям

ЗНАНИЕ    /plexus:note    одна заметка в vault и строка в проект.md
          /plexus:map     карта базы: какие папки, что куда, сколько заметок

НАСТРОЙКА /plexus:init    завести проект: база знаний, план, ledger, хук
          /plexus:update  обновить Плексус до последней версии, потом перезапуск Claude
          /plexus:help    этот экран

ЧАСТОТА   каждую сессию: start, end
          раз в неделю: roadmap sync
```

The screen is hand-written, not generated: a new skill in the plugin's `skills/`
means one more line here, added by hand when the skill is added.

## When asked about one command

`/plexus:help end` or «что делает end» — then the block above is not
printed at all. Read that one `SKILL.md` (`${CLAUDE_PLUGIN_ROOT}/skills/<имя>/SKILL.md`) and
answer in at most 12 lines: what it does, when to call it, what it touches,
what it deliberately does not do. No advice afterwards.

## Never

- Never edit a skill, the plan, the ledger or the vault; this screen is read-only.
- Never run a command to build the screen — it is already written above; the only read is the version in `plugin.json`.
- Never list built-in or plugin skills; these are the user's own commands only.
- Do not offer to run any of the listed commands. The user reads and picks.
