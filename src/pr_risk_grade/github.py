"""GitHub through the `gh` CLI. Authentication is gh's own (GH_TOKEN, or `gh auth login`)."""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import urllib.parse

PR_FIELDS = "number,title,url,state,isDraft,author,additions,deletions,changedFiles,headRefOid,baseRefOid,baseRefName"


class GitHubError(Exception):
    pass


def run_gh(args: list[str], stdin: str | None = None) -> tuple[int, str, str]:
    try:
        # Diffs aren't always UTF-8; a Latin-1 file shouldn't fail the run.
        r = subprocess.run(["gh", *args], input=stdin, capture_output=True, encoding="utf-8", errors="replace",
                           env={**os.environ, "GH_PAGER": "cat", "GH_PROMPT_DISABLED": "1"})
    except FileNotFoundError:
        raise GitHubError("the gh CLI is not installed (https://cli.github.com)") from None
    return r.returncode, r.stdout, r.stderr


def parse_ref(ref: str, repo: str | None = None) -> tuple[str | None, int]:
    """A PR reference → (owner/repo or None, number). Accepts a PR URL, owner/repo#N, #N or N."""
    m = re.fullmatch(r"https?://[^/]+/([^/]+/[^/]+)/pull/(\d+)(?:[/?#].*)?", ref.strip())
    if m:
        return m[1], int(m[2])
    m = re.fullmatch(r"([\w.-]+/[\w.-]+)#(\d+)", ref.strip())
    if m:
        return m[1], int(m[2])
    m = re.fullmatch(r"#?(\d+)", ref.strip())
    if m:
        return repo, int(m[1])
    raise ValueError(f"not a pull request reference: {ref!r} (use a URL, owner/repo#N or N with --repo)")


