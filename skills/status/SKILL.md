---
name: status
description: Show the state of the project on one dense screen — what is in progress, what comes next in the plan, hours and tokens spent per area. Reads only .claude/plan and .claude/ledger.jsonl; never the project code. Use when the user invokes /plexus:status, or says «где мы», «что осталось», «сколько потратили», «покажи прогресс», "where are we", "show progress".
version: 1.5.0
---

Перед записью файлов выполни правила из `<корень Плексуса>/lib/запись.md`. Для режимов чтения это не даёт права на запись.

# Project status

Корень Плексуса — `${CLAUDE_PLUGIN_ROOT}`; в Codex и OpenCode не раскрывается — бери путь из строки контекста «корень Плексуса: …», а если её нет — папку на два уровня выше этого SKILL.md.
Для команд ниже в Codex и OpenCode подставь определённый абсолютный корень вместо `${CLAUDE_PLUGIN_ROOT}`. В PowerShell перед путём к `python.cmd` ставь оператор вызова `&`.

Budget for one call: **no more than 4k tokens**. That holds because the numbers
are computed by scripts and the model only lays them out on screen. No file
outside the list below is opened, except for the Codex usage instructions and command below.

Speak Russian to the user throughout.

В Codex получи и покажи расход по `<корень Плексуса>/lib/расход.md`.

## Read exactly this

```
"${CLAUDE_PLUGIN_ROOT}/lib/python.cmd" "${CLAUDE_PLUGIN_ROOT}/lib/counters.py"          # recount n/m in roadmap
"${CLAUDE_PLUGIN_ROOT}/lib/python.cmd" "${CLAUDE_PLUGIN_ROOT}/lib/streams.py"           # epics Сейчас/Дальше + next stage, worktree, inbox
"${CLAUDE_PLUGIN_ROOT}/lib/python.cmd" "${CLAUDE_PLUGIN_ROOT}/lib/spend.py"             # spend per area and per stage branch
"${CLAUDE_PLUGIN_ROOT}/lib/python.cmd" "${CLAUDE_PLUGIN_ROOT}/lib/vault.py"             # knowledge base: folders + counts
cat .claude/plan/roadmap.md
git status --short | head -5
tail -3 .claude/ledger.jsonl
```

Do **not** open epic sub-plans — `counters.py` already returned the next stage.
The one exception is `/plexus:status E01`: then read that single sub-plan and show all
of its stages.

No `.claude/plan/roadmap.md` — report the missing plan and stop. Обычный вход через `/plexus:start` выполнит подготовку.

## How to render it

One block of monospaced text, no markdown tables, no prose around it. A section
with nothing in it is dropped whole. Labels stay Russian.

```
ASTRA · feat/clean-chat-and-gifts · 8 сен

СЕЙЧАС   E01 Подарки  4/6  ████████████░░░░░░
         → S03 напоминание получателю через 24ч · back
         ⚠ общая область back с E02 · db-этапы открыты и в E02
         inbox 2

ДАЛЬШЕ   E02 Админка   0/5 · back
         E03 Профиль   0/4 · front

РАСХОД   back  ██████████░░░░░░░░  12.4 ч   8.1M  этапов 6
         front ████░░░░░░░░░░░░░░   4.9 ч   3.2M  этапов 3
         llm   ██░░░░░░░░░░░░░░░░   2.1 ч   4.4M  этапов 1
         ИТОГО                     19.4 ч  15.7M  этапов 10
         E01-S03 ████████░░░░░░░░░░   5.1 ч   3.9M  сессий 1
         E01-S02 ██████░░░░░░░░░░░░   3.8 ч   2.7M  сессий 1
         main    ████░░░░░░░░░░░░░░   2.6 ч   1.4M  сессий 3

ЗНАНИЕ   решения 4 · баги 2 · приёмы 1 · интеграции 0     всего 7

ХВОСТЫ   2 файла не закоммичены
         5 сессий вне учёта — этап не закрывали через /plexus:end
```

Screen rules:

- 20 lines maximum; over budget means cutting `ДАЛЬШЕ`, never `СЕЙЧАС`;
- `ЗНАНИЕ` is one line, folders and counts exactly as `vault.py` printed them.
  The guard refused — drop the block whole and say nothing about it, except a
  base that does not exist at all: that is one line under `ХВОСТЫ`,
  «базы знаний нет»;
- percentages and bars come from the scripts — never compute them yourself;
- the branch lines are the `ПО ВЕТКАМ` block of `spend.py`, verbatim, under
  `ИТОГО`; `main` is the sessions before streams and the main-checkout work.
  Over the 20-line budget — keep the top three branches and drop the rest;
- `⚠` is the line `streams.py` printed for that epic, verbatim — two streams
  «Сейчас» share an area on their next stages, or both hold open `db` stages.
  No line printed — no `⚠` on screen;
- `inbox N` is printed by `streams.py` for that epic when it has one;
  no such line — it is dropped;
- after the block, nothing. No conclusions, no advice, no «дай знать, если».

## When something does not add up

One line under `ХВОСТЫ`, without investigating: «план и ledger разошлись —
`/plexus:roadmap sync`». This skill cannot fix discrepancies and should not try.

## Never

- Never commit, never edit the plan, never tick a checkbox.
- Never work out a `⚠` yourself from areas or sub-plans — only what `streams.py` printed.
- Never read code, notes or specs — not for a single line of this screen. The
  knowledge block comes from `vault.py`, never from opening the vault itself.
- Never compute time or tokens yourself: numbers come only from `spend.py`.
- Do not add advice about what to do next. The next stage is already on screen.
