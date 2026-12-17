"""Shared test helpers: synthetic PRs, a fake model provider, model-shaped grades."""

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
FIXTURES = ROOT / "tests" / "fixtures"

from pr_risk_grade.policy import DIMENSION_IDS, LEVELS  # noqa: E402


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def pr_from_diff(number: int, title: str, diff: str, head: str = "a" * 40) -> dict:
    """A PR as `gh pr view --json` returns it, built from a unified diff."""
    files = []
    for section in re.split(r"^diff --git ", diff, flags=re.M)[1:]:
        path = re.match(r"a/(\S+) b/", section)[1]
        lines = section.splitlines()
        adds = sum(1 for x in lines if x.startswith("+") and not x.startswith("+++"))
        dels = sum(1 for x in lines if x.startswith("-") and not x.startswith("---"))
        files.append({"path": path, "previous": None, "additions": adds, "deletions": dels})
    return {"number": number, "title": title, "url": f"https://github.com/example/shop/pull/{number}",
            "state": "OPEN", "isDraft": False, "author": {"login": "dev1"},
            "additions": sum(f["additions"] for f in files), "deletions": sum(f["deletions"] for f in files),
            "changedFiles": len(files), "files": files, "headRefOid": head, "baseRefOid": "b" * 40,
            "baseRefName": "main"}


def model_grades(levels=None, p=None, sync=False) -> dict:
    """Grades in the shape the providers return. Each dimension defaults to low, with 94% on its level."""
    levels, p = levels or {}, p or {}
    out = {}
    for d in DIMENSION_IDS:
        lvl = levels.get(d, "low")
        probs = p.get(d) or tuple(0.94 if x == lvl else 0.02 for x in LEVELS)
        out[d] = {"level": lvl, "why": f"{d} because of app/x.py", "p": dict(zip(LEVELS, probs, strict=True))}
    return {"dimensions": out, "sync": sync}


class FakeProvider:
    """Answers with `answer(user_text)`: a grades dict, or an exception instance to raise."""

    def __init__(self, answer, name="fake", model="m1"):
        self.answer, self.name, self.model = answer, name, model
        self.calls = []

    @property
    def label(self):
        return f"{self.name}:{self.model}"

    @property
    def fingerprint(self):
        return f"{self.name}|{self.model}"

    def grade(self, system, user):
        self.calls.append((system, user))
        out = self.answer(user)
        if isinstance(out, Exception):
            raise out
        return json.loads(json.dumps(out))
