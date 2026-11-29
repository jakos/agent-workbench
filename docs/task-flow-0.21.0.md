# task-flow 0.21.0: approved tasks merge into their base

Until 0.20.1, `merge` in `.claude/task-flow.policy.toml` was parsed and shown, but
nothing ran it. Every approved task stayed on `task/<id>`, and you merged it by hand.
In 0.21.0, Phase: finish runs `scripts/merge_task.py` after the finish commit. It
fast-forwards the task into its base branch when policy allows it.

## When it merges

| `merge` | What happens |
| --- | --- |
| `auto` | Every approved task is merged. |
| `auto-low-risk` | Only a task whose final review says `risk: low` is merged. |
| `ask` | An interactive run asks you. An autopilot or epic run writes a `merge` inbox item and carries on. |

Nothing is merged in three cases:
- there is no policy file (today's behaviour)
- only a user-level policy file exists: a file in your home folder never moves a
  repository's branches
- publication is opted in: those tasks reach `main` through pull requests

A base branch that tracks a remote (`<base>@{upstream}`) is left alone too: such a
branch belongs to a shared repository, so the task should reach it through a pull
request. A `merge` inbox item says so, and the run carries on. Set
`merge_with_remote = true` in the project policy file to fast-forward such a branch
locally anyway. task-flow still never pushes. The key is a boolean, `false` by
default. No preset sets it, and a user-level policy file may not set it. Northwild's
`main` has no upstream, so it merges.

The `autonomous` preset sets `merge = "auto-low-risk"`. Projects that use it now get
automatic merges of low-risk tasks. Set `merge = "ask"` to keep merging by hand.

## How it merges

- **Fast-forward only, in the root checkout.** It never creates a merge commit,
  rebases, forces, pushes or touches a remote.
- **The gate checks the task before Git moves.** `phase_gate.py merge-check` checks the
  gate log, plan approval, the APPROVED review and the recorded finish.
- **Refusals change nothing.** The merge is refused, and a `merge` inbox item names the
  command to merge by hand, when:
  - the root checkout is on another branch
  - the base has diverged
  - local work sits at a path the merge writes: a tracked change, or an untracked or
    ignored file
- **Your other uncommitted files stay where they are.**
- **Each merge is recorded.** `phase_gate.py merge` checks that the base contains the
  task's tip. It then writes `merged — <sha> into <branch>; source policy|user` to
  History and `gates.jsonl`, and closes the `merge` inbox item.

## Stacked tasks and epics

A task based on `task/<parent>` lands where its parent landed. It waits while the parent
is unmerged. After a parent is merged, `autopilot.py base` returns the updated base
branch rather than `task/<parent>`, so the next unstarted task starts from it through the
existing `phase_gate.py rebase` path.

## Exit codes of `merge_task.py`

| Exit | Meaning |
| --- | --- |
| 0 | merged, already recorded, or `merge: off` |
| 1 | not merged and nothing changed: `ask`, `parked` or `waits for` |
| 2 | refused and nothing changed |
| 3 | Git ran but the merge is not recorded; the inbox item says what to check |

`--source user` is your answer to the `ask` question. The orchestrator may pass it only
after your own yes in the conversation, and the script refuses it with `--unattended`.

## Other changes

- `merge` is a new inbox kind.
- `/task-flow:task-doctor`'s `policy.toml` row opens with the merge state: `off`, `asks`
  or `active`.

## Known limits

- `--source user` is an argument, not a witnessed approval. In an interactive run a
  model could type it without asking you. History would then say `source user`. This
  is the same trust as acting on an `ask` answer for push.
- A merge that Git completes but the gate cannot record exits 3. It is not rolled back.
- If the process dies between writing `gates.jsonl` and `status.md`, the History line
  can be missing while the gate log has the record.
