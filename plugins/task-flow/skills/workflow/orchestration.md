# task-flow orchestration — for the main session

The `/task-flow:*` commands run in the main session and follow these procedures. The
main session **orchestrates**: it creates files, runs subagents, updates `status.md`, and
talks to the user. It never plans, implements or reviews itself — that is what keeps each
role's context fresh.

Formats are defined in `${CLAUDE_PLUGIN_ROOT}/skills/workflow/SKILL.md`.

## Resolving the task

- An argument that names an existing `.work/<id>/` is that task.
- No argument: if exactly one task under `.work/` is not `done`, use it; otherwise list
  them (as `/task-flow:task-status` does) and ask which.
- A task is a `.work/<id>/` with a `status.md`. `.work/_autopilot/` holds autopilot runs
  and `.work/_epics/` holds epics; neither is a task — they have no `status.md` and are
  never listed or picked as one. An argument that names an epic id (`.work/_epics/<id>/`)
  is refused here: use `/task-flow:task-epic` for it, and never create a task whose id
  collides with an epic id (or an epic whose id collides with a task folder).
- Every subagent prompt gives absolute paths: the repository root, `.work/<id>/`, the
  worktree (or "none"), the base ref, and the round number. Nothing else — not this
  conversation, not a summary of earlier rounds.

## status.md

The orchestrator owns the header; agents only append under `## Log`.

`frozen` sets aside a task that has not started (`new`, `planned` or `approved`):
`phase_gate.py transition --task-dir .work/<id> --to frozen --message "<reason>"`.
`--to new --message "<reason>"` unfreezes it and clears plan approval, because a frozen
plan may be stale. Autopilot, epics and the task list treat `frozen` as not runnable and
not failed: it never counts towards wrong direction or pauses an epic, and its
dependents wait. `autopilot.py stack` refuses a frozen task.

```markdown
# Status: <id>
- phase: new | planned | approved | baseline | implementing | checking | reviewing | review-approved | blocked | escalated | done | frozen
- round: 0
- base: <branch or commit the task starts from>
- branch: task/<id>
- worktree: .work/<id>/worktree | none
- plan-approved: no | yes (user, <date>) | yes (--auto, <date>) | yes (policy, <date>)
- last-verdict: none | APPROVED | CHANGES_REQUESTED
## History
- <ISO timestamp> <phase> — <one line>
## Log
```

After every phase, so any run can resume: **edit the header lines in place** and **append
one line at the end of `## History`**. Never rewrite the file from memory and never add a
second `## History` or `## Log` heading — read it, change the lines, keep the rest.

## Policy

### Enforced transitions when policy is configured

These instructions override manual phase/header edits below when `policy.py show`
reports `configured`. Initialize a new status with
`uv run --script "${CLAUDE_PLUGIN_ROOT}/scripts/phase_gate.py" initialize --task-dir <absolute-task-dir> --base <base>`.
For every later phase change, use
`uv run --script "${CLAUDE_PLUGIN_ROOT}/scripts/phase_gate.py" transition --task-dir <absolute-task-dir> --to <phase>`;
add `--round <n>` only when entering implementing. The gate appends transition History;
use its `note --message <one-line-text>` action for implementer Log lines, including
BLOCKED evidence. Never rewrite the protected header. The gate preserves other prose.
The hook no longer inspects shell commands for `status.md` writes; instead every
transition and protected action compares `phase`, `round` and `plan-approved` with the
last allowed decision in `gates.jsonl`, and refuses a new attempt the log cannot
explain (a base, branch or retry line that no logged attempt and epic History
account for); either mismatch writes a `recover` inbox item naming the fields.
`gates.jsonl` stays the authority.

After planning, transition to planned. Approval uses the same script's `approve`
action with `--source policy`, only if policy authorizes that specific plan.
`--source=--auto` is recorded only when policy independently permits automatic
approval; a model-supplied flag never creates authority. For human approval, the user
reviews the current plan and types exactly `/task-flow:task-approve <task-id>`.
Only this real UserPromptSubmit command, with a nonempty session id, issues evidence.
Consume it with
`uv run --script "${CLAUDE_PLUGIN_ROOT}/scripts/phase_gate.py" approve --source user --task-dir <absolute-task-dir>`.
The task id is mandatory; quoted examples, ordinary chat, extra arguments and
model-invoked skill instructions create no authority. Context capture for task-run,
task-check and task-finish remains separate from authorization.
For autopilot and epics, a combined Start response does not authorize configured
user approvals: each plan needing human approval requires its own exact task-approve
command. Existing automatic policy decisions and legacy Start behavior are unchanged.

Evidence is single-use, expires after five minutes, and binds canonical repository,
task, plan digest, resolved attempt and action. Grants also bind their exact ceiling.
It requires a nonempty issuing session; the audit records only the `user-prompt`
channel and an irreversible reference, never the prompt or reusable nonce.
Historical `terminal` authorization audit records remain readable with their existing
meaning; terminal-channel witness files cannot authorize new approvals or grants.
Witnesses live outside the repository, in the witness root
`~/.claude/task-flow/approval-witnesses/` (or an absolute `$TASK_FLOW_WITNESS_DIR`),
one directory per repository. The entire witness root is reserved, including
temporary, lock and consumed files. Never create, edit, replace or delete it, or
`~/.claude` and `~/.claude/task-flow` above it, through model tools, and never assign
`TASK_FLOW_WITNESS_DIR`, `HOME` or `USERPROFILE` in a model command. Operands inside a
repository never resolve there, so ordinary commands on `.`, `.work` or a glob are
not refused. Main-session and agent guards run before role-specific returns.
This protects supported tool surfaces for private single-user sessions with hooks
enabled; it is not a sandbox against arbitrary adversarial code execution.

After expiry, a changed plan/attempt, replay, or missing evidence, report the refusal
and have the user review the current plan and repeat the exact command. Do not call
the issuance hook yourself. Bare consumers never issue evidence or start a challenge.
If the prompt hook is unavailable, there is no human approval or grant fallback.
Existing `--auto`/policy approval may proceed only where policy permits; it never
grants extra rounds or bypasses stop rules.

Evidence is consumed before audit append and status publication. Storage or audit
failure refuses authorization. If the audit append succeeds but status replacement
fails, keep the consumed nonce consumed, fix the filesystem problem, and have the
user issue a fresh approval command.
Retry approval to publish status; do not manually copy audit fields into status or
restore consumed evidence. An interrupted audit tail still requires the separate
`recover --source user --task-dir <absolute-task-dir>` terminal procedure; recovery
does not authorize a plan or grant rounds.

For an unstarted stacked task, compute the required base with `autopilot.py base`
and validate it through
`uv run --script "${CLAUDE_PLUGIN_ROOT}/scripts/phase_gate.py" rebase --task-dir <absolute-task-dir> --base <required-branch>`.
This is a controlled metadata change, not Git rebase. It requires current plan
approval, approved round 0, exactly one eligible persisted run, dispatch permission,
completed dependencies and an existing required local base branch. No task branch,
worktree metadata, worktree directory or audited baseline start may exist yet.
Then create isolation from that validated base. Transition approved to baseline at round 0, using `--worktree .work/<id>/worktree`
when the worktree was created, or `--worktree none` otherwise. Complete checks-0
before routing preparation or implementation. Transition to implementing with
`--round 1`, then checking and reviewing. From checking, only the `fix` action
returns to implementing at the same round (Phase: check, In-round fix loop); a plain
transition refuses that edge. Both Claude and external routes obey these
same gates. Every implementer launch prompt must include exactly one line
`Task directory: <absolute-task-dir>`; context captured from an exact task-run,
task-check or task-finish command must agree. Do not infer identity from agent_type
absence, search for a convenient active task or bypass an ambiguous context refusal.

Rebase preserves approval source, phase, round and extra-round ceilings. Its durable
plan-bound evidence links old and new raw attempt digests to the existing approval;
History prose alone grants nothing. Existing gate logs and unchanged attempt hashes
remain compatible. Changed plan, branch, authorized retry history or an unrecorded
base requires fresh approval. Direct header edits are refused. If status replacement
fails after the decision append, repeat the exact rebase: all prerequisites are
revalidated before completing that recorded mutation. A completed repeat before
isolation preserves status bytes and creates no approval. Audit failure prevents
publication. With no policy, rebase changes nothing; use the legacy header procedure.

After a validated review, transition to review-approved on APPROVED, escalated on
no progress or the round cap, or implementing with the next round otherwise.
BLOCKED evidence permits transition to blocked. An invocation failure stays in the
same phase and round; repeat the invocation after fixing its precondition.
For authorized extra rounds, the user types exactly
`/task-flow:task-grant <task-id> <ceiling>`. The ceiling is a finite integer maximum
round number above the current limit, not a count of extra rounds. Consume with
`uv run --script "${CLAUDE_PLUGIN_ROOT}/scripts/phase_gate.py" grant --source user --ceiling <ceiling> --task-dir <absolute-task-dir>`.
A grant is bound to this plan and resolved attempt, permits only that ceiling,
and cannot bypass no progress or a circuit
breaker. An escalated round-cap task can then transition to implementing; never reset
the attempt or silently raise limits.

**Three-platform Claude authorization smoke check:** optional and outside automated
acceptance. In real Claude sessions on
Windows, macOS and Linux with hooks enabled and supervised policy, create a planned
round-zero task. Record OS/runtime, exact command, observed transition and refusal
evidence for: `/task-flow:task-approve <task-id>` once (approved, user source),
`/task-flow:task-grant <task-id> 4` (ceiling 4), a bare consumer replay (refused),
an edit to the plan after prompt issuance but before consumption (refused), and a
model-side Write to `~/.claude/task-flow/approval-witnesses/` (denied). Use a fresh prompt after
each intended refusal. Fixture tests do not establish real slash-command hook behavior.

Before **any** finish side effect (including SDLC refresh, record generation,
commit or pruning), run `phase_gate.py finish --task-dir <absolute-task-dir>` using
the same uv invocation. Exit 2 leaves the operation unstarted: report its reason,
repair evidence and resume. Only a current APPROVED review with complete AC evidence
and no introduced failures permits finish. Transition to done only after finish;
prune_task.py repeats its own preflight and retains gates.jsonl. No records opt-in is
required to retain the audit log. Legacy repositories keep the procedure below.

