from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from pipeline import MARKS, duration, measure, project_view


EPOCH = 1735689600


def row(offset, kind, payload):
    timestamp = datetime.fromtimestamp(EPOCH + offset, timezone.utc).isoformat()
    return {"timestamp": timestamp.replace("+00:00", "Z"), "type": kind, "payload": payload}


def event(offset, kind, **payload):
    return row(offset, "event_msg", {"type": kind, **payload})


def tokens(offset, total, *, context_used=None, context_limit=None, **detail):
    return event(offset, "token_count", info={
        "total_token_usage": {"total_tokens": total, **detail},
        "last_token_usage": {"total_tokens": context_used},
        "model_context_window": context_limit,
    })


class PipelineTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def rollout(self, name, *rows):
        path = self.directory / f"rollout-{name}.jsonl"
        path.write_text("".join(json.dumps(item) + "\n" for item in rows), encoding="utf-8")
        return path

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.directory)

    def mark(self, stage):
        subprocess.run(
            [sys.executable, str(Path(__file__).with_name("pipeline.py").resolve()),
             str(self.directory), stage],
            env=dict(os.environ, CODEX_THREAD_ID="test-thread"), check=True,
        )

    def test_stage_and_stop_keep_journal_out_of_git_status(self):
        self.git("init", "--quiet")
        exclude = self.directory / os.fsdecode(
            self.git("rev-parse", "--git-path", "info/exclude").rstrip(b"\r\n")
        )
        exclude.write_bytes(b"# user setting\n/local-file")
        self.mark("E50-S01")
        self.assertEqual(self.git("status", "--short", "-uall"), b"")
        self.mark("stop")
        self.assertEqual(self.git("status", "--short", "-uall"), b"")
        self.assertEqual(exclude.read_bytes(), b"# user setting\n/local-file\n/.codex/pipeline.jsonl\n")
        records = [json.loads(line) for line in (self.directory / MARKS).read_text().splitlines()]
        self.assertEqual([record["stage"] for record in records], ["E50-S01", None])

    def test_stop_without_stage_creates_no_journal(self):
        self.git("init", "--quiet")
        self.mark("stop")
        self.assertFalse((self.directory / MARKS).parent.exists())
        self.assertEqual(self.git("status", "--short", "-uall"), b"")

    def test_stage_and_stop_work_outside_git(self):
        self.mark("E50-S01")
        self.mark("stop")
        records = (self.directory / MARKS).read_text().splitlines()
        self.assertEqual([json.loads(record)["stage"] for record in records], ["E50-S01", None])

    def test_existing_session_subtracts_last_counter_before_window(self):
        path = self.rollout(
            "existing",
            row(0, "session_meta", {"id": "existing"}),
            tokens(1, 100),
            tokens(8, 131),
            tokens(12, 144),
            tokens(18, 152),
            tokens(21, 200),
        )
        self.assertEqual(measure(path, EPOCH + 10, EPOCH + 20)["tokens"], 21)

    def test_new_session_uses_zero_baseline(self):
        path = self.rollout(
            "new", row(11, "session_meta", {"id": "new"}), tokens(15, 23)
        )
        self.assertEqual(measure(path, EPOCH + 10, EPOCH + 20)["tokens"], 23)

    def test_detailed_counters_use_window_baselines(self):
        path = self.rollout(
            "detail",
            tokens(8, 131, input_tokens=100, cached_input_tokens=80,
                   output_tokens=31, reasoning_output_tokens=19),
            tokens(12, 144, input_tokens=110, cached_input_tokens=87,
                   output_tokens=34, reasoning_output_tokens=21),
            tokens(20, 152, input_tokens=115, cached_input_tokens=90,
                   output_tokens=37, reasoning_output_tokens=22),
        )
        result = measure(path, EPOCH + 10, EPOCH + 20)
        self.assertEqual(result["tokens"], 13)
        self.assertEqual(result["input_tokens"], 10)
        self.assertEqual(result["cached_input_tokens"], 7)
        self.assertEqual(result["output_tokens"], 3)
        self.assertEqual(result["reasoning_output_tokens"], 2)
        self.assertEqual(measure(path, EPOCH + 20, EPOCH + 30)["cached_input_tokens"], 3)

    def test_details_require_both_endpoints_and_non_decreasing_values(self):
        path = self.rollout(
            "partial",
            tokens(8, 131, input_tokens=100, output_tokens=31, reasoning_output_tokens=19),
            tokens(12, 144, input_tokens=110, output_tokens=34, reasoning_output_tokens=21),
            tokens(18, 152, input_tokens=115, cached_input_tokens=90, reasoning_output_tokens=18),
        )
        result = measure(path, EPOCH + 10, EPOCH + 20)
        self.assertEqual(result["input_tokens"], 15)
        self.assertIsNone(result["cached_input_tokens"])
        self.assertIsNone(result["output_tokens"])
        self.assertIsNone(result["reasoning_output_tokens"])

    def test_missing_counter_is_unknown(self):
        path = self.rollout(
            "missing",
            row(11, "session_meta", {"id": "missing"}),
            event(15, "token_count", info=None),
        )
        self.assertIsNone(measure(path, EPOCH + 10, EPOCH + 20)["tokens"])

    def test_compaction_invalidates_previous_context_until_next_measurement(self):
        path = self.rollout(
            "context",
            tokens(1, 200, context_used=75, context_limit=100),
            row(3, "compacted", {"message": "PRIVATE_SUMMARY"}),
            tokens(4, 200, context_limit=100),
            tokens(5, 200, context_used=18, context_limit=100),
        )
        before = measure(path, EPOCH, EPOCH + 3)
        self.assertEqual((before["context_used"], before["context_limit"], before["compactions"]), (75, 100, 0))
        after = measure(path, EPOCH + 3, EPOCH + 5)
        self.assertEqual(after["compactions"], 1)
        self.assertIsNone(after["context_used"])
        self.assertEqual(after["context_limit"], 100)
        self.assertNotIn("PRIVATE_", json.dumps(after))
        resumed = measure(path, EPOCH + 5, EPOCH + 6)
        self.assertEqual(resumed["context_used"], 18)
        self.assertEqual(resumed["tokens"], 0)
        self.assertEqual(resumed["compactions"], 0)

    def test_model_switches_allocate_cumulative_deltas(self):
        path = self.rollout(
            "models",
            tokens(1, 100),
            tokens(3, 110),
            row(4, "turn_context", {"model": "astra"}),
            tokens(5, 135),
            row(6, "turn_context", {"model": "sol"}),
            tokens(7, 135),
            tokens(8, 150),
            row(9, "turn_context", {"model": "astra"}),
            tokens(10, 160),
        )
        result = measure(path, EPOCH + 2, EPOCH + 11)
        self.assertEqual(result["tokens"], 60)
        self.assertEqual(result["by_model"], {"astra": 35, "sol": 15})
        self.assertEqual(result["unknown_model_tokens"], 10)

    def test_task_seconds_clip_both_ends_of_window(self):
        path = self.rollout(
            "turns",
            row(0, "session_meta", {"id": "turns"}),
            event(5, "task_started", turn_id="first"),
            event(12, "task_complete", turn_id="first"),
            event(16, "task_started", turn_id="second"),
            event(23, "task_complete", turn_id="second"),
        )
        self.assertEqual(measure(path, EPOCH + 10, EPOCH + 20)["seconds"], 6)

    def test_public_measurement_omits_raw_tool_arguments_and_transcript(self):
        path = self.rollout(
            "private",
            row(0, "session_meta", {"id": "private", "cwd": "/PRIVATE_PROJECT"}),
            row(3, "turn_context", {"model": "gpt-5.3-codex"}),
            event(4, "task_started", turn_id="turn"),
            row(5, "response_item", {
                "type": "function_call",
                "name": "exec_command",
                "arguments": json.dumps({"cmd": "PRIVATE_COMMAND", "workdir": "/PRIVATE_PATH"}),
                "call_id": "call_fixture",
            }),
            row(6, "response_item", {"type": "message", "content": [{"text": "PRIVATE_TRANSCRIPT"}]}),
        )
        result = measure(path, EPOCH, EPOCH + 10)
        self.assertEqual(result["model"], "gpt-5.3-codex")
        self.assertTrue(result["active"])
        self.assertIn("action", result)
        self.assertNotIn("PRIVATE_", json.dumps(result))

    def test_windows_are_thread_local_and_stop_freezes_totals(self):
        path = self.rollout("windows", row(0, "session_meta", {}), event(1, "task_started"),
                            tokens(2, 100, input_tokens=80, cached_input_tokens=40),
                            row(4, "turn_context", {"model": "sol"}),
                            tokens(6, 125, input_tokens=100, cached_input_tokens=55),
                            row(8, "turn_context", {"model": "astra"}),
                            tokens(9, 130, input_tokens=104), tokens(13, 180, input_tokens=140))
        root = path.parent.resolve()
        (root / ".codex").mkdir()
        marks = [(4,"E50-S01","leader"),(5,"E91-S01","other"),(8,"E50-S02","leader"),(10,None,"leader")]
        (root / ".codex/pipeline.jsonl").write_text("".join(
            json.dumps(dict(at=EPOCH+t, stage=k, thread=h))+"\n" for t,k,h in marks))
        sessions = [dict(id="leader", agent_path=None, parent_id=None, path=str(path))]
        result = project_view(root, sessions, "leader")
        self.assertEqual(result["E50-S01"]["tokens"], 25)
        self.assertEqual(result["E50-S02"]["tokens"], 5)
        self.assertEqual(result["plan"]["tokens"], 30)
        self.assertEqual(result["E50-S01"]["by_model"], {"sol": 25})
        self.assertEqual(result["E50-S02"]["by_model"], {"astra": 5})
        self.assertEqual(result["E50"]["by_model"], {"sol": 25, "astra": 5})
        self.assertEqual(result["plan"]["by_model"], result["E50"]["by_model"])
        self.assertEqual(result["E50-S01"]["sessions"][0]["cached_input_tokens"], 15)
        self.assertEqual(result["E50-S01"]["cached_input_tokens"], 15)
        self.assertEqual(result["E50"]["input_tokens"], 24)
        self.assertEqual(result["plan"]["input_tokens"], 24)
        self.assertIsNone(result["plan"]["cached_input_tokens"])
        self.assertEqual(result["E50"]["seconds"], 6)
        self.assertFalse(result["E50"]["active"])
        self.assertNotIn("E91", result)

    def test_duration_counts_parallel_intervals_once(self):
        self.assertEqual(duration([(25, 30), (8, 18), (3, 10), (6, 9)]), 20)
        self.assertEqual(duration([]), 0)


if __name__ == "__main__":
    unittest.main()