class GitHub:
    def __init__(self, run=None):
        self.run = run or run_gh

    def gh(self, *args: str, stdin: str | None = None) -> str:
        code, out, err = self.run(list(args), stdin)
        if code:
            # gh prints only the HTTP status on stderr; GitHub's reason is in the JSON body on stdout.
            try:
                data = json.loads(out)
                errors = [e.get("message", "") if isinstance(e, dict) else str(e) for e in data.get("errors") or []]
                reason = " ".join(s for s in [data.get("message") or "", *errors] if s)
            except (ValueError, AttributeError):
                reason = ""
            detail = " ".join(s for s in (err.strip(), reason) if s) or out.strip()
            raise GitHubError(f"gh {' '.join(args[:3])} failed: {detail[:300]}")
        return out

    def api(self, path: str, *args: str, stdin: str | None = None):
        out = self.gh("api", path, *args, stdin=stdin)
        return json.loads(out) if out.strip() else None

    def current_repo(self) -> str:
        return self.gh("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner").strip()

    # Reading a pull request

    def pr(self, repo: str, number: int) -> dict:
        pr = json.loads(self.gh("pr", "view", str(number), "--repo", repo, "--json", PR_FIELDS))
        pr["files"] = self.files(repo, number)
        return pr

    def files(self, repo: str, number: int) -> list[dict]:
        """The changed files, from REST: GraphQL has no previous path for renames. GitHub lists at
        most 3,000; compare the length with changedFiles."""
        out = self.gh("api", f"repos/{repo}/pulls/{number}/files?per_page=100", "--paginate",
                      "--jq", ".[] | {path: .filename, previous: .previous_filename, additions, deletions}")
        return [json.loads(line) for line in out.splitlines() if line.strip()]

    def diff(self, repo: str, number: int) -> str | None:
        """The PR's diff as of now, or None when GitHub won't return it (usually because it is too large)."""
        code, out, _ = self.run(["pr", "diff", str(number), "--repo", repo], None)
        return out if code == 0 else None

    def diff_between(self, repo: str, base: str, head: str) -> str | None:
        """The diff from the merge base of `base` and `head` to `head`: the PR's diff, pinned to
        those commits. None when GitHub won't return it."""
        code, out, _ = self.run(["api", f"repos/{repo}/compare/{base}...{head}",
                                 "-H", "Accept: application/vnd.github.diff"], None)
        return out if code == 0 else None

    def head(self, repo: str, number: int) -> str:
        return self.gh("pr", "view", str(number), "--repo", repo, "--json", "headRefOid", "--jq", ".headRefOid").strip()

    def file_at(self, repo: str, path: str, ref: str) -> str | None:
        """A file's text at `ref`, or None when it doesn't exist there."""
        q = urllib.parse.quote(path)
        code, out, err = self.run(["api", f"repos/{repo}/contents/{q}?ref={ref}"], None)
        if code:
            if "404" in err or "Not Found" in err or "Not Found" in out:
                return None
            raise GitHubError(f"reading {path} at {ref[:12]} failed: {(err or out).strip()[:300]}")
        data = json.loads(out)
        if isinstance(data, list) or data.get("type") != "file":
            raise GitHubError(f"{path} at {ref[:12]} is not a file")
        return base64.b64decode(data["content"]).decode()

    def graphql(self, query: str, **variables) -> dict:
        args = ["api", "graphql", "-f", f"query={query}"]
        for k, v in variables.items():
            if v is None:
                continue
            args += ["-F" if isinstance(v, int) else "-f", f"{k}={v}"]
        data = json.loads(self.gh(*args))
        if data.get("errors"):
            raise GitHubError(f"GraphQL: {data['errors'][0].get('message', data['errors'])}")
        return data["data"]

    # Writing (the GitHub Action)

    def labels(self, repo: str, number: int) -> list[str]:
        return [x["name"] for x in self.api(f"repos/{repo}/issues/{number}/labels?per_page=100") or []]

    def add_labels(self, repo: str, number: int, names: list[str]) -> None:
        self.api(f"repos/{repo}/issues/{number}/labels", "-X", "POST", "--input", "-",
                 stdin=json.dumps({"labels": names}))

    def remove_label(self, repo: str, number: int, name: str) -> None:
        code, out, err = self.run(["api", "-X", "DELETE", f"repos/{repo}/issues/{number}/labels/{urllib.parse.quote(name, safe='')}"], None)
        if code and "404" not in err and "Not Found" not in err + out:
            raise GitHubError(f"removing label {name} failed: {(err or out).strip()[:300]}")

    def reviews(self, repo: str, number: int) -> list[dict]:
        out = self.gh("api", f"repos/{repo}/pulls/{number}/reviews?per_page=100", "--paginate",
                      "--jq", ".[] | {id, state, login: .user.login, commit_id}")
        return [json.loads(line) for line in out.splitlines() if line.strip()]

    def approve(self, repo: str, number: int, commit: str, body: str) -> dict:
        try:
            return self.api(f"repos/{repo}/pulls/{number}/reviews", "-X", "POST", "--input", "-",
                            stdin=json.dumps({"commit_id": commit, "event": "APPROVE", "body": body}))
        except GitHubError as e:
            if "not permitted to approve" in str(e):
                raise GitHubError(f"{e} Turn on \"Allow GitHub Actions to create and approve pull requests\" in the "
                                  "repository's Actions settings (and the organization's, if it restricts this), "
                                  "or pass a GitHub App token as github-token.") from None
            raise

    def dismiss(self, repo: str, number: int, review_id: int, message: str) -> None:
        self.api(f"repos/{repo}/pulls/{number}/reviews/{review_id}/dismissals", "-X", "PUT", "--input", "-",
                 stdin=json.dumps({"message": message, "event": "DISMISS"}))

    def comments(self, repo: str, number: int) -> list[dict]:
        out = self.gh("api", f"repos/{repo}/issues/{number}/comments?per_page=100", "--paginate",
                      "--jq", ".[] | {id, login: .user.login, body}")
        return [json.loads(line) for line in out.splitlines() if line.strip()]

    def comment(self, repo: str, number: int, body: str, comment_id: int | None = None) -> None:
        if comment_id:
            self.api(f"repos/{repo}/issues/comments/{comment_id}", "-X", "PATCH", "--input", "-", stdin=json.dumps({"body": body}))
        else:
            self.api(f"repos/{repo}/issues/{number}/comments", "-X", "POST", "--input", "-", stdin=json.dumps({"body": body}))