Before a gate or dispatch, run
`uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/policy.py" show --project <repo-root> --format json`
and obey `policy/1` values and sources. All policy calls use `--project <repo-root>`;
pass `--isolation active` only with a known active isolation backend, otherwise
`--isolation none` (the current default; no backend is implemented here).
Exit 2 is a precondition refusal: show the exact error, change no phase and fix the
configuration/backend before resuming. Autonomous or required isolation refuses
without an active backend. No policy file in either user or project scope means
legacy behaviour: Finish controls push/pr and `--auto` skips only plan approval as
today. An explicit supervised file always asks, including with `--auto`.

For each plan, run `policy.py plan-risk --plan <plan.md>` and then
`policy.py decide plan-approval --plan <plan.md>`. Auto or auto-low-risk with low
risk records `plan-approved: yes (policy, <date>)`, phase approved, and the preset
and rating in Log. Before `--auto` skips any approval question, also run
`policy.py allow-auto --scope plan-approval --plan <plan.md>`; only exit 0 allows
the skip. Exit 1 means ask approve / edit / cancel and log why (preset, decision,
rating). With no file, allow-auto preserves `yes (--auto, <date>)`; an explicit
policy never gains autonomy from the flag. These rules apply to autopilot and epic
start gates too: query every newly approved plan, ask the combined start question
if any plan needs approval, and preserve existing approvals. Record policy-approved
tasks with the policy provenance, including run id in Log.

The round cap is `min(3, max_rounds)`; no-progress remains mandatory and the five
Stops remain unchanged. Before autopilot creates or resumes a run, take
`autopilot.mode` as its default. `--semi` may reduce full to semi; refuse `--full`
when policy mode is semi. Legacy mode keeps the existing flag behaviour.
`budget_tokens` and `budget_usd` bound command-line budgets: take the smaller
finite value. Persist the token bound in `budget` and record the resolved USD
bound in run History; on resume retain the stricter saved/current limits. Before
dispatch, compare cumulative External USD (including backlog and producer roles)
with the USD bound; unknown spend cannot establish room under a finite bound.
Use the existing token budget checks and obey their ordinary budget stop.
Absent bounds leave command-line budgets unchanged; never increase a saved bound.

With a file, Phase: finish calls `policy.py decide push` and `policy.py decide pr`:
exit 0 permits the action, exit 1 asks. Policy wins over conflicting Finish values;
doctor warns. Local commit and remove-worktree still follow Finish. Merge runs in
Phase: finish step 6 through `merge_task.py`, which calls `policy.py decide merge`
itself. Opt-in push/PR execution uses the external trusted launcher in Phase: finish.
Release skips its approval gate only for `policy.py decide release` returning
`auto (explicit)` (exit 0); every preset and legacy mode asks.

### Closing a task that landed by hand

When an escalated or blocked task's work was finished and merged outside task-flow,
the user closes it with `/task-flow:task-close <task-id> <commit>`. This is the only
way out of `blocked`, and the only way out of a no-progress escalation.

| Requirement | Refused when |
| --- | --- |
| user prompt evidence, single-use, five minutes | missing, expired, replayed, or for another commit, plan or attempt; `--source policy` or `--auto` |
| phase `escalated` or `blocked` | any other phase |
| commit exists and the recorded base (a local branch) contains it or is it | unknown commit, a commit off the base, or a base that is not a local branch |
| the task's operation lock | another task-flow operation owns the task |

Consume with
`uv run --script "${CLAUDE_PLUGIN_ROOT}/scripts/phase_gate.py" close --source user --landed <commit> --task-dir <absolute-task-dir>`.
The gate records a `close` event with `landed: {schema: landed/1, commit, into}` in
`gates.jsonl`, moves the task to `done` at its current round, writes
`landed outside task-flow — <sha> on <base>; closed by user` to History, and resolves
the task's `blocked`, `grant` and `merge` inbox items. `/task-flow:task-list` shows the
phase as `done (landed by hand)`; `/task-flow:task-doctor`'s `tasks` row names it.
The task has no APPROVED review, so `prune_task.py` refuses it: remove its worktree
and branch by hand.

## Choosing each role's model

In a dual-host project (with `.codex/task-flow.models.toml`), the rule is one task,
one host: each task runs in the host that started its implementation. The pin in
`<task-dir>/.implementer-host.json` refuses dispatch through a second host while that task is implementing, checking or
reviewing, so two hosts never drive the same task. Native Claude roles stay available in Claude sessions; external producer and
implementer profiles and the script checker dispatch through the shared
task-operation lock when both hosts should be able to pick up any task.

At the start of every phase that runs a subagent, run `models.py roles` once from the
repository root:

```
uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/models.py" roles --project <repo-root>
```

It prints one JSON object with the five roles (`planner`, `implementer`, `checker`,
`reviewer`, `backlog`); each maps to `{"value": <configured value, or "claude" when unset>,
"kind": "claude" | "profile" | "script", "model": <opus|sonnet|haiku, or null>,
"effort": <low|medium|high|xhigh|max, or null>}`. Exit 2:
show its stderr and end the command without changing `status.md` — a precondition, not a
stop. Pass a role's subagent call the `model` argument when that role's `model` is not
null, and no `model` when it is null (the agent's frontmatter model then applies). With no
`models.toml`, every role is `{"effort": null, "kind": "claude", "model": null, "value": "claude"}` and
nothing changes. A `checker` entry of kind `script` means `scripts/gates.py` runs in
Phase baseline and Phase check (see those phases): never the checker subagent, and never
a silent fallback to it either way — kind `claude` always runs `task-flow:checker`.

The `effort` of a Claude role is its reasoning effort, set by `[roles.effort]` in
models.toml (levels `low`, `medium`, `high`, `xhigh`, `max`). Pass the `effort` argument
on every Claude subagent launch of that role when its `effort` is not null, and no
`effort` when it is null (the subagent's own default then applies, exactly as today).
This covers every task-run phase, autopilot, `--tasks` runs, epics and the backlog
role. `models.py select <role>` prints the same `effort` key; use it the same way for
the planner, reviewer and backlog. The History line that names a Claude role appends it
when set (`claude:opus, effort high`, `claude, effort low`) and is unchanged when it is
null. A profile or `script` role never has an effort, and an invocation-scoped
`--planner <profile>` override reports `effort: null`.

For one invocation-scoped override, `task-plan`, `task-run`, `task-autopilot` and
`task-epic run` accept `--planner <profile>`: resolve it with
`uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/models.py" select planner --override <profile> --project <repo-root>`
(exit 2: show stderr and end the command without changing `status.md` — a precondition,
not a stop). The override must name an **enabled configured profile** of models.toml —
never a free-form model, a `claude:*` value, `script` or a command. The explicit
override wins over the configured `[roles] planner` for that invocation only and is
passed to every newly planned task of an autopilot or epic run; the run's History
records the invocation for audit. Resuming without the flag uses the current
configuration — history is evidence, not a sticky selection — and an existing valid
`plan.md` of a `planned`/`approved` task is never silently replanned. The same `select`
subcommand resolves any role with `--override` (`models.py select <role> [--override
<profile>] --project <repo-root>`, printing `kind`, `method` (`claude` | `api` | `cli`),
`profile`, `model`, `billing`).

## Verification workers

`[gates] workers` in models.toml is a positive integer and defaults to 1 (serial).
The project file `.claude/task-flow.models.toml` overrides the user file
`~/.claude/task-flow/models.toml` key by key. Script checks (`gates.py`), the shared
CI entry point (`verify.py`) and `release.py verify` use this setting. The checker
resolves it from the task's repository root; CI and release use their selected
`--root`, regardless of the caller's working directory.

Workers execute independent commands only. Dependent commands require `workers = 1`;
there is no dependency scheduler. Reports retain input order, numbering, result
classifications and failure excerpts despite out-of-order completion. A failed check
or ordinary worker exception does not omit the other results. The default performs
checks directly on the calling thread, without a thread pool.

Configuration, list validation, authorization and sandbox capture stay before worker
submission, where applicable. Sandboxed commands keep the captured policy and filtered
environment; a sandbox error never starts a host command. Existing per-runner timeout
and exit conventions remain unchanged.

For this repository, full shared-list parity still applies: `.claude/task-flow.md`
and `.claude/task-flow.release.toml` retain the same ordered 29 commands, including
both pinned Ruff checks and plugin validation. `verify.py` refuses disagreement,
missing, duplicate or stale test entries and self-reference before execution.

## Decision inbox

When a task reaches something only a human can decide, the orchestrator does not wait:
it writes one inbox item, records what it did in History, and continues with work that
does not depend on that task. From the repository root:

```
uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/inbox.py" add --task <id> --kind <kind> --why "<one paragraph>" --command "<exact command for the user>" --evidence <path> [--evidence <path>...]
```

One file per open item, `.work/_inbox/<task>-<kind>.md`; adding an open item again
updates it. Kinds and the command each one names:

| Kind | Written at | Command for the user |
| --- | --- | --- |
| `approve` | the approval gate, when policy requires a human | `/task-flow:task-approve <id>` |
| `blocked` | a `BLOCKED` plan or implementer, or no progress | answer in `.work/<id>/task.md`, then `/task-flow:task-plan <id>` |
| `grant` | the round cap | `/task-flow:task-grant <id> <ceiling>` |
| `retry` | a failed epic member | `/task-flow:task-epic retry <epic-id> <id> --authorized` |
| `release` | the release approval gate in an unattended run | `/task-flow:task-release --target <t>` |
| `recover` | an unreadable gate log, or a status header that differs from it (written by `phase_gate.py` itself) | `phase_gate.py recover --source user` in a separate terminal for a torn log; restore the named header fields for a mismatch |
| `merge` | `merge_task.py` did not fast-forward an approved task (policy asks, a parent is not merged, or a refusal) | `git switch <base>`, then `git merge --ff-only task/<id>` (`git merge` when diverged), then `merge_task.py --task-dir .work/<id> --source user` to record it |
| `merge` (base tracks a remote) | the base branch has an upstream and the project policy does not set `merge_with_remote = true` | publish `task/<id>` through a pull request; do not merge it locally |
| `question` | anything else only the user can answer | the answer's destination |

The inbox grants nothing: every authority still needs its own typed command. The gate
resolves the item when the matching event lands — approval, grant, re-plan, epic retry,
recovery, recorded merge or a close of a task that landed by hand — by moving it to `.work/_inbox/resolved/`; `inbox.py resolve --task <id>
--kind <kind>` does the same for a `question` or `release` the user settled. The user
reads all open items with `/task-flow:task-inbox`.

### Bounded automatic recovery (policy keys)

Before writing an inbox item, try the matching recovery. Each one is allowed only by
an integer key in the project's `.claude/task-flow.policy.toml` (0 by default, at most
2, never set by a preset) and is recorded with `source policy`:

- `auto_replan` — after a `BLOCKED` plan or implementer, run
  `uv run --script "${CLAUDE_PLUGIN_ROOT}/scripts/phase_gate.py" replan --task-dir <absolute-task-dir> --message "<the BLOCKED reason>"`.
  The gate appends the reason to `task.md` under `## Revision <n>`, moves the
  previous rounds' evidence to `replans/revision-<n>/` (round metrics are renamed
  `impl-r<n>-<round>.json` and stay in spend accounting), resets the task to phase
  `new`, round 0, unapproved, records `replan — round reset; source policy` in History
  and `gates.jsonl`, and opens a `blocked` item that the new plan's approval closes.
  Then run Phase: plan again; the new plan is approved as Policy says (`auto-low-risk`
  approves it, otherwise an `approve` inbox item), and policy never approves the
  plan the re-plan replaced. After implementation started the tree must be clean,
  because a new baseline must not include abandoned changes. A refusal (the key is
  used up or 0, a dirty tree, or an enforcement change) means: write the `blocked`
  item.
