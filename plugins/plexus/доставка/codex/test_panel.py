from http.client import HTTPConnection
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from panel import MIME, SETTINGS_LIMIT, URI, server
from state import HERE, snapshot


class PanelTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.project = self.base / "project"
        self.codex = self.base / "codex-home"
        self.thread = "thread-fixture"
        env = patch.dict(os.environ, {"CODEX_HOME": str(self.codex)})
        env.start()
        self.addCleanup(env.stop)
        self.write(".codex/plexus.json", '{"profile":"balanced","budget":50,"private":"CONFIG_SECRET"}')
        self.write(".codex/config.toml", 'model="astra"\nmodel_reasoning_effort="low"\n')
        self.write(".codex/agents/sol.toml", 'model="sol"\ndeveloper_instructions="ROLE_SECRET"\n')
        self.write(".claude/plan/roadmap.md", """## В работе
- **E49 · Панель** · Подробности
## Завершено
- **E33 · Архив**
""")
        self.write(".claude/plan/E49-49.md", """- [X] S1 Модель · PRIVATE_STAGE_NOTE
  - [ ] S2 Панель
- [x] S3 ~~Снятый этап~~
- [ ] T4 Задача вне этапов
""")
        self.write(".claude/plan/archive/E33-33.md", "- [x] S1 План\n")
        self.rollout(self.project)

    def write(self, name, contents):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
        return path

    def rollout(self, cwd):
        folder = self.codex / "sessions"
        folder.mkdir(parents=True, exist_ok=True)
        rows = [
            {"type": "session_meta", "payload": {"id": self.thread, "cwd": str(cwd)}},
            {"type": "turn_context", "payload": {"model": "astra"}},
            {"type": "event_msg", "payload": {"type": "task_started"}},
            {"type": "event_msg", "payload": {"type": "token_count", "info": {
                "total_token_usage": {"input_tokens": 10, "cached_input_tokens": 2,
                                      "output_tokens": 3, "reasoning_output_tokens": 1,
                                      "total_tokens": 13},
            }}},
            {"type": "response_item", "payload": {"text": "TRANSCRIPT_SECRET"}},
            {"type": "event_msg", "payload": {"type": "task_complete"}},
        ]
        (folder / f"rollout-{self.thread}.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )

    def test_imports_without_fcntl(self):
        completed = subprocess.run(
            [sys.executable, "-c", "import sys\nsys.modules['fcntl'] = None\n"
             "import panel\nimport pilot\nimport pilot_report"],
            cwd=HERE, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def assert_projected(self, data):
        self.assertEqual(data["project"], self.project.name)
        self.assertEqual(data["profile"], "balanced")
        projected = json.loads(json.dumps(data["epics"]))
        for epic in projected:
            epic.pop("ownership")
        self.assertEqual(projected, [
            {"id": "E49", "title": "Панель", "section": "В работе", "stages": [
                {"id": "E49-S1", "title": "Модель", "done": True},
                {"id": "E49-S2", "title": "Панель", "done": False},
            ]},
            {"id": "E33", "title": "Архив", "section": "Завершено", "stages": [
                {"id": "E33-S1", "title": "План", "done": True},
            ]},
        ])
        self.assertEqual(data["usage"]["tokens"]["total_tokens"], 13)
        self.assertEqual(data["usage"]["by_role"]["root"]["total_tokens"], 13)
        self.assertEqual(data["agents"][0]["status"], "Завершён")
        self.assertEqual(data["budget"], {"limit": 50, "remaining": 37})
        self.assertEqual(data["warnings"], [])
        output = json.dumps(data)
        for private in (str(self.base), self.thread, "TRANSCRIPT_SECRET", "CONFIG_SECRET",
                        "ROLE_SECRET", "PRIVATE_STAGE_NOTE"):
            self.assertNotIn(private, output)

    def test_stage_criterion_and_dependencies(self):
        self.write(".claude/plan/E49-49.md", """
     готово, когда: PRIVATE_BEFORE_STAGE
- [x] S01 Первый · lib · PRIVATE_INLINE_NOTE
     готово, когда: тесты проходят
     на обеих системах
     Заметка: PRIVATE_AFTER_CRITERION
- [ ] S02 ~~Снятый~~
     готово, когда: PRIVATE_REMOVED_STAGE
     Блокер: PRIVATE_REMOVED_BLOCKER
- [ ] T4 Задача вне этапов
     готово, когда: PRIVATE_NON_STAGE
- [ ] S03 Доставка · после S01, S02 и E33-S02 · PRIVATE_DEP_NOTE
     Готово, когда пакет опубликован
- [ ] S04 Без метаданных
## Заметки
     готово, когда: PRIVATE_OUTSIDE_STAGE
""")
        stages = snapshot(self.project)["epics"][0]["stages"]
        self.assertEqual(stages, [
            {"id": "E49-S01", "title": "Первый", "done": True,
             "criterion": "тесты проходят на обеих системах"},
            {"id": "E49-S03", "title": "Доставка", "done": False,
             "after": ["E49-S01", "E49-S02", "E33-S02"], "criterion": "пакет опубликован"},
            {"id": "E49-S04", "title": "Без метаданных", "done": False},
        ])

    def test_github_login_by_local_alias_only(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.project), *args], check=True, capture_output=True)
        git("init", "-q")
        git("config", "user.name", "Same Name")
        git("config", "user.email", "old@example.test")
        git("add", ".claude/plan")
        git("commit", "-qm", "Initial plan")
        git("config", "user.email", "now@example.test")
        git("config", "--add", "plexus.identityAlias", "now@example.test 123+CaseName@users.noreply.github.com")
        self.assertNotIn("nickname", snapshot(self.project)["epics"][0]["ownership"])
        git("config", "--add", "plexus.identityAlias", "now@example.test old@example.test")
        self.assertEqual(snapshot(self.project)["epics"][0]["ownership"]["nickname"], "CaseName")

    def test_epic_author_from_git(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.project), *args], check=True, capture_output=True)
        git("init", "-q")
        git("config", "user.name", "Ivan")
        git("config", "user.email", "i@test")
        git("add", ".claude/plan")
        git("commit", "-qm", "plan")
        epic = snapshot(self.project)["epics"][0]
        self.assertEqual(epic["ownership"]["author"], "Ivan <i@test>")
        self.assertTrue(epic["ownership"]["mine"])
        self.assertTrue(all("ownership" not in stage for stage in epic["stages"]))

    def test_check_result_is_local_and_retry_replaces_failure(self):
        cmd = [sys.executable, str(HERE / "checks.py"), str(self.project),
               "E49-S2", "Тесты", sys.executable, "-c"]
        with patch.dict(os.environ, {"CODEX_THREAD_ID": self.thread}):
            self.assertEqual(subprocess.run(cmd+["raise SystemExit(4)"]).returncode, 4)
            self.assertEqual(snapshot(self.project,self.thread)["checks"]["E49-S2"][0]["code"], 4)
            subprocess.run(cmd+["pass # PRIVATE_COMMAND"], check=True)
        checks = snapshot(self.project,self.thread)["checks"]["E49-S2"]
        self.assertEqual([x["code"] for x in checks], [0])
        self.assertNotIn("PRIVATE_COMMAND", (self.project/".codex/plexus-checks.jsonl").read_text())
        self.assertEqual(snapshot(self.project,None)["checks"], {})

    def test_legacy_epic_without_separator(self):
        self.write(".claude/plan/roadmap.md", "## Сейчас\n- **E49 Панель** — цель · 1/2\n")
        epic = snapshot(self.project)["epics"][0]
        self.assertEqual((epic["id"], epic["title"], len(epic["stages"])), ("E49", "Панель", 2))

    def test_blocker_only_on_unfinished_stage(self):
        self.write(".claude/plan/E49-49.md", """- [x] S01 Готово
  Блокер: Старый вопрос
- [ ] S02 Проверка
  Блокер: Какую роль выбрать?
""")
        stages = snapshot(self.project, self.thread)["epics"][0]["stages"]
        self.assertNotIn("blocker", stages[0])
        self.assertEqual(stages[1]["blocker"], "Какую роль выбрать?")

    def test_snapshot_projects_stage_and_usage_fields(self):
        self.assert_projected(snapshot(self.project, self.thread))

    def test_snapshot_rejects_usage_from_another_project(self):
        self.rollout(self.base / "other-project")
        data = snapshot(self.project, self.thread)
        self.assertIsNone(data["usage"])
        self.assertIsNone(data["budget"]["remaining"])
        self.assertIn("Сессия относится к другому каталогу", data["warnings"])

    def test_snapshot_rejects_symlink_outside_project(self):
        outside = self.base / "private.toml"
        outside.write_text('model="PRIVATE_MODEL"', encoding="utf-8")
        config = self.project / ".codex/config.toml"
        config.unlink()
        config.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "за пределами проекта"):
            snapshot(self.project, self.thread)

    def test_prices_and_limit(self):
        self.write(".codex/plexus-prices.json", '{"astra":[10,1,20]}')
        self.write(".codex/plexus.json", '{"budget":10}')
        data = snapshot(self.project,self.thread)
        self.assertEqual(data["usage"]["credits"],0.000142)
        self.assertEqual(data["budget"]["remaining"],0)
        self.assertTrue(data["warnings"])

    def test_http_local_routes_and_guards(self):
        httpd = server(lambda: snapshot(self.project, self.thread))
        worker = threading.Thread(target=httpd.serve_forever)
        worker.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(httpd.shutdown)
        self.assertEqual(httpd.server_address[0], "127.0.0.1")

        def get(path, headers=None, method="GET"):
            with_connection = HTTPConnection("127.0.0.1", httpd.server_port, timeout=3)
            try:
                with_connection.request(method, path, headers=headers or {})
                response = with_connection.getresponse()
                return response.status, response.headers, response.read()
            finally:
                with_connection.close()

        status, headers, body = get("/")
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("text/html"))
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertNotIn(b"window.PLEXUS_MCP = true", body)
        status, headers, body = get("/api/state")
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("application/json"))
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assert_projected(json.loads(body))
        for path, headers, expected in (
            ("/api/state", {"Host": "attacker.invalid"}, 403),
            ("/api/state", {"Sec-Fetch-Site": "cross-site"}, 403),
            ("/.codex/config.toml", {}, 404),
            ("/api/unknown", {}, 404),
        ):
            with self.subTest(path=path, headers=headers):
                self.assertEqual(get(path, headers)[0], expected)
        self.assertGreaterEqual(get("/api/state", method="POST")[0], 400)

    def test_mcp_stdio_resource_and_read_only_tool(self):
        requests = [
            ("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                            "clientInfo": {"name": "tests", "version": "1"}}),
            ("notifications/initialized", {}),
            ("tools/list", {}),
            ("resources/list", {}),
            ("resources/read", {"uri": URI}),
            ("tools/call", {"name": "plexus_panel", "arguments": {}}),
            ("resources/read", {"uri": f"file://{self.project}/.codex/config.toml"}),
            ("tools/call", {"name": "plexus_panel", "arguments": {"project": str(self.base)}}),
            ("tools/call", {"name": "missing", "arguments": {}}),
        ]
        messages = []
        for index, (method, params) in enumerate(requests):
            request = {"jsonrpc": "2.0", "method": method, "params": params}
            if method != "notifications/initialized":
                request["id"] = index
            messages.append(json.dumps(request) + "\n")
        completed = subprocess.run(
            [sys.executable, str(HERE / "panel.py"), "--mcp", str(self.project),
             "--thread", self.thread],
            input="".join(messages), capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        replies = [json.loads(line) for line in completed.stdout.splitlines()]
        self.assertEqual([reply["id"] for reply in replies], [0, 2, 3, 4, 5, 6, 7, 8])
        self.assertTrue(all(reply["jsonrpc"] == "2.0" for reply in replies))
        init, tools, resources, resource, call, *errors = replies
        self.assertEqual(init["result"]["protocolVersion"], "2025-11-25")
        tool, = tools["result"]["tools"]
        self.assertEqual(tool["name"], "plexus_panel")
        self.assertTrue(tool["annotations"]["readOnlyHint"])
        self.assertFalse(tool["inputSchema"]["additionalProperties"])
        self.assertEqual(tool["_meta"]["ui"]["resourceUri"], URI)
        resource_info, = resources["result"]["resources"]
        self.assertEqual(resource_info["uri"], URI)
        content, = resource["result"]["contents"]
        self.assertEqual((content["uri"], content["mimeType"]), (URI, MIME))
        self.assertIn("ui/initialize", content["text"])
        self.assert_projected(call["result"]["_meta"]["plexus"])
        self.assertNotIn("TRANSCRIPT_SECRET", completed.stdout)
        self.assertNotIn(str(self.base), completed.stdout)
        for error in errors:
            self.assertIn("error", error)

    def settings_server(self, catalog):
        self.enterContext(patch("panel.discover", side_effect=lambda: dict(catalog)))
        httpd = self.enterContext(server(lambda: snapshot(self.project), project=self.project))
        worker = threading.Thread(target=httpd.serve_forever)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(httpd.shutdown)
        origin = f"http://127.0.0.1:{httpd.server_port}"

        def request(method="GET", body=None, headers=None):
            connection = HTTPConnection("127.0.0.1", httpd.server_port, timeout=3)
            try:
                if isinstance(body, dict):
                    body = json.dumps(body)
                connection.request(method, "/api/settings", body=body, headers=headers or {})
                response = connection.getresponse()
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                return response.status, json.loads(response.read())
            finally:
                connection.close()

        status, settings = request()
        self.assertEqual(status, 200)
        headers = {"Origin": origin, "X-Plexus-Token": settings["token"],
                   "Content-Type": "application/json"}
        return request, settings, headers

    def test_settings_apply_reset_and_stale_request(self):
        for args in (("init", "-qb", "feature"), ("config", "user.name", "Local Author"),
                     ("config", "user.email", "author@example.test")):
            subprocess.run(["git", "-C", str(self.project), *args], check=True, capture_output=True)
        catalog = {"available-model": ["low", "medium"]}
        request, original, headers = self.settings_server(catalog)
        self.assertEqual({key: original[key] for key in ("project", "branch", "name", "email")},
                         {"project": "project", "branch": "feature", "name": "Local Author",
                          "email": "author@example.test"})
        self.assertEqual(set(original), {"project", "version", "branch", "name", "email", "profile",
                                        "roles", "routes", "catalog", "profiles", "defaults",
                                        "token", "revision"})
        self.assertNotIn("CONFIG_SECRET", json.dumps(original))
        self.assertEqual(original["catalog"], catalog)
        self.assertEqual(original["routes"]["delphi"]["role"], "root")
        self.assertEqual(original["defaults"]["routes"]["delphi"]["role"], "sol")
        roles = {role: {"model": "available-model", "effort": "low"} for role in original["roles"]}
        routes = {**original["routes"], "delphi": {"role": "sol", "effort": "medium"}}
        body = {"profile": "custom", "roles": roles, "routes": routes, "revision": original["revision"]}

        def installer(project, *, profile, overrides, routes, catalog):
            self.assertEqual(project, self.project)
            settings = {"profile": profile, "roles": overrides or original["defaults"]["roles"],
                        "routes": routes, "budget": 50}
            self.write(".codex/plexus.json", json.dumps(settings))

        with patch("panel.install", side_effect=installer) as apply:
            status, updated = request("POST", body, headers)
            self.assertEqual(status, 200)
            self.assertEqual(updated["roles"], roles)
            self.assertEqual(updated["routes"], routes)
            self.assertEqual(updated["profile"], "custom")
            self.assertNotEqual(updated["revision"], original["revision"])
            self.assertEqual(request()[1], updated)
            self.assertEqual(request("POST", body, headers)[0], 409)
            apply.assert_called_once_with(self.project, profile="custom", overrides=roles,
                                         routes=routes, catalog=catalog)
            status, reset = request("POST", {"reset": True, "revision": updated["revision"]}, headers)
            self.assertEqual(status, 200)
            self.assertEqual({key: reset[key] for key in original["defaults"]}, original["defaults"])
            self.assertEqual(apply.call_count, 2)

    def test_settings_rejects_unsafe_requests_and_missing_catalog(self):
        catalog = {"available-model": ["low"]}
        request, original, headers = self.settings_server(catalog)
        reset = {"reset": True, "revision": original["revision"]}
        with patch("panel.install") as apply:
            for body, request_headers, expected in (
                (reset, {**headers, "Host": "attacker.invalid"}, 403),
                (reset, {**headers, "Origin": "http://attacker.invalid"}, 403),
                (reset, {**headers, "Origin": "null"}, 403),
                (reset, {**headers, "Sec-Fetch-Site": "cross-site"}, 403),
                (reset, {**headers, "X-Plexus-Token": "invalid"}, 403),
                (reset, {**headers, "Content-Type": "text/plain"}, 415),
                ("[" + " " * SETTINGS_LIMIT, headers, 413),
                ("{", headers, 400),
                ({**reset, "email": "other@example.test"}, headers, 400),
                ({"reset": 1, "revision": original["revision"]}, headers, 400),
                ({"profile": "balanced", "roles": original["roles"], "routes": {},
                  "revision": original["revision"]}, headers, 400),
            ):
                with self.subTest(expected=expected, headers=request_headers):
                    status, payload = request("POST", body, request_headers)
                    self.assertEqual(status, expected)
                    self.assertIsInstance(payload["error"], str)
            self.assertEqual(request(headers={"Origin": "http://attacker.invalid"})[0], 403)
            self.assertEqual(request(headers={"Host": "attacker.invalid"})[0], 403)
            with patch("panel.discover", side_effect=ValueError("CLI unavailable")):
                self.assertEqual(request()[1]["catalog"], {})
                self.assertEqual(request("POST", reset, headers)[0], 503)
            apply.assert_not_called()
        self.assertEqual(request()[1]["revision"], original["revision"])


if __name__ == "__main__":
    unittest.main()
