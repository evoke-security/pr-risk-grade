# pr-risk-grade

pr-risk-grade asks a language model to grade each pull request's risk on four dimensions, then
auto-approves the low-risk ones and sends the rest to a person. A replay command shows you what it
would have done to your last N days of merged PRs before you turn anything on. It never merges.

## Try it on your history

```bash
pip install git+https://github.com/evoke-security/pr-risk-grade
export ANTHROPIC_API_KEY=... RISK_GRADE_MODEL=...   # or OPENAI_API_KEY
pr-risk-grade replay --repo OWNER/REPO --days 60 --output replay.md
```

The report gives the share of PRs it would have approved, and whether those PRs were later
reverted, needed a follow-up fix, or drew review comments, compared with same-size PRs people
reviewed. Answers are cached, so you can change the policy and rerun for free.

Needs Python 3.11+ and the [GitHub CLI](https://cli.github.com), signed in.
`pr-risk-grade --help` lists the other settings, including a second model for doubtful cases
(`RISK_GRADE_ESCALATE_MODEL`).

## How a PR is decided

PRs that touch migrations, CI config, infrastructure, or agent and editor config (`CLAUDE.md`,
skills, `.vscode/`) go to a person without asking the model. Renaming a file out of one of those
paths counts as touching it. Everything else is graded low to critical against
[the rubric](src/pr_risk_grade/rubric.md):

| Dimension | Critical looks like |
| --- | --- |
| Architecture | A new service, datastore, queue or vendor, or removing a core component |
| Security | Tenant isolation, who can act as whom |
| Blast radius | Product down or data corrupted for every customer |
| Data | Irreversible deletion or rewrite at scale |

All medium or lower: approve. Any high: human review. Any critical: human review plus a note to
talk it through first. When the model is unsure about an approval, a second model decides, or a
person if you haven't set one.

Thresholds and path lists live in [`defaults.toml`](src/pr_risk_grade/defaults.toml); copy it
to `.github/pr-risk-grade.toml` to change them.

## GitHub Action

Start from [`examples/workflow.yml`](examples/workflow.yml):

```yaml
- uses: evoke-security/pr-risk-grade@v0
  env:
    RISK_GRADE_MODEL: ${{ vars.RISK_GRADE_MODEL }}
    ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
  with:
    mode: shadow   # labels only; switch to approve when you trust it
```

Shadow mode labels each PR (`risk/security:medium`, `risk/verdict:approve`, ...). The example runs
on `pull_request_target`, so the job that grades a PR comes from the base branch and the PR can't
edit it. That's safe because the action never checks out or runs the PR's code. It needs only
`contents: read` and `pull-requests: write`, and reads its config from the base commit.

### Approve mode

Approve mode adds an approving review, pinned to the graded commit, when the verdict is approve and
the PR targets the default branch (or one listed in `base-branches`). It withdraws its approvals
whenever it doesn't approve the current head, including when a run fails partway.

Before you switch it on:

- Approve with a GitHub App, not `GITHUB_TOKEN`. The repository setting that lets `GITHUB_TOKEN`
  approve applies to every workflow, including one a PR adds to itself under `pull_request`,
  which can then approve itself without this action. Keep the app's key in an environment that
  only the default branch can deploy to, so only this job can mint the token:

  ```yaml
  jobs:
    grade:
      environment: pr-risk-grade   # deployment branches: default branch only
      steps:
        - id: app
          uses: actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc # v3.4.0
          with:
            app-id: ${{ vars.RISK_GRADE_APP_ID }}
            private-key: ${{ secrets.RISK_GRADE_APP_KEY }}
        - uses: evoke-security/pr-risk-grade@<commit sha>
          env: # the model settings from the example
          with:
            mode: approve
            github-token: ${{ steps.app.outputs.token }}
            approver-login: your-app[bot]
  ```

- Turn on *Dismiss stale pull request approvals when new commits are pushed* in the branch rules.
  Without it, a push the action never sees (a commit with `[skip ci]`, say) keeps the previous
  commit's approval.
- Pin the action to a commit SHA. It holds a token that can approve PRs.

If `approver-login` doesn't match the app, the action withdraws the approval it just gave and fails,
because it couldn't find its approvals to withdraw later.

[SWITCHING.md](SWITCHING.md) covers when to tighten or relax the policy once it's live.

## Limits

- Grades vary between runs, and the model's confidence numbers aren't calibrated. Tune the
  thresholds against your replay.
- A diff written to talk the model down can work. The path rules don't depend on the model, but
  keep a person on every merge.
- Nothing grades changes that loosen CI or review gates, which is why `.github/` always goes to a
  person. Add any other place your gates live.
- Anyone with triage access can add a `risk/` label, so gate merges on the review, never on a
  label.
- Replay keeps diffs and model answers in `.pr-risk-grade-cache/`. Keep it out of git.

## Development

```bash
PYTHONPATH=src python -m unittest discover -s tests
```

## License

[Apache 2.0](LICENSE).
