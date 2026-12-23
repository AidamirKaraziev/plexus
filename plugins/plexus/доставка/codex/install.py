"""Install or check the project-local Plexus profiles. Requires Python 3.11+."""
import argparse
import hashlib
import json
import re
import sys
from models import discover, resolve, ROLES, PROFILES
from state import VERSION
import os
from pathlib import Path
import tempfile
import tomllib

HERE = Path(__file__).resolve().parent
START = '<!-- plexus-codex '
END = '<!-- /plexus-codex -->'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_object(path):
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if not isinstance(data, dict):
        raise ValueError(f"Ожидался JSON-объект в {path}")
    return data


def prepare(root, profile, overrides, budget, catalog, accept, mcp):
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
    if old and set(old) - {"schema","version","profile","roles","budget","mcp","threads"}:
        raise ValueError(f"В {path} есть неизвестные параметры. Сохраните изменения перед обновлением")
    profile = profile or old.get("profile","balanced")
    if overrides is not None and not isinstance(overrides,dict):
        raise ValueError("Неверный формат roles")
    if catalog is None:
        # Offline checks use the pinned choices and never claim account availability.
        catalog = {}
        for model, effort in PROFILES.get(profile, ()):
            catalog.setdefault(model, []).append(effort)
        for choice in (overrides or {}).values():
            if isinstance(choice,dict) and isinstance(choice.get("model"),str):
                catalog.setdefault(choice["model"], []).append(choice.get("effort","low"))
    roles = resolve(catalog, profile, overrides, policy, accept)
    enabled = old.get("mcp", False) if mcp is None else mcp
    if type(enabled) is not bool:
        raise ValueError("mcp должен быть логическим значением")
    threads = min(3,policy.get("max_threads",3))
    settings = dict(schema=1, version=VERSION, profile=profile, roles=roles,
                    budget=budget or None, mcp=enabled, threads=threads)
    return path, settings


def template(src, choice, settings, root):
    text = src.read_text(encoding="utf-8")
    for key,value in (("model",choice["model"]),("model_reasoning_effort",choice["effort"])):
        text = re.sub("^"+key+r" = .*$",lambda _: key+" = "+json.dumps(value,ensure_ascii=False),text,flags=re.M)
    if src.name == "config.toml":
        text = text.replace("max_concurrent_threads_per_session = 3",
                            f"max_concurrent_threads_per_session = {settings['threads']}")
        if settings["mcp"]:
            # Project opt-in only. Reinstall after moving the plugin.
            args = [str(HERE/"panel_install.py"),str(root),"--mcp"]
            text += "\n[mcp_servers.plexus_panel]\ncommand = "+json.dumps(sys.executable,ensure_ascii=False)
            text += "\nargs = "+json.dumps(args,ensure_ascii=False)+"\n"
    tomllib.loads(text)
    return text.encode()


def install(project, check=False, *, profile=None, overrides=None, budget=None,
            catalog=None, accept=False, mcp=None, preview=False):
    root = project.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Нужен каталог проекта")
    path, settings = prepare(root,profile,overrides,budget,catalog,accept,mcp)
    changes = {}
    data = (json.dumps(settings,ensure_ascii=False,indent=2)+"\n").encode()
    if not path.exists() or path.read_bytes() != data:
        changes[path] = data
    for role in ROLES:
        src = HERE / ("config.toml" if role == "root" else f"agents/{role}.toml")
        dst = root / '.codex' / src.relative_to(HERE)
        if dst.resolve() != dst or dst.is_symlink():
            raise ValueError(f'Ссылка вместо файла или каталога: {dst}')
        body = template(src,settings["roles"][role],settings,root)
        marker = b'# plexus-codex '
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
                    agents = cfg.get('agents', {})
                    if not isinstance(agents, dict) or not agents.get('enabled', True):
                        raise ValueError(f'В {dst} агенты недоступны')
                    cap = agents.get('max_concurrent_threads_per_session', agents.get('max_threads'))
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
    dst = root / 'AGENTS.md'
    if dst.is_symlink():
        raise ValueError(f'Ссылка вместо файла: {dst}')
    old = dst.read_bytes().decode() if dst.exists() else ''
    body = (HERE / 'rules.md').read_text(encoding='utf-8')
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
    parser.add_argument("--budget",type=int,help="Токены на сессию. 0 отключает предупреждение")
    parser.add_argument("--accept-fallback",action="store_true")
    parser.add_argument("--mcp",action=argparse.BooleanOptionalAction,default=None)
    args = parser.parse_args()
    try:
        if args.check and args.preview:
            parser.error("Выберите либо проверку, либо предварительный просмотр")
        if args.overrides and not args.overrides.is_file():
            parser.error("Нет файла с настройками ролей")
        live = args.discover or args.profile or args.overrides or args.accept_fallback
        install(args.project,args.check,profile=args.profile,
                overrides=read_object(args.overrides) if args.overrides else None,
                budget=args.budget,catalog=discover(args.cli) if live else None,
                accept=args.accept_fallback,mcp=args.mcp,preview=args.preview)
        if not args.check and not args.preview and (live or (HERE.parents[1] / "templates/settings.json").is_file()):
            from panel_install import ensure
            if binary := ensure():
                print(f"Панель {VERSION} — {binary}")
    except (OSError,ValueError) as err:
        parser.error(str(err))
