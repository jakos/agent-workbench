# task-flow 0.21.1: in-place tasks run on their own branch

A task with `worktree: none` could run every round on its base branch. Creating
`task/<id>` was only an instruction to the orchestrator, and no gate checked for it.
With `merge = "auto"`, Finish could then commit straight onto the base and skip the
fast-forward merge gate.

## Creating the branch

In-place tasks (`- worktree: no` in `.claude/task-flow.md`, or a worktree that failed)
now start from a controlled command, the sibling of `create-worktree`:

```
phase_gate.py create-branch --task-dir <absolute-task-dir>
```

- Runs at `approved` or `baseline` round 0, under the operation lock.
- Refuses when the repository root has uncommitted changes outside `.work/`.
- Creates `task/<id>` from the recorded base, or switches to it when it already exists
  and descends from the base. It never re-creates the branch.
- Records the baseline transition with `worktree: none` in `gates.jsonl`.

## The gates

Under configured policy, an in-place task is refused unless `task/<id>` exists and is
checked out in the repository root, by exact ref. This applies to:

| Gate | Where |
| --- | --- |
| `transition --to baseline` | `--worktree none`, or none recorded |
| `transition --to implementing` | every round |
| `baseline`, `implement`, `check` | the operation gates |
| `finish` | before any finish side effect, including the commit |

Worktree tasks are unchanged.

## Doctor

`/task-flow:task-doctor` has a new `in-place tasks` row. It warns when an in-place task
from `baseline` to `review-approved` has no `task/<id>` or does not have it checked out,
and when an escalated or blocked one has no branch. It is never a FAIL. A missing branch
means the rounds may have run on the base: create the branch at the commit that holds
the task's work, then check it out before resuming.
