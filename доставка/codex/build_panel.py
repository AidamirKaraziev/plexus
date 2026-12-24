"""Run with a build-only Python environment containing PyInstaller."""
from pathlib import Path
import sys

from PyInstaller.__main__ import run

here = Path(__file__).resolve().parent
base = here.parents[1]
portable = "--portable" in sys.argv
run(["--noconfirm", "--console" if portable else "--windowed",
     "--onedir" if sys.platform == "darwin" and not portable else "--onefile",
     "--name", "PlexusPanel" if portable else "Plexus", "--paths", str(base / "lib"),
     "--add-data", f"{base / 'VERSION'}:.", "--add-data", f"{here / 'panel.html'}:.",
     "--add-data", f"{here / 'config.toml'}:.", "--add-data", f"{here / 'rules.md'}:.",
     "--add-data", f"{here / 'agents'}:agents",
     str(here / ("panel.py" if portable else "desktop.py"))])
