"""Standalone Plexus panel with an embedded Python runtime."""
import os
from pathlib import Path
import sys
from threading import Thread
import webbrowser

from panel import server, snapshot


def smoke_test():
    import json
    import tkinter
    tkinter.Tcl()
    from tempfile import TemporaryDirectory
    from urllib.request import build_opener, ProxyHandler

    with TemporaryDirectory() as folder:
        project = Path(folder) / "Проект с пробелами"
        plan = project / ".claude/plan/roadmap.md"
        plan.parent.mkdir(parents=True)
        plan.write_text("## Сейчас\n- **E01 Проверка**\n", encoding="utf-8")
        with server(lambda: snapshot(project), project=project) as http:
            Thread(target=http.serve_forever, daemon=True).start()
            try:
                url = f"http://127.0.0.1:{http.server_port}"
                client = build_opener(ProxyHandler({}))
                with client.open(url, timeout=15) as page:
                    assert b"<script>" in page.read()
                with client.open(url + "/api/state", timeout=15) as data:
                    state = json.load(data)
                    assert state["project"] == project.name
                    assert state["epics"][0]["id"] == "E01"
            finally:
                http.shutdown()


def main():
    import tkinter as tk
    from tkinter import filedialog, messagebox

    window = tk.Tk()
    window.withdraw()
    window.title("Плексус")
    project = Path(sys.executable).resolve().parent
    if sys.platform == "darwin" and project.name == "MacOS" and project.parent.name == "Contents":
        project = project.parents[2]
    if not any((project / marker).is_file() for marker in (".codex/plexus.json", ".claude/plan/roadmap.md")):
        folder = filedialog.askdirectory(title="Выберите папку проекта Плексуса", mustexist=True)
        if not folder:
            return
        project = Path(folder)
    thread = os.environ.get("CODEX_THREAD_ID")

    def read():
        return snapshot(project, thread)

    try:
        read()
        with server(read, project=project) as http:
            url = f"http://127.0.0.1:{http.server_port}/"
            Thread(target=http.serve_forever, daemon=True).start()
            try:
                tk.Label(window, text=project.name, font=("TkDefaultFont", 14)).pack(pady=12)
                tk.Label(window, text=url).pack(padx=40)
                tk.Button(window, text="Открыть панель", command=lambda: webbrowser.open(url)).pack(pady=8)
                tk.Button(window, text="Остановить и закрыть", command=window.destroy).pack(pady=8)
                window.deiconify()
                window.after(100, lambda: webbrowser.open(url))
                window.mainloop()
            finally:
                http.shutdown()
    except Exception as error:
        messagebox.showerror("Не удалось открыть панель", str(error))


if __name__ == "__main__":
    if "--smoke-test" in sys.argv:
        smoke_test()
    else:
        main()
