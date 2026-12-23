"""Локальная память сессии Плексуса в каталоге Git."""

import argparse
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile


ЛИМИТ = 8 * 1024
ИМЯ = "plexus/память_сессии.md"


def путь_памяти(repo=None):
    git = subprocess.run(
        ["git", "rev-parse", "--git-path", ИМЯ],
        cwd=repo, check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return Path(repo or ".") / os.fsdecode(git.stdout.removesuffix(b"\n"))


def прочитать(путь):
    with путь.open("rb") as файл:
        данные = файл.read(ЛИМИТ + 1)
    if len(данные) > ЛИМИТ:
        raise ValueError(f"{путь}: размер превышает {ЛИМИТ} байт")
    return данные


def сводка(repo):
    """Показать краткий итог, включая записи до появления стандартных полей."""
    try:
        текст = прочитать(путь_памяти(repo)).decode("utf-8")
    except (FileNotFoundError, subprocess.CalledProcessError):
        return []
    except (OSError, ValueError):
        return ["⚠ Не удалось прочитать итог прошлой сессии."]
    поля = {
        "результат": "Сделано",
        "решение": "Решено",
        "открытый вопрос": "Осталось решить",
        "следующий шаг": "Следующий шаг",
    }
    строки = []
    запас = []
    for line in текст.splitlines():
        line = " ".join("".join(c if c.isprintable() else " " for c in line).split())
        if not line:
            continue
        key, *rest = re.split(r"[:.]| — ", line, maxsplit=1)
        value = rest[0] if rest else ""
        key = key.strip().casefold()
        if key in поля and value.strip():
            строки.append(f"{поля[key]} — {value.strip()}")
        elif key not in {"дата", "ветка", "head", "пути"}:
            запас.append(line)
    итог = строки or запас
    if not итог:
        return []
    return ["ПРОШЛАЯ СЕССИЯ", *("  " + (s if len(s) <= 240 else s[:239] + "…")
                                for s in итог[:6])]


def заменить_файл(назначение, данные):
    назначение.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=назначение.parent, delete=False) as файл:
        временный = Path(файл.name)
        try:
            файл.write(данные)
            файл.close()
            временный.replace(назначение)
        finally:
            временный.unlink(missing_ok=True)


def записать(источник, назначение):
    if источник is None:
        данные = sys.stdin.buffer.read(ЛИМИТ + 1)
        if len(данные) > ЛИМИТ:
            raise ValueError(f"stdin: размер превышает {ЛИМИТ} байт")
    else:
        данные = прочитать(источник)
    if not данные.decode("utf-8").strip():
        raise ValueError("итог сессии пуст")
    заменить_файл(назначение, данные)


def самопроверка():
    скрипт = Path(__file__).resolve()
    with tempfile.TemporaryDirectory() as каталог:
        корень = Path(каталог)
        subprocess.run(["git", "init", "-q"], cwd=корень, check=True)
        вложенный = корень / "вложенный каталог"
        вложенный.mkdir()

        def вызвать(*аргументы, cwd=корень, ввод=None):
            return subprocess.run(
                [sys.executable, str(скрипт), *аргументы],
                cwd=cwd,
                capture_output=True,
                input=ввод,
            )

        результат = вызвать("--прочитать")
        assert результат.returncode == 0 and результат.stdout == b"", результат
        источник = вложенный / "передача.md"
        данные = "память\n".encode()
        источник.write_bytes(данные)
        результат = вызвать("--записать", источник.name, cwd=вложенный)
        assert результат.returncode == 0, результат
        assert (корень / ".git" / ИМЯ).read_bytes() == данные
        результат = вызвать("--прочитать")
        assert результат.returncode == 0 and результат.stdout == данные, результат

        данные = b"x" * ЛИМИТ
        источник.write_bytes(данные)
        результат = вызвать("--записать", str(источник))
        assert результат.returncode == 0, результат
        источник.write_bytes(данные + b"x")
        результат = вызвать("--записать", str(источник))
        assert результат.returncode != 0 and str(ЛИМИТ).encode() in результат.stderr
        результат = вызвать("--прочитать", cwd=вложенный)
        assert результат.returncode == 0 and результат.stdout == данные, результат
        результат = вызвать("--записать", "-", cwd=вложенный, ввод=данные)
        assert результат.returncode == 0, результат
        данные = "итог из stdin\n".encode()
        результат = вызвать("--записать", "-", cwd=вложенный, ввод=данные)
        assert результат.returncode == 0, результат
        for ввод in (b"", b" \n", b"\xff", b"x" * (ЛИМИТ + 1)):
            результат = вызвать("--записать", "-", ввод=ввод)
            assert результат.returncode == 1, результат
            assert (корень / ".git" / ИМЯ).read_bytes() == данные

    print("Самопроверка: ок")


def main():
    парсер = argparse.ArgumentParser(description=__doc__)
    режим = парсер.add_mutually_exclusive_group(required=True)
    режим.add_argument("--записать", metavar="ФАЙЛ|-", help="прочитать итог из файла или stdin (-)")
    режим.add_argument("--прочитать", action="store_true")
    режим.add_argument("--самопроверка", action="store_true")
    параметры = парсер.parse_args()

    try:
        if параметры.самопроверка:
            самопроверка()
            return 0
        путь = путь_памяти()
        if параметры.записать is not None:
            источник = None if параметры.записать == "-" else Path(параметры.записать)
            записать(источник, путь)
        else:
            try:
                данные = прочитать(путь)
            except FileNotFoundError:
                return 0
            sys.stdout.buffer.write(данные)
    except subprocess.CalledProcessError as ошибка:
        сообщение = os.fsdecode(ошибка.stderr).strip() if ошибка.stderr else str(ошибка)
        print(сообщение, file=sys.stderr)
        return 1
    except (OSError, ValueError) as ошибка:
        print(ошибка, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
