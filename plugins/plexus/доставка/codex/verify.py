"""Verify observed Codex role/model pairs using an existing session or a paid live probe."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib

from install import HERE, install

sys.path.insert(0, str(HERE.parents[1] / "lib"))
from codex_usage import summarize


def probe(project, cli):
    prompt = ("Запусти ровно три именованных agent_type astra, sol, terra параллельно, "
              "каждому fork_turns none. Каждый читает только свой .codex/agents/<имя>.toml "
              "и возвращает имя и model. Дождись всех, не перепроверяй файлы. "
              "Если запуск невозможен, сообщи причину без подмены. Ничего не меняй.")
    result = subprocess.run([cli, "exec", "-s", "read-only", "--json", prompt],
                            cwd=project, stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=240, encoding="utf-8")
    thread = None
    for line in result.stdout.splitlines():
        event = json.loads(line)
        if event.get("type") == "thread.started":
            thread = event["thread_id"]
        if event.get("type") == "turn.failed":
            raise ValueError(event["error"]["message"])
    if result.returncode or not thread:
        raise ValueError(result.stderr[-600:] or "Нет ID сессии Codex")
    return thread


def verify(project, sid):
    sessions = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    report = summarize(sid, sessions)
    print(f"ID {sid}")
    expected = {"root": tomllib.loads((project / ".codex/config.toml").read_text(encoding="utf-8"))["model"]}
    for role in ("astra", "sol", "terra"):
        expected[role] = tomllib.loads((project / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8"))["model"]
    for row in report["sessions"]:
        role = row["role"]
        models = [group["model"] for group in row["models"]]
        if role not in expected or models != [expected.pop(role)] or not row["tokens"] or not row["tokens"]["total_tokens"]:
            raise ValueError(f"Проверьте роль {role}, модели {models} и расход")
        print(role, models[0], row["tokens"]["total_tokens"], "токенов")
    if expected or report["issues"]:
        raise ValueError(f"Нет подтверждения {list(expected)}, предупреждений {len(report['issues'])}")
    print("Итого", report["tokens"]["total_tokens"], "токенов")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--cli", default=os.environ.get("CODEX_APP_RUNTIME_CLI_PATH") or "codex")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--live", action="store_true", help="Uses your Codex allowance")
    source.add_argument("--session")
    args = parser.parse_args()
    try:
        install(args.project, check=True)
        verify(args.project, args.session or probe(args.project, args.cli))
    except (OSError, ValueError, subprocess.TimeoutExpired) as err:
        parser.error(str(err))
