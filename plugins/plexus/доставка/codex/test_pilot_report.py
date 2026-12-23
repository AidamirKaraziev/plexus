from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import tempfile
import unittest

from pilot_report import TITLE, fingerprint, publish, render


def window(coverage=0, tokens=187654):
    return {
        "completed": 10,
        "incomplete": 2,
        "token_coverage": coverage,
        "tokens": tokens,
        "ranges": {"clarification": [0.2, 0.4], "rework": [0.1, 0.2]},
        "categories": {"clarification": 2, "planned": 3, "rework": 1, "change": 2, "unknown": 2},
        "snapshot": "/PRIVATE_PROJECT/PRIVATE_SNAPSHOT",
        "cases": [{"id": "PRIVATE_ID", "reason": "PRIVATE_TEXT"}],
    }


class PilotReportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "vault" / "аналитика" / f"{TITLE}.md"

    def test_render_whitelists_aggregates_and_omits_uncovered_token_total(self):
        report = render([window(), window(3, 9500), window()], "repeat")
        self.assertIn("### Исходная выборка", report)
        self.assertIn("### После пилота", report)
        self.assertIn("### Повторный замер 1", report)
        self.assertIn("Диапазон уточнений на круг — 0.20–0.40", report)
        self.assertIn("Токены по учтённым кругам — 9500", report)
        self.assertEqual(report.count("Токены по учтённым кругам"), 1)
        self.assertNotIn("187654", report)
        self.assertNotIn("PRIVATE", report)
        self.assertIn("Решение — Повторить замер.", report)

    def test_render_rejects_bad_decision_or_data(self):
        for changed in ({"completed": 9}, {"token_coverage": 11},
                        {"incomplete": "PRIVATE"}, {"token_coverage": True},
                        {"ranges": {"clarification": [0.4, 0.2], "rework": [0.1, 0.2]}},
                        {"ranges": {"clarification": [0, float("nan")], "rework": [0.1, 0.2]}}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                render([window(), {**window(), **changed}], "hold")
        with self.assertRaises(ValueError):
            render([window(), window()], "PRIVATE")
        with self.assertRaises(ValueError):
            render([window()], "hold")

    def test_publication_requires_exact_preview_and_valid_shape(self):
        report = render([window(), window()], "expand")
        with self.assertRaises(ValueError):
            publish(self.root, report, fingerprint(report + "\n"))
        with self.assertRaises(ValueError):
            publish(self.root, report, "не код")
        with self.assertRaises(ValueError):
            unsafe = report.replace("Плановые решения — 3", "Плановые решения — [PRIVATE](/PRIVATE)")
            publish(self.root, unsafe, fingerprint(unsafe))
        with self.assertRaises(ValueError):
            unsafe = report.replace("- Покрытие расхода — 0/10", "- Покрытие расхода — 0/10\n- Токены по учтённым кругам — 123")
            publish(self.root, unsafe, fingerprint(unsafe))
        self.assertFalse((self.root / "vault").exists())

    def test_publish_keeps_existing_content_and_appends_once(self):
        self.path.parent.mkdir(parents=True)
        existing = "# Ручная заметка\r\n\r\nЧужие правки".encode()
        self.path.write_bytes(existing)
        before = render([window(), window()], "hold")
        after = render([window(), window(10, 1234)], "expand")
        self.assertEqual(publish(self.root, before, fingerprint(before)), self.path)
        self.assertEqual(publish(self.root, before, fingerprint(before)), self.path)
        self.assertEqual(publish(self.root, after, fingerprint(after)), self.path)
        self.assertEqual(self.path.read_bytes(), existing + b"\n\n" + before.encode() + b"\n" + after.encode())

    def test_publish_serializes_concurrent_writers(self):
        first = render([window(), window()], "repeat")
        second = render([window(), window()], "hold")
        with ThreadPoolExecutor(max_workers=4) as executor:
            paths = list(executor.map(lambda value: publish(self.root, value, fingerprint(value)),
                                      [first, second, first, second]))
        self.assertEqual(paths, [self.path] * 4)
        published = self.path.read_text(encoding="utf-8")
        self.assertEqual(published.count(first), 1)
        self.assertEqual(published.count(second), 1)

    def test_publish_rejects_linked_directories_and_target_file(self):
        report = render([window(), window()], "hold")
        other = self.root / "outside-vault"
        other.mkdir()
        target = other / "existing.md"
        target.write_bytes(b"keep")
        vault = self.root / "vault"
        vault.symlink_to(other, target_is_directory=True)
        with self.assertRaises(OSError):
            publish(self.root, report, fingerprint(report))
        vault.unlink()
        vault.mkdir()
        self.path.parent.symlink_to(other, target_is_directory=True)
        with self.assertRaises(OSError):
            publish(self.root, report, fingerprint(report))
        self.path.parent.unlink()
        self.path.parent.mkdir()
        self.path.symlink_to(target)
        with self.assertRaises(OSError):
            publish(self.root, report, fingerprint(report))
        self.path.unlink()
        os.link(target, self.path)
        with self.assertRaises(ValueError):
            publish(self.root, report, fingerprint(report))
        self.assertEqual(target.read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
