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

PRs that touch migrations, `.github/`, infrastructure or agent instruction files (`CLAUDE.md`,
`AGENTS.md`, skills) always go to a person, without asking the model. Everything else is graded
low to critical against [the rubric](src/pr_risk_grade/rubric.md):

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

Shadow mode labels each PR (`risk/security:medium`, `risk/verdict:approve`, ...). Approve mode
also approves when the verdict is approve, and withdraws the approval if a later push changes it.
It needs *Allow GitHub Actions to create and approve pull requests* turned on, or a GitHub App
token passed as `github-token`.

The action needs only `contents: read` and `pull-requests: write`. It never checks out or runs the
PR's code, and it reads its config from the base commit, so a PR can't loosen its own rules.

[SWITCHING.md](SWITCHING.md) covers when to tighten or relax the policy once it's live.

## Limits

- Grades vary between runs, and the model's confidence numbers aren't calibrated. Tune the
  thresholds against your replay.
- A diff written to talk the model down can work. The path rules don't depend on the model, but
  keep a person on every merge.
- Nothing grades changes that loosen CI or review gates, which is why `.github/` always goes to a
  person. Add any other place your gates live.

## Development

```bash
PYTHONPATH=src python -m unittest discover -s tests
```

## License

[Apache 2.0](LICENSE).