- `auto_extra_rounds` — at the round cap with `CHANGES_REQUESTED`, request the next
  implementing transition anyway. The gate itself grants one more round, recorded like
  a user grant with `source policy`, only when the failing set of the last round is a
  strict subset of the round before, at most `auto_extra_rounds` times per attempt
  (re-plans included). Refused with `round cap`: escalate and write the `grant` item.
  No-progress stops (equal sets) are never extended.
- `auto_epic_retry` — for a failed epic member, run
  `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/epics.py" retry . <epic-id> <id> --policy`.
  It archives the attempt and resets the task like the user's `--authorized` retry,
  recorded as `authorized by policy`. It refuses a member that stopped on no progress
  (or whose round evidence cannot be read): only the user retries those. A refusal
  means: write the `retry` item.
- `auto_torn_tombstone` — applied by the gate itself: a torn final `gates.jsonl` line
  that is not valid JSON is moved to `gates.jsonl.torn` and recorded as
  `recovered — torn final line; source policy`. A torn line that parses as JSON, or
  one beyond the count, writes the `recover` item.

Plan approval, release, the recovery of a parsable gate-log line and no-progress stops
stay human-only: no key permits them.

## Phase: new

1. Read `.claude/task-flow.md` if it exists (format: `${CLAUDE_PLUGIN_ROOT}/templates/task-flow.md`).
2. Make sure `.work/` is ignored: if `.work/.gitignore` does not exist, write it with the
   single line `*`. The workspace then ignores itself — no edit to the repo's `.gitignore`
   and none to `.git/info/exclude`, which Claude Code protects from edits.
3. Id: a ticket id from the request if there is one, else a 3–6 word kebab slug of the
   goal. If `.work/<id>/` exists, or `.work/_epics/<id>/` exists (the id collides with an
   epic), add `-2`, `-3`.
4. If goal or scope is genuinely unclear, ask **at most 2** questions, in one message.
5. Write `task.md` (Goal, Context, Constraints — the user's words, normalized, nothing
   invented) and `status.md` with phase `new`, base = the current branch.

## Phase: plan

0. **Planner selection.** From the repository root resolve the planner for this
   invocation: `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/models.py" select planner [--override <the --planner value>] --project <repo-root>`
   (exit 2: show its stderr and end the command without changing `status.md` — a
   precondition, not a stop). Read the JSON's `kind`, `method`, `profile`, `model`,
   `billing`. With no external planner configured (kind `claude`) the orchestrator
   runs the Claude subagent; `scripts/role_run.py` refuses a Claude role itself.
