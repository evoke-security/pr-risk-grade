# Tightening and relaxing the policy

Once approvals are on, treat each week of auto-approved PRs as a lot in acceptance sampling and
switch between policies the way MIL-STD-105 switches between normal, tightened and reduced
inspection. The thresholds below are the ones the original deployment used; adjust them to your
volume.

## States

| State | Policy |
| --- | --- |
| Shadow | `mode: shadow`. Grades and labels, no approvals. Where you start, and where you go to pause. |
| Normal | The defaults: every dimension medium or lower approves. |
| Tightened | Lower the ceiling of the dimension behind the problem (for example `ceilings = { data = "low" }`), or lower `escalate_at` so more PRs get the second look. |
| Relaxed | Raise one dimension's ceiling, or apply the policy to another repository. One change at a time. |

## A bad week

A week is bad when any of these happens to a PR the policy approved:

- it is reverted (write up why within a week);
- a severity 1 or 2 incident is traced to it;
- the weekly spot check, where a person reads five approved PRs after they merge, would have asked
  for changes on more than one in ten.

Also watch the four-week follow-up fix rate: more than 5 points above same-size reviewed PRs
counts as a bad week.

## Switching rules

| MIL-STD-105 | Here |
| --- | --- |
| Normal → tightened: 2 of 5 consecutive lots rejected | Two bad weeks within five: tighten. Two reverts within four weeks: go straight to Shadow. |
| Tightened → normal: 5 consecutive lots accepted | Five clean weeks in a row: back to Normal. |
| Normal → reduced: 10 consecutive lots accepted, steady production, and the responsible authority approves | Relax only after at least ten clean weeks (four at the earliest, with a month of live data), follow-up fixes at or under reviewed PRs, and sign-off from the owner named in your decision record. |
| Reduced → normal: a lot rejected, or production irregular or delayed | Any bad week, or any irregular production (below): back to Normal. |
| Discontinue after 5 rejected lots on tightened inspection | Five bad weeks while tightened, or any severity 1 or 2 incident: Shadow until the postmortem decides. |

## Irregular production

A change to the model, the provider, the rubric, the prompt, the policy settings or this tool's
version is a new production process. When one ships:

- reset the clean-week count to zero;
- drop from Relaxed to Normal;
- run `pr-risk-grade replay` with the new setup before approvals resume. Cached answers are keyed by
  the exact prompt and model, so a changed setup is graded fresh.

## Review dates

Put the decision on the calendar at weeks 4, 8 and 12 after approvals go on. Week 4: keep, tune or
pause. Week 8: with a month of live data, consider relaxing. Week 12: settle the steady state or go
back to Shadow.
