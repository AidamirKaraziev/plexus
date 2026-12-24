import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pilot_view import pilot_view


class PilotViewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "project"
        self.root.mkdir()
        self.home = base / "codex"
        env = patch.dict(os.environ, {"CODEX_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.plan = self.root / ".claude/plan/E55-язык-базы-знаний.md"
        self.plan.parent.mkdir(parents=True)
        self.store = self.home / "plexus/e55" / hashlib.sha256(os.fsencode(self.root)).hexdigest()

    def plan_status(self, pilot=False, done=False):
        self.plan.write_text(
            f"- [x] S03 Правила\n- [{'x' if pilot else ' '}] S04 Пилот\n"
            f"- [{'x' if done else ' '}] S05 Решение\n", encoding="utf-8")

    def write(self, name, data):
        path = self.store / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def snapshot(self, name="baseline-circles.json", **values):
        return self.write(name, dict(completed=10, pending=0, incomplete=2, clarifications=4,
                                     rework=1, tokens=700, token_coverage=7,
                                     snapshot="/PRIVATE_PATH") | values)

    def test_inactive_and_empty_active_are_read_only(self):
        self.assertEqual(pilot_view(self.root), {"status": "inactive", "target": 10, "windows": []})
        self.plan_status()
        data = pilot_view(self.root)
        self.assertEqual(data["status"], "active")
        self.assertEqual(data["windows"], [{
            "completed": 0, "pending": 0, "incomplete": 0, "recovered": 0, "clarifications": 0,
            "rework": 0, "tokens": 0, "token_coverage": 0, "frozen": False, "classified": True,
            "categories": dict(clarification=0, planned=0, rework=0, change=0, unknown=0),
            "ranges": dict(clarification=[0, 0], rework=[0, 0]), "disputed": 0, "reasons": {},
        }])
        self.assertFalse(self.home.exists())

    def test_pilot_done_and_windows_use_aggregates_only(self):
        self.plan_status()
        self.snapshot()
        self.write("pilot-started", "")
        self.assertEqual(pilot_view(self.root)["status"], "pilot")
        self.assertEqual(len(pilot_view(self.root)["windows"]), 1)
        self.plan_status(pilot=True)
        case = {"id": "PRIVATE_ID", "category": "unknown", "signal": "question",
                "at": "PRIVATE_TIME", "reason": "PRIVATE_TRANSCRIPT"}
        self.snapshot("after/baseline-circles.json", tokens=701, cases=[case])
        decisions = self.write("after/decisions.json", {"PRIVATE_ID": "clarification"})
        self.snapshot("repeat-1/baseline-circles.json", tokens=702, cases=[])
        (self.store / "repeat-2").mkdir()
        before = {p: p.read_bytes() for p in self.store.rglob("*") if p.is_file()}
        data = pilot_view(self.root)
        self.assertEqual([w["tokens"] for w in data["windows"]], [700, 701, 702, 0])
        self.assertEqual([w["frozen"] for w in data["windows"]], [True, True, True, False])
        self.assertEqual([w["classified"] for w in data["windows"]], [False, True, True, True])
        after = data["windows"][1]
        self.assertEqual(after["disputed"], 0)
        self.assertEqual(after["categories"]["clarification"], 1)
        self.assertEqual(after["ranges"]["clarification"], [0.1, 0.1])
        self.assertNotIn("PRIVATE", json.dumps(data))
        self.assertEqual({p: p.read_bytes() for p in self.store.rglob("*") if p.is_file()}, before)
        decisions.unlink()
        self.assertEqual(pilot_view(self.root)["windows"][1]["disputed"], 1)
        self.plan_status(pilot=True, done=True)
        self.assertEqual(pilot_view(self.root)["status"], "done")

    def test_rollout_reasons_recovery_and_ledger_invalidation(self):
        self.plan_status()
        def at(minute):
            return f"2026-12-19T10:{minute:02d}:00Z"
        def event(circle, action, minute):
            return dict(circle=circle, thread=circle, action=action, at=at(minute))
        def message(role, text, time):
            return dict(type="response_item", timestamp=at(time), payload=dict(
                type="message", role=role, content=[dict(type="input_text", text=text)]))
        ledger = self.write("circles.jsonl", "")
        events = [event("usable", "open", 2), event("usable", "close", 5),
                  event("PRIVATE_MISSING", "open", 2), event("PRIVATE_MISSING", "close", 5)]
        ledger.write_text("".join(json.dumps(item) + "\n" for item in events))
        rollout = self.home / "sessions/rollout-usable.jsonl"
        rollout.parent.mkdir()
        rows = [dict(type="session_meta", payload=dict(id="usable", cwd=str(self.root), source="vscode")),
                message("user", "$plexus:start", 1),
                message("assistant", "Что имеется в виду под полем?", 3),
                message("user", "Имя задачи", 4)]
        rollout.write_text("".join(json.dumps(item) + "\n" for item in rows))
        current = pilot_view(self.root)["windows"][0]
        self.assertEqual((current["completed"], current["categories"]["clarification"]), (1, 1))
        self.assertEqual(current["reasons"], {"Нет журнала одного из сегментов круга": 1})
        with ledger.open("a") as out:
            out.write(json.dumps(event("pending", "open", 6)) + "\n")
        self.assertEqual(pilot_view(self.root)["windows"][0]["pending"], 1)
        self.snapshot(excluded=["usable", "PRIVATE_MISSING"], cases=[])
        frozen = pilot_view(self.root)["windows"][0]
        self.assertEqual((frozen["completed"], frozen["recovered"], frozen["incomplete"]), (10, 1, 2))
        self.assertNotIn("PRIVATE", json.dumps(frozen))

    def test_bad_store_and_cross_project_links_are_unavailable(self):
        self.plan_status()
        path = self.snapshot()
        path.write_text("{bad", encoding="utf-8")
        self.assertEqual(pilot_view(self.root), {"status": "unavailable", "target": 10, "windows": []})
        path.unlink()
        outside = self.home.parent / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        path.symlink_to(outside)
        self.assertEqual(pilot_view(self.root)["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
