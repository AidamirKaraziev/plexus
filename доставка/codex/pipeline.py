"""Local task boundaries and safe, windowed Codex telemetry."""
import argparse
import json
import os
import re
import subprocess
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

MARKS = ".codex/pipeline.jsonl"
TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")


def duration(intervals):
    total = 0
    right = float("-inf")
    for a, b in sorted(intervals):
        total += max(0, b - max(a, right))
        right = max(right, b)
    return total


def read_events(path):
    with path.open("rb") as stream:
        for line in stream:
            try:
                row = json.loads(line)
                t = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).timestamp()
                payload = row["payload"]
                kind = payload.get("type")
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            row_type = row.get("type")
            if kind == "token_count":
                info = payload.get("info")
                if isinstance(info, dict):
                    usage = info.get("total_token_usage")
                    last = info.get("last_token_usage")
                    counters = {
                        key: usage.get(key) for key in ("total_tokens", *TOKEN_FIELDS)
                    } if isinstance(usage, dict) else None
                    yield t, row_type, kind, (
                        counters, last.get("total_tokens") if isinstance(last, dict) else None,
                        info.get("model_context_window"),
                    )
            elif row_type in ("session_meta", "compacted") or kind in ("task_started", "task_complete", "turn_aborted"):
                yield t, row_type, kind, None
            elif row_type == "turn_context":
                yield t, row_type, kind, payload.get("model")
            elif kind in ("function_call", "custom_tool_call"):
                yield t, row_type, kind, payload.get("name")


def token_delta(baseline, latest):
    if type(baseline) is int and type(latest) is int and 0 <= baseline <= latest:
        return latest - baseline
    return None


def measure(path, start, end):
    return measure_events(read_events(path), start, end)


def measure_events(events, start, end):
    baseline = latest = opened = model = None
    previous_total = context_used = context_limit = None
    compactions = 0
    model_counts = Counter()
    detail_baseline = detail_latest = {}
    spans = []
    action = "Работает"
    for t, row_type, kind, value in events:
        if t >= end:
            break
        if row_type == "session_meta" and start <= t < end:
            baseline = previous_total = 0
            detail_baseline = dict.fromkeys(TOKEN_FIELDS, 0)
        if row_type == "turn_context":
            model = value
        if row_type == "compacted":
            context_used = None
            if t >= start:
                compactions += 1
        if kind == "token_count":
            counters, used, limit = value
            if type(used) is int and used >= 0:
                context_used = used
            if type(limit) is int and limit > 0:
                context_limit = limit
            if counters is not None:
                total = counters["total_tokens"]
                if t < start:
                    detail_baseline = counters
                    if type(total) is int:
                        baseline = previous_total = total
                else:
                    detail_latest = counters
                    if type(total) is int:
                        latest = total
                        delta = token_delta(previous_total, total)
                        if delta:
                            model_counts[model if isinstance(model, str) and model else None] += delta
                        previous_total = total
        if kind == "task_started":
            opened = t
            action = "Работает"
        elif kind in ("task_complete", "turn_aborted"):
            if opened is not None and t > start:
                spans.append((max(start, opened), t))
            opened = None
            action = "Завершено" if kind == "task_complete" else "Остановлено"
        elif kind in ("function_call", "custom_tool_call") and t >= start:
            action = {"exec_command":"Терминал", "apply_patch":"Правки файлов",
                      "spawn_agent":"Запуск агента", "wait_agent":"Ожидание агента",
                      "write_stdin":"Проверка команды"}.get(value, "Вызов инструмента")
    if opened is not None:
        spans.append((max(start, opened), end))
    details = {key: token_delta(detail_baseline.get(key), detail_latest.get(key)) for key in TOKEN_FIELDS}
    tokens = token_delta(baseline, latest)
    if tokens is None or sum(model_counts.values()) > tokens:
        model_counts.clear()
    model_counts.pop(None, None)
    return dict(tokens=tokens, model=model, active=opened is not None,
                seconds=duration(spans), action=action, spans=spans, **details,
                context_used=context_used, context_limit=context_limit, compactions=compactions,
                by_model=dict(model_counts), unknown_model_tokens=(tokens or 0) - sum(model_counts.values()))


