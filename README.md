# pr-risk-grade

Grades a pull request's risk on four dimensions with a language model and decides whether it can
be auto-approved, needs a normal review, or should also be talked through before it merges. It
comes with a replay command that grades the PRs your repository merged over the last N days, so
you can see what your auto-approval rate would have been, and how those PRs turned out, before you
turn anything on.

A person still merges every PR. The tool only labels, and in approve mode, approves.

## How a PR is decided

1. **Paths that always go to a person.** A PR that touches a database migration, `.github/`,
   infrastructure or deploy files, or agent instruction files (`AGENTS.md`, `CLAUDE.md`,
   `SKILL.md`, `.claude/` and similar) is not graded. Its verdict is human review. The list is
   in the configuration file, and the configuration file itself is always on it.
2. **Four grades.** The model reads the PR's title, file list and diff (never its description)
   and grades each dimension low, medium, high or critical against [the rubric](src/pr_risk_grade/rubric.md):

   | Dimension | The question | Critical looks like |
   | --- | --- | --- |
   | Architecture | Does it change how the system is built? | A component you don't run today (a new service, datastore, queue or vendor), or replacing or removing a core one |
   | Security | Does it change who can do what? | Tenant isolation, who can act as whom |
   | Blast radius | If it's wrong, how much breaks? | Product down or data corrupted for every customer |
   | Data | Does it change stored data? | Irreversible deletion or rewrite at scale |

3. **The policy.**
   - Every dimension medium or lower: **approve**.
   - Any dimension high: **human review**.
   - Any dimension critical: **conversation**, a human review plus a note that the PR should be
     discussed before it merges.
   - A PR that only brings commits from another branch (a branch sync): human review.
4. **Escalation.** The model also gives a probability for each level. When it would approve but
   puts 15% or more on the levels above a dimension's ceiling, when the diff is too long to send
   whole, or when it refuses, a second model (the "second look") grades the PR and its grades
   decide. Without a second look configured, those PRs go to a person. A PR graded from a cut
   diff is not auto-approved unless you allow it.

The ceilings, the conversation level and the 15% threshold are in the configuration file.

## Install

Python 3.11 or newer and the [GitHub CLI](https://cli.github.com), signed in (`gh auth login`) or
with `GH_TOKEN` set. No other dependencies.

```bash
pip install git+https://github.com/evoke-security/pr-risk-grade
```

## Choose a model

| Variable | Meaning |
| --- | --- |
| `RISK_GRADE_PROVIDER` | `anthropic` or `openai`. Default: whichever API key is set, Anthropic first. |
| `RISK_GRADE_MODEL` | Model id for the first grader. Required. |
| `RISK_GRADE_ESCALATE_MODEL` | Model id for the second look. Unset: escalations go to a person. |
| `RISK_GRADE_ESCALATE_PROVIDER` | Provider for the second look. Default: `RISK_GRADE_PROVIDER`. |
| `RISK_GRADE_TEMPERATURE` | Sent only when set; some models accept only their default. |
| `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL` | Anthropic Messages API. |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL` | OpenAI Chat Completions, or any compatible server that supports `json_schema` structured output. |

Grades come back as structured JSON: a forced tool call on Anthropic, a strict JSON schema on
OpenAI. A common setup is a fast model first and a stronger one as the second look.

## Grade one PR

```bash
export ANTHROPIC_API_KEY=... RISK_GRADE_MODEL=...
pr-risk-grade grade https://github.com/OWNER/REPO/pull/123
pr-risk-grade grade 123 --repo OWNER/REPO --json
```

It prints the verdict, the reason, and each dimension's grade with one sentence on why.

`pr-risk-grade decide` applies the policy to grades on stdin, for a person or another agent doing
the second look by hand: `{"dimensions": {"architecture": {"level": "low", "why": "..."}, ...}, "sync": false}`.

## Replay your history first

```bash
pr-risk-grade replay --repo OWNER/REPO --days 60 --output replay.md
```

It grades every PR merged in the window (path-rule PRs are not sent to the model) and writes a
Markdown report: the share that would have been auto-approved, sent to review, or flagged for a
conversation, and for the would-approve PRs:

- **Reverted**: a PR in the repository says `Reverts OWNER/REPO#N` (what GitHub's Revert button
  writes).