1. Kind `claude` (value `claude` or `claude:*`, also the result with no config): run
   subagent `task-flow:planner` with the paths (its model and effort as in "Choosing each role's
   model").
   Kind `profile`: from the repository root, in the background (the planning run can
   outlast the Bash tool's foreground limit), run
   `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/role_run.py" --role planner --task-dir <abs .work/<id>> --project <repo-root> --worktree <abs worktree | none> [--profile <value> when --planner was given]`
   and wait. The runner gives the model the same agent body and contract as the Claude
   planner plus a read-only transport adapter, validates the returned artifact against
   the workflow contract and the actual base's gate, makes exactly one repair attempt
   on an invalid result, and atomically publishes only the validated `plan.md`; it also
   writes the invocation metrics `role-planner-<invocation-id>.json`. The model never
   writes files; a CLI producer profile runs through its verified `read_only_command`
   and the host captures the final message. Exit 0: continue at step 2. Exit 3: the
   published `plan.md` is a valid `BLOCKED: yes` plan; step 2 applies unchanged. Exit 1
   or 2: show the one redacted result line, leave phase, round and `status.md`
   unchanged and end the command — a resumable failed precondition, not a stop and not
   a new phase; the same command plans again, and the run never falls back to the
   Claude subagent silently.
2. If `plan.md` starts its open questions with `BLOCKED: yes`: show the questions, set
   phase `new`, try `auto_replan` (Bounded automatic recovery), and otherwise write a
   `blocked` inbox item (Decision inbox) quoting the questions, and end this task's run; an autopilot run continues with independent tasks. After
   the user answers, append the answers to `task.md` and re-plan.
3. Otherwise set phase `planned` and show a short summary: goal, profiles, number of
   steps, the acceptance criteria verbatim, the verification commands. The History
   line names the planner: `claude`, `claude:<model>` (each followed by `, effort <level>`
   when an effort was passed), or `planner <profile> (external,
   <method>/<model>): published plan.md` — recorded only when planning succeeded, so a
   failed or refused external run leaves `status.md` untouched. After a successful
   external planner run, recompute the task's External USD from all invocation records
   (`impl-*.json` and `role-*.json`), including reviewer usage. Add the column with 0
   cells when needed. Null totals display unknown with known subtotals preserved in
   reports; never increment a prior total on resume.
4. **Approval gate.** Apply Policy (`decide plan-approval` and `allow-auto`) first. When it requires a question, ask: approve / edit / cancel (with `AskUserQuestion` when
   available). Do not continue without an explicit approve. When no one can answer
   (an autopilot loop, or `--auto` refused by policy), write an `approve` inbox item
   with the plan summary instead of asking, and end this task's run. "Edit" means the user's
   changes go into `task.md` as constraints and the planner runs again.
   With configured policy, human approval means the exact task-approve command and
   evidence consumer above; a conversational answer alone does not authorize it.
5. On approve: `plan-approved: yes (user, <date>)`, phase `approved`, through the
   gate when policy is configured and through the legacy header procedure otherwise.
   With `--auto`: run `policy.py allow-auto --scope plan-approval --plan <plan.md>`
   first; skip only on exit 0. Legacy records `yes (--auto, <date>)`; configured
   approval records `yes (policy, <date>)` with preset and rating in Log. Exit 1
   asks anyway and logs why.
   `--auto` skips only this question; it changes nothing else in the run and never permits
   an early stop.

## Phase: baseline (round 0)

For configured-policy tasks with a worktree, run `phase_gate.py create-worktree
--task-dir <absolute-task-dir>` after resolving any stacked base. That command
holds the operation lock while authorizing baseline and creating or verifying
the registered task worktree. Continue at step 3 with that worktree. For in-place
tasks (`worktree: no`, or a worktree that failed), run `phase_gate.py create-branch
--task-dir <absolute-task-dir>` instead: under the same lock it refuses a root with
uncommitted changes outside `.work/`, creates `task/<id>` from the recorded base (or
switches to it when it already exists and descends from the base), and records the
baseline transition with `worktree: none`. Continue at step 3's checks. Configured
policy refuses the baseline, implementing, check and finish gates of an in-place task
unless `task/<id>` is checked out in the repository root.

1. Refuse unless `plan-approved` is yes. For a newly dispatched stacked task under
   configured policy, compute and validate its base with the controlled `rebase`
   action above before creating isolation. On re-entry, keep the existing base.
2. Isolation — **skip this step only when the worktree path `.work/<id>/worktree`
   exists**; reuse it and never re-create it. When `status.md` says `worktree: none`
   and branch `task/<id>` already exists, run `create-branch` below: it checks that
   branch out and never re-creates it. Otherwise, unless `.claude/task-flow.md` says
   `worktree: no`:
   `git worktree add -b task/<id> .work/<id>/worktree <base>`. If worktrees are disabled or
   fail, run `uv run --script "${CLAUDE_PLUGIN_ROOT}/scripts/phase_gate.py" create-branch --task-dir <absolute-task-dir>`
   from the repository root; never switch or create the branch by hand. Exit 2 when
   the root has uncommitted changes: stop and ask (a precondition, not a stop).
3. Set round 0, phase `baseline` (configured policy: `transition --to baseline` with
   `--worktree .work/<id>/worktree` or `--worktree none`), then run baseline checks.
   When the `checker` entry of `models.py roles` (as in
   "Choosing each role's model") has kind `script`: from the repository root, in the
   background, run
   `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/gates.py" --task-dir <abs .work/<id>> --worktree <abs worktree | none> --round 0`
   and wait. Exit 0: continue exactly as after the checker subagent — show the table from
   `checks-0.md`; the History line names `checker: script`. Exit 2: show stderr and end
   the command without changing `status.md` (a precondition, not a stop; the same command
   resumes). Otherwise run subagent `task-flow:checker` with round 0 (its model and effort as in
   "Choosing each role's model"). It runs the plan's verification commands on the
   untouched base and writes `checks-0.md`.
4. Failures in `checks-0.md` do not stop the run. They are recorded; continue to round 1.

On re-entry (`/task-flow:task-check` at round 0, or resuming from phase `baseline`) run
steps 1-3 again; step 2 reuses an existing worktree or branch and never re-creates it.

## Phase: implement (round n)

1. Refuse unless `plan-approved` is yes.
2. Round 1 requires `checks-0.md`; if it is missing, run **Phase: baseline** first.
3. Pick the implementer.
   - (a) Resolve the roles from the repository root with `models.py roles`:
     `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/models.py" roles --project <repo-root> --task-dir <abs .work/<id>>`.
     Use the returned implementer value and routing evidence, never a taskless default
     when routing is active. Preview does not approve or pin; implementation preflight
     publishes the attempt History event. Reuse the pin on later rounds and resumes;
     a configuration change between rounds is re-pinned and recorded in History, a
     change during a round or a plan change refuses.
     Exit 2: show its stderr and end the command without changing `status.md` (a
     precondition, like the uncommitted-changes check, not a stop). Read the
     `implementer` entry of the JSON (as in "Choosing each role's model").
   - (b) For active routing with no current attempt pin, while status is still round 0
     (after ordinary plan approval and baseline), run
     `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/implement.py" --task-dir <abs .work/<id>> --worktree <abs worktree | none> --round 1 --profile <value> --prepare-routing`.
     This performs the same preflight and publishes only the selection History event;
     no model runs and no round advances. Exit 2: show the resumable refusal and leave
     phase/round unchanged. On success, or when the attempt is already pinned, set
     round n, phase `implementing`. Never prepare a new pin on a started unpinned attempt;
     it requires an explicitly authorized restart/retry.
   - (c) Kind `claude` (value `claude` or `claude:*`, also the result with no config):
     run subagent `task-flow:implementer` with the paths, and for n > 1 the path of
     `review-<n-1>.md`, passing the entry's `model` as the subagent call's `model`
     argument when it is not null and its `effort` as the `effort` argument when it is
     not null, exactly as today otherwise. The subagent never writes `status.md`: record
     each `Log: <line>` of its final report as `<line>`, and its `BLOCKED: <reason>` line
     as is, with `phase_gate.py note --message` (legacy repositories append them under
     `## Log`).
   - (d) Kind `profile`: the entry's `value` is the profile name. From the repository
     root, in the background
     (the round can outlast the Bash tool's foreground limit), run
     `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/implement.py" --task-dir <abs .work/<id>> --worktree <abs worktree | none> --round <n> --profile <value>`
     and wait for it. Read its exit code and its one result line (the last stdout line
     starting with `ok:`, `failed:`, `refused:` or `blocked:`). The script writes the
     `## Log` lines and stages the changes; the orchestrator does not.
     Exit 0: continue (the next phase is check). Exit 3: the script wrote `BLOCKED:`;
     step 4 applies unchanged. Exit 1 or 2: show the line, leave phase `implementing` and
     round n, and end the command; the same command (`task-run <id>` /
     `task-implement <id>`) runs round n again. This is not one of the stops, does not count
     as a round, and is not a judgment that the run cannot pass.
   - (e) The History line names the implementer: `claude`, or `claude:<model>` (each
     followed by `, effort <level>` when an effort was passed), or
     `<profile> (external): <result line>`.
   - (f) **Execution metadata (records only).** When the selected worktree (or the
     repository root when `worktree: none`) has `.claude/task-flow.records.toml` with
     `[records] enabled = true`, a Claude implementer round also writes
     `<task-dir>/impl-<n>.json`:
     `{"kind": "claude", "profile": "claude", "model": "<model>"}` with the `model`
     argument passed to the subagent call, or the implementer agent file's frontmatter
     `model` when none was passed (null); when an `effort` argument was passed it also
     carries `"effort": "<level>"`, and the key is omitted otherwise. It is resolved and recorded at implement
     time, never inferred from `models.toml` at finish; an unavailable model stays
     `unknown`. External rounds already get their `impl-<n>.json` from `implement.py`.
     Without the config, nothing is written.
4. If the implementer reported `BLOCKED:` (now in the Log): phase `blocked`, show the problem,
   try `auto_replan` (Bounded automatic recovery); otherwise write a `blocked` inbox
   item that quotes the `BLOCKED:` line, and end this task's run.

## Phase: check (round n)

Phase `checking`. When the `checker` entry of `models.py roles` has kind `script`, run
`scripts/gates.py` exactly as in Phase baseline step 3 but with `--round <n>`: exit 0
continues (show the table from `checks-<n>.md`; the History line names `checker:
script`), exit 2 shows stderr and ends the command without changing `status.md` (a
precondition, not a stop; the same command resumes). Otherwise run subagent
`task-flow:checker` (its model and effort as in "Choosing each role's
model"). It writes `checks-<n>.md`. When the
current round is 0 (approved, no round run yet), run **Phase: baseline** instead.

**In-round fix loop** (configured policy only; `fix_attempts`, default 1, 0 turns it
off). After `checks-<n>.md` is written, before the review:

1. When `checks-<n>.md` has no introduced failure (FAIL or ERROR that is not
   pre-existing per `checks-0.md`), go to Phase: review. Pre-existing failures never
   start a fix try.
2. Otherwise run
   `uv run --script "${CLAUDE_PLUGIN_ROOT}/scripts/phase_gate.py" fix --task-dir <absolute-task-dir>`.
   The gate checks the introduced failures itself with the parser `stopped()` uses,
   counts this round's tries against `fix_attempts`, moves `checks-<n>.md` to
   `checks-<n>-try<k>.md` and sets phase `implementing` at the same round n, with the
   History line `implementing — round n, fix k; phase gate`. A refusal of
   `no further fix try`, `fix_attempts is 0`, `requires configured policy` or
   `changed before it was completed` means: go to Phase: review. A refusal for any
   other reason is a failed precondition: show it and end the command. After a crash,
   repeating `fix` completes the logged try and never counts a new one.
3. Run the implementer for fix try k. Claude route: the launch prompt adds the lines
   `Fix try: <k>` and `Fix try checks: <absolute path of checks-<n>-try<k>.md>`, names
   no review file, and says: fix only the introduced failures listed there; run each
   failing command, or its narrowest form, before reporting; do not widen scope or
   rework other parts of the round; Log lines start `round <n> fix <k> implementer:`.
   A records-enabled Claude try writes `impl-<n>-fix<k>.json`.
   External route: add `--fix-try <k>` to the `implement.py` command of Phase:
   implement step 3d; its records are `impl-<n>-fix<k>.json` and
   `impl-<n>-fix<k>.progress.jsonl`. `BLOCKED:`, exit 1 and exit 2 behave as in
   Phase: implement: a failed invocation resumes the same fix try.
4. Transition to `checking` and run this phase again. It writes a new `checks-<n>.md`;
   repeat from step 1.

A fix try is not a round: it does not count toward the round cap, and its checks are
not a no-progress comparison point. Only the round-end `checks-<n>.md` and
`review-<n>.md` feed the stop rules. Recompute External USD from all `impl-*.json`
after a try, as after a round.

## Phase: review (round n)

1. Refuse when the current round is 0. Round 0 is the baseline and has no reviewer; tell
   the user to run `/task-flow:task-implement`.
2. Refuse when `checks-<n>.md` for the current round n >= 1 does not exist.
3. Resolve `models.py select reviewer --project <repo-root>`. For the Claude route,
   first run `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/risk.py" assess --repo <repo-root> --task-dir <abs .work/<id>> --worktree <abs worktree | none> --round <n>`.
   Supply its complete trusted JSON to the reviewer alongside the existing inputs.
   Configuration is pinned to the recorded base, never the changed worktree. After
   the Claude review is written run the same command with `validate` instead of
   `assess`, before interpreting the verdict or advancing phase. Nonzero exit is a
   resumable artifact/precondition failure: show the diagnostic, do not advance
   phase, round or verdict; correct the artifact and resume. Disabled configuration
   is a successful no-op and keeps prior review requirements.
   Kind `claude`: set
   phase `reviewing` and run `task-flow:reviewer` with the configured Claude model
   override and the configured `effort` argument when not null, or its frontmatter
   default. Kind `profile`: run
   `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/role_run.py" --role reviewer --task-dir <abs .work/<id>> --project <repo-root> --worktree <abs worktree | none> --round <n>`.
   The external route computes the same trusted risk assessment before contact and
   requires attention at or above the floor in host validation before publication.
   The runner verifies current-round checks, base, complete inputs and
   `gates.reviewer_independence` before contact. It excludes status Log, implementer
   narratives and earlier reviews. It validates raw review Markdown and permits one
   artifact repair. When the round had fix tries, the Claude launch prompt lists the
   `checks-<n>-try<k>.md` files as history only; the external runner adds them to its
   inputs the same way. Rounds without fix tries keep the same prompt.
   Exit 1 or 2: show the diagnostic and end the command without
   changing phase, round or verdict; resume invokes the same role again. Never silently
   fall back to Claude. Only exit 0 publishes a valid `review-<n>.md`: set phase
   `reviewing`, read its Verdict and set `last-verdict`. Recompute task External USD
   from all `impl-*.json` and `role-*.json` invocation records, including reviewer
   repairs and failed billable attempts. Do not add previous totals again.

## The loop — /task-flow:task-run

```
new → plan → approval gate → baseline(0) → for n in 1..min(3, max_rounds): implement(n) → check(n) → review(n)
    check(n): no introduced failures             → review(n)
              introduced failures, tries left    → fix(n, k) → check(n) → (repeat)
              introduced failures, no tries left → review(n)
    APPROVED            → phase review-approved; tell the user to run /task-flow:task-finish
    CHANGES_REQUESTED   → n = min(3, max_rounds): escalate (round cap)
                          n >= 2: no-progress check first; if it fires, escalate
                          otherwise: next round
```

No-progress check, computed mechanically after review n (n >= 2) with verdict
`CHANGES_REQUESTED`: the failing set of round n is the **introduced** commands (Result FAIL
or ERROR in `checks-<n>.md` and not pre-existing per the contract; pre-existing ones are
excluded) plus the AC ids with Result FAIL in `review-<n>.md`. If it is
**non-empty** and **equal** to the failing set of round n-1, escalate. An empty set never
triggers it.

### Stops

The run stops only at: (1) the approval gate, (2) `BLOCKED` from an agent (planner or
implementer), (3) `APPROVED`, (4) no progress, (5) the round cap (at most 3, lowered by policy). `--auto`
skips the approval gate only when Policy allows it; the other four stops
apply identically with and without `--auto`, which never permits an early stop.

A failure or refusal of an external implementer (Phase: implement, step 3d) ends the
command like a failed precondition: `status.md` is unchanged and the same command resumes
the round. It is not a stop and not a judgment that the run cannot pass.

An in-round fix try (Phase: check, In-round fix loop) is not a stop and not a round: the
run goes on to the review when the tries are used up.

**Never stop early on a prediction that the run cannot pass**, and never skip a round on
your own judgment. A check that fails every round is not a reason to stop; the no-progress
rule and the cap handle it. This governs one task's run. The autopilot's circuit breaker is
not an exception: it runs only between tasks (see Autopilot).

For enabled tasks, escalation summaries keep the fixed summary headings and open
`## Goal` with the current round's validated risk, explanation and attention list,
before any other substantive content. If that round has no review report
`risk: unavailable`, never invent or reassess a rating. Disabled tasks retain the
existing summary instructions. Risk introduces no additional approval gate or stop.

Escalate: phase `escalated`, write `summary.md` (stop reason — `no progress` or `round
cap` — goal, what each round changed, which criteria pass, what still fails with the
reviewer's fix list, for no progress the repeated failing set, a recommendation), show it,
write an inbox item — `grant` with the next ceiling for the round cap, `blocked` for no
progress, whose stop no grant overrides — and end this task's run. The History line names the reason. The user may then edit the plan and run again;
the round count restarts only when they say so. If they finish and merge the work by
hand instead, they close the task with `/task-flow:task-close <id> <commit>` (see
Closing a task that landed by hand).

Resuming: `/task-flow:task-run <id>` continues from the phase in `status.md`.

## Autopilot — /task-flow:task-autopilot

Takes requirements to a stack of finished tasks. Every task is an ordinary task-flow task
and runs the unchanged loop above. The run lives in `.work/_autopilot/<run-id>/`:
`requirements.md`, `backlog.md`, `run.md`, `report.md`. The orchestrator owns `run.md`;
`autopilot.py` only reads it.

```markdown
# Autopilot: <run-id>
- mode: semi | full
- base: <branch the run starts from>
- budget: <integer tokens> | none
- budget-scope: claude | all
- backlog-usd: <number> | unknown
- planning-tokens: <integer> | unknown
- continue-past: none | <task-id>, <task-id>
- bootstrap: none | <task-id>
- source: backlog | tasks | epic
- epic: <epic-id>            (only with `source: epic`)
- state: gathering | planning | ready | running | paused | stopped | done
## Tasks
| # | Task | Depends on | Tokens used | External USD |
| --- | --- | --- | --- | --- |
| 1 | bootstrap-project | - | 0 | 0 |
| 2 | add-config-loader | bootstrap-project | unknown | unknown |
## History
- <ISO timestamp> <state> — <one line>
```

`Depends on` is `-` or comma-separated ids of earlier rows. `Tokens used` is the sum of
`total_tokens` of every subagent run for that task after approval (checker, implementer,
reviewer; Claude subagent runs only), an integer, or `unknown` once any result lacked a
figure (sticky). The optional fifth column `External USD` is written when `models.py
roles` reports implementer kind `profile` at Gather, and is otherwise absent, so runs
without `models.toml` keep today's 4-column format; if it is missing when a cost must
be recorded, add it to the header and every row with `0`. Its values are a USD sum in
plain decimal notation, never scientific notation — write `0.000012`, not `1.2e-05` (6
decimal places are enough, because `implement.py` rounds `cost_usd` to 6; `autopilot.py`
accepts either notation when reading) — or `unknown` (sticky) when an `impl-<n>.json`
that should exist is missing or unreadable, **or when its `cost_usd` is null** (a
`driver = "cli"` subscription round or unknown usage: do not add anything numerically and
do not write `0` — write `unknown`; a later numeric round adds to the known subtotal and
the run total is then reported `at least`). `budget` is tokens in `budget-scope` (absent means `claude`). `bootstrap` names
the bootstrap task; it is row 1 and every other row depends on it directly. `source` is
optional and absent means `backlog`; `tasks` marks a run built from an explicit
`--tasks` list (see "Explicit task list" below) and requires `bootstrap: none`, row 1
depending on `-`, and every later row depending on exactly the previous row. `source:
epic` marks a run generated from an epic's graph (see "Epics — /task-flow:task-epic"
below) and requires the extra `epic: <epic-id>` header line; `autopilot.py` then validates
that the epic exists under `.work/_epics/<epic-id>/`, is linked to this run id, is not
completed, and that the `## Tasks` table matches the epic's rows and dependencies exactly.

1. **Preconditions** (new run only, before anything is written). Refuse, saying why, when
   `.claude/task-flow.md` sets `worktree: no` or `Finish → commit` to anything but `yes`
   (stacked tasks need a worktree and a commit per task). Run
   `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/autopilot.py" inspect .` from
   the repository root (exit 2: stop with its message).
   **`commits: no`**: `git worktree add` needs a commit to base tasks on. If the index is
   empty (`git ls-files` prints nothing), ask: create an empty initial commit / stop.
   Create runs `git commit --allow-empty -m "chore: initial commit"` (no attribution
   lines, hooks not skipped), then `inspect` again. If the index is not empty, or the user
   picks stop: stop with "This repository has no commit yet; task-flow bases each task's
   worktree on a commit. Make an initial commit, then run the autopilot again." This
   question is asked even with `--auto` (`--auto` skips only the start gate) and is not a
   stop of the run: no run folder exists yet. Remember `thin` for Decompose. Ensure
   `.work/.gitignore` as in Phase: new.
2. **Gather.** Run id = 3–6 word kebab slug, `-2`, `-3` on collision. Create
   `.work/_autopilot/<run-id>/run.md` (state `gathering`, mode from Policy (legacy: `semi` unless `--full`),
   budget from `--budget` or `none`, `budget-scope` from `--budget-scope claude|all`
   or `claude`, `backlog-usd: 0`, `planning-tokens: 0`, `continue-past: none`,
   `bootstrap: none`, base = current branch). Resolve the roles once with
   `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/models.py" roles --project <repo-root>`
   (exit 2: show its stderr and end the command without changing `run.md` — a
   precondition, not a stop); when the implementer's `kind` is `profile`, create the
   `## Tasks` table with the `External USD` column (header plus `0` in every row),
   otherwise with today's 4 columns. From the user: write `requirements.md` from
   the argument text; if goal or scope is unclear, ask at most 3 messages of at most 4
   questions each, appending answers in the user's words, nothing invented. With
   `--from-repo`: use the backlog selection and external command in Decompose below;
   for kind `claude` the backlog agent extends requirements from cited repository sources. Append the `inspect`
   output to `requirements.md` under
   `## Repository`.
3. **Decompose.** Resolve `models.py select backlog --project <repo-root>`.
   Kind `claude`: run `task-flow:backlog` (configured Claude model override and
   configured `effort` argument when not null, or frontmatter default), telling it `thin: yes|no` from inspect. Kind `profile`: run
   `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/role_run.py" --role backlog --run-dir <abs .work/_autopilot/<run-id>> --project <repo-root> --worktree none`.
   For `--from-repo`, use that command with `--from-repo` in Gather instead of calling
   the Claude backlog agent: it gathers and decomposes in one invocation. Skip this
   second decomposition when that validated pair already exists. Ordinary decomposition
   preserves requirements.md and returns backlog Markdown. Repository gathering returns
   the exact JSON envelope documented in workflow/SKILL.md; both members validate
   before staged publication, with rollback on handled replacement failures. The host
   resolves thinness and checks bootstrap dependencies before publication.
   Exit 1 or 2: leave run state and task folders unchanged, show the diagnostic and
   end the command; resume retries the external role, never Claude silently. Exit 3
   (or Claude `BLOCKED: yes`): show questions and create no tasks; append user answers
   to requirements and repeat. Exit 0: continue. Recompute run-level backlog USD from
   `role-backlog-*.json`, including failures, repairs and fallbacks; write
   `backlog-usd: <number | unknown>` in run.md and include the known subtotal in reports.
   For Claude thin decomposition, check the bootstrap rules and permit one correction
   attempt; do not create tasks from an invalid backlog.
4. **Create and plan.** For each backlog task, in order, follow Phase: new without
   questions (id from the backlog, de-duplicated; `task.md` from its Goal/Context/
   Constraints plus a Context line naming the run and its dependencies; `status.md` with
   the run's base) and add its row to `run.md`; with a bootstrap task set `bootstrap:` to
   its final id. Then Phase: plan steps 0–3 for each task **without the approval gate**, in
   table order; each planner runs with its model and effort as in "Choosing each role's model" (via
   Phase: plan steps 0–1), passing the run's `--planner <profile>` through as the
   invocation override when the command was given one — the run's History records the
   invocation once (`planned — planner override <profile> (<method>/<model>)`, only
   when at least one task was planned with it). **With a bootstrap task, the bootstrap task is planned first**, completely
   (its planner `BLOCKED: yes` questions asked and answered into its `task.md`, and
   re-planned, until its `plan.md` is not blocked), before any other task is planned. Every
   later task's `task.md` Context then carries the line: "Toolchain and verification: read
   `.work/<bootstrap-id>/plan.md` (the bootstrap task's plan) and use the toolchain and
   Verification commands it sets up, not only its `task.md`." and the planner prompt for
   those tasks says the same; the planner agent itself is unchanged. For the remaining
   tasks, collect planner `BLOCKED: yes` questions, ask them in one message, append the
   answers to each `task.md`, re-plan those. Add every subagent's `total_tokens` to
   `planning-tokens` (`unknown` if any is missing); an external planner round adds no
   Claude tokens — its USD goes to the task's `External USD` cell via its
   `role-planner-*.json`, like step 3's note. State `planning`, then `ready`. All
   tasks are still planned before the overview. Later plans are not re-planned after the
   bootstrap task finishes, and `planned`/`approved` tasks keep their plan on resume.
5. **Overview (always, both modes).** Run
   `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/models.py" roles --project <repo-root>`
   (exit 2: show its stderr and end the command without changing `run.md` — a
   precondition, not a stop) and read the implementer's `kind` and the planner's `kind`.
   Show, per task, id, goal
   line and dependencies, marking the bootstrap task; then the output of
   `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/autopilot.py" estimate .work/_autopilot/<run-id> --implementer-kind <implementer kind> --planner-kind <planner kind> --budget-scope <persisted scope>`
   verbatim; the mode; and the sentence: estimates are coarse; the main session's own
   tokens are not counted; Claude cannot see your plan's session or weekly limit, check it
   with `/usage`.
   Copy each `routing-preview <JSON>` line emitted by estimate verbatim into run.md
   History as `- <timestamp> routing-preview <JSON>`. These versioned digest records
   describe the shown overview, never approval or an attempt pin. Use task-aware
   per-task selections; the taskless implementer kind is only a legacy estimate fallback.
6. **Start gate.** Consult Policy for every plan, including `allow-auto` before
   any `--auto` skip. If a question is required, ask start / edit / cancel. Start: in every task's `status.md` set
   `plan-approved: yes (user, <date>, autopilot <run-id>)` and phase `approved`. Edit: the
   change goes into that task's `task.md` (or `requirements.md` for backlog changes),
   re-plan or re-decompose, show the overview again; an edit that re-plans the bootstrap
   task re-plans every later task after it, so they keep reading its current `plan.md`.
   With `--auto`, skip only when `allow-auto` returns yes for every plan.
   Legacy records `yes (--auto, <date>, autopilot <run-id>)`; configured policy
   records `yes (policy, <date>)` with preset, rating and run id in Log. Otherwise
   ask and log why. State `running` only after approval.
7. **Loop (between tasks).** Each iteration, run
   `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/models.py" roles --project <repo-root>`
   (exit 2: show its stderr and end the command without changing `run.md` — a
   precondition, not a stop) and read the implementer's `kind` and the planner's `kind`,
   then run
   `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/autopilot.py" next .work/_autopilot/<run-id> --implementer-kind <implementer kind> --planner-kind <planner kind> --budget-scope <persisted scope>`
   and obey it exactly; never pick another task or stop on your own judgment.
   If `next` refuses because a routing preview changed or is missing, repeat overview
   and the existing start gate (steps 5-6) before dispatch; preserve the existing
   `--auto` question behavior. Never refresh digest records after the gate silently. The breaker
   defaults to Claude tokens. In `all` scope it includes reported external tokens and
   retains conservative future stage estimates; pass the persisted `--budget-scope`.
   - `run <id>`: if the task has not started (phase `approved`, no worktree), compute
     the required base with
     `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/autopilot.py" base .work/_autopilot/<run-id> <id>`
     (that is `task/<id>` of the last `done` row of this run in table order, or the run's
     base if none; for a `source: epic` run: the epic's `base` for a root row and
     `task/<parent>` for a child of a done parent). With configured policy, validate
     and record it using `phase_gate.py rebase --task-dir <absolute-task-dir> --base <required-branch>`
     with the uv invocation above. Only legacy repositories edit the `status.md`
     `base:` header directly. Then create isolation from that base, transition to
     baseline with worktree metadata, and run baseline checks, following The loop
     from the task's current phase. Never rebase an already started task.
     Every within-task stop (BLOCKED, APPROVED, no progress, round cap) and "never stop
     early" apply unchanged and end only that task. On `review-approved` follow Phase:
     finish steps 1–3, 5 and 6, and replace step 4 with: no push, no PR, keep the worktree,
     ask nothing; these go into `report.md`. Step 6's merge runs with `--unattended`:
     append its line to `run.md` History as `merge <id>: <line>`. A parked or refused
     merge leaves a `merge` inbox item and never stops the run or fails the task.
     After every subagent call add its `total_tokens` to the task's `Tokens used`; that column stays Claude subagents only,
     an external implementer round (Phase: implement, step 3d) adds nothing to it. After
     each external implementer round that exits 0, 1 or 3, read
     `.work/<id>/impl-<n>.json` and recompute the task's External USD from all
     implementation and role invocation records. Never add a prior total again on
     resume. Include failed billable attempts, repairs and fallbacks. When the column
     is absent, add it with 0 cells. Null totals write unknown and reports retain the
     known subtotal. Record the actual implementer profile and measured or unknown
     external USD in History. Apply the same recomputation after planner/reviewer
     execution. If an external
     round ends with exit 1 or 2, set state `paused` (also with `--auto`), show the line
     and append the History line `paused: external implementer failed (<id>)`; do not run
     `next`. Otherwise append a History line to `run.md`, then run `next` again with the
     same `--implementer-kind`.
   - A task that ended at a stop other than `APPROVED` parks: it already has its inbox
     item (Decision inbox); append the History line `parked <id>: <kind>` and run `next`
     again with the same `--implementer-kind`. Dependents of a parked task wait;
     independent tasks run, in `--semi` and `--full` alike.
   - `wait-inbox: <n> items`: nothing is runnable until the user decides. State
     `paused`, append `paused: wait-inbox (<n> items)`, run `inbox.py list` and show its
     output verbatim. The user types the listed commands; resuming the run calls `next`
     again.
   - `stop: <reason>`: state `stopped`. `done`: state `done`.
8. **Report.** On `stopped` or `done` write `report.md`: the stop reason (the `next` line
   verbatim), one row per task (phase, rounds, the implementer profiles used — the
   distinct `profile` values of its `impl-*.json` in round order, or `claude` when there
   are none —, Claude tokens used, External USD, the 1-round and 3-round estimates), a
   totals line with the Claude tokens (`planning-tokens` plus the sum of `Tokens used`,
   `at least` when any is `unknown`) and the external USD (the sum of the `External USD`
   column, `at least` when any row is `unknown` — a null CLI cost is never added as 0 —,
   or `0` when the column is absent), the branch stack in order (the last `done`
   branch contains all finished work), which tasks were merged into the base and which
   wait in the inbox, skipped
   and failed tasks with their `summary.md`, and what is left to the user: push, PRs,
   worktree removal. Show it.

### Explicit task list (`--tasks`)

Write run metadata through `autopilot.py write-run <run-dir>
--expected-sha256 <hash-or-missing> --input <draft>`. The hash is SHA-256 of
the original run.md bytes. Use `missing` for initial creation. Reload and
recompute the update on a stale-write refusal. Use epic commands for epic
membership changes. Batch mutations acquire the batch lock before a task lock
when both are needed.

`/task-flow:task-autopilot --tasks <id>[,<id>...]` runs tasks that already exist in
`.work/` as a stacked series in the given order, instead of decomposing requirements; a
run without `--tasks` is unchanged. For such a run, steps 2–4 (Gather, Decompose,
Create and plan) are replaced by:

(a) **Preconditions** as in step 1, except: `--tasks` together with requirement text or
`--from-repo` is refused; `commits: no` or `thin: yes` is refused (no initial-commit
question) with the hint to bootstrap the repository first — a decomposed autopilot run
or a bootstrap task of its own — then run `--tasks` again.
(b) Resolve the roles with `models.py roles` (exit 2: as in step 5) and run
`uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/autopilot.py" stack . <ids> --implementer-kind <implementer kind>`
from the repository root. Exit 2: show the message and end the command before anything
is written (a precondition, not a stop). Exit 0: its output is the `## Tasks` table.
(c) Run id and `run.md` as in Gather, with state `planning`, `bootstrap: none`,
`source: tasks` and base = the current branch, and the `stack` output as `## Tasks`
(with the `External USD` column when the implementer's kind is `profile`, as in
Gather). Write `requirements.md`: the id list as given, and the `inspect` output under
`## Repository`. No `backlog.md`. Ensure `.work/.gitignore` as in Phase: new.
(d) Set each listed task's `status.md` `base:` to the run's base (all of them are `new`,
`planned` or `approved`).
(e) Plan every `new` task in table order with Phase: plan steps 0–3 without the approval
gate (passing the command's `--planner <profile>` through as the override when given),
collecting `BLOCKED: yes` questions in one message, appending the answers to each
`task.md` and re-planning those; `planned` and `approved` tasks keep their plan. Add
every planner subagent's `total_tokens` to `planning-tokens` (`unknown` if any is
missing; an external planner adds no Claude tokens — its USD goes to the task's
`External USD` cell via its `role-planner-*.json`).
State `planning`, then `ready`.
(f) **Overview, Start gate, Loop and Report** as in steps 5–8, with: no bootstrap task is
marked; the `warning:` line of `autopilot.py estimate` (more than 10 tasks) is shown
verbatim; Edit re-plans only that task — changing the list means cancel and start
again; Start approves the tasks that are not `approved` yet with
`yes (user, <date>, autopilot <run-id>)`, legacy `yes (--auto, <date>, autopilot <run-id>)`,
or `yes (policy, <date>)` as decided by Policy (preset, rating and run id in Log),
while tasks already `approved` keep their `plan-approved` line.
(g) Failure handling is the unchanged `next`: because every row depends on the previous
one, every task after a failed one waits, and the run ends in `wait-inbox`. Documented,
not special-cased.

**Stops of an autopilot run:** the start gate (skipped by `--auto` only when Policy allows), backlog or planner
`BLOCKED` before the loop, `wait-inbox` (nothing runnable while tasks are parked), `stop:` (circuit breaker), `done`, and the pause
after a failed external implementer round (exit 1 or 2; a defined rule, with and without
`--auto`, because `next` would return `run <id>` for the same task again). The no-commit
question and the other Preconditions come before a run exists and are preconditions, not
stops. The breaker has exactly the triggers of `autopilot.py next` (wrong direction,
burn rate, budget — token scope defaults to Claude, and all scope adds reported external tokens) and is evaluated
only between tasks, never inside a task's run; `next` returns `run <id>` for a task
already in progress.

**Resuming:** `/task-flow:task-autopilot <run-id>` continues from the `run.md` state;
`paused` by `wait-inbox` runs `next` again (decided items have resumed their tasks);
`paused` by the History line `paused:
external implementer failed (<id>)` runs `autopilot.py next
--implementer-kind <implementer kind>`, which returns `run <id>`, so the task's round runs
again. State `planning` of a `source: tasks` run plans the remaining `new` tasks (step (e)
of "Explicit task list"); nothing is decomposed. Preconditions are not re-run. A
`source: epic` run resumes exactly like any other: `/task-flow:task-autopilot <run-id>`
continues from the `run.md` state, and the epic stays linked to that same run id — a
second run cannot claim the same epic (`autopilot.py` refuses).

## Epics — /task-flow:task-epic

An epic gives a group of tasks one persistent id, created before execution and run or
resumed through the ordinary autopilot loop. It lives in `.work/_epics/<epic-id>/` and is
never a task: no `status.md`, never listed or picked by `task-list`. The strict
`epic.md` contract (fields, states, ordered `## Tasks` table with at most one parent per
row, `## History`) is defined in SKILL.md → epics; `scripts/epics.py` parses and validates
it strictly before every command, writes UTF-8/LF atomically, and every refusal leaves
the existing files unchanged. Task ids and epic ids never collide in either creation
direction, and a task belongs to at most one non-completed epic.

All `epics.py` calls run from the repository root:
`uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/epics.py" <command> . <epic-id> ...`
(exit 2: show its stderr, change nothing).

1. **new.** `epics.py new . <epic-id> --title T --goal G --base B [--tasks a,b,...]`.
   - The epic id must not match any existing `.work/<id>/` task folder — `epics.py new`
     refuses the collision, so pick another id (Phase: new step 3 applies the same rule in
     the other direction).
   - With `--tasks`: the existing eligible tasks (`new`/`planned`/`approved`, plan where
     required, no worktree) are grouped in the given order as a linear chain — row n
     depends on row n-1. Existing `done` tasks may be members (they are never rerun);
     failed, in-progress or unknown tasks are refused.
   - Goal-only (no `--tasks`): create the empty epic, then stage the decomposition in an
     ordinary autopilot planning folder (`.work/_autopilot/<run-id>/` with only
     `requirements.md` written from the goal), use the configured backlog selection and
     command from Decompose (kind `claude` retains the existing agent),
     show the resulting decomposition for approval, create the ordinary task folders with
     Phase: new, and attach them with `add`. **No creation path starts implementation.**
   - Explicit dependencies (including independent roots) are expressed by editing the
     strict `## Tasks` table of `epic.md` directly; every command re-validates it.
     Multiple parents are rejected — joining branches needs a separate integration design.
2. **add / remove (idle only).** `epics.py add . <epic-id> --tasks a,b [--depends-on <row-id>|-]`
   appends existing eligible tasks (default parent: the current last row; `-` makes an
   independent root); `epics.py remove . <epic-id> --tasks a,b` removes rows. Both refuse
   while the epic is `active` (execution freezes membership), when a task has started, and
   when a removal would leave a dangling dependency. Additions are allowed between
   attempts; adding a task to a `completed` epic reopens it as `pending`. While a run is
   linked, both commands also regenerate that run's `## Tasks` table from the epic graph:
   existing rows keep their `Tokens used` / `External USD` cells and every header field
   (including `planning-tokens`), new rows start at `0`, one History line is appended to
   `run.md`, and the run state returns to `planning` — so resuming the run goes through
   planning, the overview and the start gate again before anything executes, and no
   started-task state or historical total is overwritten. `epics.py sync-run . <epic-id>`
   does the same regeneration after a hand edit of `epic.md`.
3. **run.** Create (or resume) an ordinary autopilot run for the epic and link it:
   `epics.py link . <epic-id> <run-id>` (refused unless `run.md` declares `source: epic`
   and `epic: <epic-id>`). Write `run.md` as in Gather, but with `source: epic`,
   `epic: <epic-id>`, and the `## Tasks` table **generated from the epic's graph** (same
   rows, same `Depends on` cells) — never edited by hand. Then run steps 5–8 of Autopilot
   unchanged: role resolution, `estimate` (with `--planner-kind`), the overview, the
   start gate (Policy decides whether `--auto` skips
   only that question), the `next`-driven loop and `report.md`. A `--planner <profile>`
   given to `task-epic run` is passed to every newly planned member task as in Autopilot
   step 4. The same epic id always
   resumes the same linked run; idle additions are incorporated through a fresh
   planning/start gate — step 2's regeneration of the linked run's table sets its state
   back to `planning` — without overwriting started-task state or historical totals.
   - Base selection for a `run <id>` is `autopilot.py base`, which for a `source: epic`
     run returns the **epic's `base` for root rows** and **`task/<parent>` for a row whose
     single parent is done** — irrespective of unrelated completed rows.
   - Newly added or changed plans cannot inherit a stale approval: the start gate approves
     the batch again.
4. **status.** `epics.py status . <epic-id>` prints the deterministic report: per task its
   phase, rounds, verdict, risk (unavailable until a merged risk schema exists), known
   tokens/external USD with `at least` labels for unknowns, blocker chains, concrete human
   next actions, and an escaped, state-coloured Mermaid diagram. The spend section is
   cumulative — the linked run's `planning-tokens` plus its task rows, or the archived
   attempt `spend.md` snapshots when a task has no row in the linked run — and never
   double counts across repeated status/retry calls. `task-list --epic <id>`
   filters tasks by membership. When the epic is completed, `epics.py report . <epic-id>`
   writes `.work/_epics/<epic-id>/report.md` (goal, results, cumulative spend,
   failures/retries, **all** delivery branches); partial completion is never reported as
   success. `delivery` (per-task | epic) is intent only until `agent-pr-path` merges: an
   epic performs no push, PR or aggregate integration commit; each member reaches the
   epic's base only through Phase: finish step 6's fast-forward merge, and a branched
   forest reports all of its branches rather than claiming the last one contains the epic.
   A child of a merged parent starts from the epic's base (`autopilot.py base`).
5. **retry.** A failed member is retried through the epic: `epics.py retry . <epic-id>
   <task-id> --authorized` archives the task's current round artifacts
   (`checks-*.md`, `review-*.md`, `impl-*.json`, `summary.md`) under
   `.work/_epics/<epic-id>/attempts/<task-id>/attempt-<k>/` — task pruning only prunes
   `.work/<task-id>/`, so the archive survives — together with a `spend.md` snapshot of
   the task's tokens/USD at that moment, records the attempt and the previous round count
   in the epic's History, and is idempotent (re-running with nothing new changes
   nothing). With `--authorized` — the user's explicit authorization of a round reset;
   **`--auto` never passes it** — the command also resets the task's `status.md` in
   place (phase `approved`, round 0, one History line), so the ordinary task loop
   `/task-flow:task-run <task-id>` starts a **new attempt at round 1**; the 3-round cap
   and the no-progress rule apply unchanged per authorized attempt. Without
   `--authorized` the command refuses and changes nothing, including the task's
   `status.md`. Then delegate to the ordinary task loop. Declining a retry keeps the
   dependents blocked; a retry never silently clears breaker history and never
   authorizes outbound actions. Status/report spend is cumulative: the linked run's
   `planning-tokens` plus its per-task rows (cumulative per task, so archived attempts
   are already inside them), or the archived `spend.md` snapshots when a task has no row
   in the linked run — `unknown` stays sticky (`at least`), and a run without the
   `External USD` column counts as `0`, exactly like `autopilot.py`.

## Phase: finish — /task-flow:task-finish

1. Refuse unless `last-verdict: APPROVED`.
2. Write `summary.md` with the fixed headings of the summary contract (SKILL.md →
   summary.md): `## Goal`, `## Changes`, `## Verification`, `## Rounds`,
   `## Out of scope` — goal, what changed (files), how each criterion was verified, rounds taken, anything left out of
   scope.
   For tasks enabled at their recorded base, put the current validated review's
   risk, why and attention list first within `## Goal`, immediately after the summary
   title and Goal heading, before any other substantive content. Reuse the validated
   review; never ask an agent to reassess. Missing review means unavailable.
   Keep the six fixed summary headings (title plus five sections) unchanged.
   Disabled tasks keep the existing summary instructions.
3. **Task record (opt-in, before the commit).** When the selected worktree (or the
   repository root when `worktree: none`) contains `.claude/task-flow.records.toml`
   with `[records] enabled = true`, run from the repository root, in the background,
   and wait:
   `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/task_record.py" render --repo <abs repository root> --task-dir <abs .work/<id>> --worktree <abs worktree | none>`
   then the same command with `trailers` instead of `render`; its stdout is the
   sanitized trailer block (`Task-Id`, `Task-Rounds`, `Task-Implementer`,
   `Task-Plan-Approved`, exactly one enum-valued `Task-Risk` when base-pinned risk
   reporting applies and the final review has a valid rating, and exactly one
   `Task-Epic: <epic-id>` when the task is a member
   of an epic under `.work/_epics/`; a disabled or non-epic repository is unchanged). Exit 0: continue — stage `docs/tasks/<id>.md` in the
   worktree together with the task's other changes, and append the trailer block once
   at the end of the proposed commit message, after a blank line, keeping the
   conventional subject and body and any unrelated trailers intact. Any non-zero
   exit: show stderr and end the command before the commit — a precondition, not a
   stop; fix and run the same command again. No record file and no trailers are
   produced on failure, an identical re-run is a no-op, and a different existing
   `docs/tasks/<id>.md` is refused. With no config file or `enabled = false` the
   script is a no-op that writes nothing and prints no trailers, and finish follows
   the old procedure unchanged — no extra approval gate. Record generation never
   commits, pushes, opens a PR, contacts a model or prunes; it reads only the root
   task artifacts listed in SKILL.md → Task records.
4. Propose a conventional commit message and a PR description built from `summary.md`
   (plus the trailer block of step 3 when it produced one). For enabled tasks the
   proposed PR description opens its substantive content with the same current-round
   risk, why and attention list from the validated review, before the goal or changes.
   Without a review report unavailable. Do not reassess risk or add an approval gate.
   This step proposes text; publication still requires the existing separate question.
5. Commit on the task branch (in the worktree, or `task/<id>` checked out in the root
   for an in-place task) — allowed without asking unless the
   config says otherwise — including the staged `docs/tasks/<id>.md` from step 3.
   For configured policy and a task worktree, use `phase_gate.py finish-commit
   --task-dir <absolute-task-dir> --message-file <message-file>` after staging the
   reviewed changes and deterministic finish files. Show the commit.
6. With a policy file, call `policy.py decide push` and `policy.py decide pr`
   with the project and isolation arguments from Policy. Exit 0 permits the action;
   exit 1 asks first; exit 2 refuses. Without a file, use Finish as today.
   **Merge.** Then, from the repository root, run
   `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/merge_task.py" --task-dir <absolute-task-dir> --isolation <active|none>`
   (add `--unattended` in autopilot and epic runs) and show its line. It
   fast-forwards `task/<id>` into the task's base branch in the root checkout when
   `policy.py decide merge` allows it (`auto`; `auto-low-risk` only for a `risk: low`
   review), records `merged — <sha> into <branch>; source policy|user` in History and
   `gates.jsonl`, and closes the `merge` inbox item. It never creates a merge commit,
   rebases, pushes or touches a remote. A base branch that tracks a remote
   (`<base>@{upstream}`) is left alone with a `merge` inbox item to publish through a
   PR (exit 1, not a failure), unless the project policy sets `merge_with_remote =
   true`, which allows the local fast-forward but still never pushes. Exit 0: merged,
   already recorded, or
   `merge: off` (no project policy file, or publication opt-in). Exit 1 `ask: …`: ask
   the user; only on their own yes in this conversation run it again with
   `--source user` (never in an unattended run); on no leave the branch. Other exit 1
   lines (`parked`, `waits for task/<parent>`) and exit 2 (refused: the gate, the root
   checkout on another branch, a diverged base, or local work at a path the merge
   writes; nothing changed) leave or name a `merge` inbox item; carry on. Exit 3: Git
   ran but the merge is not recorded; show the line, the inbox item says what to check.
   Never merge, switch branches or stash for it by hand.
   Ask before removing the worktree unless Finish allows it.
7. Phase `done`.
8. **Prune** (not asked): from the repository root run
   `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/prune_task.py" .work/<id>` and
   show its output. Every top-level `.md` file stays (task, plan, status, summary, checks,
   reviews) and so do the `impl-*.json` files and the final `role-*.json` metrics of
   external role invocations (only their scratch/progress files are pruned), everything
   else in the folder is deleted, and `worktree/` is left to the
   worktree question in step 4. If the script exits non-zero, show stderr: exit 2 means it
   refused and deleted nothing, exit 1 means some entries (`failed: <name>`) could not be
   removed and the rest was pruned. Do not retry or delete by hand.

### Trusted publication handoff (project opt-in)

Frozen since task-flow 0.20.0: no new features; fixes only.

Without `[publish] enabled = true` in project policy, follow the finish steps above
unchanged. With opt-in, the existing local finish sequence still runs, including
the finish gate, summary, record and trailers, and commit.
Require records enabled and a validated current review with Human attention. The
review transition must have captured `publication-review-<n>.md` before reviewer
launch. Missing evidence refuses publication; never manufacture a snapshot after
review. No arbitrary source edits are allowed after that snapshot.

After the local commit, the token-free orchestrator runs
`uv run --script plugins/task-flow/scripts/publish_task.py prepare --task-dir <absolute-task-dir>`
and shows `publication-request.md` and its digest. This replaces direct push/PR
execution in finish step 6 for opted-in tasks. Plan approval grants neither push nor
PR creation. Each action uses its own current policy decision or a human grant from
`grant-push` / `grant-pr` with the same `--task-dir` in a separate interactive
terminal. These grants bind the request digest, including attempt, plan, reviewed
source, checks and final commit. A changed request invalidates both grants.

The operator launches `publish_task.py publish --task-dir <absolute-task-dir>` using
uv from a separate trusted terminal or service outside the model process tree.
Only that process receives the configured `TASK_FLOW_PUBLISH_*` credential. Never
put it in the orchestrator, native subagents, API runners, CLI profiles, prompts,
command arguments, repository files or metrics; `pass_env` is not an exception.
The publisher isolates GitHub CLI configuration and authentication and records
non-secret resumable receipts. Authentication failures never fall back to a cached
personal login. Local completion may proceed independently of this external handoff.

Retain `publication*.md` through pruning. Do not remove worktrees or branches needed
by descendants. Report three outcomes separately: local completion, PR publication,
and integration into `main`. Children open draft against the parent recorded by task
status. The external operator runs `advance` with `--task-dir` after parent delivery;
it verifies fresh main ancestry, retargets to `main`, and returns while still draft.
On a later invocation it requires successful required checks on the current test
merge commit, binding both the head and new base, before marking ready. Humans merge
with merge commits. `delivery` (or `autopilot.py delivery <absolute-task-dir>`) verifies
the exact task commit against freshly fetched `main`; a merged intermediate PR stays
undelivered. No automatic merge, force-rebase or branch deletion is supported.


For publication opt-in, `publication-check-<n>.md` binds the source before checks;
the review transition rejects source changes made during or after those checks.
The transition to review-approved seals the review digest
and source snapshot in `publication-approval-<n>.md`. Subsequent review edits refuse
publication. Agent write tools cannot create or edit publication evidence or grants;
trusted workflow scripts own these retained Markdown files.

## Release — /task-flow:task-release

A release is not a task run: the five stops of a run (SKILL.md → Stops) do not apply to it;
it has exactly one gate of its own, the approval in step 5, which `--auto` does not exist
to skip.

All `release.py` calls run from the repository root:
`uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/release.py" <subcommand> ...`.
The targets and their version files, tag patterns, changelog paths, scopes and checks
live in `.claude/task-flow.release.toml` (override with `--config <path>`).

1. **Target.** Run `release.py targets`. When `$ARGUMENTS` has no `--target` and the
   config holds more than one target, ask which one; every later command then gets
   `--target <t>` in addition to `$ARGUMENTS`.
2. **Check.** Run `release.py check $ARGUMENTS` minus `--dry-run` (plus `--target <t>`
   when needed) — `check` has no `--dry-run` option. Exit 2 (a config or usage error):
   show stderr and end. Exit 1 (a refusal): show the failures and end — nothing has
   changed.
3. **Verify.** Run `release.py verify --target <t>` in the background (the checks can take
   a minute) and wait for it. Non-zero exit: show the output and end.
4. **Dry run** (only when `$ARGUMENTS` has `--dry-run`): run
   `release.py apply $ARGUMENTS` with `--dry-run`, show its output, and end. A dry run
   asks nothing.
5. **Approval gate — explicit policy only, no `--auto`.** Call
   `policy.py decide release` with project and isolation arguments from Policy.
   Skip the question only on exit 0 with `auto (explicit)`; log that explicit
   source. Exit 1 asks; exit 2 refuses. Show current → new version and the
   bump, any `warnings` from step 2 (for example tasks in flight, which do not block a release), the files that change, the changelog entry, the commit message and the tag.
   When exit 1 requires a question and no one can answer (an unattended run), write a
   `release` inbox item (Decision inbox) with the version, the bump and the tag, and
   end; the release itself stays human-only.
   When exit 1 requires a question, ask approve / edit / cancel. Edit version: remember that explicit `<version>` and re-run
   step 2 with it (replacing any version or `--major` / `--minor` / `--patch` in
   `$ARGUMENTS`). Edit entry: write the edited entry to
   `.work/_release/<target>-entry.md` (`.work/` is ignored, so the tree stays clean)
   and pass `--entry-file .work/_release/<target>-entry.md` in step 6. Cancel: end.
6. **Apply.** Run `release.py apply` with exactly the arguments of the last successful
   step-2 `check` run, minus `--dry-run` — that is the approved explicit `<version>` (or
   the original version or `--major` / `--minor` / `--patch` when it was not edited),
   plus `--target <t>`, `--since <ref>` and `--date` when they were given — plus
   `--entry-file .work/_release/<target>-entry.md` when the entry was edited; show its
   one result line. Never retry on your own.
7. **Push question — separate, default no.** Yes: `git push origin <branch>`, then
   `git push origin refs/tags/<tag>` — never `--tags`, never `--force`, never tag deletion
   or moving a tag. No: print both commands for later.

## Doctor — /task-flow:task-doctor

1. From the repository root, run
   `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/doctor.py" $ARGUMENTS`.
2. Show stdout verbatim — do not re-run the script, and do not summarise, re-sort, add or
   drop rows. Exit 1 means the FAIL rows are the result, not an error of the command;
   exit 2 is a usage error: show stderr and end.
3. Change nothing and offer no fixes beyond the printed ones: the doctor is read-only
   (there is no `--fix`), and it never prints a secret — key values are redacted.
4. If the command cannot start because `uv` is not found, print the uv installer
   one-liners for PowerShell
   (`powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`)
   and POSIX (`curl -LsSf https://astral.sh/uv/install.sh | sh`) and "restart Claude Code".
5. `--online` adds one authenticated request per profile in use,
   `GET <base_url>/models` — the provider's model list, which costs no tokens — and says
   whether the configured `model` is among the listed ids.

## Routing in the overview and dispatch

For every planned task resolve `models.py roles --project <repo-root> --task-dir <abs .work/<id>>`
using repository-root artifacts and configuration. Show the returned band
(or unclassified/default), inputs and selected profile with `autopilot.py estimate`
before the existing start gate. Distinguish a read-only preview from a pinned attempt.
Use per-task implementer kinds for mixed-task estimates, including stacked and epic
tasks. Do not use one run-wide model judgment. A plan/rule change regenerates the
overview and returns through the existing start gate; a pinned incompatible attempt
refuses and requires restoration or an explicitly authorized restart/retry.

Keep ordinary approval, phase, round, three-round/no-progress and failure/resume
handling unchanged. `--auto` skips only existing questions when Policy allows it. Pass the task-aware selected
starting profile to `implement.py`; it validates the pin before model contact and
publishes selection only after successful preflight. Actual fallback profiles and
nullable costs remain in round evidence; never reset or double-count External USD
because selection changed. A preflight refusal does not advance a round.

## External role accounting and budget scope

`task-autopilot` and `task-epic run` accept `--budget-scope claude|all`; persist it
in run.md at creation, including prepared-task and epic runs. Resume keeps the stored
scope; an explicit change updates the header and repeats the overview/start gate.
Absent scope means `claude`. Pass the stored scope to `autopilot.py estimate` and
`next` with `--budget-scope`. The script refuses conflicting scope flags.
In `all`, sum reported external input and output tokens by invocation identity once,
including backlog, planner, implementer and reviewer; cached tokens are already part
of input. Retain conservative stage estimates for future external work. Unknown usage
prevents asserting that a finite all-scope budget fits and stops before the next task.
USD never becomes tokens. An active task always resumes before run-level checks.
Report backlog USD separately at run level and include it in the overall external
spend; reviewer USD belongs to its task. Recompute from invocation records rather than
incrementing persisted totals. Preserve known subtotals alongside unknown totals.
Claude tokens remain in planning-tokens and Tokens used; exclude all external stage
usage from those cells. No changes to approval gates, round cap or no-progress rules.
