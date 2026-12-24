"""Render and explicitly publish aggregate Codex language-pilot results."""
from contextlib import contextmanager
import hashlib
import hmac
import math
import os
from pathlib import Path
import re
import stat


TITLE = "Итоги замеров языка Codex"
HEADING = "## Сравнение выборок Codex"
DECISIONS = {
    "expand": "Расширить пилот.",
    "hold": "Отложить расширение пилота.",
    "repeat": "Повторить замер.",
}
CATEGORIES = {
    "clarification": "Уточнения из-за неясного текста",
    "rework": "Переделки из-за неверного понимания",
    "planned": "Плановые решения",
    "change": "Изменения требований",
    "unknown": "Неопределённые случаи",
}
RANGES = {
    "clarification": "Диапазон уточнений на круг",
    "rework": "Диапазон переделок на круг",
}
COUNT = r"(?:0|[1-9][0-9]*)"
RATE = rf"{COUNT}\.[0-9]{{2}}"
WINDOW = re.compile("\n".join([
    "### ([^\n]+)",
    "- Зачтено — 10",
    rf"- Исключено — {COUNT}",
    *(rf"- {label} — {COUNT}" for label in CATEGORIES.values()),
    *(rf"- {label} — ({RATE})–({RATE})" for label in RANGES.values()),
    r"- Покрытие расхода — (10|[0-9])/10",
    rf"(?P<tokens>- Токены по учтённым кругам — {COUNT}\n)?",
]))


def count(value):
    if type(value) is not int or value < 0:
        raise ValueError("Ожидается целое неотрицательное число")
    return value


def range_text(bounds):
    if not isinstance(bounds, (tuple, list)) or len(bounds) != 2:
        raise ValueError("Ожидаются две границы диапазона")
    lower, upper = bounds
    try:
        valid = all(type(value) in (float, int) and math.isfinite(value) for value in bounds)
    except OverflowError:
        valid = False
    if not valid or not 0 <= lower <= upper:
        raise ValueError("Некорректные границы диапазона")
    return f"{max(0, lower):.2f}–{max(0, upper):.2f}"


def window_title(index):
    if index == 0:
        return "Исходная выборка"
    if index == 1:
        return "После пилота"
    return f"Повторный замер {index - 1}"


def render(windows: list[dict], decision: str) -> str:
    if decision not in DECISIONS:
        raise ValueError("Неизвестный код решения")
    if len(windows) < 2:
        raise ValueError("Нужны исходная выборка и выборка после пилота")
    blocks = [HEADING]
    for index, window in enumerate(windows):
        completed = count(window["completed"])
        coverage = count(window["token_coverage"])
        if completed != 10 or coverage > completed:
            raise ValueError("Нужна выборка из десяти кругов с корректным покрытием расхода")
        lines = [
            f"### {window_title(index)}",
            f"- Зачтено — {completed}",
            f"- Исключено — {count(window['incomplete'])}",
        ]
        lines.extend(f"- {label} — {count(window['categories'][key])}" for key, label in CATEGORIES.items())
        lines.extend(f"- {label} — {range_text(window['ranges'][key])}" for key, label in RANGES.items())
        lines.append(f"- Покрытие расхода — {coverage}/{completed}")
        if coverage:
            lines.append(f"- Токены по учтённым кругам — {count(window['tokens'])}")
        blocks.append("\n".join(lines))
    blocks.append(f"Решение — {DECISIONS[decision]}")
    return "\n\n".join(blocks) + "\n"


def fingerprint(report: str) -> str:
    return hashlib.sha256(report.encode("utf-8")).hexdigest()[:16]


def validate_report(report):
    sections = report.rstrip("\n").split("\n\n")
    if (len(sections) < 4 or sections[0] != HEADING or not report.endswith("\n") or report.endswith("\n\n")
            or sections[-1] not in {f"Решение — {value}" for value in DECISIONS.values()}):
        raise ValueError("Нужен отчёт из предварительного просмотра")
    for index, block in enumerate(sections[1:-1]):
        match = WINDOW.fullmatch(block + "\n")
        if (match is None or match[1] != window_title(index)
                or bool(int(match[6])) != bool(match["tokens"])
                or any(float(match[lo]) > float(match[lo + 1]) for lo in (2, 4))):
            raise ValueError("Нужен отчёт из предварительного просмотра")


@contextmanager
def directory(parent, name):
    try:
        os.mkdir(name, dir_fd=parent)
    except FileExistsError:
        pass
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def publish(root: Path, report: str, approval: str) -> Path:
    if not isinstance(approval, str) or not re.fullmatch(r"[a-f0-9]{16}", approval):
        raise ValueError("Не совпадает код предварительного просмотра")
    if not hmac.compare_digest(fingerprint(report), approval):
        raise ValueError("Не совпадает код предварительного просмотра")
    validate_report(report)
    if os.name == "nt":
        raise ValueError("Для безопасной публикации отчёта нужен Linux или macOS.")
    import fcntl
    root = root.resolve(strict=True)
    name = f"{TITLE}.md"
    content = report.encode("utf-8")
    project = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with directory(project, "vault") as vault, directory(vault, "аналитика") as notes:
            # Serialize creation as well as append, including the first publication.
            fcntl.flock(notes, fcntl.LOCK_EX)
            fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK,
                         0o644, dir_fd=notes)
            with os.fdopen(fd, "a+b") as output:
                info = os.fstat(output.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("Файл отчёта должен быть обычным файлом vault")
                fcntl.flock(output, fcntl.LOCK_EX)
                output.seek(0)
                existing = output.read()
                if not existing:
                    output.write(f"# {TITLE}\n\n".encode("utf-8") + content)
                elif b"\n" + content not in b"\n" + existing:
                    separator = b"" if existing.endswith(b"\n\n") else b"\n" if existing.endswith(b"\n") else b"\n\n"
                    output.write(separator + content)
    finally:
        os.close(project)
    return root / "vault" / "аналитика" / name
