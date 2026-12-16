"""The rubric (Markdown) → the grader's instructions."""

from __future__ import annotations

import re

from .policy import DIMENSIONS, LEVELS


class RubricError(Exception):
    pass


OUTPUT_CONTRACT = """\
## Your answer
Answer through the structured output you are given, nothing else. For each of the four dimensions \
(architecture, security, blast_radius, data) give:
- `level`: low, medium, high or critical;
- `why`: one short sentence naming the file or files behind the level;
- `p`: your probability for each of the four levels, summing to 1. Put weight on every level you \
can't rule out from what you can see; it decides whether a second reviewer looks.
Set `sync` as the Branch syncs section says."""


DEFAULT_SYNC = """\
## Branch syncs
Set `sync` to true when the pull request only brings commits that already landed on another branch."""


def parse(text: str) -> dict:
    """rubric.md → {preamble, dims: {id: {question, levels: {level: meaning}}}, sync}."""
    preamble, *sections = re.split(r"^## ", text, flags=re.M)
    out = {"preamble": preamble.strip(), "dims": {}, "sync": None}
    for section in sections:
        head, _, body = section.partition("\n")
        name, _, question = head.partition(":")
        ids = [i for i, n in DIMENSIONS if n.lower() == name.strip().lower()]
        if ids:
            levels = dict(re.findall(r"^- (low|medium|high|critical):\s*(.+)$", body, flags=re.M))
            out["dims"][ids[0]] = {"question": question.strip(), "levels": levels}
        elif "branch sync" in name.lower():
            out["sync"] = body.strip()
    return out


def instructions(text: str, repo: str, description: str = "") -> str:
    """The grader's system prompt: the rubric with `{repo}` filled in, then the output contract.
    Fails when a dimension lacks one of the four levels."""
    r = parse(text)
    missing = [n for i, n in DIMENSIONS if len(r["dims"].get(i, {}).get("levels", {})) != len(LEVELS)]
    if missing:
        raise RubricError(f"the rubric lacks four levels for {', '.join(missing)}")
    if "{repo}" not in r["preamble"]:
        raise RubricError("the rubric's opening paragraph must name {repo}")
    filled = text.replace("{repo}", f"{repo}, {description}" if description else repo, 1).rstrip()
    if r["sync"] is None:
        filled += f"\n\n{DEFAULT_SYNC}"
    return f"{filled}\n\n{OUTPUT_CONTRACT}\n"
