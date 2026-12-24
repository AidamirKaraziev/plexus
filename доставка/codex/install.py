"""Install or check the project-local Plexus profiles. Requires Python 3.11+."""
import argparse
import hashlib
import json
import re
import sys
from models import discover, resolve, validate_routes, ROLES, PROFILES, ROUTE_EFFORTS
from state import VERSION
import os
from pathlib import Path
import tempfile
import tomllib

HERE = Path(__file__).resolve().parent
START = '<!-- plexus-codex '
END = '<!-- /plexus-codex -->'
TASKS = {
    "plan": "Планирование и сложные решения по архитектуре и бухгалтерии",
    "delphi": "Анализ сложного Delphi-кода",
    "review": "Независимая экспертиза",
    "code": "Разработка Go и React и тестирование",
    "reference": "Перенос справочников",
    "search": "Поиск и осмотр интерфейса",
    "notes": "Заметки, Canvas и однотипные правки",
}
DEFAULT_ROUTES = {
    task: {"role": role, "effort": None}
    for task, role in zip(TASKS, ("root", "sol", "astra", "sol", "sol", "terra", "terra"))
}
LEGACY_ROUTES = {**DEFAULT_ROUTES, "delphi": {"role": "root", "effort": None}}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_object(path):
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if not isinstance(data, dict):
        raise ValueError(f"Ожидался JSON-объект в {path}")
    return data


def prepare(root, profile, overrides, budget, catalog, accept, mcp, routes=None):
    directory = root / ".codex"
    if directory.resolve() != directory:
        raise ValueError("Каталог .codex не должен быть ссылкой")
    path = directory / "plexus.json"
    if path.is_symlink() or (directory / "plexus-policy.json").is_symlink():
        raise ValueError("Настройки проекта не должны быть ссылками")
    old = read_object(path)
    if path.exists() and old.get("schema") != 1:
        raise ValueError(f"Неизвестный формат {path}")
    policy = read_object(directory / "plexus-policy.json")
    if set(policy) - {"allowed","max_threads","max_budget"}:
        raise ValueError("Неизвестное ограничение в plexus-policy.json")
    maximum = policy.get("max_budget")
    if maximum is not None and (type(maximum) is not int or maximum <= 0):
        raise ValueError("max_budget должен быть положительным целым")
    if budget is None:
        budget = old.get("budget") or maximum
    if budget is not None and (type(budget) is not int or budget < 0):
        raise ValueError("Бюджет задаётся целым числом токенов")
    if maximum and (not budget or budget > maximum):
        raise ValueError(f"Максимальный бюджет — {maximum} токенов")
    if profile is None and overrides is None:
        overrides = old.get("roles")
    if old and set(old) - {"schema","version","profile","roles","budget","mcp","threads","routes"}:
        raise ValueError(f"В {path} есть неизвестные параметры. Сохраните изменения перед обновлением")
    profile = profile or old.get("profile","balanced")
    if overrides is not None and not isinstance(overrides,dict):
        raise ValueError("Неверный формат roles")
    live_catalog = catalog
    if catalog is None:
        # Offline checks use the pinned choices and never claim account availability.
        catalog = {}
        defaults = dict(zip(ROLES, PROFILES.get(profile, ())))
        for model, effort in defaults.values():
            catalog.setdefault(model, []).append(effort)
        for role, choice in (overrides or {}).items():
            if isinstance(choice, dict):
                model, effort = defaults.get(role, (None, None))
                model = choice.get("model", model)
                if isinstance(model, str):
                    catalog.setdefault(model, []).append(choice.get("effort", effort))
    roles = resolve(catalog, profile, overrides, policy, accept)
    if routes is None:
        routes = old.get("routes", LEGACY_ROUTES) if old else DEFAULT_ROUTES
    routes = validate_routes(routes, DEFAULT_ROUTES, roles, live_catalog)
    enabled = old.get("mcp", False) if mcp is None else mcp
    if type(enabled) is not bool:
        raise ValueError("mcp должен быть логическим значением")
    threads = min(3,policy.get("max_threads",3))
    settings = dict(schema=1, version=VERSION, profile=profile, roles=roles, routes=routes,
                    budget=budget or None, mcp=enabled, threads=threads)
    return path, settings


