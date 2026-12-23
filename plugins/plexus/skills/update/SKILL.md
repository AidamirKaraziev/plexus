---
name: update
description: Update Plexus to the latest version — both marketplaces (plexus, plexus-beta) that are installed and the plugin in every scope. Use when the user invokes /plexus:update, or says «обнови Плексус», «есть новая версия», "update plexus".
version: 2.0.0
---

Перед записью файлов выполни правила из `<корень Плексуса>/lib/запись.md`. Для режимов чтения это не даёт права на запись.

# Update Plexus

Корень Плексуса — `${CLAUDE_PLUGIN_ROOT}`; в Codex и OpenCode не раскрывается — бери путь из строки контекста «корень Плексуса: …», а если её нет — папку на два уровня выше этого SKILL.md.
Для команд ниже в Codex и OpenCode подставь определённый абсолютный корень вместо `${CLAUDE_PLUGIN_ROOT}`. В PowerShell перед путём к `python.cmd` ставь оператор вызова `&`.

В Codex из доверенного проекта выполни
`"<корень Плексуса>/lib/python.cmd" "<корень Плексуса>/доставка/codex/setup.py" . --update`.
Если клиент отличается от codex в PATH, передай --cli с путём к его исполняемому файлу.
Покажи версию, результат проверки и необходимость новой сессии. При конфликте
сообщи причину и сохрани настройки. На этом закончи.

In other environments, run exactly one command and print its last line as the answer:

```
bash ${CLAUDE_PLUGIN_ROOT}/lib/обновить.sh
```

Nothing else: no other files, no advice, no offers. If the script exits with a
non-zero code, show its message as is.

В Codex вместо скрипта — `codex plugin marketplace upgrade`, затем `codex plugin add plexus@plexus`; покажи последнюю строку вывода.
В OpenCode вместо скрипта — `opencode plugin update plexus`; покажи последнюю строку вывода.
