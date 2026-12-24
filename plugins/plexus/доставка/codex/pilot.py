"""Codex-only E55 baseline. Persist local closure markers and a frozen aggregate."""
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from language_metrics import LIMIT as TARGET, collect_circles

FIELDS = ("completed", "clarifications", "rework", "tokens", "token_coverage", "incomplete")
PLAN = ".claude/plan/E55-язык-базы-знаний.md"


def active(root):
    plan = root / PLAN
    if not plan.is_file() or not plan.resolve().is_relative_to(root):
        return False
    text = plan.read_text(encoding="utf-8")
    return bool(re.search(r"^- \[x\] S03 ", text, re.M | re.I)
                and re.search(r"^- \[ \] S0[45] ", text, re.M))


CATEGORIES = ("clarification", "planned", "rework", "change", "unknown")


def classify_snapshot(data, directory, resolve, *, correct=False):
    """Apply local human decisions without modifying the frozen observations."""
    if "cases" not in data:
        if resolve:
            raise ValueError("No classified cases")
        return
    cases = data.pop("cases")
    path = directory / "decisions.json"
    stored = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    originals = {c["id"]: c["category"] for c in cases}
    history = stored.get("history")
    if history is None:
        # Legacy decisions have no reliable time. Preserve them on the next edit.
        history = [dict(id=k, previous=originals[k], category=v, at=None) for k, v in stored.items()]
    decisions = {entry["id"]: entry["category"] for entry in history}
    if resolve:
        identifier, category = resolve
        if category not in CATEGORIES or identifier not in originals or (
                not correct and originals[identifier] != "unknown"):
            raise ValueError("Проверьте ID и категорию. Для исправления используйте --correct.")
        previous = decisions.get(identifier, originals[identifier])
        if identifier not in decisions or previous != category:
            history.append(dict(id=identifier, previous=previous, category=category,
                                at=datetime.now(timezone.utc).isoformat()))
            with tempfile.NamedTemporaryFile(dir=directory, delete=False, mode="w") as tmp:
                json.dump({"history": history}, tmp)
            os.replace(tmp.name, path)
            decisions[identifier] = category
    data["history"] = history
    data["assessments"] = [dict(case, current=decisions.get(case["id"], case["category"]))
                           for case in cases]
    counts = Counter()
    disputed = []
    uncertain = Counter()
    for case in cases:
        category = decisions.get(case["id"], case["category"])
        if category == "unknown":
            if case["id"] not in decisions:
                disputed.append(case)
            uncertain[case["signal"]] += 1
        counts[category] += 1
    data["ranges"] = {
        key: (counts[key] / data["completed"], (counts[key] + uncertain[signal]) / data["completed"])
        for key, signal in (("clarification", "question"), ("rework", "revision"))
    }
    data["categories"] = {key: counts[key] for key in CATEGORIES}
    data["disputed"] = disputed


def compare(before, after):
    """Report sensitivity to unclassified events, not a statistical confidence interval."""
    if not all("ranges" in window for window in (before, after)):
        return ["Сравнение недоступно. Нет классификации для одного из периодов."]
    lines = []
    uncertain = False
    for key, label in (("clarification", "Уточнения"), ("rework", "Переделки")):
        a, b = before["ranges"][key]
        c, d = after["ranges"][key]
        lines.append(f"{label} на круг · до {a:.2f}–{b:.2f} · после {c:.2f}–{d:.2f}")
        uncertain |= (a != b or c != d) and max(a, c) <= min(b, d)
    if uncertain:
        lines.append("Отложить расширение. Неопределённые случаи могут изменить вывод. Разберите их.")
    elif after["ranges"]["rework"][0] > before["ranges"]["rework"][1]:
        lines.append("Отложить расширение. Разберите рост переделок и повторите замер на следующих 10 кругах.")
    return lines


def review_lines(data):
    for case in data.get("disputed", [])[:3]:
        situation = ("Ответ на вопрос Плексуса" if case["signal"] == "question"
                     else "Просьба пересмотреть результат")
        yield f"{case['id']} · {case['at']} · {situation}. {case['reason']}"


