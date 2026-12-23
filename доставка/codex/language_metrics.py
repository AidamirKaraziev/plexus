"""Aggregate the local Codex language pilot without exporting transcript contents."""
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess


LIMIT = 10
COMMAND = re.compile(
    r"^\s*(?:\[?\$|/)plexus:(start|task|end)(?=$|\s|\]\()"
)
QUESTION_TOOLS = {"AskUserQuestion", "request_user_input", "request_user_input_async"}
OBJECTION = re.compile(
    r"неправильно|не то\b|не так\b|не годится|так не пойд[её]т|"
    r"переделай|верни как было|you misunderstood|that's wrong|redo\b", re.I
)
REQUIREMENT_CHANGE = re.compile(r"нов(?:ое|ые) требован|передумал|changed (?:my mind|the requirements)", re.I)
SELF_EDIT = re.compile(r"сам\w*\s+(?:поправ|исправ|подправ|отредактир|измен)", re.I)
PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.M)

AMBIGUITY = re.compile(
    r"что (?:ты|вы) име(?:ешь|ете) в виду|что имеется в виду|"
    r"что означает|неясно|двусмыслен|неоднознач|уточни(?:те)? (?:что|какой|какие|как)\b|"
    r"what (?:do you mean|does .+ mean)|ambiguous|unclear", re.I
)
PLANNED = re.compile(
    r"подтверд(?:и|ите|ишь)|согласу(?:ем|й|йте)|утвержда(?:ем|ете)|"
    r"выбер(?:и|ите) (?:вариант|подход|способ|порядок)|"
    r"какой вариант (?:выбира(?:ем|ете)|предпочитаете)|"
    r"approve|confirm (?:the|this)|which option (?:do you prefer|should we choose)", re.I
)
ORIGINAL_REQUEST = re.compile(
    r"я просил[аи]?\b|в исходном (?:задании|запросе)|изначально (?:я|просил|требовал)|"
    r"неверно понял|не так понял|неправильно понял|"
    r"i(?: originally)? asked|original (?:request|requirement)|you misunderstood", re.I
)
NEW_REQUIREMENT = re.compile(
    r"измен(?:илось|ились|ил[аи]?|яем) требован|"
    r"смен(?:им|ил[аи]?) (?:цель|требован)|теперь вместо|"
    r"добав(?:им|ь|ьте) новое требован|"
    r"new requirement|instead,? (?:now|let.s)|change (?:the|our) requirements", re.I
)
CLASSIFICATION_REASONS = {
    "clarification": "Вопрос о значении или неоднозначности запроса",
    "planned": "Выбор варианта или согласование следующего шага",
    "rework": "Исправление со ссылкой на исходное задание",
    "change": "Пользователь явно изменил требования",
    "unknown": "Недостаточно однозначных признаков причины",
}


def object_value(value):
    return value if isinstance(value, dict) else {}


def user_command(text):
    match = COMMAND.match(text)
    if not match:
        return None
    if match[1] == "start":
        tail = text[match.end():].lstrip()
        if tail.startswith("]("):
            _, _, tail = tail.partition(")")
        if re.match(r"^\s*panel\b", tail, re.I):
            return None
    return match[1]


def message_text(payload):
    parts = payload.get("content")
    if not isinstance(parts, list):
        return ""
    return "\n".join(
        part["text"] for part in map(object_value, parts)
        if part.get("type") in {"input_text", "output_text"} and isinstance(part.get("text"), str)
    ).strip()


def timestamp(value):
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except (ValueError, OverflowError):
            pass
    return datetime.max.replace(tzinfo=timezone.utc)