def project_view(root, sessions, thread):
    marks = root / MARKS
    if not marks.is_file() or not marks.resolve().is_relative_to(root):
        return {}
    events = []
    for line in marks.read_text().splitlines():
        try:
            item = json.loads(line)
            if item.get("thread") == thread and type(item.get("at")) in (float, int):
                events.append(item)
        except (ValueError, AttributeError):
            continue
    groups = {}
    rollouts = {}
    now = time.time()
    events.append(dict(at=now))
    for event, following in zip(events, events[1:]):
        key = event.get("stage")
        if not key or event["at"] >= following["at"]:
            continue
        for session in sessions:
            path = Path(session["path"])
            if path.stat().st_mtime < event["at"]:
                continue
            # Parse only the allowlisted telemetry once per file per snapshot.
            if path not in rollouts:
                rollouts[path] = list(read_events(path))
            row = measure_events(rollouts[path], event["at"], following["at"])
            if not row["spans"] and not row["compactions"] and all(
                row[field] is None for field in ("tokens", *TOKEN_FIELDS)
            ):
                continue
            lead = session["id"] == thread
            name = (session["agent_path"] or "").split("/")[-1]
            row.update(lead=lead, id=session["id"][-6:], parent=(session["parent_id"] or "")[-6:],
                       name="Руководитель" if lead else name or session["agent_role"] or "Исполнитель",
                       goal=event.get("goal") if lead else event.get("jobs", {}).get(name),
                       active=row["active"] and following["at"] == now)
            if not row["active"] and following["at"] != now:
                row["action"] = "Этап закрыт"
            for group in (key, key.split("-")[0], "plan"):
                groups.setdefault(group, []).append(row)
    result = {}
    for key, rows in groups.items():
        counts = [r["tokens"] for r in rows if r["tokens"] is not None]
        by_model = Counter()
        for row in rows:
            by_model.update(row["by_model"])
        details = {}
        for field in TOKEN_FIELDS:
            values = [row[field] for row in rows]
            details[field] = None if None in values else sum(values)
        result[key] = dict(seconds=duration(s for r in rows for s in r["spans"]),
                           tokens=sum(counts) if counts else None, partial=len(counts)<len(rows),
                           active=any(r["active"] for r in rows),
                           by_model=dict(by_model), unknown_model_tokens=sum(r["unknown_model_tokens"] for r in rows),
                           sessions=[{k:v for k,v in r.items() if k!="spans"} for r in rows] if "-" in key else [],
                           **details)
    return result


def exclude_journal(root):
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--git-path", "info/exclude"], cwd=root,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
        )
    except FileNotFoundError:
        return
    if result.returncode:
        return
    exclude = root / os.fsdecode(result.stdout.rstrip(b"\r\n"))
    exclude.parent.mkdir(parents=True, exist_ok=True)
    pattern = f"/{MARKS}".encode()
    lock = exclude.with_name(f"{exclude.name}.lock")
    deadline = time.monotonic() + 5
    while True:
        try:
            with lock.open("xb"):
                pass
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
    try:
        with exclude.open("a+b") as stream:
            stream.seek(0)
            existing = stream.read()
            if pattern not in existing.splitlines():
                separator = b"\n" if existing and not existing.endswith(b"\n") else b""
                stream.write(separator + pattern + b"\n")
    finally:
        lock.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("project", type=Path)
    parser.add_argument("stage", help="E50-S01 or stop")
    parser.add_argument("goal", nargs="?", default="")
    parser.add_argument("--job", action="append", default=[], help="agent_name=short task")
    args = parser.parse_args()
    if not re.fullmatch(r"E\d+-(?:S)?\d+|stop", args.stage) or not os.getenv("CODEX_THREAD_ID"):
        parser.error("Нужны CODEX_THREAD_ID и ID задачи или stop")
    root = args.project.resolve()
    target = root / MARKS
    if not target.resolve().is_relative_to(root):
        parser.error("Путь за пределами проекта")
    if args.stage == "stop" and not target.exists():
        raise SystemExit(0)
    record = dict(thread=os.environ["CODEX_THREAD_ID"], at=time.time(),
                  stage=None if args.stage=="stop" else args.stage, goal=args.goal, jobs=dict(j.split("=",1) for j in args.job))
    exclude_journal(root)
    target.parent.mkdir(exist_ok=True)
    with target.open("a", encoding="utf-8") as f:
        print(json.dumps(record, ensure_ascii=False), file=f)