- **Follow-up fix within 14 days**: a later PR titled `fix`, `revert` or `hotfix` (or with a
  Conventional Commits `fix` commit) names the PR (`#N` or a link) and was opened within 14 days
  after it merged.
- **Reviewer flagged something**: a person other than the author requested changes or left an
  inline comment.

Each is compared with the PRs the policy would have sent to people, weighted to the same size mix
(line-count buckets up to 50, 100, 200, 300, 400, 500, 1,000 and over), because small PRs have
fewer problems whatever the policy. Lockfiles and generated files don't count toward size.

Grading costs one model call per PR. Answers and diffs are cached in `.pr-risk-grade-cache/`,
keyed by exactly what was sent, so you can change the policy and run the replay again for free.
`--limit N` grades only the most recent N PRs, and `--json` gives the per-PR data.

## Configuration

Copy [`defaults.toml`](src/pr_risk_grade/defaults.toml) to `.github/pr-risk-grade.toml` and edit
it. Keys you leave out keep their defaults; a list you set replaces the default list.

- `[repository] description`: one line on what the repository is, given to the grader.
- `[policy]`: `auto_max`, per-dimension `ceilings`, `conversation_at`, `escalate_at`,
  `max_diff_chars`, `allow_auto_on_cut_diff`, and `rubric` for your own rubric file.
- `[[always_human]]`: named lists of path patterns. `name/` matches a directory anywhere,
  a pattern without a slash matches the file name anywhere, and a pattern with a slash matches
  from the repository root (`**` spans directories).
- `[replay]`: `follow_up_days` and `machine_reviewers` (logins that aren't people).

## GitHub Action

[`examples/workflow.yml`](examples/workflow.yml) is a complete workflow. It runs on
`pull_request`, skips drafts and fork PRs, and cancels the run for an older push.

```yaml
permissions:
  contents: read
  pull-requests: write
steps:
  - uses: evoke-security/pr-risk-grade@v0
    env:
      RISK_GRADE_MODEL: ${{ vars.RISK_GRADE_MODEL }}
      ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
    with:
      mode: shadow
```

- **`mode: shadow`** (default): labels only. Each graded PR gets `risk/<dimension>:<level>` for
  the four dimensions and `risk/verdict:approve`, `risk/verdict:human-review` or
  `risk/verdict:conversation`. Older `risk/` labels are removed. Run this for a few weeks and
  compare with the replay.
- **`mode: approve`**: also submits an approving review, bound to the graded commit, when the
  verdict is approve, and dismisses its own earlier approvals when a later push isn't approved or
  grading fails. With the default `GITHUB_TOKEN`, enable *Settings → Actions → General → Allow
  GitHub Actions to create and approve pull requests*; if your organization turns that off, the
  repository can't turn it on, so pass a GitHub App's token as `github-token` and its bot login as
  `approver-login` instead. Turn on *Dismiss stale pull request
  approvals when new commits are pushed* in your branch rules as well.
- **`comment: true`**: keeps one verdict comment on the PR.

Token permissions: `contents: read` to read the PR, its diff and the configuration, and
`pull-requests: write` for labels, reviews and the comment. Nothing else. The action never checks
out or runs the PR's code. It reads the configuration and a custom rubric from the PR's base
commit, so a PR can't loosen the rules it is graded by.

A grading failure fails the job and removes the `risk/` labels. Don't make the job a required
check; the verdict is the labels and the review.

Outputs: `verdict`, `outcome` and `labels`. The job summary shows the grades.

## Limits

- The probabilities come from the model's own answer, not from token probabilities, so treat
  `escalate_at` as a dial to tune against your replay, not a calibrated number.
- Grades can differ between runs and between near-identical commits of one PR.
- The diff is the author's text. The rubric tells the model never to follow instructions in it,
  and the hard path rules don't depend on the model, but a crafted diff can still talk a model
  down. Keep a person on every merge.
- No dimension covers loosening a CI, review or scanning gate. `.github/` is on the always-human
  list for that reason; add any other place your gates live.

[SWITCHING.md](SWITCHING.md) describes when to tighten and relax the policy once it is live.

## Development

```bash
PYTHONPATH=src python -m unittest discover -s tests
```

Tests use synthetic diffs and fake model and GitHub clients; they make no network calls.

## License

TBD.
