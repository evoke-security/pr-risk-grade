# Tightening and relaxing the policy

Use this once something acts on the verdict, such as a step of your own that approves PRs graded
approve. Treat each week of auto-approved PRs as a lot in acceptance sampling, then move between
policies the way MIL-STD-105 moves a supplier between normal, tightened and reduced inspection.
The thresholds below are the ones we started with. Adjust them to your volume.

## States

| State | Policy |
| --- | --- |
| Shadow | Grades and labels, and nothing acts on the verdict. Where you start, and where you go to pause. |
| Normal | The defaults: every dimension medium or lower approves. |
| Tightened | Lower the ceiling of the dimension behind the problem (for example `ceilings = { data = "low" }`), or lower `escalate_at` so more PRs get the second look. |
| Relaxed | Raise one dimension's ceiling, or apply the policy to another repository. One change at a time. |

## A bad week

A week is bad if a PR the policy approved:

- gets reverted (write up why within a week)
- is the cause of a severity 1 or 2 incident

It's also bad if the weekly spot check, where a person reads five approved PRs after they merge,
would have asked for changes on more than one in ten. Or if the four-week follow-up fix rate runs
more than 5 points above reviewed PRs of the same size.

## Switching rules

| MIL-STD-105 | Here |
| --- | --- |
| Normal → tightened: 2 of 5 consecutive lots rejected | Two bad weeks within five: tighten. Two reverts within four weeks: go straight to Shadow. |
| Tightened → normal: 5 consecutive lots accepted | Five clean weeks in a row: back to Normal. |
| Normal → reduced: 10 consecutive lots accepted, steady production, and the responsible authority approves | Relax only after at least ten clean weeks (four at the earliest, with a month of live data), follow-up fixes at or under reviewed PRs, and sign-off from whoever owns the decision. |
| Reduced → normal: a lot rejected, or production irregular or delayed | Any bad week, or any irregular production (below): back to Normal. |
| Discontinue after 5 rejected lots on tightened inspection | Five bad weeks while tightened, or any severity 1 or 2 incident: Shadow until the postmortem decides. |

## Irregular production

A change to the model, the provider, the rubric, the prompt, the policy settings or this tool's
version is a new production process. When one ships:

- reset the clean-week count to zero
- drop from Relaxed to Normal
- run `pr-risk-grade replay` with the new setup before approvals resume (the cache is keyed by the
  exact prompt and model, so the new setup gets graded fresh)

## Review dates

Put three dates on the calendar when approvals go on. At week 4, decide whether to keep, tune or
pause. At week 8, with a month of live data behind you, consider relaxing. By week 12, settle on a
steady state or go back to Shadow.
