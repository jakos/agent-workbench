# task-flow 0.20.1: four small fixes from using 0.20.0

Using 0.20.0 on 2026-11-28 and 2026-11-29 turned up four problems. Each one either
refused normal work or made a repair take several passes. 0.20.1 fixes them and changes
nothing else.

## Reading the witness folder

The guard refused any command that named the witness folder and contained a `>`, so
even `ls ~/.claude/task-flow/approval-witnesses 2>&1` was refused as a mutation. Now a
redirect counts as a write to its target only:
- `2>&1`, `>&2`, `>/dev/null`, `2>$null` and `2>nul` write nothing.
- A plain literal target outside the folder is allowed in a single simple command,
  such as `ls <folder> > out.txt`.
- Every other redirect still counts as a mutation and gets the same checks as before.
  That covers quoted targets, variables, substitutions, globs, and literal targets
  after `;`, `&`, `|`, a newline, `cd` or an assignment, any of which could make the
  target an alias of the folder.

Mutating programs, interpreters, issuance and root-variable assignments are refused as
before. An Opus review of the first version of this fix found bypasses through `cd`,
variables, links and line continuations. Each one is now a regression test.

## Freezing a task

There was no way to set aside a task that had not started. A hand edit of the phase
trips the tamper check, so tasks got a "Frozen" note in `task.md` instead. `phase_gate.py`
now has phase `frozen`:

```
phase_gate.py transition --task-dir .work/<id> --to frozen --message "<reason>"
phase_gate.py transition --task-dir .work/<id> --to new --message "<reason>"
```

- Freezing works from `new`, `planned` or `approved`. No plan is needed.
- Unfreezing returns the task to `new` and clears plan approval, because a frozen plan
  may be stale.
- Both are recorded in History and `gates.jsonl`.
- Autopilot, epics and the task list treat `frozen` as not runnable and not failed. It
  never counts towards wrong direction and never pauses an epic. Its dependents wait.

## Epic repairs in one pass

`epics.py validate` printed one error per run, so repairing one Northwild epic took
four runs. It now prints every independent error, one per line, still with exit 2. The
other commands still stop at the first error.

## Common hand edits in `epic.md`

- `state: done` is read as `completed`, and the next mutation writes `completed`.
- A dependency on a task outside the epic whose phase is `done` is already satisfied:
  the row becomes a root.
- Still refused: an unknown task, a dependency outside the epic that is not done, two
  parents, forward and cyclic dependencies, and a History timestamp without a zone.
- `/task-flow:task-doctor` has a new `epics` row. It warns with the first error of each
  epic that fails to validate, and it is never a FAIL.
