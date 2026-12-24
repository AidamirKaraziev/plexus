"""Fetch the panel for this plugin version, or run the bundled Python source."""
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[1]
VERSION = (BASE / "VERSION").read_text(encoding="utf-8").strip()


def target(system=None, machine=None):
    arch = (machine or platform.machine()).lower()
    if arch == "amd64":
        arch = "x86_64"
    return {("Windows", "x86_64"): "Windows-x64",
            ("Linux", "x86_64"): "Linux-x64",
            ("Darwin", "arm64"): "macOS-arm64"}.get((system or platform.system(), arch))


def release_asset(version, platform_name):
    settings = BASE / "templates/settings.json"
    if not settings.exists():
        settings = BASE / "публичное/templates/settings.json"
    config = json.loads(settings.read_text(encoding="utf-8"))
    repo = config["extraKnownMarketplaces"]["plexus"]["source"]["repo"]
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+/plexus", repo):
        raise ValueError("Неверный адрес репозитория")
    name = "PlexusPanel-" + platform_name + (".exe" if platform_name == "Windows-x64" else "")
    tag = "v" + version
    with urlopen(f"https://api.github.com/repos/{repo}/releases/tags/{tag}", timeout=6) as response:
        release = json.load(response)
    if release["tag_name"] == tag:
        for asset in release["assets"]:
            if asset["name"] == name:
                digest = asset.get("digest") or ""
                if re.fullmatch("sha256:[a-f0-9]{64}", digest):
                    return f"https://github.com/{repo}/releases/download/{tag}/{name}", digest[7:]
    raise ValueError(f"Нет проверенной сборки {name} для {tag}")


def download(url, path):
    with urlopen(url, timeout=30) as response, path.open("wb") as out:
        while block := response.read(1024 * 1024):
            out.write(block)


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def ensure():
    system = target()
    if not system:
        return None
    try:
        if not re.fullmatch(r"\d+\.\d+\.\d+(?:-beta\.\d+)?", VERSION):
            raise ValueError("Неверная версия Плексуса")
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
        folder = home / "plexus" / "panel" / VERSION / system
        binary = folder / ("PlexusPanel.exe" if system == "Windows-x64" else "PlexusPanel")
        stamp = folder / "sha256"
        if binary.is_file() and stamp.is_file() and checksum(binary) == stamp.read_text(encoding="ascii"):
            return binary
        url, digest = release_asset(VERSION, system)
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            path = Path(temp) / binary.name
            download(url, path)
            if checksum(path) != digest:
                raise ValueError("Не совпадает SHA-256 панели")
            path.chmod(0o755)
            marker = Path(temp) / "sha256"
            marker.write_text(digest, encoding="ascii")
            path.replace(binary)
            marker.replace(stamp)
        return binary
    except (OSError, ValueError, KeyError, TypeError, HTTPException) as error:
        print(f"Панель запустится через Python. Причина — {error}", file=sys.stderr)
        return None


def launch(args):
    # A checkout must run its own source even when the version matches a cached release.
    binary = None if (BASE / ".git").exists() else ensure()
    if binary:
        try:
            if os.name == "nt":
                return subprocess.call([binary, *args])
            os.execv(binary, [str(binary), *args])
        except OSError as error:
            print(f"Запуск панели через Python — {error}", file=sys.stderr)
    return subprocess.call([sys.executable, HERE / "panel.py", *args])


if __name__ == "__main__":
    raise SystemExit(launch(sys.argv[1:]))