def template(src, choice, settings, root, name=None):
    text = src.read_text(encoding="utf-8")
    for key,value in (("model",choice["model"]),("model_reasoning_effort",choice["effort"])):
        text = re.sub("^"+key+r" = .*$",lambda _: key+" = "+json.dumps(value,ensure_ascii=False),text,flags=re.M)
    if name is not None:
        text = re.sub(r'^name = .*$', f'name = "{name}"', text, flags=re.M)
    if src.name == "config.toml":
        text = text.replace("max_concurrent_threads_per_session = 3",
                            f"max_concurrent_threads_per_session = {settings['threads']}")
        if settings["mcp"]:
            # Project opt-in only. Reinstall after moving the plugin.
            command = sys.executable
            args = [str(HERE/"panel_install.py"),str(root),"--mcp"]
            if getattr(sys, "frozen", False):
                config = root / ".codex/config.toml"
                if not config.is_file():
                    raise ValueError("Сначала подключите сервер plexus_panel через установщик")
                existing = tomllib.loads(config.read_text(encoding="utf-8"))
                servers = existing.get("mcp_servers", {})
                server = servers.get("plexus_panel") if isinstance(servers, dict) else None
                if (not isinstance(server, dict) or server.keys() != {"command", "args"}
                        or not isinstance(server["command"], str)
                        or not isinstance(server["args"], list)
                        or not all(isinstance(arg, str) for arg in server["args"])):
                    raise ValueError("В проекте отсутствует совместимый сервер plexus_panel")
                command, args = server["command"], server["args"]
            text += "\n[mcp_servers.plexus_panel]\ncommand = "+json.dumps(command,ensure_ascii=False)
            text += "\nargs = "+json.dumps(args,ensure_ascii=False)+"\n"
    tomllib.loads(text)
    return text.encode()


def route_agents(settings):
    agents = {}
    for task, route in settings["routes"].items():
        role, effort = route["role"], route["effort"]
        agents[task] = (f"{role}_{effort}"
                        if effort is not None and effort != settings["roles"][role]["effort"]
                        else role)
    return agents


