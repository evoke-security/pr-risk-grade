# pr-risk-grade

pr-risk-grade asks a language model to grade a pull request's risk on four dimensions, then
decides whether the PR can be auto-approved, needs a normal review, or should be talked through
before it merges.

Before you turn any of that on, `pr-risk-grade replay` grades the PRs your repository merged in the
last N days and tells you what share it would have approved and how those PRs turned out.

The tool adds labels and, in approve mode, an approving review. It never merges; a person still
does that.

## How a PR is decided

1. Some paths always go to a person. A PR that touches a database migration, `.github/`,
   infrastructure or deploy files, or agent instruction files (`AGENTS.md`, `CLAUDE.md`,
   `SKILL.md`, `.claude/` and similar) skips the model and goes to human review. The list lives
   in the configuration file, and the configuration file itself is always on it.
2. Everything else gets four grades. The model reads the PR's title, file list and diff (never
   its description) and grades each dimension low, medium, high or critical against
   [the rubric](src/pr_risk_grade/rubric.md):

   | Dimension | The question | Critical looks like |
   | --- | --- | --- |
   | Architecture | Does it change how the system is built? | A component you don't run today (a new service, datastore, queue or vendor), or replacing or removing a core one |
   | Security | Does it change who can do what? | Tenant isolation, who can act as whom |
   | Blast radius | If it's wrong, how much breaks? | Product down or data corrupted for every customer |
   | Data | Does it change stored data? | Irreversible deletion or rewrite at scale |

3. The policy turns grades into a verdict:
   - every dimension medium or lower: approve
   - any dimension high: human review
   - any dimension critical: conversation, which is a human review plus a note asking for the PR
     to be discussed before it merges
   - a branch sync (a PR that only brings over commits from another branch): human review
4. Doubtful approvals get a second look. Along with each grade, the model gives a probability for
   every level. If it would approve but puts 15% or more on levels above a dimension's ceiling, a
   second model grades the PR and its grades decide. The same happens when the diff is too long
   to send whole or the first model refuses. With no second model configured, those PRs go to a
   person. A PR graded from a cut diff is never auto-approved unless you allow it.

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

On OpenAI the grades come back through a strict JSON schema. On Anthropic they come back through a
forced tool call, or, for models that reject forced tool calls (Sonnet 5.5 does), an offered tool
the prompt asks the model to use. We tested with Claude Haiku grading first and Sonnet as the
second look.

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
- **`mode: approve`**: when the verdict is approve, also submits an approving review tied to the
  graded commit. If a later push isn't approved, or grading fails, it dismisses its own earlier
  approvals. With the default `GITHUB_TOKEN` you need to enable *Settings → Actions → General →
  Allow GitHub Actions to create and approve pull requests*. An organization can block that
  setting for all its repositories; if yours does, pass a GitHub App's token as `github-token`
  and the app's bot login as `approver-login`. Also turn on *Dismiss stale pull request approvals
  when new commits are pushed* in your branch rules.
- **`comment: true`**: keeps one verdict comment on the PR.

The token needs `contents: read` (the PR, its diff, the configuration) and `pull-requests: write`
(labels, reviews, the comment), and nothing more. The action never checks out or runs the PR's
code. It reads the configuration and any custom rubric from the PR's base commit, so a PR can't
loosen the rules it is graded by.

If grading fails, the job fails and the `risk/` labels come off. Don't make the job a required
check. The labels and the review carry the verdict.

Outputs: `verdict`, `outcome` and `labels`. The job summary shows the grades.

## Limits

- The probabilities are numbers the model writes in its answer. They aren't token log-probs and
  they aren't calibrated, so set `escalate_at` by looking at what your replay escalates.
- Grades can differ between runs and between near-identical commits of one PR.
- The diff is the author's text. The rubric tells the model never to follow instructions in it,
  and the hard path rules don't depend on the model, but a crafted diff can still talk a model
  down. Keep a person on every merge.
- No dimension covers loosening a CI, review or scanning gate. `.github/` is on the always-human
  list for that reason; add any other place your gates live.

Once approvals are live, [SWITCHING.md](SWITCHING.md) covers when to tighten the policy and when
to relax it.

## Development

```bash
PYTHONPATH=src python -m unittest discover -s tests
```

Tests use synthetic diffs and fake model and GitHub clients; they make no network calls.

## License

TBD.
