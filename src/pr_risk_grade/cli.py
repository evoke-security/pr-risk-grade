"""pr-risk-grade: grade pull requests' risk on four dimensions and replay the policy over history."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time

from . import __version__, action, config, providers, replay
from .github import GitHub, GitHubError, parse_ref
from .grade import Grader, decide_manual, render
from .providers import ProviderError

ENV_HELP = """\
environment:
  RISK_GRADE_PROVIDER            anthropic or openai (default: whichever API key is set)
  RISK_GRADE_MODEL               model id for the first grader (required)
  RISK_GRADE_ESCALATE_PROVIDER   provider for the second look (default: RISK_GRADE_PROVIDER)
  RISK_GRADE_ESCALATE_MODEL      model id for the second look; unset means escalations go to a person
  RISK_GRADE_TEMPERATURE         sampling temperature, sent only when set
  ANTHROPIC_API_KEY, ANTHROPIC_BASE_URL, OPENAI_API_KEY, OPENAI_BASE_URL
  GitHub access is the gh CLI's: GH_TOKEN or `gh auth login`.
"""


def _local_config(path: str | None) -> config.Config:
    """The config for local runs: --config, else .github/pr-risk-grade.toml if it exists, else defaults."""
    chosen = path or (config.DEFAULT_PATH if pathlib.Path(config.DEFAULT_PATH).exists() else None)
    text = pathlib.Path(chosen).read_text() if chosen else None
    in_repo = chosen if chosen and not os.path.isabs(chosen) else config.DEFAULT_PATH
    return config.load(text, in_repo, rubric_loader=lambda p: pathlib.Path(p).read_text())


def cmd_grade(args) -> int:
    gh = GitHub()
    repo, number = parse_ref(args.pr, args.repo)
    repo = repo or gh.current_repo()
    cfg = _local_config(args.config)
    first, second = providers.from_env()
    pr = gh.pr(repo, number)
    result = Grader(cfg, repo, first, second).grade(pr, lambda: gh.diff_between(repo, pr["baseRefOid"], pr["headRefOid"]))
    print(json.dumps(result, indent=2) if args.json else render(result))
    return 0


def cmd_replay(args) -> int:
    gh = GitHub()
    repo = args.repo or gh.current_repo()
    cfg = _local_config(args.config)
    first, second = providers.from_env()
    now = time.time()
    start = now - args.days * replay.DAY
    print(f"Reading PRs merged in {repo} since {replay.day(start)}…", file=sys.stderr)
    merged, known = replay.fetch(gh, repo, start, now, set(cfg.machine_reviewers))
    if args.limit:
        merged = merged[-args.limit:]
    cache = None if args.no_cache else args.cache_dir
    grader = Grader(cfg, repo, first, second, cache_dir=cache)
    print(f"Grading {len(merged)} merged PRs with {first.label}…", file=sys.stderr)
    replay.grade_all(gh, grader, repo, merged, args.jobs, cache)
    s = replay.summarize(merged, known, cfg, now)
    if args.json:
        out = {k: v for k, v in s.items() if not k.endswith("_prs") and k != "errors"}
        out["prs"] = [{"number": p["number"], "title": p["title"], "lines": p["lines"], "outcome": p["outcome"],
                       "summary": p.get("result", {}).get("summary"), "error": p.get("error"),
                       "reverted": p["was_reverted"], "follow_ups": p["follow_ups"],
                       "reviewed": p["reviewed"], "flagged": p["found"]} for p in merged]
        text = json.dumps(out, indent=2)
    else:
        text = replay.report(s, repo, args.days, start, now, cfg, first.label, second.label if second else None)
    if args.output:
        pathlib.Path(args.output).write_text(text + "\n")
        print(f"Wrote {args.output}", file=sys.stderr)
    else:
        print(text)
    return 0


def cmd_decide(args) -> int:
    cfg = _local_config(args.config)
    try:
        data = json.loads(sys.stdin.read())
    except json.JSONDecodeError:
        data = None
    result = decide_manual(data, cfg)
    print(json.dumps(result, indent=2) if args.json else render(result))
    return 0


def cmd_action(args) -> int:
    branches = [b.strip() for b in (args.base_branches or "").split(",") if b.strip()]
    return action.main(args.mode, args.config or config.DEFAULT_PATH, args.comment, args.approver_login, branches)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pr-risk-grade", description=__doc__, epilog=ENV_HELP,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name, help_, func):
        s = sub.add_parser(name, help=help_, description=help_, epilog=ENV_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
        s.add_argument("--config", help=f"configuration file (default: {config.DEFAULT_PATH} if it exists, else built-in defaults)")
        s.set_defaults(func=func)
        return s

    g = add("grade", "Grade one pull request: per-dimension grades, why, and the verdict.", cmd_grade)
    g.add_argument("pr", help="PR URL, owner/repo#N, or N (with --repo, or the current directory's repository)")
    g.add_argument("--repo", help="owner/repo, when PR is a number")
    g.add_argument("--json", action="store_true", help="print the full result as JSON")

    r = add("replay", "Grade the PRs merged in the last N days and report what auto-approval would have done.", cmd_replay)
    r.add_argument("--days", type=int, required=True, help="window length in days")
    r.add_argument("--repo", help="owner/repo (default: the current directory's repository)")
    r.add_argument("--jobs", type=int, default=4, help="PRs graded at once (default 4)")
    r.add_argument("--limit", type=int, help="grade only the N most recently merged PRs")
    r.add_argument("--cache-dir", default=".pr-risk-grade-cache", help="where model answers and diffs are kept (default .pr-risk-grade-cache)")
    r.add_argument("--no-cache", action="store_true", help="don't read or write the cache")
    r.add_argument("--output", help="write the report here instead of stdout")
    r.add_argument("--json", action="store_true", help="JSON instead of a Markdown report")

    d = add("decide", "Apply the policy to grades on stdin (for a person's or another agent's second look).", cmd_decide)
    d.add_argument("--json", action="store_true", help="print the full result as JSON")

    a = add("github-action", "Run as the GitHub Action (reads GITHUB_EVENT_PATH).", cmd_action)
    a.add_argument("--mode", choices=action.MODES, default="shadow", help="shadow: labels only (default); approve: also approve")
    a.add_argument("--comment", action="store_true", help="also keep one verdict comment on the PR")
    a.add_argument("--approver-login", default="github-actions[bot]", help="the login the token approves as (default github-actions[bot])")
    a.add_argument("--base-branches", help="comma-separated branches a PR must target to be approved (default: the default branch)")
    return p


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.func(args)
    except (config.ConfigError, ProviderError, GitHubError, ValueError, OSError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