def install(project, check=False, *, profile=None, overrides=None, budget=None,
            catalog=None, accept=False, mcp=None, preview=False, routes=None):
    root = project.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Нужен каталог проекта")
    path, settings = prepare(root,profile,overrides,budget,catalog,accept,mcp,routes=routes)
    changes = {}
    data = (json.dumps(settings,ensure_ascii=False,indent=2)+"\n").encode()
    if not path.exists() or path.read_bytes() != data:
        changes[path] = data
    agents = route_agents(settings)
    variants = {name for name in agents.values() if name not in ROLES}
    marker = b'# plexus-codex '
    for name in (*ROLES, *sorted(variants)):
        role, _, effort = name.partition("_")
        choice = settings["roles"][role]
        if effort:
            choice = {**choice, "effort": effort}
            src = HERE / f"agents/{role}.toml"
            dst = root / ".codex/agents" / f"{name}.toml"
        else:
            src = HERE / ("config.toml" if role == "root" else f"agents/{role}.toml")
            dst = root / '.codex' / src.relative_to(HERE)
        if dst.resolve() != dst or dst.is_symlink():
            raise ValueError(f'Ссылка вместо файла или каталога: {dst}')
        body = template(src,choice,settings,root,name=name if effort else None)
        managed = marker + digest(body).encode() + b'\n' + body
        if dst.exists():
            old = dst.read_bytes()
            if old == managed:
                continue
            head, _, rest = old.partition(b'\n')
            if old != body and head != marker + digest(rest).encode():
                if src.name == 'config.toml':
                    cfg = tomllib.loads(old.decode())
                    wanted = tomllib.loads(body.decode())
                    agent_config = cfg.get('agents', {})
                    if not isinstance(agent_config, dict) or not agent_config.get('enabled', True):
                        raise ValueError(f'В {dst} агенты недоступны')
                    cap = agent_config.get('max_concurrent_threads_per_session', agent_config.get('max_threads'))
                    if settings["mcp"] and cfg.get("mcp_servers",{}).get("plexus_panel") != wanted["mcp_servers"]["plexus_panel"]:
                        raise ValueError(f"Сохранён пользовательский {dst}. Добавьте сервер plexus_panel вручную или отключите --mcp")
                    if (root/".codex/plexus-policy.json").exists() and "max_threads" in read_object(root/".codex/plexus-policy.json") and (type(cap) is not int or not 1 <= cap <= settings["threads"]):
                        raise ValueError(f"Ограничьте max_concurrent_threads_per_session в {dst} до {settings['threads']}")
                    keys = ('model', 'model_reasoning_effort')
                    if all(cfg.get(k, wanted[k]) == wanted[k] for k in keys):
                        prefix = ''.join(f'{k} = {json.dumps(wanted[k])}\n' for k in keys if k not in cfg)
                        if prefix:
                            changes[dst] = prefix.encode() + old
                        continue
                raise ValueError(f'Сохранён пользовательский файл {dst}. Сверьте его с {src}.')
        changes[dst] = managed
    for role in ROLES:
        for effort in ROUTE_EFFORTS:
            name = f"{role}_{effort}"
            if name in variants:
                continue
            dst = root / ".codex/agents" / f"{name}.toml"
            if dst.is_symlink() or not dst.is_file():
                continue
            head, _, rest = dst.read_bytes().partition(b'\n')
            if head == marker + digest(rest).encode():
                changes[dst] = None
    dst = root / 'AGENTS.md'
    if dst.is_symlink():
        raise ValueError(f'Ссылка вместо файла: {dst}')
    old = dst.read_bytes().decode() if dst.exists() else ''
    routing = "\n".join(f"- {label}: `{agents[task]}`." for task, label in TASKS.items())
    body = (HERE / 'rules.md').read_text(encoding='utf-8').replace("{{routes}}", routing)
    block = START + digest(body.encode()) + ' -->\n' + body + END
    if START in old or END in old:
        if old.count(START) != 1 or old.count(END) != 1:
            raise ValueError('Повреждены границы блока в AGENTS.md')
        before, _, tail = old.partition(START)
        checksum, _, tail = tail.partition(' -->\n')
        previous, _, after = tail.partition(END)
        if checksum != digest(previous.encode()):
            raise ValueError('Локальные правки в блоке Plexus в AGENTS.md')
        new = before + block + after
    else:
        new = old + ('\n\n' if old else '') + block + '\n'
    if new != old:
        changes[dst] = new.encode()
    if preview:
        print(json.dumps({**settings,"changes":[str(p.relative_to(root)) for p in changes]},ensure_ascii=False))
        return
    if check and changes:
        raise ValueError('Требуют установки: ' + ', '.join(map(str, changes)))
    for path, data in changes.items():
        if data is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write(data)
        try:
            if path.exists():
                os.chmod(tmp.name, path.stat().st_mode & 0o777)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    print(f'Проверены astra, sol, terra. Изменено файлов: {len(changes)}.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', type=Path)
    parser.add_argument('--check', action='store_true')
    parser.add_argument("--preview",action="store_true",help="Показать настройки без записи")
    parser.add_argument("--discover",action="store_true",help="Проверить живой каталог Codex")
    parser.add_argument("--cli",default=os.environ.get("CODEX_APP_RUNTIME_CLI_PATH") or "codex")
    parser.add_argument("--profile",choices=[*PROFILES,"custom"])
    parser.add_argument("--overrides",type=Path,help="JSON с настройками ролей")
    parser.add_argument("--routes",type=Path,help="JSON с распределением задач")
    parser.add_argument("--budget",type=int,help="Токены на сессию. 0 отключает предупреждение")
    parser.add_argument("--accept-fallback",action="store_true")
    parser.add_argument("--mcp",action=argparse.BooleanOptionalAction,default=None)
    args = parser.parse_args()
    try:
        if args.check and args.preview:
            parser.error("Выберите либо проверку, либо предварительный просмотр")
        if args.overrides and not args.overrides.is_file():
            parser.error("Нет файла с настройками ролей")
        if args.routes and not args.routes.is_file():
            parser.error("Нет файла с распределением задач")
        live = args.discover or args.profile or args.overrides or args.routes or args.accept_fallback
        install(args.project,args.check,profile=args.profile,
                overrides=read_object(args.overrides) if args.overrides else None,
                routes=read_object(args.routes) if args.routes else None,
                budget=args.budget,catalog=discover(args.cli) if live else None,
                accept=args.accept_fallback,mcp=args.mcp,preview=args.preview)
        if not args.check and not args.preview and (live or (HERE.parents[1] / "templates/settings.json").is_file()):
            from panel_install import ensure
            if binary := ensure():
                print(f"Панель {VERSION} — {binary}")
    except (OSError,ValueError) as err:
        parser.error(str(err))
