"""One creator per epic. Git remains the only source of project identity."""
import argparse
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit

from plan_history import EPIC, PLAN, authors, circle_author, git, revision


def email(value):
    match = re.fullmatch(r"(?:.*<([^\s<>@]+@[^\s<>@]+)>|([^\s<>@]+@[^\s<>@]+))", value.strip())
    return (match[1] or match[2]).casefold() if match else ""


VERSION_FILE = Path(__file__).resolve().parents[1] / "VERSION"
BARE_EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*")


def confirmation_version(repo):
    if not git(repo, "rev-parse", "--git-dir"):
        raise ValueError("Укажите репозиторий Git")
    try:
        version = VERSION_FILE.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        raise ValueError("Не удалось прочитать VERSION") from None
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-beta\.\d+)?", version):
        raise ValueError("Не удалось определить версию из VERSION")
    return version


def confirm_email(repo, address):
    version = confirmation_version(repo)
    if not BARE_EMAIL.fullmatch(address):
        raise ValueError("Укажите почту без имени, пробелов или пароля")
    for key, value in (("user.email", address),
                       ("plexus.confirmedEmail", f"{version} {email(address)}")):
        result = subprocess.run(
            ["git", "-C", str(repo), "config", "--local", "--replace-all", "--", key, value],
            capture_output=True, check=False)
        if result.returncode:
            raise ValueError(f"Не удалось сохранить {key} в настройках репозитория")
    print("Почта подтверждена —", address)



def profile(repo):
    version = confirmation_version(repo)
    # Never print a URL: it may contain a token, a username or a password.
    remote = git(repo, "remote", "get-url", "origin")
    try:
        host = urlsplit(remote).hostname if "://" in remote else None
    except ValueError:
        host = None
    if not host and (match := re.match(r"^(?:[^@/]+@)?([\w.-]+):", remote)):
        host = match[1]
    local = email(git(repo, "config", "--local", "--get", "user.email"))
    selected = email(git(repo, "config", "--get", "user.email"))
    confirmed = git(repo, "config", "--local", "--get", "plexus.confirmedEmail")
    print("Сервер Git —", host or "не определён")
    print("Почта проекта —", local or "не задана")
    print("Действующая почта —", selected or "не задана")
    needs_confirmation = not selected or local != selected or confirmed != f"{version} {selected}"
    print("СПРОСИТЬ ПОЧТУ —", "да" if needs_confirmation else "нет")


class Ownership:
    def __init__(self, repo):
        self.repo = Path(repo).resolve()
        self.me = email(git(self.repo, "config", "--get", "user.email"))
        self.emails = {self.me} if self.me else set()
        for pair in git(self.repo, "config", "--local", "--get-all", "plexus.identityAlias").splitlines():
            primary, _, alias = pair.partition(" ")
            if self.me and email(primary) == self.me and email(alias):
                self.emails.add(email(alias))
        self.head = revision(self.repo)
        self.history = authors(self.repo, self.head)
        self.modules = {}
        path = self.repo / PLAN
        if path.is_file() and path.resolve().is_relative_to(self.repo):
            for line in path.read_text(encoding="utf-8").splitlines():
                if match := EPIC.match(line):
                    code = match[1]
                    module = next((p[7:].strip() for p in line.split(" · ") if p.startswith("модуль:")), "")
                    self.modules[code] = module if code not in self.modules else None

    def get(self, code):
        eid = code.partition("-")[0]
        module = self.modules.get(eid)
        author = self.history.get(eid, "") if module is not None else ""
        return dict(author=author, mine=email(author) in self.emails, module=module or "")

    def circle(self, header, code, path=None):
        if code or path is None:
            return self.get(code)
        file = Path(path).resolve()
        person = ""
        if file.is_relative_to(self.repo):
            person = circle_author(self.repo, self.head, file.relative_to(self.repo).as_posix())
        return dict(author=person, mine=email(person) in self.emails, module="")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--profile", action="store_true")
    action.add_argument("--confirm-email", metavar="EMAIL")
    action.add_argument("--check", metavar="ID")
    args = parser.parse_args()
    if args.profile or args.confirm_email is not None:
        try:
            if args.profile:
                profile(args.repo)
            else:
                confirm_email(args.repo, args.confirm_email)
        except ValueError as exc:
            parser.error(str(exc))
        return
    if not re.fullmatch(r"E\d+(?:-S\d+)?", args.check):
        parser.error("Нужен ID эпика или этапа")
    view = Ownership(args.repo).get(args.check)
    if not view["mine"]:
        parser.error("Работа недоступна. Автор эпика — " + (view["author"] or "неизвестен"))
    print("Вы автор эпика")


if __name__ == "__main__":
    main()
