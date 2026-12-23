import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pilot


class PilotTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.plan = self.root / pilot.PLAN
        self.plan.parent.mkdir(parents=True)
        self.plan.write_text("- [x] S03 review\n- [ ] S04 pilot\n")

    @staticmethod
    def sample(root, sessions, events, **kwargs):
        n = sum(e["action"] == "close" for e in events)
        return dict(completed=n, pending=3, incomplete=0, clarifications=2*n, rework=1,
                    tokens=98, token_coverage=n-1, private="excluded")

    def test_threshold_duplicate_and_frozen_totals(self):
        with patch.object(pilot, "collect_circles", self.sample):
            for i in range(9):
                result = pilot.monitor(self.root, self.home, "thread", action="close", circle=str(i))
                self.assertFalse(result["ready"])
            self.assertEqual(pilot.monitor(self.root, self.home, "thread", action="close", circle="8")["completed"], 9)
            saved = pilot.monitor(self.root, self.home, "thread", action="close", circle="9")
        self.assertTrue(saved["ready"])
        self.assertEqual(saved["token_coverage"], 9)
        self.assertNotIn("private", json.loads(Path(saved["snapshot"]).read_text()))
        with patch.object(pilot, "collect_circles", side_effect=AssertionError):
            self.assertEqual(pilot.monitor(self.root, self.home, "thread", action="close", circle="10"), saved)
            self.assertEqual(pilot.monitor(self.root, self.home), saved)
        self.assertIsNone(pilot.monitor(self.root, self.home, started=True))
        self.assertIsNone(pilot.monitor(self.root, self.home))
        self.plan.write_text("- [x] S03 review\n- [x] S04 pilot\n")
        self.assertIsNone(pilot.monitor(self.root, self.home))

    def test_other_project_and_invalid_thread(self):
        self.assertIsNone(pilot.monitor(self.home, self.home))
        self.assertFalse(self.home.exists())
        with self.assertRaises(ValueError):
            pilot.monitor(self.root, self.home, "../test")

    def test_project_isolation(self):
        other = self.root / "another"
        (other / pilot.PLAN).parent.mkdir(parents=True)
        (other / pilot.PLAN).write_text(self.plan.read_text())
        with patch.object(pilot, "collect_circles", self.sample):
            pilot.monitor(self.root, self.home, "thread", action="close", circle="one")
            self.assertEqual(pilot.monitor(other, self.home)["completed"], 0)

    def test_real_rollouts_and_cli_prompt(self):
        import os
        import subprocess
        import sys
        from datetime import datetime, timezone

        sessions = self.home / "sessions"
        sessions.mkdir(parents=True)
        def run(action, circle, thread="main"):
            return subprocess.check_output(
                [sys.executable, pilot.__file__, str(self.root), action, circle],
                env=dict(os.environ, CODEX_HOME=str(self.home), CODEX_THREAD_ID=thread), text=True)

        def append(kind, **payload):
            row = dict(type=kind, timestamp=datetime.now(timezone.utc).isoformat(), payload=payload)
            with (sessions / "rollout-main.jsonl").open("a") as out:
                out.write(json.dumps(row)+"\n")

        run("--open", "missing", "lost")
        failed = run("--close", "missing", "lost")
        self.assertIn("0/10", failed)
        self.assertIn("Круг не зачтён. Нет журнала", failed)
        self.assertNotIn("Круг не зачтён.", run("--close", "missing", "lost"))
        append("session_meta", id="main", cwd=str(self.root), source="vscode")
        for i in range(10):
            append("response_item", type="message", role="user",
                   content=[dict(type="input_text", text="[$plexus:start](/plugin/SKILL.md)")])
            run("--open", str(i))
            append("response_item", type="message", role="user",
                   content=[dict(type="input_text", text="Проверь документ")])
            append("response_item", type="message", role="assistant",
                   content=[dict(type="output_text", text="Документ проверен")])
            text = run("--close", str(i))
            self.assertIn(f"{i+1}/10", text)
            self.assertIn("неполная история у 1", text)
            self.assertEqual("E55-S04" in text, i == 9)
        self.assertEqual(pilot.monitor(self.root, self.home)["token_coverage"], 0)

        saved = pilot.monitor(self.root, self.home)
        path = Path(saved["snapshot"])
        original = path.read_bytes()
        ledger = path.with_name("circles.jsonl")
        first, last = [json.loads(line)["at"] for line in ledger.read_text().splitlines()[:2]]
        restored = [
            dict(type="session_meta", timestamp=first, payload=dict(id="lost", cwd=str(self.root), source="vscode")),
            dict(type="response_item", timestamp=first, payload=dict(type="message", role="user",
                 content=[dict(type="input_text", text="$plexus:task")])),
            dict(type="response_item", timestamp=last, payload=dict(type="message", role="assistant",
                 content=[dict(type="output_text", text="Проверил документы")])),
        ]
        (sessions / "rollout-lost.jsonl").write_text("".join(json.dumps(r)+"\n" for r in restored))
        result = pilot.monitor(self.root, self.home)
        self.assertEqual((result["completed"], result["recovered"]), (10, 1))
        self.assertEqual(path.read_bytes(), original)

    def test_reminder_only_on_regular_start(self):
        from datetime import datetime, timedelta, timezone

        def check(**kwargs):
            return pilot.monitor(self.root, self.home, **kwargs)

        with patch.object(pilot, "collect_circles", self.sample):
            for i in range(10):
                pilot.monitor(self.root, self.home, "main", circle=str(i), action="close")
        now = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
        check(defer=True, now=now)
        due = now + timedelta(days=7)
        self.assertFalse(check(start=True, now=due-timedelta(seconds=1))["ready"])
        self.assertFalse(check(now=due)["ready"])
        self.assertTrue(check(start=True, now=due)["ready"])
        check(defer=True, now=due)
        self.assertFalse(check(start=True, now=due+timedelta(days=6))["ready"])
        check(started=True)
        self.assertIsNone(check(start=True, now=due+timedelta(days=8)))

    def test_real_circle_hooks(self):
        import os
        import subprocess
        import sys

        lib = Path(pilot.__file__).resolve().parents[2] / "lib"
        (self.plan.parent / "roadmap.md").write_text("## Сейчас\n")
        circle = self.root / "vault/круги/образец.md"
        circle.parent.mkdir(parents=True)
        circle.write_text("---\nэтап: \nстатус: утверждено 2026-11-01\n---\n\n# образец\n\n"
                          "## Задачи\n\n### один\nкому: работник\nпроверка: тест\n\n## Итог\n")
        for args in (["init", "-q"], ["config", "user.name", "Test"], ["config", "user.email", "test@example.org"],
                     ["add", "."], ["-c", "commit.gpgsign=false", "commit", "-qm", "test"]):
            subprocess.run(["git", *args], cwd=self.root, check=True)

        def run(thread, script, *args, expected=0):
            proc = subprocess.run([sys.executable, lib / script, *args], cwd=self.root, capture_output=True,
                                  env=dict(os.environ, CODEX_HOME=str(self.home), CODEX_THREAD_ID=thread))
            self.assertEqual(proc.returncode, expected, proc.stdout.decode()+proc.stderr.decode())
            return proc.stderr.decode()

        run("a", "экран_старта.py", "--взять", "образец")
        run("a", "экран_выхода.py", "--закрыть", "образец", expected=2)
        run("a", "экран_выхода.py", "--журнал", "образец", "--статус", "пауза")
        run("b", "экран_старта.py", "--взять", "образец")
        circle.write_text(circle.read_text() + "\n  ✓  один\n")
        reason = run("b", "экран_выхода.py", "--закрыть", "образец")
        self.assertIn("Круг не зачтён.", reason)
        self.assertIn("0/10", reason)
        ledger, = self.home.rglob("circles.jsonl")
        events = [json.loads(line) for line in ledger.read_text().splitlines()]
        self.assertEqual([(e["action"], e["thread"]) for e in events],
                         [("open", "a"), ("pause", "a"), ("open", "b"), ("close", "b")])
        self.assertNotIn("образец", ledger.read_text())
        self.assertEqual(pilot.monitor(self.root, self.home)["incomplete"], 1)

    def test_summary_and_decisions_leave_snapshot_unchanged(self):
        from contextlib import redirect_stdout
        from io import StringIO

        def sample(root, sessions, events, **kwargs):
            for i, category in enumerate((*pilot.CATEGORIES, "unknown")):
                kwargs["classifications"].append(dict(id=f"{i:016x}", category=category,
                    signal="question", at="2026-12-19T13:00:00Z", reason="Недостаточно данных"))
            return self.sample(root, sessions, events)
        with patch.object(pilot, "collect_circles", sample):
            for i in range(10):
                data = pilot.monitor(self.root, self.home, "main", circle=str(i), action="close")
        path = Path(data["snapshot"])
        before = path.read_bytes()
        self.assertEqual(len(data["disputed"]), 2)
        with redirect_stdout(StringIO()) as out:
            pilot.summary(data)
        self.assertIn("данные о токенах 9/10", out.getvalue())
        self.assertIn("Не определено · 2", out.getvalue())
        with self.assertRaises(ValueError):
            pilot.monitor(self.root, self.home, resolve=("0000000000000000", "planned"))
        pilot.monitor(self.root, self.home, resolve=("0000000000000004", "unknown"))
        pilot.monitor(self.root, self.home, resolve=("0000000000000005", "change"))
        after = pilot.monitor(self.root, self.home)
        self.assertEqual(after["disputed"], [])
        self.assertEqual(after["categories"], dict(clarification=1, planned=1, rework=1, change=2, unknown=1))
        self.assertEqual(before, path.read_bytes())

    def test_legacy_snapshot_no_invented_classes(self):
        with patch.object(pilot, "collect_circles", self.sample):
            for i in range(10):
                result = pilot.monitor(self.root, self.home, "main", circle=str(i), action="close")
        path = Path(result["snapshot"])
        legacy = json.loads(path.read_text())
        legacy.pop("cases")
        path.write_text(json.dumps(legacy))
        self.assertNotIn("categories", pilot.monitor(self.root, self.home))

    def test_second_window_and_three_case_review(self):
        def sample(root, sessions, events, **kwargs):
            for i in range(5):
                kwargs["classifications"].append(dict(id=f"{i:016x}", category="unknown",
                    signal="question", at="2026-12-19T13:00:00Z", reason="Недостаточно данных"))
            return self.sample(root, sessions, events)
        with patch.object(pilot, "collect_circles", sample):
            for i in range(10):
                before = pilot.monitor(self.root, self.home, "main", circle=str(i), action="close")
            self.assertEqual(len(list(pilot.review_lines(before))), 3)
            frozen = Path(before["snapshot"]).read_bytes()
            pilot.monitor(self.root, self.home, started=True)
            self.plan.write_text("- [x] S03 review\n- [x] S04 pilot\n- [ ] S05 adoption\n")
            self.assertEqual(pilot.monitor(self.root, self.home)["completed"], 0)
            for i in range(10):
                after = pilot.monitor(self.root, self.home, "main", circle=str(i+10), action="close")
        self.assertFalse(after["ready"])
        self.assertNotEqual(before["snapshot"], after["snapshot"])
        self.assertIn("Отложить", after["comparison"][-1])
        self.assertEqual(after["ranges"]["clarification"], (0, 0.5))
        self.assertEqual(after["ranges"]["rework"], (0, 0))
        result = pilot.monitor(self.root, self.home, baseline=True, resolve=("0000000000000000", "planned"))
        self.assertEqual(len(result["disputed"]), 4)
        self.assertEqual(len(pilot.monitor(self.root, self.home)["disputed"]), 5)
        self.assertEqual(Path(before["snapshot"]).read_bytes(), frozen)

    def test_non_overlapping_ranges(self):
        before = dict(ranges=dict(clarification=(0.5, 0.7), rework=(0.3, 0.4)))
        after = dict(ranges=dict(clarification=(0.1, 0.2), rework=(0, 0.1)))
        self.assertEqual(len(pilot.compare(before, after)), 2)
        after["ranges"]["rework"] = (0.5, 0.6)
        self.assertIn("рост переделок", pilot.compare(before, after)[-1])

    def test_repeat_history_and_approved_transfer(self):
        def sample(root, sessions, events, **kwargs):
            kwargs["classifications"].append(dict(id="0123456789abcdef", category="planned",
                signal="question", at="2026-12-19T13:00:00Z", reason="PRIVATE"))
            return self.sample(root, sessions, events)

        def collect_window(prefix):
            for i in range(10):
                data = pilot.monitor(self.root, self.home, "main", circle=f"{prefix}-{i}", action="close")
            return Path(data["snapshot"])

        def call(**kw):
            return pilot.monitor(self.root, self.home, **kw)

        with patch.object(pilot, "collect_circles", sample):
            first = collect_window("first")
            call(started=True)
            self.plan.write_text("- [x] S03 review\n- [x] S04 pilot\n- [ ] S05 adoption\n")
            with self.assertRaises(ValueError):
                call(repeat=True)
            second = collect_window("second")
            saved = first.read_bytes(), second.read_bytes()
            self.assertFalse((first.parent / "repeat-1").exists())
            call(repeat=True)
            with self.assertRaises(ValueError):
                call(repeat=True)
            reused = call(thread="main", circle="first-1", action="close")
            self.assertEqual(reused["completed"], 0)
            third = collect_window("third")
            self.assertEqual(len({first, second, third}), 3)
            initial = call(report="hold")["message"].split()[-1]
            item = "0123456789abcdef"
            call(resolve=(item, "change"), correct=True, window=1)
            edited = call(resolve=(item, "rework"), correct=True, window=1)
            self.assertEqual(edited["categories"]["rework"], 1)
            self.assertEqual([x["previous"] for x in edited["history"]], ["planned", "change"])
            self.assertEqual(edited["assessments"][0]["category"], "planned")
            self.assertEqual(call(window=0)["categories"]["planned"], 1)
            self.assertEqual((first.read_bytes(), second.read_bytes()), saved)
            with self.assertRaises(ValueError):
                call(report="hold", approval=initial)
            self.assertFalse((self.root / "vault").exists())
            preview = call(report="hold")["message"]
            self.assertIn("Повторный замер 1", preview)
            self.assertNotIn(item, preview)
            self.assertNotIn("PRIVATE", preview)
            code = preview.split()[-1]
            call(report="hold", approval=code)
            call(report="hold", approval=code)
            note, = (self.root / "vault").rglob("*.md")
            self.assertEqual(note.read_text().count("Повторный замер 1"), 1)
            self.assertNotIn(code, note.read_text())
