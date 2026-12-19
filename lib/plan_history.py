"""Find the author who introduced each epic ID in the current Git history."""
from functools import lru_cache
import re
import subprocess

EPIC = re.compile(r"^-\s+\*\*(E\d+)\b")
PLAN = ".claude/plan/roadmap.md"


def git(repo, *args):
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                            encoding="utf-8", errors="replace", check=False)
    return result.stdout.strip("\n") if not result.returncode else ""


def revision(repo):
    # At a shallow boundary every line looks new. Never credit the boundary author.
    status = git(repo, "rev-parse", "--is-shallow-repository", "--show-prefix", "HEAD").splitlines()
    return status[2] if len(status) == 3 and status[:2] == ["false", ""] else ""


@lru_cache(maxsize=8)
def authors(repo, head):
    if not head:
        return {}
    history = git(repo, "log", "--reverse", "--topo-order", "--no-merges",
                  "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
                  "--format=%x00%an <%ae>", "--unified=0", head, "--", PLAN)
    result = {}
    for commit in history.split("\0")[1:]:
        person, _, diff = commit.partition("\n")
        for line in diff.splitlines():
            if line.startswith("+") and (match := EPIC.match(line[1:])):
                result.setdefault(match[1], person)
    return result


@lru_cache(maxsize=64)
def circle_author(repo, head, relative):
    if not head:
        return ""
    return git(repo, "--literal-pathspecs", "log", "-1", "--diff-filter=A",
               "--format=%an <%ae>", head, "--", relative)
