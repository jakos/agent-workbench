# task-flow 0.22.0: close a task that landed by hand

A task stopped by no progress stays `escalated`, because no grant overrides that stop.
A `blocked` task has no way out either. When you finish such a task's work yourself and
merge it into the base, close the task:

```text
/task-flow:task-close <task-id> <commit>
```

`<commit>` is the commit that landed, as 4 to 64 hex digits.

## What the gate checks

- **Your prompt.** The user-prompt hook issues single-use evidence for that task,
  plan, attempt and full commit id. It expires after five minutes. Policy, `--auto`
  and the model cannot close a task.
- **The phase.** Only `escalated` and `blocked` tasks close.
- **The commit.** It must exist, and the task's recorded base branch must contain it
  or point at it.
- **The operation lock.** No other task-flow operation may hold the task.

## What it records

- a `close` event in `gates.jsonl` with `landed: {schema: landed/1, commit, into}`
- phase `done` at the current round, and the History line
  `landed outside task-flow — <sha> on <base>; closed by user`
- the task's open `blocked`, `grant` and `merge` inbox items move to `resolved/`

`/task-flow:task-list --all` shows the phase as `done (landed by hand)`.
`/task-flow:task-doctor` has a new `tasks` row that counts tasks per phase and names
the ones that landed by hand.

## Known limits

- The task has no APPROVED review, so `prune_task.py` refuses it. Remove its worktree
  and branch by hand.
- The command is Claude Code only. Codex has no prompt hook for it.
