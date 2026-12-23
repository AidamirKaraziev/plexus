import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from language_metrics import collect, collect_circles


def row(kind, **payload):
    return {"type": kind, "payload": payload}


def event(kind, **fields):
    return row("event_msg", type=kind, **fields)


def message(role, text, **fields):
    return row("response_item", type="message", role=role, content=[
        {"type": "input_text" if role == "user" else "output_text", "text": text}
    ], **fields)


def tokens(count):
    return event("token_count", info={"total_token_usage": {"total_tokens": count}})


def end(**fields):
    return [event("task_started", turn_id="end"), message("user", "$plexus:end"),
            event("task_complete", turn_id="end", **fields)]


class LanguageMetricsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.sessions = self.root / "sessions"
        self.sessions.mkdir()
        self.env = patch.dict(os.environ, {"CODEX_THREAD_ID": "active"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def write(self, session, rows, *, copy="", date="2026-12-19T10:00:00Z", **fields):
        meta = {"id": session, "cwd": str(self.root), "source": "vscode", "timestamp": date, **fields}
        path = self.sessions / f"rollout-{session}{copy}.jsonl"
        path.write_text("\n".join(json.dumps(item) for item in [row("session_meta", **meta), *rows]),
                        encoding="utf-8")

    def test_project_interactive_and_explicit_start_only(self):
        self.write("valid", [message("user", "[$plexus:task](plugin://task) название"), *end()],
                   thread_source="user")
        self.write("mention", [message("user", "Проверим $plexus:start в заметках"), *end()])
        self.write("panel", [message("user", "[$plexus:start](plugin://start) panel"), *end()])
        self.write("child", [message("user", "$plexus:start"), *end()], source={"subagent": {}})
        self.write("child-with-parent", [message("user", "$plexus:start"), *end()], parent_thread_id="valid")
        self.write("background", [message("user", "$plexus:start"), *end()], source="exec")
        self.write("foreign", [message("user", "$plexus:start"), *end()], cwd=str(self.root.parent))
        self.assertEqual(collect(self.root, self.sessions), {
            "completed": 1, "clarifications": 0, "rework": 0, "tokens": 0, "token_coverage": 0, "pending": 0,
        })

    def test_turn_is_not_circle_and_close_markers_are_authoritative(self):
        start = [message("user", "$plexus:start"), event("task_complete", turn_id="regular")]
        self.write("regular", start)
        self.write("failed", [*start, *end(error="PRIVATE_ERROR")])
        self.write("closed", [*start, *end(), tokens(21)])
        self.write("active", [*start, *end(), tokens(6)])
        self.write("resumed", [*start, *end(), event("task_started", turn_id="resume")])
        data = collect(self.root, self.sessions)
        self.assertEqual((data["completed"], data["pending"], data["tokens"]), (1, 4, 21))
        data = collect(self.root, self.sessions, {"active", "regular", "missing"})
        self.assertEqual((data["completed"], data["pending"], data["tokens"], data["token_coverage"]), (2, 3, 6, 1))
        self.assertEqual(collect(self.root, self.sessions, set())["completed"], 0)

    def test_question_and_rework_dedup_and_latest_tokens(self):
        question = message("assistant", "Какой вариант?", id="q")
        correction = message("user", "Не так, переделай", id="a")
        call = row("response_item", type="function_call", call_id="ask",
                   name="request_user_input_async")
        answer = row("response_item", type="function_call_output", call_id="ask",
                     output=json.dumps({"answers": {"q": {"answers": ["PRIVATE_ANSWER"]}}}))
        messages = [
            message("user", "$plexus:task"), question, question, correction, correction, call, answer, answer,
            row("compacted", replacement_history=[question, correction]),
            message("assistant", "Есть ещё вопросы?"), message("user", "$plexus:end"),
            tokens(80), tokens(120),
        ]
        self.write("dedup", messages)
        self.write("dedup", messages[:4], copy="-shorter")
        data = collect(self.root, self.sessions, {"dedup"})
        self.assertEqual(data, {"completed": 1, "clarifications": 2, "rework": 1,
                                "tokens": 120, "token_coverage": 1, "pending": 0})

    def test_first_ten_by_session_start_and_token_coverage(self):
        for day in reversed(range(1, 13)):
            usage = [tokens(day)] if day != 5 else []
            self.write(f"circle-{day}", [message("user", "/plexus:task"), *usage, *end()],
                       date=f"2026-12-{day:02d}T12:00:00Z")
        data = collect(self.root, self.sessions)
        self.assertEqual((data["completed"], data["token_coverage"], data["tokens"], data["pending"]),
                         (10, 9, 50, 0))


    @staticmethod
    def at(minute):
        return f"2026-12-19T10:{minute:02d}:00Z"

    def timed(self, minute, item):
        return {**item, "timestamp": self.at(minute)}

    def mark(self, minute, circle, thread, action):
        return dict(circle=circle, thread=thread, action=action, at=self.at(minute))

    def test_circles_resume_and_split_shared_chat(self):
        self.write("shared", [
            self.timed(1, tokens(80)),
            self.timed(2, message("user", "$plexus:start")),
            self.timed(3, message("assistant", "Какой вариант?")),
            self.timed(4, message("user", "Второй")),
            self.timed(5, message("user", "$plexus:task")),
            self.timed(7, message("assistant", "Первый этап выполнен.")),
            self.timed(8, tokens(110)),
            self.timed(12, message("assistant", "Непривязанный вопрос?")),
            self.timed(13, message("user", "Игнорировать")),
            self.timed(14, tokens(130)),
            self.timed(15, message("user", "/plexus:task")),
            self.timed(17, message("assistant", "Второй круг проверен.")),
            self.timed(18, message("user", "Не так, переделай")),
            self.timed(19, tokens(180)),
        ])
        self.write("resume", [
            self.timed(10, message("user", "$plexus:start")),
            self.timed(13, message("assistant", "После передачи готова проверка.")),
            self.timed(14, tokens(40)),
        ])
        marks = [
            self.mark(6, "first", "shared", "open"), self.mark(9, "first", "shared", "pause"),
            self.mark(11, "first", "resume", "open"), self.mark(16, "first", "resume", "close"),
            self.mark(16, "second", "shared", "open"), self.mark(21, "second", "shared", "close"),
        ]
        self.assertEqual(collect_circles(self.root, self.sessions, [*reversed(marks), marks[-1]]), {
            "completed": 2, "clarifications": 1, "rework": 1, "tokens": 120,
            "token_coverage": 2, "pending": 0, "incomplete": 0,
        })

    def test_verified_open_without_chat_command_excludes_older_questions(self):
        self.write("shared", [
            self.timed(1, message("assistant", "Какой вариант для предыдущей работы?")),
            self.timed(2, message("user", "Первый.")),
            self.timed(3, message("assistant", "Закрываем предыдущую работу?")),
            self.timed(5, message("user", "Да. Продолжим с новым заданием.")),
            self.timed(6, message("assistant", "Уточните, какое поле проверить?")),
            self.timed(7, message("user", "Имя задачи.")),
            self.timed(8, message("assistant", "Проверка имени задачи завершена.")),
        ])
        opened = self.mark(4, "new", "shared", "open")
        closed = self.mark(9, "new", "shared", "close")

        reasons = {}
        unverified = collect_circles(self.root, self.sessions, [opened, closed], reasons=reasons)
        self.assertEqual((unverified["completed"], unverified["incomplete"]), (0, 1))
        self.assertIn("явного запуска", reasons["new"])

        reasons, cases = {}, []
        verified = collect_circles(
            self.root, self.sessions, [dict(opened, verified_start=True), closed],
            reasons=reasons, classifications=cases,
        )
        self.assertEqual((verified["completed"], verified["incomplete"], verified["clarifications"]), (1, 0, 1))
        self.assertEqual(reasons, {})
        self.assertEqual([(case["signal"], case["at"]) for case in cases],
                         [("question", "2026-12-19T10:06:00+00:00")])

    def test_circles_incomplete_missing_or_ambiguous_history(self):
        good = [
            self.timed(1, message("user", "$plexus:start")),
            self.timed(5, message("assistant", "Этап выполнен с проверкой.")),
        ]
        self.write("real", good)
        self.write("damaged", good)
        damaged = self.sessions / "rollout-damaged.jsonl"
        damaged.write_text(damaged.read_text().replace("\n{", "\n{invalid\n{", 1))
        self.write("without-start", good[1:])
        self.write("empty", [good[0], self.timed(5, message("assistant", "Ок."))])
        self.write("overlap", good)
        marks = []
        for thread in ("real", "damaged", "without-start", "empty", "overlap"):
            marks += [self.mark(2, thread, thread, "open"), self.mark(6, thread, thread, "close")]
        marks += [
            self.mark(4, "overlap-other", "overlap", "open"),
            self.mark(7, "overlap-other", "overlap", "close"),
            self.mark(2, "missing", "missing", "open"), self.mark(6, "missing", "missing", "close"),
            self.mark(2, "waiting", "waiting", "open"), self.mark(4, "waiting", "waiting", "pause"),
        ]
        marks.append(self.mark(8, "no-open", "waiting", "close"))
        reasons = {}
        totals = collect_circles(self.root, self.sessions, marks, reasons=reasons)
        self.assertEqual(totals, collect_circles(self.root, self.sessions, marks))
        self.assertEqual(totals, {
            "completed": 1, "clarifications": 0, "rework": 0, "tokens": 0,
            "token_coverage": 0, "pending": 1, "incomplete": 7,
        })
        self.assertEqual(reasons, {
            "damaged": "Журнал повреждён или его записи нельзя разделить по времени",
            "without-start": "Нет явного запуска круга до открытия",
            "empty": "Нет содержательной переписки по кругу",
            "overlap": "Пересечение кругов в одном диалоге",
            "overlap-other": "Пересечение кругов в одном диалоге",
            "missing": "Нет журнала одного из сегментов круга",
            "no-open": "Нет согласованных границ открытия и закрытия",
        })

    def test_circles_first_ten_by_close_skip_incomplete_and_handle_missing_tokens(self):
        marks = []
        for i in reversed(range(12)):
            thread = f"circle-{i}"
            if i:
                rows = [self.timed(1, message("user", "$plexus:task")),
                        self.timed(3, message("assistant", "Есть результат с проверкой."))]
                if i != 4:
                    rows.append(self.timed(4, tokens(i)))
                self.write(thread, rows)
            marks += [self.mark(2, thread, thread, "open"), self.mark(10 + i, thread, thread, "close")]
        reasons = {}
        totals = collect_circles(self.root, self.sessions, marks, reasons=reasons)
        self.assertIn("первых 10", reasons["circle-11"])
        self.assertEqual(set(reasons), {"circle-0", "circle-11"})
        self.assertEqual((totals["completed"], totals["incomplete"], totals["tokens"],
                          totals["token_coverage"]), (10, 1, 51, 9))


    def test_classifies_answered_signals_and_keeps_raw_totals(self):
        plan = row("response_item", type="function_call", call_id="ask",
                   name="mcp__message_user__request_user_input_async",
                   arguments=json.dumps({"questions": [{"header": "Выберите вариант",
                                                       "question": "Подтвердите следующий шаг"}]}))
        answer = row("response_item", type="function_call_output", call_id="ask",
                     output=json.dumps({"answers": {"q": {"answers": ["PRIVATE_ANSWER"]}}}))
        items = [
            (1, message("user", "$plexus:start")),
            (2, message("assistant", "Что имеется в виду под полем PRIVATE_NOTE?", id="q1")),
            (2, message("assistant", "Что имеется в виду под полем PRIVATE_NOTE?", id="q1")),
            (3, message("user", "Имя задачи.")),
            (4, plan), (5, answer), (6, plan), (7, answer),
            (8, message("assistant", "Проверка завершена.")),
            (9, message("user", "Не так, я просил проверить только исходный формат.")),
            (10, message("assistant", "Проверил исходный формат.")),
            (11, message("user", "Новые требования: проверять обе формы.")),
            (12, message("assistant", "Так подходит?")),
            (13, message("user", "Да.")),
            (14, message("assistant", "Перепроверю?")),
        ]
        self.write("signals", [self.timed(minute, item) for minute, item in items])
        marks = [self.mark(5, "signals", "signals", "open"), self.mark(16, "signals", "signals", "close")]
        cases = []
        totals = collect_circles(self.root, self.sessions, marks, classifications=cases)
        self.assertEqual(totals, collect_circles(self.root, self.sessions, marks))
        self.assertEqual([(case["signal"], case["category"]) for case in cases], [
            ("question", "clarification"), ("question", "planned"), ("revision", "rework"),
            ("revision", "change"), ("question", "unknown"),
        ])
        self.assertEqual(cases[0]["at"], "2026-12-19T10:02:00+00:00")
        self.assertEqual(len({case["id"] for case in cases}), len(cases))
        for case in cases:
            self.assertRegex(case["id"], r"^[0-9a-f]{16}$")
            self.assertEqual(set(case), {"id", "category", "signal", "at", "reason"})
        self.assertNotIn("PRIVATE_", json.dumps(cases, ensure_ascii=False))
        again = [{"already": "present"}]
        collect_circles(self.root, self.sessions, list(reversed(marks)), classifications=again)
        self.assertEqual(again[1:], cases)

    def test_classification_conflicts_and_limit(self):
        marks = []
        for i in range(12):
            thread = f"classification-{i}"
            if i:
                self.write(thread, [
                    self.timed(1, message("user", "$plexus:task")),
                    self.timed(3, message("assistant", "Неясно. Подтвердите вариант?")),
                    self.timed(4, message("user", "Новые требования. Но я просил иначе.")),
                ])
            marks += [self.mark(2, thread, thread, "open"), self.mark(5 + i, thread, thread, "close")]
        cases = []
        self.assertEqual(collect_circles(self.root, self.sessions, marks, classifications=cases)["completed"], 10)
        self.assertEqual(len(cases), 20)
        self.assertEqual({case["category"] for case in cases}, {"unknown"})


if __name__ == "__main__":
    unittest.main()
