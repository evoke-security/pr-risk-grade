"""A change described by nothing but a unified diff (`git diff`), for grading outside GitHub."""

from __future__ import annotations

import ast
import re

_SECTION = re.compile(r"^diff --git ", re.M)


def _path(raw: str, prefix: str) -> str | None:
    """A path from a diff header line. Git quotes paths with unusual characters ("a/x\\ty") and
    writes non-ASCII bytes as octal escapes."""
    if raw.startswith('"'):
        raw = ast.literal_eval(raw)
        try:
            raw = raw.encode("latin-1").decode("utf-8", "replace")
        except UnicodeEncodeError:  # already text: core.quotePath is off
            pass
    else:
        raw = raw.split("\t")[0]
    if raw == "/dev/null":
        return None
    return raw.removeprefix(prefix)


def _file(section: str) -> dict:
    head, _, rest = section.partition("\n")
    old = new = None
    adds = dels = 0
    in_hunk = False
    for line in rest.splitlines():
        if in_hunk:
            if line.startswith("+"):
                adds += 1
            elif line.startswith("-"):
                dels += 1
        elif line.startswith("@@"):
            in_hunk = True
        elif line.startswith("rename from "):
            old = _path(line[len("rename from "):], "")
        elif line.startswith("rename to "):
            new = _path(line[len("rename to "):], "")
        elif line.startswith("--- "):
            old = old or _path(line[4:], "a/")
        elif line.startswith("+++ "):
            new = new or _path(line[4:], "b/")
    if old is None and new is None:
        # No ---/+++ lines (binary file, mode change): the header names the path twice.
        m = re.fullmatch(r'a/(.+) b/\1', head) or re.fullmatch(r'"a/(.+)" "b/\1"', head)
        new = _path(f'"{m[1]}"' if head.startswith('"') else m[1], "") if m else head
    path = new or old
    return {"path": path, "previous": old if old and new and old != new else None, "additions": adds, "deletions": dels}


def change_from_diff(diff: str, title: str = "") -> dict:
    """The shape Grader.grade() takes, built from `git diff` output. A deleted file is listed under
    its old path, and a rename under its new one with `previous` set."""
    files = [_file(s) for s in _SECTION.split(diff)[1:]]
    return {"number": None, "title": title, "headRefOid": None, "files": files, "changedFiles": len(files),
            "additions": sum(f["additions"] for f in files), "deletions": sum(f["deletions"] for f in files)}
