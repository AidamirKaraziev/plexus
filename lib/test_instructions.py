"""Проверки связей между инструкциями Плексуса."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Instructions(unittest.TestCase):
    def test_shared_rules(self):
        for name, marker, callers in (
            ("пилот", "--resolve ID CATEGORY", ("start", "task", "end")),
            ("расход", "codex_usage.py", ("status", "task", "end")),
            ("оркестрация", "Не подменяй роль", ("architect", "analyst", "task")),
        ):
            path = f"lib/{name}.md"
            self.assertIn(marker, (ROOT / path).read_text(encoding="utf-8"))
            for caller in callers:
                with self.subTest(path=path, caller=caller):
                    text = (ROOT / "skills" / caller / "SKILL.md").read_text(encoding="utf-8")
                    self.assertIn(path, text)
                    self.assertNotIn(marker, text)

    def test_write_rules(self):
        rule = "lib/запись.md"
        self.assertTrue((ROOT / rule).is_file())
        for path in [*(ROOT / "skills").glob("*/SKILL.md"), *(ROOT / "agents").glob("*.md")]:
            with self.subTest(path=path):
                self.assertIn(rule, path.read_text(encoding="utf-8").split("---", 2)[-1])
        end = (ROOT / "skills/end/SKILL.md").read_text(encoding="utf-8")
        for flag in ("--записать", "--из"):
            self.assertIn(flag + " - <<'PLEXUS_", end)
        self.assertNotIn("rm -f", end)

    def test_routes(self):
        skills = {p.parent.name: p.read_text(encoding="utf-8")
                  for p in (ROOT / "skills").glob("*/SKILL.md")}
        self.assertIn("НЕТ_ПЛАНА", skills["start"])
        self.assertIn("skills/roadmap/SKILL.md", skills["init"])
        self.assertIn("skills/start/SKILL.md", skills["init"])
        self.assertNotIn("--confirm-email", skills["init"])
        self.assertIn("skills/task/SKILL.md", skills["end"])
        self.assertNotIn("уборка.py --забрать`", skills["end"])
        self.assertNotIn("продолжит молча", skills["help"])
        for path in (ROOT / "lib").glob("*.py"):
            if not path.name.startswith("test_"):
                self.assertNotIn("запусти /plexus:init", path.read_text(encoding="utf-8"), str(path))


if __name__ == "__main__":
    unittest.main()
