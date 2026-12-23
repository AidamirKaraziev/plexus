"""Install or refresh Plexus from GitHub and configure a trusted project in one command."""
from pathlib import Path
import argparse
import json
import os
import subprocess
import sys
import tempfile


def setup(project, cli, update, source):
    home = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex").resolve()
    cache = home / "plugins/cache/plexus/plexus"
    if source and Path(source).is_dir():
        source = str(Path(source).resolve())
    with tempfile.TemporaryDirectory() as work:
        def run(*cmd):
            subprocess.run([cli,*cmd],cwd=work,check=True)
        if update or cache.exists():
            run("plugin","marketplace","upgrade","plexus")
        else:
            if not source:
                raise ValueError("Для первой установки укажите --source владелец/репозиторий")
            run("plugin","marketplace","add",source)
        run("plugin","add","plexus@plexus")
    installed = list(cache.glob("*/.codex-plugin/plugin.json"))
    if len(installed) != 1:
        raise ValueError(f"Проверьте установку в {cache}")
    root = installed[0].parents[1]
    version = json.loads(installed[0].read_text(encoding="utf-8"))["version"]
    if version != (root/"VERSION").read_text().strip() or version != root.name:
        raise ValueError("Разные версии манифеста, кэша и пакета")
    command = [sys.executable,str(root/"доставка/codex/install.py"),str(project.resolve()),"--cli",cli]
    subprocess.run([*command,"--discover"],check=True)
    subprocess.run([*command,"--check"],check=True)
    print(f"Плексус {version} установлен. Откройте новую сессию Codex.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project",type=Path)
    parser.add_argument("--cli",default=os.environ.get("CODEX_APP_RUNTIME_CLI_PATH") or "codex")
    parser.add_argument("--source",help="GitHub owner/repository")
    parser.add_argument("--update",action="store_true")
    args = parser.parse_args()
    try:
        if not args.project.is_dir():
            parser.error("Нужен существующий каталог проекта")
        setup(args.project,args.cli,args.update,args.source)
    except (OSError,ValueError,subprocess.CalledProcessError) as error:
        parser.error(str(error))
