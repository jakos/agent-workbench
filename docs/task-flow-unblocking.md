# task-flow 0.19.0: removing the stops that blocked every task

By late November 2026 almost every task-flow task stopped for reasons unrelated to its
own work. This branch removes those stops by hand, outside the task-flow process,
and ships them as task-flow 0.19.0. It makes the workflow more automatic. No
human-only gate was loosened.

## What blocked task-flow

1. **Hooks guessed from shell text.** The witness guard refused any command that
   held a "mutating" word or a `>` when an operand was `.`, `..`, `.work` or a glob.
   All of these were ancestors of `.work/.approval-witnesses/`. That refused
   `git checkout -b`, `grep … 2>&1`, `sed -n … *.py` and `rm *.tmp` (DE01). A
   reviewed fix for `cat …/status.md 2>&1` (DE14) never reached `main`.
2. **The dual-host change disabled native Claude roles.** Every `task-flow:*`
   subagent was refused while `.codex/task-flow.models.toml` existed. That turned
   off the Claude route in this repository.
3. **Validators refused output instead of repairing it.** Reviews that wrote
   `none — explanation` (DE05), plans with indented step continuations (DE06),
   oversized review packages, baselines that failed as expected, and routes changed
   between rounds (DE08) all stopped the run until a human stepped in.

## What changed

- **Status-hook fix landed** (DE14). The reviewed commit from
  `hook-status-read-false-positive` is cherry-picked. Reads of `status.md` with a
  redirect pass. Every write form stays refused.
- **Approval witnesses moved out of the repository** (DE01). They now live in
  `~/.claude/task-flow/approval-witnesses/<repo-hash>/`. No repository path is an
  ancestor, so the word-and-glob ancestor rule is deleted. Still refused:
  - issuing a witness from model tools
  - any mutating command that names the witness storage
  - mutating operands inside the root or on `~/.claude` and `~/.claude/task-flow`
  - assigning `TASK_FLOW_WITNESS_DIR`, `HOME` or `USERPROFILE`
- **One PreToolUse process** (DE19). `phase_gate.py hook` also runs the role rules
  of `guard.py`, which halves the `uv` start-up cost on every Edit, Write and shell
  call.
- **No dual-host refusal.** The rule is now one task, one host. The implementer host
  pin already refuses a second host on a task that is implementing, checking or
  reviewing.
- **Contracts accept natural output.**
  - Scope `none — …` on one line approves; any other Scope text still blocks.
  - Indented step continuation lines are accepted.
- **Reviewer diff is compacted before refusing.** When the package is over the
  limit, the diff is rebuilt once with `--unified=0`. Every changed line and every
  full touched file stay.
- **Routes re-pin at a round boundary** (DE08).
  - A changed model configuration between implementer rounds is re-pinned and
    recorded in History, for both the routing pin and the host pin.
  - A change during a round is still refused.
  - A plan change is always refused.
- **Baselines may fail without parseable detail.** Such a failure is recorded as a
  pre-existing `unparsed baseline failure`. The reviewer sees the raw `checks-0.md`
  section.

## What was parked

`process-tree-cleanup` (job-object process-tree kills, DE10/DE13) has 2,751 lines
staged in core runners and is rated high-risk. Its work is saved as a WIP commit on
`task/process-tree-cleanup`, not landed. Finishing it needs two more changes:

- report escaped POSIX descendants as `unknown`
- correct the guarantee wording in the dead-ends audit

## Deliberately not changed

The round cap, plan approval, grants, release and the approval-witness semantics
stay human-only, exactly as before. A witness is still issued only by the real
user-prompt hook and is still single-use. `onFailure: block` stays on every hook.

## What comes next

- **A decision inbox:** collect the questions that need a human, so an unattended
  run can park a task instead of stopping.
- **Automatic re-plan** after a `BLOCKED` result.
- **A strip/freeze list** for low-value surface (done in 0.20.0: three unused
  subsystems removed, sandbox and publication frozen), and slimming `epics.py`.
- **Finishing `process-tree-cleanup`** as its own reviewed change.

The per-path details are in the [dead-ends audit](task-flow-dead-ends.md).
