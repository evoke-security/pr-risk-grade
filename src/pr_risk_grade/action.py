"""The GitHub Action: grade the PR that triggered the run, label it, and in approve mode approve it.

Shadow mode (the default) only labels. Approve mode also submits an approving review when the
verdict is approve and the PR targets an allowed base branch, and withdraws its own approvals
whenever it doesn't approve the current head, including when anything fails. The configuration
and a custom rubric are read from the PR's base commit, never from the PR.
"""

from __future__ import annotations

import json
import os
import secrets
import sys

from . import config, providers, rubric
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


def _own_approvals(gh: GitHub, repo: str, number: int, approver: str) -> list[dict]:
    return [r for r in gh.reviews(repo, number) if r["login"] == approver and r["state"] == "APPROVED"]


def _withdraw(gh: GitHub, repo: str, number: int, reviews: list[dict], log) -> None:
    for r in reviews:
        gh.dismiss(repo, number, r["id"], DISMISS)
        log(f"dismissed approval {r['id']} on #{number}")


def _blocker(result: dict | None, pr: dict | None, author: str | None, approver: str, branches: list[str]) -> str | None:
    """Why the action won't approve this PR, or None when it will."""
    if not result or result["verdict"] != "approve":
        return "the verdict isn't approve"
    if author == approver:
        return "the PR's author is the approver"
    if pr["baseRefName"] not in branches:
        # Config and rubric come from the base, and the author picks the base: approving into an
        # unprotected branch, then retargeting the PR, would carry the approval past the rules.
        return f"the PR targets {pr['baseRefName']}, not {' or '.join(branches)}"
    return None


def run(event: dict, mode: str, config_path: str, comment: bool, approver: str, gh: GitHub, env=None,
        log=None, base_branches: list[str] | None = None) -> tuple[int, dict | None]:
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
    branches = base_branches or [event["repository"]["default_branch"]]

    path = config.repo_path(config_path)
    result, failure, pr = None, None, None
    try:
        def rubric_at_base(p):
            text = gh.file_at(repo, p, base)
            if text is None:
                raise config.ConfigError(f"policy.rubric names {p}, which doesn't exist at the base commit")
            return text

        text = gh.file_at(repo, path, base)
        if text is None and path != config.DEFAULT_PATH:
            raise config.ConfigError(f"{path} doesn't exist at the base commit")
        cfg = config.load(text, path, rubric_loader=rubric_at_base)
        first, second = providers.from_env(env)
        pr = gh.pr(repo, number)
        # The diff is pinned to the head that gets approved, not fetched as of "now".
        result = Grader(cfg, repo, first, second).grade(pr, lambda: gh.diff_between(repo, pr["baseRefOid"], pr["headRefOid"]))
        head = pr["headRefOid"]
    except (config.ConfigError, rubric.RubricError, ProviderError, GitHubError, ValueError) as e:
        failure = f"risk grading failed: {e}"
        log(failure)
        head = ev["head"]["sha"]

    try:
        if gh.head(repo, number) != head:
            log(f"#{number} got a new push during grading; the run for it decides.")
            return 0, result

        sync_labels(gh, repo, number, result["labels"] if result else [])
        body = (render(result) if result else failure) + f"\n\n{MARK}"
        if mode == "approve":
            mine = _own_approvals(gh, repo, number, approver)
            why_not = _blocker(result, pr, (ev.get("user") or {}).get("login"), approver, branches)
            if why_not:
                log(f"not approving: {why_not}")
                _withdraw(gh, repo, number, mine, log)
            else:
                if not any(r["commit_id"] == head for r in mine):
                    review = gh.approve(repo, number, head, body)
                    login = ((review or {}).get("user") or {}).get("login")
                    if login and login != approver:
                        gh.dismiss(repo, number, review["id"], DISMISS)
                        raise GitHubError(f"the token approves as {login} but approver-login is {approver}, so the "
                                          f"action couldn't withdraw its approvals later. Set approver-login: {login}.")
                    log(f"approved #{number} at {head[:7]}")
                _withdraw(gh, repo, number, [r for r in mine if r["commit_id"] != head], log)
        if comment:
            existing = [c for c in gh.comments(repo, number) if c["login"] == approver and MARK in (c["body"] or "")]
            gh.comment(repo, number, body, existing[0]["id"] if existing else None)
    except BaseException:
        # An approval must not outlive a run that failed halfway.
        if mode == "approve":
            try:
                _withdraw(gh, repo, number, _own_approvals(gh, repo, number, approver), log)
            except Exception as e:
                log(f"couldn't withdraw approvals: {e}")  # the original error is the one to raise
        raise

    _append(env.get("GITHUB_STEP_SUMMARY"), body.replace(MARK, "") + "\n")
    if result:
        _append(env.get("GITHUB_OUTPUT"), f"verdict={result['verdict']}\noutcome={result['outcome']}\nlabels={','.join(result['labels'])}\n")
    log(body.replace(MARK, "").strip())
    return (1 if failure else 0), result


def main(mode: str, config_path: str, comment: bool, approver: str, base_branches: list[str]) -> int:
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if not event_path:
        print("ERROR: GITHUB_EVENT_PATH is not set; this command runs inside GitHub Actions.", file=sys.stderr)
        return 2
    with open(event_path) as f:
        event = json.load(f)
    # The log carries model text and file names; stop the runner from reading workflow commands in it.
    token = secrets.token_hex(16)
    print(f"::stop-commands::{token}", flush=True)
    try:
        code, _ = run(event, mode, config_path, comment, approver, GitHub(), base_branches=base_branches)
    finally:
        print(f"::{token}::", flush=True)
    return code
