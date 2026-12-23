#!/usr/bin/env python3
"""Проверка связи критериев приёмки с задачами круга."""

import argparse
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

from аналитика_заметки import КРИТЕРИЙ, раздел


ПОЛЕ = re.compile(r"критерии:[ \t]*(К[1-9][0-9]*(?:[ \t]*,[ \t]*К[1-9][0-9]*)*)[ \t]*")
ОГРАДА = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def без_блоков_кода(текст: str) -> str:
    строки = []
    ограда = ""
    for строка in текст.splitlines():
        совпадение = ОГРАДА.match(строка)
        if ограда:
            if совпадение:
                знак, хвост = совпадение.groups()
                if знак.startswith(ограда) and not хвост.strip():
                    ограда = ""
        elif совпадение:
            ограда = совпадение[1]
        else:
            строки.append(строка)
    return "\n".join(строки)


def пропуски(аналитика: Path, круг: Path) -> list[int]:
    текст = без_блоков_кода(аналитика.read_text(encoding="utf-8"))
    критерии = {
        int(совпадение[1])
        for строка in раздел(текст, "Критерии приёмки").splitlines()
        if (совпадение := КРИТЕРИЙ.match(строка))
    }
    if not критерии:
        raise ValueError(f"{аналитика}: нет критериев приёмки К1…")

    текст = без_блоков_кода(круг.read_text(encoding="utf-8"))
    покрыты = set()
    в_задаче = False
    for строка in раздел(текст, "Задачи").splitlines():
        if строка.startswith("### "):
            в_задаче = bool(строка[4:].strip())
        elif строка.startswith("# "):
            break
        elif в_задаче and (поле := ПОЛЕ.fullmatch(строка)):
            покрыты.update(int(код.strip()[1:]) for код in поле[1].split(","))
    return sorted(критерии - покрыты)


def самопроверка() -> None:
    with TemporaryDirectory() as папка:
        аналитика = Path(папка) / "аналитика.md"
        круг = Path(папка) / "круг.md"
        аналитика.write_text("## Критерии приёмки\n- К1. Первый\n* К2. Второй\n",
                             encoding="utf-8")
        задачи = (
            "## Решено до старта\nкритерии: К2\n"
            "## Задачи\nкритерии: К2\n"
            "### Первая задача\nготово, когда: К2 выполнен\n"
            "```markdown\nкритерии: К2\n```\n"
        )
        конец = "\n## Вопросы\n### Вопрос\nкритерии: К2\n"
        for поля, ожидаются in (
            ("критерии: К1", [2]),
            ("критерии: К10", [1, 2]),
            ("критерии: К1, К2", []),
            ("критерии: К1\n### Вторая задача\nкритерии: К2", []),
        ):
            круг.write_text(задачи + поля + конец, encoding="utf-8")
            результат = пропуски(аналитика, круг)
            if результат != ожидаются:
                raise ValueError(f"{поля}: ожидались {ожидаются}, получены {результат}")
        круг.write_text("", encoding="utf-8")
        if пропуски(аналитика, круг) != [1, 2]:
            raise ValueError("пустой круг должен дать все пропуски")
        аналитика.write_text("", encoding="utf-8")
        try:
            пропуски(аналитика, круг)
        except ValueError:
            pass
        else:
            raise ValueError("пустая аналитика должна дать ошибку")


def main() -> int:
    парсер = argparse.ArgumentParser(description=__doc__)
    парсер.add_argument("аналитика", type=Path, nargs="?")
    парсер.add_argument("круг", type=Path, nargs="?")
    парсер.add_argument("--самопроверка", action="store_true", dest="самопроверка")
    args = парсер.parse_args()
    if args.самопроверка:
        if args.аналитика is not None or args.круг is not None:
            парсер.error("--самопроверка запускается без путей")
    elif args.аналитика is None or args.круг is None:
        парсер.error("укажите два пути: аналитика круг")

    try:
        if args.самопроверка:
            самопроверка()
            print("Самопроверка пройдена")
            return 0
        пропущены = пропуски(args.аналитика, args.круг)
    except (OSError, ValueError) as ошибка:
        print(ошибка, file=sys.stderr)
        return 2

    if пропущены:
        print("Пропущенные критерии: " + ", ".join(f"К{номер}" for номер in пропущены))
        return 1
    print("Все критерии покрыты задачами")
    return 0


if __name__ == "__main__":
    sys.exit(main())
