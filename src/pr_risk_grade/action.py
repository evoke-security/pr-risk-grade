"""The GitHub Action: grade the PR that triggered the run, label it, and in approve mode approve it.

Shadow mode (the default) only labels. Approve mode also submits an approving review when the
verdict is approve, and dismisses its own earlier approvals when it isn't (or grading fails).
The configuration and a custom rubric are read from the PR's base commit, never from the PR.
"""

from __future__ import annotations

import json
import os
import sys

from . import config, providers
from .github import GitHub, GitHubError
from .grade import Grader, render
from .providers import ProviderError

MARK = "<!-- pr-risk-grade -->"
DISMISS = "pr-risk-grade no longer approves this pull request; see its risk/ labels."
MODES = ("shadow", "approve")


def _append(path: str | None, text: str) -> None:
    if path:
        with open(path, "a") as f:
            f.write(text)


def sync_labels(gh: GitHub, repo: str, number: int, want: list[str]) -> None:
    have = [x for x in gh.labels(repo, number) if x.startswith("risk/")]
    for name in have:
        if name not in want:
            gh.remove_label(repo, number, name)
    missing = [x for x in want if x not in have]
    if missing:
        gh.add_labels(repo, number, missing)


def run(event: dict, mode: str, config_path: str, comment: bool, approver: str, gh: GitHub, env=None,
        log=None) -> tuple[int, dict | None]:
    """Returns (exit code, result). Writes nothing when the PR's head moved during the run."""
    env = os.environ if env is None else env
    log = log or (lambda msg: print(msg, file=sys.stderr))
    if mode not in MODES:
        raise ValueError(f"mode must be {' or '.join(MODES)}, not {mode!r}")
    ev = event.get("pull_request")
    if not ev:
        log("pr-risk-grade runs on pull_request or pull_request_target events; nothing to do.")
        return 0, None
    repo, number, base = event["repository"]["full_name"], ev["number"], ev["base"]["sha"]
    if ev.get("draft") or ev.get("state") != "open":
        log(f"#{number} is a draft or not open; nothing to do.")
        return 0, None

    path = config.repo_path(config_path)
    result, failure = None, None
    try:
        def rubric_at_base(p):
            text = gh.file_at(repo, p, base)
            if text is None:
                raise config.ConfigError(f"policy.rubric names {p}, which doesn't exist at the base commit")
            return text

        cfg = config.load(gh.file_at(repo, path, base), path, rubric_loader=rubric_at_base)
        first, second = providers.from_env(env)
        pr = gh.pr(repo, number)
        grader = Grader(cfg, repo, first, second)
        hits = cfg.always_human_hits([f["path"] for f in pr["files"]])
        result = grader.grade(pr, None if hits else gh.diff(repo, number))
        head = pr["headRefOid"]
    except (config.ConfigError, ProviderError, GitHubError, ValueError) as e:
        failure = f"risk grading failed: {e}"
        log(failure)
        head = ev["head"]["sha"]

    if gh.head(repo, number) != head:
        log(f"#{number} got a new push during grading; the run for it decides.")
        return 0, result

    sync_labels(gh, repo, number, result["labels"] if result else [])
    body = (render(result) if result else failure) + f"\n\n{MARK}"
    if mode == "approve":
        mine = [r for r in gh.reviews(repo, number) if r["login"] == approver and r["state"] == "APPROVED"]
        author = (ev.get("user") or {}).get("login")
        if result and result["verdict"] == "approve" and author != approver:
            if not any(r["commit_id"] == head for r in mine):
                gh.approve(repo, number, head, body)
                log(f"approved #{number} at {head[:7]}")
        else:
            for r in mine:
                gh.dismiss(repo, number, r["id"], DISMISS)
                log(f"dismissed approval {r['id']} on #{number}")
    if comment:
        existing = [c for c in gh.comments(repo, number) if c["login"] == approver and MARK in (c["body"] or "")]
        gh.comment(repo, number, body, existing[0]["id"] if existing else None)

    _append(env.get("GITHUB_STEP_SUMMARY"), body.replace(MARK, "") + "\n")
    if result:
        _append(env.get("GITHUB_OUTPUT"), f"verdict={result['verdict']}\noutcome={result['outcome']}\nlabels={','.join(result['labels'])}\n")
    log(body.replace(MARK, "").strip())
    return (1 if failure else 0), result


def main(mode: str, config_path: str, comment: bool, approver: str) -> int:
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if not event_path:
        print("ERROR: GITHUB_EVENT_PATH is not set; this command runs inside GitHub Actions.", file=sys.stderr)
        return 2
    with open(event_path) as f:
        event = json.load(f)
    code, _ = run(event, mode, config_path, comment, approver, GitHub())
    return code
