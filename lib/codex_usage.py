#!/usr/bin/env python3
"""Measure observed token usage for a Codex session and its descendants."""

import argparse
import json
import os
from collections import defaultdict, deque
from pathlib import Path


FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
)
# Codex reports cached reads within input and reasoning within output.
# Preserve the provider's total alongside those two breakdown fields.
ZERO = (0,) * len(FIELDS)


def obj(value):
    return value if isinstance(value, dict) else {}


def label(value):
    return value if isinstance(value, str) and value else None


def usage(value):
    fields = tuple(obj(value).get(field) for field in FIELDS)
    if all(type(field) is int and field >= 0 for field in fields):
        return fields
    return None


def add(left, right):
    return tuple(a + b for a, b in zip(left, right))


def subtract(left, right):
    return tuple(a - b for a, b in zip(left, right))


def as_tokens(counts):
    return dict(zip(FIELDS, counts)) if counts is not None else None


def read_rollout(path, issues, metadata_only=False):
    meta = {}
    model = None
    cumulative = ZERO
    models = defaultdict(lambda: ZERO)
    pending = ZERO
    previous_model = None
    total = None

    def record(model_name, counts):
        nonlocal total
        models[model_name] = add(models[model_name], counts)
        total = add(total or ZERO, counts)

    try:
        with path.open("rb") as stream:
            for number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    row = obj(json.loads(line))
                except (ValueError, UnicodeError):
                    issues.append({"kind": "invalid_json", "line": number})
                    continue
                payload = obj(row.get("payload"))
                match row.get("type"):
                    case "session_meta":
                        if not meta:
                            meta = payload
                            model = label(meta.get("model"))
                            if metadata_only:
                                break
                    case "turn_context":
                        model = label(payload.get("model"))
                    case "event_msg" if payload.get("type") == "token_count":
                        info = obj(payload.get("info"))
                        current = usage(info.get("total_token_usage"))
                        last = usage(info.get("last_token_usage"))
                        if current is None:
                            if last is None:
                                issues.append({"kind": "usage_unavailable", "line": number})
                                continue
                            # A later snapshot can include intervening last-only events.
                            pending = add(pending, last)
                            record(model, last)
                            continue
                        delta = subtract(current, cumulative)
                        if delta == ZERO and total is not None:
                            continue
                        cumulative = current
                        remaining = subtract(delta, pending)
                        pending = ZERO
                        if min(remaining) < 0:
                            issues.append({"kind": "counter_discontinuity", "line": number})
                        elif last == remaining or model == previous_model or total is None:
                            record(model, remaining)
                        elif last is not None and min(subtract(remaining, last)) >= 0:
                            # The last request is attributable to the current
                            # model. A gap across a model change may span both.
                            record(model, last)
                            record(None, subtract(remaining, last))
                        else:
                            record(None, remaining)
                        previous_model = model
    except OSError as error:
        issues.append({"kind": "read_error", "error": error.strerror})

    spawn = obj(obj(obj(meta.get("source")).get("subagent")).get("thread_spawn"))
    return {
        "id": label(meta.get("id")),
        "parent_id": label(spawn.get("parent_thread_id")),
        "agent_path": label(spawn.get("agent_path")),
        "agent_nickname": label(spawn.get("agent_nickname")) or label(meta.get("agent_nickname")),
        "agent_role": label(spawn.get("agent_role")) or label(meta.get("agent_role")),
        "path": str(path),
        "tokens": as_tokens(total),
        "models": [{"model": name, "tokens": as_tokens(counts)}
                   for name, counts in models.items()],
    }


def summarize(root_id, sessions_dir):
    sessions = {}
    children = defaultdict(list)
    issues = []
    if not sessions_dir.is_dir():
        issues.append({"kind": "sessions_directory_unavailable", "path": str(sessions_dir)})
    for path in sorted(sessions_dir.rglob("rollout-*.jsonl")):
        file_issues = []
        session = read_rollout(path, file_issues, metadata_only=True)
        session_id = session["id"]
        if session_id is None:
            issues.append({"kind": "session_id_unavailable", "path": str(path)})
        elif session_id in sessions:
            issues.append({"kind": "duplicate_session_id", "id": session_id, "path": str(path)})
        else:
            sessions[session_id] = session
            children[session["parent_id"]].append(session_id)
        issues.extend({"id": session_id, "path": str(path), **issue} for issue in file_issues)

    selected = {}
    queue = deque([root_id])
    while queue:
        session_id = queue.popleft()
        if session_id in selected:
            continue
        session = sessions.get(session_id)
        if session is not None:
            details = []
            selected[session_id] = read_rollout(Path(session["path"]), details)
            issues.extend({"id": session_id, "path": session["path"], **i} for i in details)
        queue.extend(children[session_id])
    if root_id not in selected:
        issues.append({"kind": "root_session_not_found", "id": root_id})

    total = None
    models = defaultdict(lambda: ZERO)
    roles = defaultdict(lambda: ZERO)
    for session in selected.values():
        session["role"] = (
            "root" if session["id"] == root_id
            else session["agent_role"] or session["agent_path"] or "subagent"
        )
        counts = usage(session["tokens"])
        if counts is None:
            issues.append({"kind": "session_usage_unavailable", "id": session["id"]})
            continue
        total = add(total or ZERO, counts)
        roles[session["role"]] = add(roles[session["role"]], counts)
        for group in session["models"]:
            name = group["model"]
            models[name] = add(models[name], usage(group["tokens"]))
            if name is None:
                issues.append({"kind": "model_attribution_unavailable", "id": session["id"]})

    return {
        "root_id": root_id,
        "tokens": as_tokens(total),
        "by_model": [{"model": name, "tokens": as_tokens(counts)}
                     for name, counts in models.items()],
        "by_role": {role: as_tokens(counts) for role, counts in roles.items()},
        "sessions": list(selected.values()),
        "issues": [issue for issue in issues if issue.get("id") in (None, root_id)
                   or issue["id"] in selected],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("id", help="Root thread ID")
    parser.add_argument("--sessions", type=Path, default=Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions")
    parser.add_argument("--brief", action="store_true", help="Only totals, roles and warnings")
    args = parser.parse_args()
    result = summarize(args.id, args.sessions.expanduser())
    if args.brief:
        print(json.dumps({k: result[k] for k in ("tokens", "by_role", "issues")}, ensure_ascii=False))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if any(session["id"] == args.id for session in result["sessions"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
