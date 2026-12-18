"""Run an explicitly supplied check locally. Never persist its arguments or output."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

FILE = ".codex/plexus-checks.jsonl"


def results(root, thread):
    path = root / FILE
    if not thread or not path.is_file() or not path.resolve().is_relative_to(root):
        return {}
    latest = {}
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                entry = json.loads(line)
                if entry["thread"] != thread or not re.fullmatch(r"E\d+-S?\d+", entry["stage"]):
                    continue
                label = entry["label"]
                if not isinstance(label, str) or not 1 <= len(label) <= 64:
                    continue
                code = entry["code"]
                if type(code) is not int:
                    continue
                latest.setdefault(entry["stage"], {})[label] = dict(
                    label=label, code=code, at=int(entry["at"]), seconds=max(0, int(entry["seconds"])))
            except (TypeError, KeyError, ValueError, OverflowError):
                continue
    return {stage: list(rows.values()) for stage, rows in latest.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("stage")
    parser.add_argument("label")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    root = args.project.resolve(strict=True)
    thread = os.environ.get("CODEX_THREAD_ID")
    path = root / FILE
    if not thread or not re.fullmatch(r"E\d+-S?\d+", args.stage) or not 1 <= len(args.label) <= 64:
        parser.error("Нужны CODEX_THREAD_ID, ID задачи и краткое название")
    if not path.resolve().is_relative_to(root) or not args.command:
        parser.error("Проверьте путь проекта и команду")
    path.parent.mkdir(exist_ok=True)
    started = time.monotonic()
    try:
        code = subprocess.run(args.command, cwd=root).returncode
    except OSError as exc:
        print(exc, file=sys.stderr)
        code = 127
    record = dict(thread=thread, stage=args.stage, label=args.label, code=code,
                  at=time.time(), seconds=time.monotonic()-started)
    with path.open("a", encoding="utf-8") as f:
        print(json.dumps(record, ensure_ascii=False), file=f)
    return code


if __name__ == "__main__":
    sys.exit(main())