def summary(data):
    n = data["completed"]
    print(f"Выборка · зачтено {n} · исключено {data['incomplete']} · данные о токенах {data['token_coverage']}/{n}")
    print(f"Сигналы · уточнения {data['clarifications']} · переделки {data['rework']}")
    if "categories" not in data:
        print("Для этого снимка классификация недоступна.")
        return
    counts = data["categories"]
    print(f"По причинам · неясный текст {counts['clarification']} · неверное понимание {counts['rework']}")
    print(f"Отдельно · плановые решения {counts['planned']} · изменения требований {counts['change']}")
    print(f"Не определено · {counts['unknown']} · ожидают разбора {len(data['disputed'])}")


def sample_dirs(directory):
    windows = [directory, directory / "after"]
    while (path := directory / f"repeat-{len(windows)-1}").is_dir():
        windows.append(path)
    return windows


def read_window(directory):
    snapshot = directory / "baseline-circles.json"
    if not snapshot.is_file():
        raise ValueError("Сначала завершите сбор десяти проверяемых кругов.")
    data = json.loads(snapshot.read_text(encoding="utf-8"))
    classify_snapshot(data, directory, None)
    if "ranges" not in data or data["completed"] != TARGET:
        raise ValueError("Для сравнения нужны полные классифицированные выборки.")
    return data


def monitor(root, home, thread=None, *, circle=None, action=None, started=False, defer=False,
            start=False, now=None, resolve=None, baseline=False, correct=False, window=None,
            repeat=False, report=None, approval=None, from_lock=False):
    root = root.resolve()
    if not active(root):
        # A completed plan stops automatic measurement, not access to its records.
        if not (report or window is not None or baseline) or not (root / PLAN).is_file():
            return None
    key = hashlib.sha256(os.fsencode(root)).hexdigest()
    directory = home / "plexus" / "e55" / key
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "counter.lock").open("a+b") as lock:
        # Closing the descriptor releases the lock on both platforms.
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        windows = sample_dirs(directory)
        post = (directory / "pilot-started").exists() and bool(re.search(
            r"^- \[x\] S04 ", (root / PLAN).read_text(encoding="utf-8"), re.M | re.I))
        if post and report and approval == "":
            raise ValueError("Нужен код предварительного просмотра.")
        if repeat or report:
            if not post:
                raise ValueError("Сначала завершите пилот и замер после него.")
            samples = [read_window(folder) for folder in windows]
            if repeat:
                target = directory / f"repeat-{len(windows)-1}"
                target.mkdir(mode=0o700)
                return {"message": f"Повторный замер {len(windows)-1} начат · 0/{TARGET}"}
            from pilot_report import render, fingerprint, publish
            if report == "expand" and len(compare(samples[0], samples[-1])) > 2:
                raise ValueError("Расширение отложено. Проверьте диапазоны и рост переделок.")
            text = render(samples, report)
            if approval:
                path = publish(root, text, approval)
                return {"message": f"Итоги записаны в {path}"}
            return {"message": text + "\nКод приёмки · " + fingerprint(text)}
        explicit = baseline or window is not None
        index = 0 if baseline else window if window is not None else len(windows)-1 if post else 0
        if index < 0 or index >= len(windows) or (index and not post):
            raise ValueError("Такой выборки нет.")
        target = windows[index]
        if explicit and not (target / "baseline-circles.json").is_file():
            raise ValueError("Выборка пока не собрана.")
        if index and (started or defer):
            raise ValueError("Пилот уже начат.")
        target.mkdir(mode=0o700, exist_ok=True)
        if index and circle:
            key = hashlib.sha256(circle.encode()).hexdigest()
            for previous in windows[:index]:
                ledger = previous / "circles.jsonl"
                if ledger.exists() and any(json.loads(line)["circle"] == key
                                           for line in ledger.read_text().splitlines()):
                    action = thread = circle = None
                    break
        result = update(root, home, target, thread, circle, action, started, defer, start,
                        now or datetime.now(timezone.utc), resolve, explicit, correct, from_lock)
        if index and result:
            result["after"] = True
            result["window"] = index
            result["ready"] = False
            if "snapshot" in result:
                before = read_window(directory)
                result["comparison"] = compare(before, result)
                result["offer_repeat"] = result["ranges"]["rework"][0] > before["ranges"]["rework"][0]
        return result


