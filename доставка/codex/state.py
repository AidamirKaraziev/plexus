"""Read-only projection shared by the terminal, local view and MCP App."""
import argparse
import json
from decimal import Decimal
import os
from pathlib import Path
import re
import sys
import tomllib

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[1]
VERSION = (BASE / "VERSION").read_text().strip()
sys.path.insert(0, str(BASE / "lib"))
from codex_usage import summarize
from pipeline import project_view
from checks import results
from ownership import Ownership
from plan_history import EPIC
from plan_history import EPIC


def local(root, name):
    path = root / name
    if not path.resolve().is_relative_to(root):
        raise ValueError(f"Файл за пределами проекта {name}")
    return path


def epics(root):
    plan = local(root, ".claude/plan/roadmap.md")
    if not plan.is_file():
        return []
    result = []
    section = ""
    for line in plan.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            section = line[3:].strip()
        match = EPIC.match(line)
        if not match:
            continue
        key = match[1]
        heading, end, tail = line[match.end():].partition("**")
        if not end:
            continue
        title = heading.strip(" ·") or tail.partition(" — ")[0].split(" · ")[0].strip() or key
        stages = []
        paths = sorted(plan.parent.glob(key + "-*.md"))
        if not paths:
            paths = sorted((plan.parent / "archive").glob(key + "-*.md"))
        for path in paths[:1]:
            body = local(root, path).read_text(encoding="utf-8")
            for row in body.splitlines():
                blocker = re.fullmatch(r"\s+Блокер:\s*(.+)", row, re.I)
                if blocker and stages and not stages[-1]["done"]:
                    stages[-1]["blocker"] = blocker[1].strip()
                stage = re.match(r"^\s*-\s*\[([xX ])\]\s*(?:(S\d+) )?(.+)", row)
                if stage and "~~" not in row and not re.match(r"^[A-Z]\d+\s", stage[3]):
                    done, code, name = stage.groups()
                    stages.append(dict(id=key+"-"+(code or str(len(stages)+1)), title=name.split(" · ")[0], done=done.lower()=="x"))
        epic = dict(id=key, title=title, section=section, stages=stages)
        description = tail.partition(" — ")[2].split(" · ")[0].strip()
        if description:
            epic["description"] = description
        result.append(epic)
    return result


def usage_for(root, thread, warnings, pipeline):
    if not thread:
        return None, {}
    folder = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex") / "sessions"
    report = summarize(thread, folder)
    if not report["sessions"]:
        warnings.append("Нет журнала сессии Codex")
        return None, {}
    sessions = report["sessions"]
    with Path(sessions[0]["path"]).open("rb") as stream:
        cwd = None
        for line in stream:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry,dict) and entry.get("type") == "session_meta":
                cwd = entry["payload"].get("cwd")
                break
    if not cwd or Path(cwd).resolve() != root:
        warnings.append("Сессия относится к другому каталогу")
        return None, {}
    pipeline.update(project_view(root, sessions, thread))
    statuses = {}
    for item in sessions:
        if item["role"] not in ("root", "astra", "sol", "terra"):
            continue
        status = "Нет данных"
        with Path(item["path"]).open("rb") as stream:
            for line in stream:
                if b'"event_msg"' not in line:
                    continue
                try:
                    row = json.loads(line)
                    event = row["payload"].get("type")
                except (ValueError, KeyError, AttributeError):
                    continue
                status = {"task_started":"Запущен", "task_complete":"Завершён",
                          "turn_aborted":"Остановлен"}.get(event, status)
        statuses[item["role"]] = status
    if report["issues"]:
        warnings.append("Расход неполный. Проверьте журналы Codex.")
    roles = {k:v for k,v in report["by_role"].items() if k in statuses}
    usage = dict(tokens=report["tokens"], by_role=roles)
    prices = local(root,".codex/plexus-prices.json")
    if prices.is_file() and not report["issues"]:
        rates = json.loads(prices.read_text(encoding="utf-8"))
        if not isinstance(rates,dict):
            raise ValueError("Неверный формат тарифов")
        usage["credits"] = estimate(rates,report["by_model"])
    return usage, statuses


def estimate(prices, rows):
    """Rates per million tokens, supplied explicitly by the local project."""
    cost = Decimal(0)
    for row in rows:
        rate = prices.get(row["model"])
        if not isinstance(rate, list) or len(rate)!=3 or any(type(x) not in (int,float) or x<0 for x in rate):
            return None
        entry, cache, out = map(lambda value: Decimal(str(value)),rate)
        t = row["tokens"]
        cost += (t["input_tokens"]-t["cached_input_tokens"])*entry + t["cached_input_tokens"]*cache + t["output_tokens"]*out
    return float(round(cost/1000000,6)) if rows and cost.is_finite() else None


def snapshot(project, thread=None):
    root = Path(project).resolve(strict=True)
    warnings = []
    settings = local(root, ".codex/plexus.json")
    config = json.loads(settings.read_text(encoding="utf-8")) if settings.exists() else {}
    pipeline = {}
    usage, statuses = usage_for(root, thread, warnings, pipeline)
    agents = []
    for role in ("root","astra","sol","terra"):
        path = local(root, ".codex/config.toml" if role=="root" else f".codex/agents/{role}.toml")
        if path.is_file():
            cfg = tomllib.loads(path.read_text(encoding="utf-8"))
            agents.append(dict(role=role, model=cfg.get("model","—"), effort=cfg.get("model_reasoning_effort","—"),
                               status=statuses.get(role,"Настроен")))
    limit = config.get("budget")
    budget = None
    if limit:
        spent = (usage or {}).get("tokens")
        left = max(0,limit-spent["total_tokens"]) if spent and not warnings else None
        budget = dict(limit=limit, remaining=left)
        if left == 0:
            warnings.append("Бюджет сессии исчерпан. Приостановите новые задания.")
    roadmap = epics(root)
    book = Ownership(root)
    for epic in roadmap:
        epic["ownership"] = book.get(epic["id"])
    return dict(project=root.name, version=VERSION, profile=config.get("profile","Без профиля"),
                checks=results(root, thread) if usage else {}, pipeline=pipeline, epics=roadmap, agents=agents, usage=usage, warnings=warnings, budget=budget)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", nargs="?", default=".")
    parser.add_argument("--thread", default=os.environ.get("CODEX_THREAD_ID"))
    parser.add_argument("--brief", action="store_true")
    args = parser.parse_args()
    state = snapshot(args.project, args.thread)
    if args.brief:
        del state["epics"], state["pipeline"], state["checks"]
    print(json.dumps(state, ensure_ascii=False))
