"""Replay: grade the PRs merged in the last N days and see how the ones the policy would have
auto-approved turned out, against PRs of the same sizes it would have sent to people.

What counts:
  reverted          a PR in the repository whose body says "Reverts <owner>/<repo>#N" (what GitHub's
                    Revert button writes) names it
  follow-up fix     a later PR whose title starts with fix, revert or hotfix, or that has a
                    Conventional Commits `fix` commit, names it (#N or a /pull/N link) in its title or
                    body, and was opened after it merged and within follow_up_days (14) of the merge
  reviewer flagged  a person (not the author, not a bot) requested changes or started an inline
                    review thread
  same sizes        the rate among PRs sent to people, in the same line-count bucket, averaged over
                    the would-approve PRs (so a mix of small PRs is compared with small PRs)
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import pathlib
import re
import sys

from .github import GitHubError
from .providers import ProviderError

DAY = 86_400
SIZES = [50, 100, 200, 300, 400, 500, 1000, float("inf")]
CHUNK_DAYS = 7
PAGE = 25
SEARCH_CAP = 1000

_PR_FIELDS = """
  number title body url state isDraft createdAt mergedAt additions deletions changedFiles headRefOid
  author { login __typename }
  commits(first: 100) { nodes { commit { messageHeadline parents { totalCount } } } }
"""
_FULL_FIELDS = _PR_FIELDS + """
  files(first: 100) { totalCount nodes { path additions deletions } }
  reviews(first: 50) { nodes { author { login __typename } state submittedAt } }
  reviewThreads(first: 50) { nodes { comments(first: 1) { nodes { author { login __typename } } } } }