def update(root, home, directory, thread, circle, action, started, defer, start, now, resolve, baseline, correct, from_lock):
    snapshot = directory / "baseline-circles.json"
    accepted = directory / "pilot-started"
    if accepted.exists() and not baseline:
        return None
    reminder = directory / "remind-after"
    ledger = directory / "circles.jsonl"
    reasons = {}
    notice = None
    if not snapshot.exists():
        if started or defer or resolve:
            raise ValueError("Missing baseline")
        events = []
        if ledger.exists():
            events = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
        closing = None
        if action or circle or thread:
            if (action not in ("open", "pause", "close") or not circle or not circle.strip()
                    or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", thread or "")):
                raise ValueError("Нужны событие, круг и диалог Codex")
            # Store only a stable key, never the task title.
            key = hashlib.sha256(circle.encode()).hexdigest()
            last = next((e for e in reversed(events) if e["circle"] == key), None)
            if not last or (last["action"] != "close" and
                            (last["action"], last["thread"]) != (action, thread)):
                event = dict(circle=key, thread=thread, action=action,
                             at=datetime.now(timezone.utc).isoformat())
                if from_lock and action == "open":
                    lock_path = root / ".claude" / "locks" / (circle + ".json")
                    if (Path(circle).name != circle or lock_path.is_symlink()
                            or not lock_path.resolve().is_relative_to(root) or not lock_path.is_file()):
                        raise ValueError("Нет подтверждения взятия круга")
                    lock = json.loads(lock_path.read_text(encoding="utf-8"))
                    if not all(lock.get(k) for k in ("кто", "с", "цель")):
                        raise ValueError("Неполная запись о взятии круга")
                    event["verified_start"] = True
                with ledger.open("a", encoding="utf-8") as file:
                    file.write(json.dumps(event) + "\n")
                events.append(event)
                if action == "close":
                    closing = key
        cases = []
        data = collect_circles(root, home / "sessions", events, reasons=reasons,
                               incomplete_only=True, classifications=cases)
        notice = reasons.get(closing)
        if data["completed"] < TARGET:
            return dict(data, ready=False, notice=notice, recovered=0)
        frozen = {k: data[k] for k in FIELDS}
        frozen["cases"] = cases
        frozen["excluded"] = sorted(reasons)
        frozen["saved_utc"] = datetime.now(timezone.utc).isoformat()
        # Concurrent starts may finish the same sample. Publish only the first.
        with tempfile.NamedTemporaryFile(dir=directory, delete=False, mode="w") as tmp:
            json.dump(frozen, tmp)
        try:
            os.link(tmp.name, snapshot)
        except FileExistsError:
            pass
        finally:
            Path(tmp.name).unlink()
    data = json.loads(snapshot.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("completed") != TARGET or not all(
        type(data.get(k)) is int and data[k] >= 0 for k in FIELDS
    ):
        raise ValueError("Invalid baseline")
    if started:
        accepted.touch(mode=0o600)
        return None
    if defer:
        due = now + timedelta(days=7)
        with tempfile.NamedTemporaryFile(dir=directory, delete=False, mode="w") as tmp:
            tmp.write(due.isoformat())
        os.replace(tmp.name, reminder)
        return None
    classify_snapshot(data, directory, resolve, correct=correct)
    ready = True
    if reminder.exists():
        ready = start and now >= datetime.fromisoformat(reminder.read_text())
    excluded = set(data.pop("excluded", []))
    recovered = 0
    if excluded and ledger.is_file():
        # Keep all events for boundary checks, even for circles outside the sample.
        events = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
        current = {}
        collect_circles(root, home / "sessions", events, reasons=current, incomplete_only=True)
        closed = {e["circle"] for e in events if e["action"] == "close"}
        recovered = len((excluded & closed) - current.keys())
    return dict(data, ready=ready, snapshot=str(snapshot), recovered=recovered, notice=notice)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    group = parser.add_mutually_exclusive_group()
    for action in ("open", "pause", "close"):
        group.add_argument("--" + action, metavar="КРУГ")
    group.add_argument("--started", action="store_true", help="После согласия на запуск пилота")
    group.add_argument("--start", action="store_true", help="Обычный Start без panel")
    group.add_argument("--defer", action="store_true", help="Отложить приглашение на семь суток")
    group.add_argument("--review", action="store_true", help="Показать только спорные случаи")
    group.add_argument("--resolve", nargs=2, metavar=("ID", "CATEGORY"),
                       help="Решение человека для спорного случая. " + ", ".join(CATEGORIES))
    group.add_argument("--correct", nargs=2, metavar=("ID", "CATEGORY"), help="Исправить любую категорию")
    group.add_argument("--history", action="store_true", help="Исходные оценки и история решений")
    group.add_argument("--repeat", action="store_true", help="После разбора причин и согласия на следующие 10 кругов")
    group.add_argument("--preview", choices=("expand", "hold", "repeat"), help="Подготовить сводку без записи")
    group.add_argument("--publish", nargs=2, metavar=("DECISION", "APPROVAL"), help="Записать принятую сводку")
    parser.add_argument("--window", type=int, help="0 — до пилота, 1 — после, 2 и далее — повторы")
    parser.add_argument("--baseline", action="store_true", help="Разбор исходной десятки после пилота")
    parser.add_argument("--from-lock", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.baseline and args.window is not None:
        parser.error("Укажите только одну выборку")
    if (args.baseline or args.window is not None) and not (args.resolve or args.review or args.history or args.correct):
        parser.error("Выборка применяется с --review, --history, --correct или --resolve")
    if args.publish and (args.publish[0] not in ("expand", "hold", "repeat") or not args.publish[1]):
        parser.error("Укажите решение и код принятой сводки")
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        action = next((k for k in ("open", "pause", "close") if getattr(args, k)), None)
        result = monitor(args.project, home, os.environ.get("CODEX_THREAD_ID") if action else None,
                         circle=getattr(args, action) if action else None, action=action, started=args.started,
                         defer=args.defer, start=args.start, resolve=args.correct or args.resolve,
                         baseline=args.baseline, window=args.window, correct=bool(args.correct),
                         repeat=args.repeat, report=args.publish[0] if args.publish else args.preview,
                         approval=args.publish[1] if args.publish else None, from_lock=args.from_lock)
    except ValueError as exc:
        if str(exc) and str(exc)[0] in "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ":
            print(str(exc))
        else:
            print("Не удалось проверить данные замера Codex.")
        return 1
    except (OSError, TypeError, KeyError):
        print("Замер Codex недоступен. Проверьте журналы и локальное хранилище E55.")
        return 1
    if not result and (args.publish or args.preview or args.repeat or args.correct or args.history):
        print("Замер недоступен для текущего этапа проекта.")
        return 1
    if result:
        if "message" in result:
            print(result["message"])
            return 0
        phase = " после пилота" if result.get("after") else ""
        if result.get("window", 0) > 1:
            phase = f" · повтор {result['window']-1}"
        print(f"Замер Codex{phase} · {result['completed']}/{TARGET} завершённых кругов")
        if result["notice"]:
            print("Круг не зачтён.", result["notice"])
        if result["incomplete"]:
            print(f"Отдельно · при отборе неполная история у {result['incomplete']} закрытых кругов. В зачёт не входят.")
        if result["recovered"]:
            print(f"Из них восстановлено после фиксации выборки — {result['recovered']}. Исходная десятка сохранена.")
        if (args.history or args.correct) and "snapshot" in result:
            summary(result)
            for case in result.get("assessments", []):
                if not args.correct or case["id"] == args.correct[0]:
                    print(case["id"], case["at"], case["category"], "→", case["current"])
            for edit in result.get("history", []):
                if not args.correct or edit["id"] == args.correct[0]:
                    print(edit["at"] or "ранее", edit["id"], edit["previous"], "→", edit["category"])
        elif (args.review or args.resolve) and "snapshot" in result:
            summary(result)
            for line in review_lines(result):
                print(line)
        elif result.get("after") and "comparison" in result:
            summary(result)
            print(*result["comparison"], sep="\n")
            if result.get("offer_repeat"):
                print("После разбора причин роста переделок предложи ещё 10 кругов. Дождись согласия.")
        elif result["ready"]:
            summary(result)
            print("E55-S04 · Предложи запустить пилот после проверки исходной выборки. Дождись решения человека.")
            print("Снимок", result["snapshot"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
