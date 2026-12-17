"""The GitHub Action: grade the PR that triggered the run and label it.

It never approves, comments or merges. The verdict is in the labels, the job summary and the
`verdict` output; what acts on it is up to the workflow. The configuration and a custom rubric
are read from the PR's base commit, never from the PR.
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


def run(event: dict, config_path: str, gh: GitHub, env=None, log=None) -> tuple[int, dict | None]:
    """Returns (exit code, result). Writes nothing when the PR's head moved during the run."""
    env = os.environ if env is None else env
    log = log or (lambda msg: print(msg, file=sys.stderr))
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

        text = gh.file_at(repo, path, base)
        if text is None and path != config.DEFAULT_PATH:
            raise config.ConfigError(f"{path} doesn't exist at the base commit")
        cfg = config.load(text, path, rubric_loader=rubric_at_base)
        first, second = providers.from_env(env)
        pr = gh.pr(repo, number)
        # The diff is pinned to the graded head, not fetched as of "now".
        result = Grader(cfg, repo, first, second).grade(pr, lambda: gh.diff_between(repo, pr["baseRefOid"], pr["headRefOid"]))
        head = pr["headRefOid"]
    except (config.ConfigError, rubric.RubricError, ProviderError, GitHubError, ValueError) as e:
        failure = f"risk grading failed: {e}"
        log(failure)
        head = ev["head"]["sha"]

    if gh.head(repo, number) != head:
        log(f"#{number} got a new push during grading; the run for it decides.")
        return 0, result

    sync_labels(gh, repo, number, result["labels"] if result else [])
    body = render(result) if result else failure
    _append(env.get("GITHUB_STEP_SUMMARY"), body + "\n")
    if result:
        _append(env.get("GITHUB_OUTPUT"), f"verdict={result['verdict']}\noutcome={result['outcome']}\n"
                                          f"labels={','.join(result['labels'])}\nhead={head}\n")
    log(body)
    return (1 if failure else 0), result


def main(config_path: str) -> int:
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
        code, _ = run(event, config_path, GitHub())
    finally:
        print(f"::{token}::", flush=True)
    return code
