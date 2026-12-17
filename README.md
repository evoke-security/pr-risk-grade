# pr-risk-grade

pr-risk-grade asks a language model to grade a code change's risk on four dimensions, then says
whether it's low-risk enough to approve without a person. A replay command shows you what it would
have said about your last N days of merged PRs, and how those PRs turned out.

It only grades. What happens with the verdict (labels, an approval, a merge rule) is up to you and
your code host.

## Try it on your history

```bash
pip install git+https://github.com/evoke-security/pr-risk-grade
export ANTHROPIC_API_KEY=... RISK_GRADE_MODEL=...   # or OPENAI_API_KEY
pr-risk-grade replay --repo OWNER/REPO --days 60 --output replay.md
```

The report gives the share of PRs it would have approved, and whether those PRs were later
reverted, needed a follow-up fix, or drew review comments, compared with same-size PRs people
reviewed. Answers are cached, so you can change the policy and rerun for free.

Replay reads history from GitHub. It needs Python 3.11+ and the [GitHub CLI](https://cli.github.com),
signed in. `pr-risk-grade --help` lists the other settings, including a second model for doubtful
cases (`RISK_GRADE_ESCALATE_MODEL`).

## Grade one change

```bash
pr-risk-grade grade https://github.com/OWNER/REPO/pull/123
git diff origin/main...HEAD | pr-risk-grade grade --diff - --title "Add invoice export" --json
```

The second form takes any `git diff`, so it works in GitLab CI, Bitbucket, Gerrit or a pre-push
hook. `--json` gives the verdict and the grades for your pipeline to act on.

## How a change is decided

Changes that touch migrations, CI config, infrastructure, or agent and editor config
(`CLAUDE.md`, skills, `.vscode/`) go to a person without asking the model. Renaming a file out of
one of those paths counts as touching it. Everything else is graded low to critical against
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

[`examples/workflow.yml`](examples/workflow.yml) labels every PR with its grades and verdict
(`risk/security:medium`, `risk/verdict:approve`, ...) and writes them to the job summary:

```yaml
- uses: evoke-security/pr-risk-grade@v0   # pin to a commit SHA
  env:
    RISK_GRADE_MODEL: ${{ vars.RISK_GRADE_MODEL }}
    ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
```

It needs only `contents: read` and `pull-requests: write`, never checks out or runs the PR's code,
and reads its config from the base commit, so a PR can't loosen its own rules. The example runs on
`pull_request_target` so a PR can't edit the job that grades it either.

The action never approves. Its `verdict` and `head` outputs are there for a step of your own that
does. If you add one, give it a token that only that job can use (a GitHub App's, kept in an
environment limited to your default branch), and approve `head`, the commit that was graded.
Turning on GitHub's "Allow GitHub Actions to create and approve pull requests" instead lets any
workflow approve, including one a PR adds to itself. [SWITCHING.md](SWITCHING.md) covers when to
tighten or relax the policy once something acts on it.

## Limits

- Grades vary between runs, and the model's confidence numbers aren't calibrated. Tune the
  thresholds against your replay.
- A diff written to talk the model down can work. The path rules don't depend on the model, but
  keep a person on every merge.
- Nothing grades changes that loosen CI or review gates, which is why `.github/` always goes to a
  person. Add any other place your gates live.
- Anyone with triage access can add a `risk/` label, so never gate merges on a label.
- Replay keeps diffs and model answers in `.pr-risk-grade-cache/`. Keep it out of git.

## Development

```bash
PYTHONPATH=src python -m unittest discover -s tests
```

## License

[Apache 2.0](LICENSE).