"""
QUERY = """query($q: String!, $cursor: String) {
  search(query: $q, type: ISSUE, first: %d, after: $cursor) {
    issueCount
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest { %s } }
  }
}"""

CONVENTIONAL = re.compile(r"^\s*([a-zA-Z]+)(\([^)]*\))?!?:\s*")
FIX_TITLE = re.compile(r"^\s*(fix|revert|hotfix)\b", re.I)
REVERTS = re.compile(r"Reverts ([\w.-]+/[\w.-]+)#(\d+)")


def ts(iso: str | None) -> float | None:
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() if iso else None


def day(t: float) -> str:
    return dt.datetime.fromtimestamp(t, dt.UTC).strftime("%Y-%m-%d")


def iso(t: float) -> str:
    return dt.datetime.fromtimestamp(t, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize(node: dict, repo: str, machines: set[str]) -> dict:
    """One GraphQL PR node → what the replay needs."""
    author = (node.get("author") or {}).get("login") or "ghost"
    def person(a):
        return bool(a) and a.get("__typename") != "Bot" and a.get("login") not in machines \
            and a.get("login") != author and not str(a.get("login", "")).endswith("[bot]")
    commits = [c["commit"] for c in (node.get("commits") or {}).get("nodes") or [] if c.get("commit")]
    types = [(m[1].lower() if (m := CONVENTIONAL.match(c.get("messageHeadline") or "")) else None)
             for c in commits if ((c.get("parents") or {}).get("totalCount") or 1) < 2]
    reviews = [r for r in (node.get("reviews") or {}).get("nodes") or [] if person(r.get("author")) and r.get("submittedAt")]
    threads = [t["comments"]["nodes"][0] for t in (node.get("reviewThreads") or {}).get("nodes") or []
               if (t.get("comments") or {}).get("nodes")]
    body = node.get("body") or ""
    text = f"{node.get('title') or ''}\n{body}"
    link = re.compile(rf"github\.com/{re.escape(repo)}/pull/(\d+)", re.I)
    refs = {int(m[1]) for m in re.finditer(r"(?<![\w/.-])#(\d+)\b", text)} | {int(m[1]) for m in link.finditer(text)}
    refs.discard(node["number"])
    rev = REVERTS.search(body)
    files = node.get("files") or {}
    return {
        "number": node["number"], "title": node.get("title") or "", "url": node.get("url"), "author": author,
        "state": node.get("state"), "draft": bool(node.get("isDraft")),
        "created_at": ts(node.get("createdAt")), "merged_at": ts(node.get("mergedAt")),
        "additions": node.get("additions") or 0, "deletions": node.get("deletions") or 0,
        "changedFiles": node.get("changedFiles") or 0, "headRefOid": node.get("headRefOid"),
        "files": [{"path": f["path"], "additions": f.get("additions") or 0, "deletions": f.get("deletions") or 0}
                  for f in files.get("nodes") or []],
        "files_total": files.get("totalCount", 0),
        "reviewed": bool(reviews),
        "found": any(r.get("state") == "CHANGES_REQUESTED" for r in reviews) or any(person(c.get("author")) for c in threads),
        "reverts": int(rev[2]) if rev and rev[1].lower() == repo.lower() else None,
        "refs": refs,
        "fix": bool(FIX_TITLE.match(node.get("title") or "")) or "fix" in types,
    }


def size(pr: dict, cfg) -> int:
    """Lines changed, without lockfiles and generated files (all lines when the file list is partial)."""
    if pr["changedFiles"] > len(pr["files"]):
        return pr["additions"] + pr["deletions"]
    return sum(f["additions"] + f["deletions"] for f in pr["files"] if cfg.counted(f["path"]))


def bucket(lines: int) -> int:
    return next(i for i, top in enumerate(SIZES) if lines <= top)


def size_label(i: int) -> str:
    return f"over {SIZES[i - 1]:,}" if SIZES[i] == float("inf") else f"up to {SIZES[i]:,}"


def follow_ups(prs: list[dict], days: int) -> dict[int, list[int]]:
    """Merged PR number → the later fix PRs that name it within `days` of its merge."""
    by = {p["number"]: p for p in prs}
    out: dict[int, list[int]] = {}
    for q in prs:
        if not q["fix"]:
            continue
        for n in sorted(q["refs"]):
            p = by.get(n)
            if p and p["merged_at"] and p["merged_at"] < q["created_at"] <= p["merged_at"] + days * DAY:
                out.setdefault(n, []).append(q["number"])
    return out


def search(gh, repo: str, qualifier: str, start: float, end: float, fields: str) -> list[dict]:
    """Every PR matching `qualifier` (merged or created) in [start, end], in CHUNK_DAYS searches."""
    nodes, t = [], start
    while t < end:
        stop = min(t + CHUNK_DAYS * DAY, end)
        q = f"repo:{repo} is:pr {qualifier}:{iso(t)}..{iso(stop)}"
        cursor = None
        while True:
            for attempt in range(3):
                try:
                    data = gh.graphql(QUERY % (PAGE, fields), q=q, cursor=cursor)["search"]
                    break
                except GitHubError as e:
                    if attempt == 2 or not re.search(r"50[234]|timeout|timed out", str(e), re.I):
                        raise
            if data["issueCount"] > SEARCH_CAP:
                raise GitHubError(f"more than {SEARCH_CAP} PRs in one {CHUNK_DAYS}-day search ({q}); GitHub search can't list them all")
            nodes += [n for n in data["nodes"] if n]
            if not data["pageInfo"]["hasNextPage"]:
                break
            cursor = data["pageInfo"]["endCursor"]
        t = stop
    return nodes


def fetch(gh, repo: str, start: float, end: float, machines: set[str]) -> tuple[list[dict], list[dict]]:
    """(PRs merged in the window, every PR known: those plus every PR opened since the window began)."""
    merged = {n["number"]: normalize(n, repo, machines) for n in search(gh, repo, "merged", start, end, _FULL_FIELDS)}
    known = dict(merged)
    for n in search(gh, repo, "created", start, end, _PR_FIELDS):
        known.setdefault(n["number"], normalize(n, repo, machines))
    return sorted(merged.values(), key=lambda p: p["merged_at"]), list(known.values())


def _diff(gh, repo: str, pr: dict, cache: pathlib.Path | None) -> str | None:
    path = cache / "diffs" / repo.replace("/", "__") / f"{pr['number']}-{pr['headRefOid']}.diff" if cache and pr.get("headRefOid") else None
    if path and path.exists():
        return path.read_text()
    diff = gh.diff(repo, pr["number"])
    if path and diff is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(diff)
    return diff


def grade_all(gh, grader, repo: str, prs: list[dict], jobs: int, cache_dir: str | None, log=None) -> None:
    """Grades each PR in place (`result`, or `error` when grading failed)."""
    log = log or (lambda msg: print(msg, file=sys.stderr))
    cache = pathlib.Path(cache_dir) if cache_dir else None

    def one(pr):
        try:
            if pr["changedFiles"] > len(pr["files"]):
                pr["files"] = gh.files(repo, pr["number"])
            if grader.cfg.always_human_hits([f["path"] for f in pr["files"]]):
                pr["result"] = grader.grade(pr, None)
            else:
                pr["result"] = grader.grade(pr, _diff(gh, repo, pr, cache))
        except (ProviderError, GitHubError) as e:
            pr["error"] = str(e)
        return pr

    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        for pr in pool.map(one, prs):
            done += 1
            what = pr["result"]["verdict"] if "result" in pr else f"error: {pr['error']}"
            log(f"[{done}/{len(prs)}] #{pr['number']} {what}")


def summarize(prs: list[dict], known: list[dict], cfg, now: float) -> dict:
    """Counts and quality for graded PRs (each with `result` or `error`)."""
    reverted = {p["reverts"] for p in known if p["reverts"]}
    fixes = follow_ups(known, cfg.follow_up_days)
    for p in prs:
        p["lines"] = size(p, cfg)
        p["outcome"] = p["result"]["outcome"] if "result" in p else "error"
        p["was_reverted"] = p["number"] in reverted
        p["follow_ups"] = fixes.get(p["number"], [])
    auto = [p for p in prs if p["outcome"] == "auto"]
    people = [p for p in prs if p["outcome"] in ("review", "conversation", "escalate")]

    def same_mix(group, pool, hit):
        rates = {}
        for i in range(len(SIZES)):
            b = [p for p in pool if bucket(p["lines"]) == i]
            if b:
                rates[i] = sum(map(hit, b)) / len(b)
        known_rates = [rates[bucket(p["lines"])] for p in group if bucket(p["lines"]) in rates]
        return sum(known_rates) / len(known_rates) if known_rates else None

    def measure(hit, only=lambda p: True):
        a, pool = [p for p in auto if only(p)], [p for p in people if only(p)]
        return {"n": sum(map(hit, a)), "of": len(a), "rate": sum(map(hit, a)) / len(a) if a else None,
                "people_n": sum(map(hit, pool)), "people_of": len(pool),
                "people_rate": sum(map(hit, pool)) / len(pool) if pool else None,
                "expected": same_mix(a, pool, hit)}

    counts = {o: sum(p["outcome"] == o for p in prs) for o in ("auto", "review", "conversation", "escalate", "person", "error")}
    by_size = []
    for i in range(len(SIZES)):
        b = [p for p in prs if bucket(p["lines"]) == i]
        if b:
            by_size.append({"label": size_label(i), "n": len(b), **{o: sum(p["outcome"] == o for p in b) for o in counts}})
    return {
        "total": len(prs), "counts": counts, "by_size": by_size,
        "second_look": sum(1 for p in prs if p.get("result", {}).get("first")),
        "reverted": measure(lambda p: p["was_reverted"]),
        "follow_up": measure(lambda p: bool(p["follow_ups"])),
        "flagged": measure(lambda p: p["found"], only=lambda p: p["reviewed"]),
        "open_window": sum(1 for p in auto if p["merged_at"] > now - cfg.follow_up_days * DAY),
        "auto_prs": auto,
        "conversation_prs": [p for p in prs if p["outcome"] == "conversation"],
        "errors": [p for p in prs if p["outcome"] == "error"],
    }


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


def _share(n: int, total: int) -> str:
    return f"{n} ({_pct(n / total if total else None)})"


def report(s: dict, repo: str, days: int, start: float, now: float, cfg, grader_label: str, second_label: str | None) -> str:
    total, c = s["total"], s["counts"]
    ceilings = ", ".join(f"{d} ≤ {lvl}" for d, lvl in cfg.ceilings.items())
    lines = [
        f"## Replay: {repo}, PRs merged in the last {days} days ({day(start)} to {day(now)})",
        "",
        f"Grader: {grader_label}" + (f", second look: {second_label}" if second_label else ", no second look")
        + f". Policy: auto-approve when every dimension ≤ {cfg.auto_max}" + (f" ({ceilings})" if ceilings else "")
        + f", conversation at {cfg.conversation_at}, escalate at {cfg.escalate_at:.0%} doubt.",
        "",
        "| Verdict | PRs | Share |",
        "| --- | ---: | ---: |",
        f"| Approve | {c['auto']} | {_pct(c['auto'] / total if total else None)} |",
        f"| Human review | {c['review'] + c['escalate']} | {_pct((c['review'] + c['escalate']) / total if total else None)} |",
        f"| Conversation (human review plus a conversation) | {c['conversation']} | {_pct(c['conversation'] / total if total else None)} |",
        f"| Always to a person (path rules, not graded) | {c['person']} | {_pct(c['person'] / total if total else None)} |",
    ]
    if c["error"]:
        lines.append(f"| Not graded (errors) | {c['error']} | {_pct(c['error'] / total)} |")
    lines += [f"| **Merged PRs** | **{total}** | |", ""]
    if c["escalate"] or s["second_look"]:
        lines += [f"{s['second_look']} PRs were decided by the second look; {c['escalate']} escalated PRs went to a person "
                  "because no second look could grade them.", ""]

    def row(name, m, unit="merged"):
        mine = f"{m['n']} of {m['of']} {unit} ({_pct(m['rate'])})" if m["of"] else "none"
        return f"| {name} | {mine} | {_pct(m['expected'])} | {m['people_n']} of {m['people_of']} ({_pct(m['people_rate'])}) |"

    lines += [
        "### Would the auto-approved PRs have been fine?",
        "",
        "They were all reviewed by people at the time, so we know how they turned out.",
        "",
        "| Measure | Would auto-approve | Sent to people, same sizes | Sent to people, all |",
        "| --- | ---: | ---: | ---: |",
        row("Reverted", s["reverted"]),
        row(f"Follow-up fix within {cfg.follow_up_days} days", s["follow_up"]),
        row("Reviewer flagged something", s["flagged"], "reviewed"),
        "",
    ]
    if s["open_window"]:
        lines += [f"{s['open_window']} of the would-approve PRs merged less than {cfg.follow_up_days} days ago; "
                  "their follow-up window is still open.", ""]
    lines += ["### By size (lines changed, without lockfiles and generated files)", "",
              "| Lines | PRs | Approve | Human review | Conversation | Path rules |", "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for b in s["by_size"]:
        lines.append(f"| {b['label']} | {b['n']} | {_share(b['auto'], b['n'])} | {b['review'] + b['escalate']} | {b['conversation']} | {b['person']} |")
    bad = [p for p in s["auto_prs"] if p["was_reverted"] or p["follow_ups"]]
    if bad:
        lines += ["", "### Would-approve PRs that were reverted or needed a follow-up fix", ""]
        for p in bad:
            what = (["reverted"] if p["was_reverted"] else []) + [f"follow-up #{n}" for n in p["follow_ups"]]
            lines.append(f"- #{p['number']} {p['title']} ({p['lines']:,} lines): {', '.join(what)}; graded {p['result'].get('summary', '')}")
    if s["conversation_prs"]:
        lines += ["", "### Flagged for a conversation", ""]
        lines += [f"- #{p['number']} {p['title']}: {p['result'].get('summary', '')}" for p in s["conversation_prs"]]
    if s["errors"]:
        lines += ["", "### Not graded", ""] + [f"- #{p['number']}: {p['error']}" for p in s["errors"]]
    lines += [
        "",
        "<sub>Reverted: a PR whose body says \"Reverts owner/repo#N\" names it. Follow-up fix: a later PR titled fix, revert "
        "or hotfix (or with a fix commit) names it within the window after its merge. Reviewer flagged something: a person "
        "other than the author requested changes or left an inline comment. Same sizes: the rate among PRs sent to people "
        f"in the same line-count bucket ({', '.join(size_label(i) for i in range(len(SIZES)))}), averaged over the "
        "would-approve PRs.</sub>",
    ]
    return "\n".join(lines)