@contextmanager
def rollout_stream(path, zstd):
    if path.suffix == ".jsonl":
        with path.open("rb") as stream:
            yield stream
    else:
        with subprocess.Popen([zstd, "-dc", "--", str(path)], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as process:
            try:
                yield process.stdout
            finally:
                if process.poll() is None:
                    process.terminate()


def entries(stream):
    for line in stream:
        try:
            yield object_value(json.loads(line))
        except (ValueError, UnicodeError):
            continue


def tool_answer(payload):
    output = payload.get("output")
    if isinstance(output, str):
        try:
            output = json.loads(output)
        except ValueError:
            return False
    answers = object_value(object_value(output).get("answers"))
    return any(isinstance(values, list) and any(isinstance(value, str) and value.strip() for value in values)
               for values in (object_value(answer).get("answers") for answer in answers.values()))


def session_metadata(first, root):
    if first.get("type") != "session_meta":
        return None
    meta = object_value(first.get("payload"))
    session_id, cwd = meta.get("id"), meta.get("cwd")
    source = meta.get("source")
    if (not isinstance(session_id, str) or not session_id
            or meta.get("parent_thread_id")
            or source not in (None, "vscode", "cli", "app", "desktop", "tui")
            or meta.get("thread_source") not in (None, "user")
            or not isinstance(cwd, str) or not Path(cwd).is_absolute()
            or Path(cwd).resolve() != root):
        return None
    return session_id, timestamp(meta.get("timestamp", first.get("timestamp")))


def human_message(text):
    return bool(text) and not text.startswith((
        "<environment_context>", "<INSTRUCTIONS>", "# AGENTS.md instructions",
        "<user_shell_command>", "<skill>"))


def accumulated_tokens(payload):
    total = object_value(object_value(payload.get("info")).get("total_token_usage")).get("total_tokens")
    return total if type(total) is int and total >= 0 else None


def inspect_rollout(stream, root):
    rows = entries(stream)
    meta = session_metadata(next(rows, {}), root)
    return inspect_rows(rows, *meta) if meta else None


def inspect_rows(rows, session_id, start, started=False):
    closed = engaging = question = False
    end_turn = None
    turn = None
    turn_started = False
    ending = False
    clarifications = rework = 0
    tokens = None
    question_calls, seen, patch_files = set(), set(), set()
    length = 0
    for length, row in enumerate(rows, 1):
        payload = object_value(row.get("payload"))
        kind = payload.get("type")
        if row.get("type") == "event_msg":
            if kind == "task_started":
                turn = payload.get("turn_id")
                turn_started = True
                closed = False
            elif kind in {"task_complete", "turn_aborted"}:
                if ending and payload.get("turn_id") == end_turn:
                    closed = kind == "task_complete" and not payload.get("error")
                    ending = False
                turn_started = False
            elif kind == "token_count":
                total = accumulated_tokens(payload)
                if total is not None:
                    tokens = total
            continue
        if row.get("type") != "response_item":
            continue
        uid = payload.get("id")
        key = (kind, uid) if isinstance(uid, str) else None
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        if kind == "message":
            text = message_text(payload)
            role = payload.get("role")
            if role == "user" and human_message(text):
                command = user_command(text)
                if not started:
                    started = command in {"start", "task"}
                    continue
                closed = False
                ending = command == "end" and turn_started
                end_turn = turn
                if command is None and question:
                    clarifications += 1
                question = False
                question_calls.clear()
                if engaging and not command and not REQUIREMENT_CHANGE.search(text):
                    if OBJECTION.search(text) or (SELF_EDIT.search(text) and any(p in text for p in patch_files)):
                        rework += 1
                patch_files.clear()
                engaging = False
            elif role == "assistant" and started and text:
                engaging = True
                question |= text.endswith("?")
        elif started and kind in {"function_call", "custom_tool_call"}:
            name, call = payload.get("name"), payload.get("call_id")
            if isinstance(call, str) and isinstance(name, str) and name.rsplit("__", 1)[-1] in QUESTION_TOOLS:
                question_calls.add(call)
                question = True
            if name == "apply_patch":
                patch = payload.get("input", payload.get("arguments"))
                if isinstance(patch, str):
                    patch_files.update(PATCH_FILE.findall(patch))
                    engaging = True
        elif started and kind in {"function_call_output", "custom_tool_call_output"}:
            call = payload.get("call_id")
            if isinstance(call, str) and call in question_calls and tool_answer(payload):
                clarifications += 1
                question = False
                question_calls.clear()
    if not started:
        return None
    return session_id, (start, length,
                        closed, clarifications, rework, tokens)


def collect(root: Path, sessions: Path | None = None, closed: set[str] | None = None) -> dict:
    """Return counts over the first ten completed, distinct pilot dialogues."""
    root = root.resolve()
    if sessions is None:
        sessions = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    rollouts = {}
    paths, zstd = rollout_paths(sessions)
    for path in paths:
        try:
            with rollout_stream(path, zstd) as stream:
                result = inspect_rollout(stream, root)
        except (OSError, RuntimeError, ValueError):
            continue
        if result:
            session_id, item = result
            if session_id not in rollouts or item[1] > rollouts[session_id][1]:
                rollouts[session_id] = item

    active = os.environ.get("CODEX_THREAD_ID")
    totals = dict(completed=0, clarifications=0, rework=0, tokens=0, token_coverage=0, pending=0)
    for session_id, (_, _, ended, questions, rewrites, tokens) in sorted(
            rollouts.items(), key=lambda pair: (pair[1][0], pair[0])):
        finished = session_id in closed if closed is not None else ended and session_id != active
        if not finished:
            totals["pending"] += 1
        elif totals["completed"] < LIMIT:
            totals["completed"] += 1
            totals["clarifications"] += questions
            totals["rework"] += rewrites
            if tokens is not None:
                totals["tokens"] += tokens
                totals["token_coverage"] += 1
    return totals


def rollout_paths(sessions):
    zstd = shutil.which("zstd")
    paths = sorted(sessions.rglob("rollout-*.jsonl"))
    if zstd:
        paths.extend(sorted(sessions.rglob("rollout-*.jsonl.zst")))
    return paths, zstd


@dataclass
class Segment:
    circle: str
    thread: str
    opened: datetime
    first: bool
    ended: datetime | None = None
    previous_end: datetime | None = None
    verified_start: bool = False


def circle_segments(events):
    grouped = defaultdict(set)
    closed = {}
    invalid = {}
    verified = set()
    for event in map(object_value, events):
        circle, thread = event.get("circle"), event.get("thread")
        action = event.get("action")
        if not isinstance(circle, str) or not circle or action not in ("open", "pause", "close"):
            continue
        at = timestamp(event.get("at"))
        if action == "close":
            closed[circle] = min(at, closed.get(circle, at))
        if not isinstance(thread, str) or not thread or at == timestamp(None):
            invalid.setdefault(circle, "Некорректная отметка круга")
            grouped[circle]
            continue
        grouped[circle].add((at, action, thread))
        if action == "open" and event.get("verified_start") is True:
            verified.add((circle, thread, at))

    by_circle = {}
    by_thread = defaultdict(list)
    for circle, lifecycle in grouped.items():
        segments = []
        active = None
        for at, action, thread in sorted(lifecycle):
            if action == "open":
                if active is not None:
                    if active.thread != thread:
                        invalid.setdefault(circle, "Нет границы между сегментами круга")
                    continue
                active = Segment(circle, thread, at, not segments,
                                 verified_start=(circle, thread, at) in verified)
                segments.append(active)
                by_thread[thread].append(active)
            elif active is None or active.thread != thread or active.opened >= at:
                invalid.setdefault(circle, "Нет согласованных границ открытия и закрытия")
            else:
                active.ended = at
                active = None
            if action == "close":
                break
        by_circle[circle] = segments

    for segments in by_thread.values():
        segments.sort(key=lambda segment: (segment.opened, segment.circle))
        # Track the furthest boundary, including overlaps from non-adjacent intervals.
        previous = None
        for segment in segments:
            if previous:
                boundary = previous.ended
                if boundary is None or boundary >= segment.opened:
                    for candidate in (previous.circle, segment.circle):
                        invalid.setdefault(candidate, "Пересечение кругов в одном диалоге")
                segment.previous_end = boundary
            if (previous is None or (previous.ended is not None
                                     and (segment.ended is None or segment.ended > previous.ended))):
                previous = segment
    return by_circle, closed, invalid


def timed_rollout(stream, root, threads):
    first_line = stream.readline()
    first = next(entries([first_line]), {})
    meta = session_metadata(first, root)
    if not meta or meta[0] not in threads:
        return None
    rows = []
    bad = []
    previous_time = meta[1] if meta[1] != timestamp(None) else None
    seen = set()
    gap = False
    for line in stream:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except (ValueError, UnicodeError):
            gap = True
            continue
        if not isinstance(row, dict):
            gap = True
            continue
        payload = object_value(row.get("payload"))
        kind = payload.get("type")
        relevant = row.get("type") == "response_item" and (
            (kind == "message" and payload.get("role") in ("user", "assistant"))
            or kind in ("function_call", "custom_tool_call", "function_call_output", "custom_tool_call_output"))
        token = row.get("type") == "event_msg" and kind == "token_count"
        if not relevant and not token:
            continue
        at = timestamp(row.get("timestamp"))
        if at == timestamp(None):
            gap |= relevant
            continue
        if gap:
            bad.append((previous_time, at))
            gap = False
        if previous_time is not None and at < previous_time:
            bad.append((at, previous_time))
        previous_time = at
        uid = payload.get("id")
        key = (kind, uid) if isinstance(uid, str) and uid and relevant else None
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        rows.append((at, row))
    if gap:
        bad.append((previous_time, None))
    rows.sort(key=lambda item: item[0])
    return meta[0], (rows, bad)


def stage_rollouts(root, sessions, threads):
    logs = {}
    paths, zstd = rollout_paths(sessions)
    for path in paths:
        try:
            with rollout_stream(path, zstd) as stream:
                result = timed_rollout(stream, root, threads)
        except (OSError, RuntimeError, ValueError):
            continue
        if result:
            thread, log = result
            old = logs.get(thread)
            if old is None or len(log[0]) > len(old[0]):
                logs[thread] = log
            elif len(log[0]) == len(old[0]) and log != old:
                # Diverging copies with the same coverage cannot be separated safely.
                logs[thread] = (old[0], [(None, None)])
    return logs


def question_kind(text):
    unclear, planned = bool(AMBIGUITY.search(text)), bool(PLANNED.search(text))
    if unclear == planned:
        return "unknown"
    return "clarification" if unclear else "planned"


def questionnaire_text(payload):
    value = payload.get("arguments", payload.get("input", ""))
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return value
    questions = object_value(value).get("questions")
    if not isinstance(questions, list):
        return ""
    return " ".join(
        item[field] for item in map(object_value, questions)
        for field in ("header", "question", "title") if isinstance(item.get(field), str)
    )


def signal_cases(segment, rows):
    cases = []
    pending = []
    question_calls, seen_calls, patch_files = set(), set(), set()
    seen_messages = set()
    serials = defaultdict(int)
    engaging = False

    def add(signal, category, at):
        when = at.isoformat()
        serial = serials[(signal, when)]
        serials[(signal, when)] += 1
        identity = json.dumps([segment.circle, segment.thread, signal, when, serial], ensure_ascii=False)
        cases.append({
            "id": hashlib.sha256(identity.encode()).hexdigest()[:16],
            "category": category, "signal": signal, "at": when,
            "reason": CLASSIFICATION_REASONS[category],
        })

    def answered():
        if pending:
            categories = {kind for _, kind in pending}
            category = next(iter(categories)) if len(categories) == 1 else "unknown"
            add("question", category, pending[0][0])
        pending.clear()
        question_calls.clear()

    for at, row in rows:
        if row.get("type") != "response_item":
            continue
        payload = object_value(row.get("payload"))
        kind = payload.get("type")
        if kind == "message":
            text = message_text(payload)
            role = payload.get("role")
            key = (at, role, text)
            if key in seen_messages:
                continue
            seen_messages.add(key)
            if role == "assistant" and text:
                engaging = True
                if text.endswith("?"):
                    pending.append((at, question_kind(text)))
            elif role == "user" and human_message(text):
                if user_command(text):
                    pending.clear()
                    question_calls.clear()
                else:
                    answered()
                    change = REQUIREMENT_CHANGE.search(text) or NEW_REQUIREMENT.search(text)
                    original = ORIGINAL_REQUEST.search(text)
                    revision = bool(engaging and (
                        OBJECTION.search(text) or re.search(r"неверно понял|не так понял|you misunderstood", text, re.I)
                        or (SELF_EDIT.search(text) and any(path in text for path in patch_files))))
                    if change or revision:
                        if change and original:
                            category = "unknown"
                        elif change:
                            category = "change"
                        elif original:
                            category = "rework"
                        else:
                            category = "unknown"
                        add("revision", category, at)
                patch_files.clear()
                engaging = False
        elif kind in ("function_call", "custom_tool_call"):
            name, call = payload.get("name"), payload.get("call_id")
            if (isinstance(call, str) and call not in seen_calls and isinstance(name, str)
                    and name.rsplit("__", 1)[-1] in QUESTION_TOOLS):
                seen_calls.add(call)
                question_calls.add(call)
                pending.append((at, question_kind(questionnaire_text(payload))))
            if name == "apply_patch":
                patch = payload.get("input", payload.get("arguments"))
                if isinstance(patch, str):
                    patch_files.update(PATCH_FILE.findall(patch))
                    engaging = True
        elif kind in ("function_call_output", "custom_tool_call_output"):
            call = payload.get("call_id")
            if isinstance(call, str) and call in question_calls and tool_answer(payload):
                answered()
    return sorted(cases, key=lambda case: case["at"])


def segment_metrics(segment, log, classify=False):
    rows, bad = log
    kickoff = None
    for at, row in rows:
        if at > segment.opened:
            break
        if segment.previous_end is not None and at <= segment.previous_end:
            continue
        payload = object_value(row.get("payload"))
        if row.get("type") == "response_item" and payload.get("type") == "message" and payload.get("role") == "user":
            command = user_command(message_text(payload))
            if command == "end":
                kickoff = None
            elif kickoff is None and command in ("start", "task"):
                kickoff = at
    if segment.ended is None:
        return "Нет отметки паузы или закрытия сегмента"
    if segment.first and kickoff is None and not segment.verified_start:
        return "Нет явного запуска круга до открытия"
    start = kickoff if kickoff is not None else segment.opened
    if any((left is None or left <= segment.ended) and (right is None or right >= start)
           for left, right in bad):
        return "Журнал повреждён или его записи нельзя разделить по времени"
    before = [row for at, row in rows if at < start]
    window = [(at, row) for at, row in rows if start <= at <= segment.ended]
    selected = [row for _, row in window]
    if not selected or not any(at >= segment.opened and at <= segment.ended for at, _ in rows):
        return "Нет записей между открытием и закрытием сегмента"
    substantive = False
    baseline = None
    prior_exchange = False
    snapshots = []
    for row in before:
        payload = object_value(row.get("payload"))
        if row.get("type") == "event_msg" and payload.get("type") == "token_count":
            counter = accumulated_tokens(payload)
            if counter is not None:
                baseline = counter
        if row.get("type") == "response_item" and payload.get("role") == "assistant" and message_text(payload):
            prior_exchange = True
    for row in selected:
        payload = object_value(row.get("payload"))
        if row.get("type") == "event_msg" and payload.get("type") == "token_count":
            counter = accumulated_tokens(payload)
            if counter is not None:
                snapshots.append(counter)
        if row.get("type") == "response_item" and payload.get("role") == "assistant":
            text = message_text(payload)
            substantive |= bool(text and text.casefold().strip(".! ") not in {"ок", "готово", "done", "ok"})
        if payload.get("type") in ("function_call_output", "custom_tool_call_output") and tool_answer(payload):
            substantive = True
    if baseline is None and not prior_exchange:
        baseline = 0
    tokens = None
    if baseline is not None and snapshots:
        counters = [baseline, *snapshots]
        if all(left <= right for left, right in zip(counters, counters[1:])):
            tokens = snapshots[-1] - baseline
    _, (_, _, _, questions, rewrites, _) = inspect_rows(selected, segment.thread, start, started=True)
    cases = signal_cases(segment, window) if classify else []
    return questions, rewrites, tokens, substantive, cases


def collect_circles(root: Path, sessions: Path | None, events: list[dict], *,
                    reasons: dict[str, str] | None = None, incomplete_only=False,
                    classifications: list[dict] | None = None) -> dict:
    """Aggregate up to ten verifiably closed circles, ordered by close time.

    When provided, reasons receives explanations for omissions and classifications
    receives recognized signals for the circles included in the aggregate.
    """
    if sessions is None:
        sessions = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    grouped, closed, invalid = circle_segments(events)
    threads = {segment.thread for circle in closed for segment in grouped.get(circle, [])}
    logs = stage_rollouts(root.resolve(), sessions, threads) if threads else {}
    totals = dict(completed=0, clarifications=0, rework=0, tokens=0, token_coverage=0,
                  pending=len(grouped.keys() - closed.keys()), incomplete=0)
    for circle in sorted(closed, key=lambda identifier: (closed[identifier], identifier)):
        segments = grouped.get(circle, [])
        reason = invalid.get(circle, "")
        metrics = []
        if not segments and not reason:
            reason = "Нет отметки открытия круга"
        if not reason:
            for segment in segments:
                if segment.thread not in logs:
                    reason = "Нет журнала одного из сегментов круга"
                    break
                result = segment_metrics(segment, logs[segment.thread],
                                         classify=classifications is not None and totals["completed"] < LIMIT)
                if isinstance(result, str):
                    reason = result
                    break
                metrics.append(result)
            if not reason and not any(metric[3] for metric in metrics):
                reason = "Нет содержательной переписки по кругу"
        if reason:
            totals["incomplete"] += 1
        elif totals["completed"] < LIMIT:
            if classifications is not None:
                classifications.extend(case for metric in metrics for case in metric[4])
            totals["completed"] += 1
            totals["clarifications"] += sum(metric[0] for metric in metrics)
            totals["rework"] += sum(metric[1] for metric in metrics)
            if all(metric[2] is not None for metric in metrics):
                totals["tokens"] += sum(metric[2] for metric in metrics)
                totals["token_coverage"] += 1
        elif not incomplete_only:
            reason = f"Круг закрыт после первых {LIMIT} проверяемых кругов"
        if reason and reasons is not None:
            reasons[circle] = reason
    return totals
