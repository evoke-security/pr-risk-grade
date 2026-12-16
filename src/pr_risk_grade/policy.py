"""The four dimensions, their levels, and the policy that turns grades into an outcome.

Outcomes:
  auto          every dimension at or below its ceiling (auto_max, medium by default)
  review        some dimension above its ceiling, or a branch sync
  conversation  some dimension at conversation_at (critical by default): review plus a
                "this should be a conversation" comment
  escalate      the grader would approve but puts escalate_at (15%) or more on the levels above
                some dimension's ceiling, read only part of the diff, or refused: a second look
                decides, and without one a person does
  person        the PR touches a path that always goes to a person; it is not graded
"""

from __future__ import annotations

import json

DIMENSIONS = [("architecture", "Architecture"), ("security", "Security"), ("blast_radius", "Blast radius"), ("data", "Data")]
DIMENSION_IDS = [i for i, _ in DIMENSIONS]
LEVELS = ["low", "medium", "high", "critical"]

VERDICTS = {
    "auto": "approve",
    "review": "human review",
    "escalate": "human review",
    "person": "human review",
    "conversation": "conversation",
}
GRADES_SHAPE = '{"dimensions": {"architecture": {"level": "low", "why": "..."}, ...four dimensions}, "sync": false}'


def parse_grades(data, with_p: bool = False):
    """Grades → {dims: {id: {level, why[, p]}}, sync}, or None when they don't have that shape.

    With `with_p`, each dimension must also carry `p`, a probability per level (normalized here).
    Models sometimes send `dimensions` as a JSON string instead of an object; that is decoded."""
    if isinstance(data, dict) and isinstance(data.get("dimensions"), str):
        try:
            data = {**data, "dimensions": json.loads(data["dimensions"])}
        except json.JSONDecodeError:
            return None
    if not isinstance(data, dict) or not isinstance(data.get("dimensions"), dict):
        return None
    dims = {}
    for i in DIMENSION_IDS:
        x = data["dimensions"].get(i)
        if not isinstance(x, dict) or x.get("level") not in LEVELS:
            return None
        d = {"level": x["level"], "why": str(x.get("why", ""))[:300]}
        if with_p:
            p = x.get("p")
            if not isinstance(p, dict):
                return None
            vals = [p.get(lvl) for lvl in LEVELS]
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 for v in vals) or sum(vals) <= 0:
                return None
            total = sum(vals)
            d["p"] = {lvl: v / total for lvl, v in zip(LEVELS, vals, strict=True)}
        dims[i] = d
    return {"dims": dims, "sync": data.get("sync") is True}


def decide(score, cfg):
    """The outcome of one set of grades under `cfg`'s thresholds: (outcome, escalate reason)."""
    idx = LEVELS.index
    top = max(idx(d["level"]) for d in score["dims"].values())
    if score["sync"]:
        return "review", None
    if top >= idx(cfg.conversation_at):
        return "conversation", None
    if any(idx(d["level"]) > idx(cfg.ceiling(i)) for i, d in score["dims"].items()):
        return "review", None
    for i, d in score["dims"].items():
        above = LEVELS[idx(cfg.ceiling(i)) + 1:]
        if "p" in d and sum(d["p"][lvl] for lvl in above) >= cfg.escalate_at:
            return "escalate", "doubt"
    return "auto", None


def summary(score) -> str:
    return ", ".join(f'{n.lower()} {score["dims"][i]["level"]}' for i, n in DIMENSIONS)


def labels(score) -> list[str]:
    return [f'risk/{i}:{score["dims"][i]["level"]}' for i in DIMENSION_IDS]
