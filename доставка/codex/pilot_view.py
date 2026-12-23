"""Read-only, aggregate projection of the local Codex language pilot."""
from collections import Counter
from copy import deepcopy
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
from time import monotonic

from language_metrics import collect_circles
from pilot import CATEGORIES, FIELDS, PLAN, TARGET, active, classify_snapshot, sample_dirs


PUBLIC_REASONS = {
    "Некорректная отметка круга",
    "Нет границы между сегментами круга",
    "Нет согласованных границ открытия и закрытия",
    "Пересечение кругов в одном диалоге",
    "Нет отметки паузы или закрытия сегмента",
    "Нет явного запуска круга до открытия",
    "Журнал повреждён или его записи нельзя разделить по времени",
    "Нет записей между открытием и закрытием сегмента",
    "Нет отметки открытия круга",
    "Нет журнала одного из сегментов круга",
    "Нет содержательной переписки по кругу",
}


def view(status, windows=None):
    return {"status": status, "target": TARGET, "windows": windows or []}


def local(path, base):
    if not path.resolve().is_relative_to(base):
        raise ValueError("Файл замера за пределами локального каталога")
    return path


def storage(path, home):
    if local(path, home).resolve() != path:
        raise ValueError("Ссылка в локальном хранилище замера")
    return path


def finished(text, stage):
    return bool(re.search(rf"^- \[x\] {stage} ", text, re.M | re.I))


def count(value):
    if type(value) is not int or value < 0:
        raise ValueError("Некорректный счётчик замера")
    return value


def bounds(values):
    if (not isinstance(values, (tuple, list)) or len(values) != 2
            or not all(type(value) in (float, int) and math.isfinite(value) for value in values)
            or not 0 <= values[0] <= values[1]):
        raise ValueError("Некорректный диапазон замера")
    return list(values)


@lru_cache(maxsize=32)
def measure(root, sessions, ledger, signature, period, include_cases):
    # Signature notices edits to the ledger. The period refreshes late rollout writes.
    events = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
    cases = [] if include_cases else None
    reasons = {}
    totals = collect_circles(root, sessions, events, reasons=reasons,
                             incomplete_only=True, classifications=cases)
    closed = {event["circle"] for event in events if event["action"] == "close"}
    return totals, cases, reasons, closed


def read_window(root, home, directory):
    storage(directory, home)
    snapshot = storage(directory / "baseline-circles.json", home)
    storage(directory / "decisions.json", home)
    ledger = storage(directory / "circles.jsonl", home)
    frozen = snapshot.is_file()
    reasons = {}
    recovered = 0
    data = {}
    if frozen:
        data = json.loads(snapshot.read_text(encoding="utf-8"))
        if data.get("completed") != TARGET:
            raise ValueError("Некорректный снимок замера")
    if ledger.is_file():
        stat = ledger.stat()
        signature = (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
        totals, cases, reasons, closed = measure(root, home / "sessions", ledger, signature,
                                                 int(monotonic() // 15), not frozen)
        if frozen:
            if "excluded" in data:
                excluded = set(data["excluded"])
                recovered = len((excluded & closed) - reasons.keys())
                reasons = {circle: reason for circle, reason in reasons.items() if circle in excluded}
        else:
            data = dict(totals, cases=deepcopy(cases))

    classified = "cases" in data or not frozen
    if "cases" in data and data.get("completed", 0):
        classify_snapshot(data, directory, None)
    categories = data.get("categories", {})
    ranges = data.get("ranges", {})
    disputed = data.get("disputed", [])
    histogram = Counter(
        reason if reason in PUBLIC_REASONS else "Другая причина незачёта"
        for reason in reasons.values()
    )
    public = {key: count(data.get(key, 0)) for key in (*FIELDS, "pending")}
    if public["completed"] > TARGET or public["token_coverage"] > public["completed"]:
        raise ValueError("Некорректное покрытие замера")
    return dict(public, recovered=recovered, frozen=frozen, classified=classified,
                categories={key: count(categories.get(key, 0)) for key in CATEGORIES},
                ranges={key: bounds(ranges.get(key, (0, 0))) for key in ("clarification", "rework")},
                disputed=len(disputed) if isinstance(disputed, list) else count(disputed),
                reasons=dict(sorted(histogram.items())))


def pilot_view(root: Path) -> dict:
    """Return local pilot windows in baseline, after, and repeat order."""
    try:
        root = root.resolve()
        plan = local(root / PLAN, root)
        if not plan.is_file():
            return view("inactive")
        text = plan.read_text(encoding="utf-8")
        done = finished(text, "S05")
        if not done and not active(root):
            return view("inactive")
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
        key = hashlib.sha256(os.fsencode(root)).hexdigest()
        directory = storage(home / "plexus" / "e55" / key, home)
        accepted = storage(directory / "pilot-started", home).is_file()
        folders = sample_dirs(directory)
        post = (accepted and finished(text, "S04")) or (done and folders[1].is_dir())
        status = "done" if done else "pilot" if accepted else "active"
        return view(status, [read_window(root, home, folder)
                             for folder in (folders if post else folders[:1])])
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, OverflowError):
        return view("unavailable")
