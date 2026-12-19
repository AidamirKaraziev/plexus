from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ownership import Ownership, VERSION_FILE, confirm_email, profile


SCRIPT = Path(__file__).with_name("ownership.py").resolve()
ME = "Тест <me@example.test>"


class OwnershipTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        git_env = patch.dict(os.environ, env)
        git_env.start()
        self.addCleanup(git_env.stop)
        self.git("init", "-q")
        self.git("config", "user.name", "Тест")
        self.git("config", "user.email", "me@example.test")
        self.plan = self.repo / ".claude" / "plan"
        self.plan.mkdir(parents=True)
        self.road = self.plan / "roadmap.md"
        self.road.write_text("## Сейчас\n- **E01 · Первый** · модуль: API\n- **E02** Второй\n", encoding="utf-8")
        self.stages = self.plan / "E01-эпик.md"
        self.stages.write_text("- [ ] S01 Работа\n", encoding="utf-8")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(self.repo), *args],
            capture_output=True, text=True, check=False)

    def commit_plan(self, message):
        self.git("add", ".claude/plan")
        self.git("commit", "-qm", message)

    def test_git_origin_survives_foreign_edits_and_reordering(self):
        self.road.write_text(
            "## Сейчас\n- **E01 · Эпик** · 0/1\n- **E02 · Второй**\n", encoding="utf-8")
        self.stages.write_text("- [ ] S01 Этап\n- [ ] S02 Запасной\n", encoding="utf-8")
        self.commit_plan("Первое появление ID")
        self.git("config", "user.email", "other@example.test")
        self.road.write_text(
            "## Сейчас\n- **E02 · Второй**\n- **E01 · Переименован** · 1/2\n", encoding="utf-8")
        self.stages.write_text("- [ ] S02 Запасной\n- [x] S01 Переименован\n", encoding="utf-8")
        self.commit_plan("Чужая правка названий, счётчика и порядка")

        book = Ownership(self.repo)
        for code in ("E01", "E01-S01", "E01-S02"):
            with self.subTest(code=code):
                self.assertEqual(book.get(code), dict(
                    author=ME, module="", mine=False))

        with self.road.open("a", encoding="utf-8") as file:
            file.write("- **E03 · Новый без коммита**\n")
        self.git("add", str(self.road))
        unpublished = Ownership(self.repo).get("E03")
        self.assertEqual((unpublished["author"], unpublished["mine"]), ("", False))

    def test_local_alias_is_scoped_to_the_current_identity(self):
        self.commit_plan("Первый автор")
        self.git("config", "user.email", "new@example.test")
        self.assertFalse(Ownership(self.repo).get("E02")["mine"])
        self.git("config", "--local", "plexus.identityAlias", "new@example.test me@example.test")
        self.assertTrue(Ownership(self.repo).get("E02")["mine"])
        self.git("config", "user.email", "someone@example.test")
        self.assertFalse(Ownership(self.repo).get("E02")["mine"])

    def test_foreign_stage_still_belongs_to_epic_creator(self):
        self.road.write_text("## Сейчас\n- **E01** Первый\n", encoding="utf-8")
        self.commit_plan("План")
        self.git("config", "user.email", "other@example.test")
        with self.stages.open("a", encoding="utf-8") as file:
            file.write("- [ ] S05 Отдельная работа\n")
        self.commit_plan("Добавлен этап")
        book = Ownership(self.repo)
        self.assertFalse(book.get("E01")["mine"])
        self.assertEqual(book.get("E01-S05"), book.get("E01"))
        self.assertEqual(book.get("E01-S05")["author"], ME)
        self.assertEqual(self.cli("--check", "E01-S05").returncode, 2)

    def test_profile_does_not_disclose_credentials(self):
        self.git("remote", "add", "origin", "https://someone:fake-token@example.test/team/repo")
        result = self.cli("--profile")
        self.assertIn("example.test", result.stdout)
        self.assertNotIn("fake-token", result.stdout + result.stderr)
        self.assertNotIn("someone", result.stdout)

    def test_confirm_email_is_local_and_bound_to_effective_address(self):
        def config(key):
            return subprocess.check_output(
                ["git", "-C", str(self.repo), "config", "--local", "--get", key], text=True).strip()

        self.assertIn("СПРОСИТЬ ПОЧТУ — да", self.cli("--profile").stdout)
        result = self.cli("--confirm-email", "new@example.test")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Почта подтверждена — new@example.test", result.stdout)
        self.assertEqual(config("user.email"), "new@example.test")
        self.assertEqual(config("plexus.confirmedEmail"),
                         f"{VERSION_FILE.read_text().strip()} new@example.test")
        self.assertIn("СПРОСИТЬ ПОЧТУ — нет", self.cli("--profile").stdout)
        self.git("config", "--local", "user.email", "other@example.test")
        self.assertIn("СПРОСИТЬ ПОЧТУ — да", self.cli("--profile").stdout)

    def test_new_release_asks_again_for_same_email(self):
        version = self.repo / "test-VERSION"
        version.write_text("3.1.0\n", encoding="utf-8")
        with patch("ownership.VERSION_FILE", version):
            with redirect_stdout(StringIO()):
                confirm_email(self.repo, "me@example.test")

            def question():
                output = StringIO()
                with redirect_stdout(output):
                    profile(self.repo)
                return output.getvalue().splitlines()[-1]

            self.assertEqual(question(), "СПРОСИТЬ ПОЧТУ — нет")
            version.write_text("3.1.1\n", encoding="utf-8")
            self.assertEqual(question(), "СПРОСИТЬ ПОЧТУ — да")

    def test_confirm_email_rejects_bad_address_and_non_repository(self):
        config = self.repo / ".git" / "config"
        before = config.read_bytes()
        result = self.cli("--confirm-email", "Имя <new@example.test>")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(config.read_bytes(), before)
        with tempfile.TemporaryDirectory() as outside:
            for args in (("--profile",), ("--confirm-email", "me@example.test")):
                with self.subTest(args=args):
                    result = self.cli("--repo", outside, *args)
                    self.assertEqual(result.returncode, 2)

    def test_duplicate_and_shallow_are_not_auto_selected(self):
        self.commit_plan("Первый")
        clone = self.repo / "copy"
        self.git("clone", "--depth=1", self.repo.as_uri(), str(clone))
        self.assertFalse(Ownership(clone).get("E01")["author"])
        with self.road.open("a", encoding="utf-8") as file:
            file.write("- **E01 · Повтор**\n")
        self.assertFalse(Ownership(self.repo).get("E01")["mine"])

    def test_panel_updates_ownership_after_head_changes(self):
        panel_dir = Path(__file__).resolve().parents[1] / "доставка" / "codex"
        with patch.object(sys, "path", [str(panel_dir), *sys.path]):
            from state import snapshot

        self.road.write_text("## Сейчас\n- **E01 · Эпик**\n", encoding="utf-8")
        self.commit_plan("Первый эпик")
        self.git("switch", "-qc", "new-epic")
        with self.road.open("a", encoding="utf-8") as file:
            file.write("- **E03 · Новый эпик**\n")
        result = snapshot(self.repo)
        before = next(epic["ownership"] for epic in result["epics"] if epic["id"] == "E03")
        self.assertEqual((before["author"], before["mine"]), ("", False))

        self.commit_plan("Новый эпик появился в HEAD")
        result = snapshot(self.repo)
        after = next(epic["ownership"] for epic in result["epics"] if epic["id"] == "E03")
        self.assertEqual((after["author"], after["mine"]), (ME, True))


if __name__ == "__main__":
    unittest.main()
