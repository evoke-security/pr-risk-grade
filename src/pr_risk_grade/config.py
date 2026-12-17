"""Configuration: the policy thresholds, the paths that always go to a person, and sizing."""

from __future__ import annotations

import fnmatch
import re
import tomllib
from dataclasses import dataclass, field
from importlib import resources

from .policy import DIMENSION_IDS, LEVELS

DEFAULT_PATH = ".github/pr-risk-grade.toml"
SELF_RULE = "pr-risk-grade configuration"


class ConfigError(Exception):
    pass


def default_text() -> str:
    return resources.files(__package__).joinpath("defaults.toml").read_text()


def builtin_rubric() -> str:
    return resources.files(__package__).joinpath("rubric.md").read_text()


def _segment_match(name: str, pattern: str) -> bool:
    # Case-insensitive on purpose: on macOS and Windows checkouts `claude.md` is CLAUDE.md, and a
    # rule that misses a path sends a PR to the model instead of a person.
    return fnmatch.fnmatchcase(name.lower(), pattern.lower())


def _anchored_regex(pattern: str) -> re.Pattern[str]:
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z", re.I)


def path_matches(path: str, pattern: str) -> bool:
    """Whether `path` (repo-relative, `/`-separated) matches one always_human/uncounted pattern.

    `dir/` matches the directory anywhere, and also a path that *is* the directory: a symlink or
    submodule named `.claude` replaces what `.claude/` holds."""
    path = path.lstrip("/")
    parts = path.split("/")
    if pattern.endswith("/"):
        want = pattern.strip("/").split("/")
        return any(
            all(_segment_match(parts[i + j], w) for j, w in enumerate(want)) for i in range(len(parts) - len(want) + 1)
        )
    if "/" not in pattern:
        return _segment_match(parts[-1], pattern)
    return bool(_anchored_regex(pattern.lstrip("/")).match(path))


@dataclass
class PathRule:
    name: str
    patterns: list[str]

    def hits(self, paths: list[str]) -> list[str]:
        return [p for p in paths if any(path_matches(p, pat) for pat in self.patterns)]


@dataclass
class Config:
    description: str = ""
    auto_max: str = "medium"
    ceilings: dict[str, str] = field(default_factory=dict)
    conversation_at: str = "critical"
    escalate_at: float = 0.15
    max_diff_chars: int = 400_000
    allow_auto_on_cut_diff: bool = False
    rubric: str = ""
    escalate_max_diff_chars: int = 400_000
    follow_up_days: int = 14
    machine_reviewers: list[str] = field(default_factory=list)
    always_human: list[PathRule] = field(default_factory=list)
    uncounted: list[str] = field(default_factory=list)
    rubric_text: str = ""

    def ceiling(self, dim: str) -> str:
        return self.ceilings.get(dim, self.auto_max)

    def always_human_hits(self, files: list[dict]) -> list[tuple[str, list[str]]]:
        """Rules a PR's files trip, checking a renamed file's old path too: moving a workflow out of
        .github/ disables it as surely as deleting it."""
        paths = [p for f in files for p in (f["path"], f.get("previous")) if p]
        return [(r.name, h) for r in self.always_human if (h := r.hits(paths))]

    def counted(self, path: str) -> bool:
        return not any(path_matches(path, pat) for pat in self.uncounted)


SCHEMA = {
    "repository": {"description": str},
    "policy": {
        "auto_max": str, "ceilings": dict, "conversation_at": str, "escalate_at": (int, float),
        "max_diff_chars": int, "allow_auto_on_cut_diff": bool, "rubric": str,
    },
    "escalate": {"max_diff_chars": int},
    "replay": {"follow_up_days": int, "machine_reviewers": list},
    "always_human": list,
    "sizing": {"uncounted": list},
}


