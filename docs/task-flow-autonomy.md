# task-flow 0.20.0: carry on, record, ask later

task-flow 0.19.0 removed the stops that blocked every task. Some stops still remain:
decisions that only a human can make. In 0.20.0, task-flow no longer waits at those
stops. It parks the item, records what it did and why, and continues with work that
does not depend on it. It then asks you once, in one place. Every human-only authority
stays human-only unless your project's policy file says otherwise, and even then only
a bounded number of times.

## The decision inbox

When a task reaches a decision that only you can make, the orchestrator writes one file,
`.work/_inbox/<task>-<kind>.md`. The file names the task, when it was parked, why, the
evidence paths, and the exact command for you to type. `/task-flow:task-inbox` lists
the open items, oldest first, in its reply.

| Kind | Written when | You type |
| --- | --- | --- |
| `approve` | the plan needs your approval | `/task-flow:task-approve <id>` |
| `blocked` | a plan or implementation reported `BLOCKED`, or a run made no progress | answer in `task.md`, then `/task-flow:task-plan <id>` |
| `grant` | the round cap was reached | `/task-flow:task-grant <id> <ceiling>` |
| `retry` | an epic member failed | `/task-flow:task-epic retry <epic> <id> --authorized` |
| `release` | a release needs approval in an unattended run | `/task-flow:task-release` |
| `recover` | the gate log is torn, or `status.md` no longer matches it | the recovery command, or restore the named fields |
| `question` | anything else | the answer |

The inbox grants nothing. An item closes when its own gate event lands: the approval,
the grant, the re-plan's approval, the retry, or the recovery.

`autopilot.py next` now parks a failed task in `--semi` and `--full` runs alike.
- Independent tasks still run.
- Dependent tasks wait.
- When nothing is runnable, it returns `wait-inbox: <n> items`.

Wrong direction (two failures in a row), burn rate and budget still stop the run.

## Bounded automatic recovery

Four integer keys in the project's `.claude/task-flow.policy.toml` allow trusted code
to act without you.
- Each key is 0 by default in the plugin template and may be at most 2.
- Each is project-only: the user file refuses them.
- No preset sets them.
- This repository sets each to 1.

- `auto_replan`: after `BLOCKED`, the gate appends the reason to `task.md` as
  `## Revision <n>` and archives the old rounds. It then resets the task, and the
  planner runs again. The new plan is approved the way policy says. Policy never
  approves the plan the re-plan replaced. After implementation has started, the tree
  must be clean.
- `auto_extra_rounds`: at the round cap, the gate grants one more round, but only when
  the failing set of the last round is a strict subset of the round before. It records
  this like your grant, with the source `policy`.
- `auto_epic_retry`: `epics.py retry --policy` resets a failed epic member like your
  `--authorized` retry. It never resets one that stopped on no progress.
- `auto_torn_tombstone`: a torn final `gates.jsonl` line that is not valid JSON moves
  to `gates.jsonl.torn`.

What the keys never permit:
- approving a plan by themselves
- a release
- recovering a gate-log line that parses as JSON
- extending a no-progress stop

These stay with you.

## Plans state their known limits

A plan may add `## Known limits`. A criterion that makes a universal claim (all,
every, never, whole, guarantee, any platform) names its limits there, or narrows the
claim. `role_contracts.py` warns when such a claim has no limits; the warning never
refuses the plan. The reviewer treats a gap inside a stated limit as a suggestion, not a
blocker. Without this, five review rounds of `process-tree-cleanup` each found one more
case of a promise no plan could keep.

## Enforcement at transitions

The `phase_gate.py` hook no longer reads shell text for `status.md` writes or script
invocations. That text matching caused the false refusals in DE01, DE14 and the
Northwild stops.

On Bash and PowerShell the hook keeps:
- the witness checks
- the separate-terminal recovery check
- the finish gate on a raw `git commit` in task context
- the role rules (agents do not commit or push)

Every transition and protected action instead compares `status.md`'s phase, round and
plan approval with the last allowed decision in `gates.jsonl`. It also refuses a new
attempt that neither the log nor the epic's History can explain. A mismatch is refused
and parked as a `recover` item. Hand edits become detectable rather than impossible.
`gates.jsonl` stays the authority. The known limits are listed in the
[dead-ends audit](task-flow-dead-ends.md) under DE14.

The Claude implementer now returns its `Log:` and `BLOCKED:` lines in its report, and
the orchestrator records them (DE07).

Changes to the enforcement code itself are made on a normal branch, outside task-flow.
The planner blocks a task that would change them.

## Removed and frozen

- **Removed:** `metrics.py`, `pr_review.py` (with its workflow, bench and `REVIEW.md`)
  and `sdlc_status.py`. None of them is on the plan → review path, and none was in use.
  A `[metrics]` table in a policy file is now refused.
- **Frozen**, which means fixes only: `sandbox.py` and `publish_task.py`. Their open
  follow-up tasks should not be started.
