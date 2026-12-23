"""Read-only projection shared by the terminal, local view and MCP App."""
import argparse
import json
from decimal import Decimal
import os
from pathlib import Path
import re
import shutil
import sys
import tomllib

HERE = Path(__file__).resolve().parent
BASE = HERE if getattr(sys, "frozen", False) else HERE.parents[1]
VERSION = (BASE / "VERSION").read_text().strip()
sys.path.insert(0, str(BASE / "lib"))
from codex_usage import summarize
from pipeline import project_view
from checks import results
from pilot_view import pilot_view
from ownership import Ownership, email
from plan_history import EPIC, git


def github_login(person):
    # The numeric GitHub prefix is optional on older commits.
    match = re.fullmatch(r"(?:.*<)?(?:[0-9]+\+)?([a-z0-9][a-z0-9-]{0,38})@users\.noreply\.github\.com>?", person, re.I)
    return match[1] if match else ""


def author_labels(book):
    # Resolve historical addresses only through the user's explicit local aliases.
    logins = {}
    for value in [*book.history.values(), git(book.repo, "config", "--get", "user.email")]:
        if login := github_login(value):
            logins[email(value)] = login
    for pair in git(book.repo, "config", "--local", "--get-all", "plexus.identityAlias").splitlines():
        alias = pair.partition(" ")[2]
        if email(alias) in book.emails and (login := github_login(alias)):
            logins[email(alias)] = login
    mine = {login for address, login in logins.items() if address in book.emails}
    if len(mine) == 1:
        logins.update(dict.fromkeys(book.emails, next(iter(mine))))
    return logins


def local(root, name):
    path = root / name
    if not path.resolve().is_relative_to(root):
        raise ValueError(f"Файл за пределами проекта {name}")
    return path


def stage_dependencies(epic_id, fields):
    after = []
    for field in fields:
        if not field.startswith("после "):
            continue
        for item in re.split(r"\s*,\s*|\s+и\s+", field.removeprefix("после ").strip()):
            match = re.fullmatch(r"(?:(E\d+)[ -])?(S\d+)", item)
            if match:
                after.append(f"{match[1] or epic_id}-{match[2]}")
    return list(dict.fromkeys(after))


def project_stages(epic_id, body):
    stages = []
    current = None
    criterion_indent = None
    fence = None
    for row in body.splitlines():
        if marker := re.match(r"^\s*(`{3,}|~{3,})", row):
            if fence is None:
                fence = marker[1]
            elif marker[1].startswith(fence):
                fence = None
            current, criterion_indent = None, None
            continue
        if fence is not None:
            continue
        stage = re.match(r"^\s*-\s*\[([xX ])\]\s*(?:(S\d+) )?(.+)", row)
        if stage:
            current, criterion_indent = None, None
            if "~~" in row or re.match(r"^[A-Z]\d+\s", stage[3]):
                continue
            done, code, name = stage.groups()
            title, *fields = name.split(" · ")
            current = dict(id=f"{epic_id}-{code or len(stages) + 1}", title=title, done=done.lower() == "x")
            if after := stage_dependencies(epic_id, fields):
                current["after"] = after
            stages.append(current)
            continue
        if not row.strip() or row.lstrip().startswith("#"):
            current, criterion_indent = None, None
        if current is None:
            continue
        blocker = re.fullmatch(r"\s+Блокер:\s*(.+)", row, re.I)
        criterion = re.fullmatch(r"(\s*)Готово, когда(?::\s*|\s+)(\S.*)", row, re.I)
        if blocker and not current["done"]:
            current["blocker"] = blocker[1].strip()
        if criterion:
            current["criterion"] = criterion[2].strip()
            criterion_indent = len(criterion[1])
            continue

        indent = len(row) - len(row.lstrip())
        text = row.strip()
        metadata = re.match(r"(?:[-+*]\s|[^\W\d_][\w -]{0,40}:)", text)
        if criterion_indent is not None and indent >= max(1, criterion_indent) and not metadata:
            current["criterion"] += " " + text
        else:
            criterion_indent = None
    return stages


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
            stages = project_stages(key, body)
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


def snapshot(project, thread=None, *, include_measurements=True):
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
    if roadmap and shutil.which("git"):
        book = Ownership(root)
        labels = author_labels(book)
        for epic in roadmap:
            owner = book.get(epic["id"])
            if login := labels.get(email(owner["author"])):
                owner["nickname"] = login
            epic["ownership"] = owner
    elif roadmap:
        warnings.append("Git недоступен. Авторы этапов не показаны.")
    return dict(measurements=pilot_view(root) if include_measurements else None,
                project=root.name, version=VERSION, profile=config.get("profile","Без профиля"),
                checks=results(root, thread) if usage else {}, pipeline=pipeline, epics=roadmap, agents=agents, usage=usage, warnings=warnings, budget=budget)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", nargs="?", default=".")
    parser.add_argument("--thread", default=os.environ.get("CODEX_THREAD_ID"))
    parser.add_argument("--brief", action="store_true")
    args = parser.parse_args()
    state = snapshot(args.project, args.thread, include_measurements=not args.brief)
    if args.brief:
        del state["epics"], state["pipeline"], state["checks"]
    print(json.dumps(state, ensure_ascii=False))