def _check(data: dict, where: str) -> None:
    for section, value in data.items():
        spec = SCHEMA.get(section)
        if spec is None:
            raise ConfigError(f"{where}: unknown section [{section}]")
        if isinstance(spec, dict):
            if not isinstance(value, dict):
                raise ConfigError(f"{where}: [{section}] must be a table")
            for key, v in value.items():
                if key not in spec:
                    raise ConfigError(f"{where}: unknown key {section}.{key}")
                if not isinstance(v, spec[key]) or (spec[key] is int and isinstance(v, bool)):
                    raise ConfigError(f"{where}: {section}.{key} has the wrong type")
        elif not isinstance(value, spec):
            raise ConfigError(f"{where}: {section} has the wrong type")


def _level(value: str, key: str) -> str:
    if value not in LEVELS:
        raise ConfigError(f"{key} must be one of {', '.join(LEVELS)}, not {value!r}")
    return value


def _rules(items: list, where: str) -> dict[str, list[str]]:
    rules = {}
    for item in items:
        if not isinstance(item, dict) or set(item) != {"name", "patterns"}:
            raise ConfigError(f"{where}: each [[always_human]] needs exactly name and patterns")
        pats = item["patterns"]
        if not isinstance(item["name"], str) or not isinstance(pats, list) or not all(isinstance(p, str) and p for p in pats):
            raise ConfigError(f"{where}: always_human {item.get('name')!r} needs a name and non-empty pattern strings")
        rules[item["name"]] = pats
    return rules


def repo_path(path: str) -> str:
    """A path as GitHub lists it: relative to the repository root, without a leading ./ or /."""
    return path.removeprefix("./").lstrip("/")


def load(text: str | None = None, path: str = DEFAULT_PATH, rubric_loader=None) -> Config:
    """Defaults merged with `text` (the user's TOML). `path` is where that file lives in the repo,
    and `rubric_loader(path)` reads a custom rubric named by it. Both always go to a person."""
    data = tomllib.loads(default_text())
    rules = _rules(data["always_human"], "defaults")
    if text is not None:
        try:
            user = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{path}: {e}") from None
        _check(user, path)
        for section, value in user.items():
            if section == "always_human":
                # Added to the defaults, so adding a rule can't silently drop .github/. A rule
                # with a default's name replaces it; empty patterns turn it off.
                rules |= _rules(value, path)
            elif isinstance(value, dict):
                data.setdefault(section, {}).update(value)
            else:
                data[section] = value
    pol = data["policy"]
    ceilings = pol.get("ceilings", {})
    for dim, lvl in ceilings.items():
        if dim not in DIMENSION_IDS:
            raise ConfigError(f"policy.ceilings: unknown dimension {dim!r}")
        _level(lvl, f"policy.ceilings.{dim}")
    if not 0 < pol["escalate_at"] <= 1:
        raise ConfigError("policy.escalate_at must be above 0 and at most 1")
    cfg = Config(
        description=data["repository"]["description"].strip(),
        auto_max=_level(pol["auto_max"], "policy.auto_max"),
        ceilings=dict(ceilings),
        conversation_at=_level(pol["conversation_at"], "policy.conversation_at"),
        escalate_at=float(pol["escalate_at"]),
        max_diff_chars=pol["max_diff_chars"],
        allow_auto_on_cut_diff=pol["allow_auto_on_cut_diff"],
        rubric=pol["rubric"].strip(),
        escalate_max_diff_chars=data["escalate"]["max_diff_chars"],
        follow_up_days=data["replay"]["follow_up_days"],
        machine_reviewers=list(data["replay"]["machine_reviewers"]),
        always_human=[PathRule(name, pats) for name, pats in rules.items() if pats],
        uncounted=list(data["sizing"]["uncounted"]),
    )
    protected = [repo_path(path)]
    if cfg.rubric:
        if rubric_loader is None:
            raise ConfigError(f"policy.rubric is set to {cfg.rubric!r} but nothing can read it")
        cfg.rubric_text = rubric_loader(repo_path(cfg.rubric))
        protected.append(repo_path(cfg.rubric))
    else:
        cfg.rubric_text = builtin_rubric()
    cfg.always_human.append(PathRule(SELF_RULE, protected))
    return cfg
