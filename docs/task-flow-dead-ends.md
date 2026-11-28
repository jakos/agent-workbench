# task-flow dead ends and blocking paths

Audited commit: 085aa93

This page maps every path in task-flow that stopped work in recent tasks or that
can stop a fully automatic run, including a run in which task-flow changes itself.
It is the first step towards that mode: each dead end gets a remedy and a follow-up
task, and no enforcement is loosened by this page.

## Method

- Sources: the hooks (`plugins/task-flow/hooks/hooks.json:16`), the scripts they and
  the orchestration call (`phase_gate.py`, `rules.py`, `guard.py`, `policy.py`,
  `role_contracts.py`, `role_run.py`, `role_runtime.py`, `implement.py`, `models.py`,
  `prune_task.py`, `release.py`, `epics.py`, `gates.py`, `cli_driver.py`,
  `approval_witness.py`), the agent definitions, the
  [workflow contract](../plugins/task-flow/skills/workflow/SKILL.md) and
  `orchestration.md`, all read at the audited commit.
- Incidents 1 to 13 are the blocking incidents listed for this task (from the tasks
  gate-under-5-minutes, claude-subagent-effort, in-session-plan-approval,
  in-session-approval-2 and hook-status-read-false-positive, and the 0.17.0 and
  0.18.0 releases). Each was traced to the statement that enforces it. Entries marked
  `Incident: none` were found by reading the code and instructions; each names the
  statement that blocks, and the entry says when it was not observed in a run.
- `Automatic run` answers: can a run with no human at the keyboard get past this
  point within the existing rules? `yes` — always; `partly` — only on some routes or
  with a workaround the agent can apply itself; `no` — a human action is required
  (an edit, an approval, a deletion, or a process kill).
- Every `path:line` reference is checked by `plugins/task-flow/tests/test_docs.py`:
  the file must exist and the line must be within the file. A follow-up task that
  removes or moves a cited statement must update its entry here, or that test fails.
  The test checks structure and that each citation resolves, not that it points at
  the right statement; the line numbers are those of the audited commit.
- Truncation markers are written here with a letter (`[N more lines]`), never with
  digits, because a digit form makes this page itself an incomplete input for an
  external reviewer (DE04).

## Dead ends

### DE01: Witness guard refuses read-only shell commands
- Incident: 1
- Enforced at: `plugins/task-flow/scripts/rules.py:356`, `plugins/task-flow/scripts/rules.py:315`, `plugins/task-flow/scripts/approval_witness.py:42`, `plugins/task-flow/scripts/phase_gate.py:1771`
- How it blocks: before 0.19.0 witnesses lived in `.work/.approval-witnesses/`, and `witness_command` refused any command with a `>` (also `2>&1`) or a word such as `sed`, `replace` or `cp` when a word resolved to `.`, `..` or `.work`, the ancestors of that directory; a slash-less glob resolved to `.`. So `git checkout -b task/x`, `git fetch . a:main`, `grep 'a.*b' . 2>&1`, `sed -n 1,5p *.py` and `rm *.tmp` were refused. Since 0.19.0 witnesses live outside the repository in `~/.claude/task-flow/approval-witnesses/<repo-hash>/`, so no repository path is an ancestor and the ancestor rule is gone.
- Automatic run: yes — fixed in 0.19.0; ordinary commands on `.`, `.work` and globs pass, and the installed plugin needs the 0.19.0 release (see Self-hosting).
- Remedy: done in 0.19.0. Still refused: issuance from model tools, any mutating command that names the witness storage, a mutating operand inside the root or on `~/.claude` or `~/.claude/task-flow`, mutation with the cwd there, and assigning `TASK_FLOW_WITNESS_DIR`, `HOME` or `USERPROFILE`. Since 0.20.0 these witness checks, the separate-terminal recovery check, the finish gate on a raw `git commit` in task context and the role rules are the only shell checks of the `phase_gate.py hook`; it no longer matches shell text for status writes or script phase actions.
- Follow-up: none — fixed in 0.19.0 by moving the witnesses out of the repository

### DE02: Chained epic removal refused as a dangling dependency
- Incident: 2
- Enforced at: `plugins/task-flow/scripts/epics.py:947`, `plugins/task-flow/scripts/epics.py:948`
- How it blocks: `cmd_remove` checks every remaining row for a parent in the removal set, but it also checks the rows being removed, so removing a parent together with its only child (a chain) is refused as "dangling dependency" although no remaining row would depend on a removed one; in the incident `epic.md` was edited by hand.
- Automatic run: partly — removing the rows one at a time, leaf first, passes the check; removing them in one call is refused.
- Remedy: skip rows whose task id is itself in the removal set; add a test for removing a chain and keep the refusal when a remaining row depends on a removed one.
- Follow-up: epic-chained-remove

### DE03: Plans that the implementer cannot satisfy, or with worktree-relative paths
- Incident: 3
- Enforced at: `plugins/task-flow/agents/planner.md:22`, `plugins/task-flow/scripts/phase_gate.py:1369`, `plugins/task-flow/scripts/phase_gate.py:1056`, `plugins/task-flow/skills/workflow/SKILL.md:360`
- How it blocks: the planner is told only that criteria must be decidable; nothing checks that the implementer can produce the evidence or that cited paths are repository-relative, so a wrong plan reaches implementation; the implementer may only report `BLOCKED:`, which returns to the human; a plan edit changes the plan digest, so the approval found by `authorize` no longer matches and every protected action refuses until a new approval; a blocked or invalid plan makes every gate action refuse.
- Automatic run: no — getting out needs a human edit of `task.md`, a re-plan and, under a policy that asks for human approval, a fresh `/task-flow:task-approve`.
- Remedy: validate plan inputs mechanically before approval (no absolute or worktree-relative paths, no `manual:` verification when the task forbids manual criteria, every cited test file present or created by a step); after `BLOCKED:` let the orchestrator append the reason to `task.md` as an audited revision and re-plan, with approval still decided by policy.
- Follow-up: plan-contract-repair

### DE04: Truncation-marker text in a legitimate file refuses external review
- Incident: 4
- Enforced at: `plugins/task-flow/scripts/role_run.py:207`, `plugins/task-flow/scripts/role_run.py:388`, `plugins/task-flow/scripts/role_contracts.py:97`, `plugins/task-flow/scripts/implement.py:1045`, `plugins/task-flow/tests/test_implement.py:888`
- How it blocks: `read_required` and the touched-file loop refuse any input that contains text matching `TRUNCATION_MARKERS`; the implementer's own post-edit output produces the `...[N more lines]` form, and a test asserts it literally, so any change that touches that test file (or a document quoting the marker) is refused by the external reviewer before model contact, on every resume.
- Automatic run: no — the same inputs refuse every time; only a Claude reviewer, or changing the file so the literal disappears, gets past.
- Remedy: decide completeness by provenance, not by text: check markers only in content the host itself truncated (tool output, model artifacts) and read repository files whole by size limit alone; keep refusing oversized and binary inputs.
- Follow-up: review-input-contract

### DE05: Review Scope must be exactly none for approval
- Incident: 5
- Enforced at: `plugins/task-flow/scripts/role_contracts.py:873`, `plugins/task-flow/scripts/phase_gate.py:792`
- How it blocks: before 0.19.0 `validate_review` counted any Scope other than exactly `none` as a must-fix item, so an approving review that wrote `none — <explanation>` contradicted itself and was refused, and the gate re-validates the review on the transition to review-approved. Since 0.19.0 `none` followed by a dash or colon and an explanation, on one line, counts as an empty scope.
- Automatic run: yes — fixed in 0.19.0; any other Scope text still blocks an approval.
- Remedy: done in 0.19.0.
- Follow-up: none — fixed in 0.19.0; every other Scope text still blocks approval

### DE06: Multi-line plan steps rejected with one reason per line
- Incident: 6
- Enforced at: `plugins/task-flow/scripts/role_contracts.py:267`, `plugins/task-flow/scripts/role_contracts.py:279`, `plugins/task-flow/skills/workflow/orchestration.md:368`
- How it blocks: before 0.19.0 `_check_steps` refused every continuation line as "not a numbered step line", while criteria already accepted indented continuations. Since 0.19.0 indented continuation lines under Steps are skipped exactly as under criteria; an unindented stray line still fails. The Claude planner route still has no automatic repair loop.
- Automatic run: partly — indented continuations pass since 0.19.0; other plan errors from the Claude planner still need a manual repair message.
- Remedy: indented continuations done in 0.19.0; after a Claude planner run, validate with `role_contracts.py` and give the planner one automatic repair with the reasons, as `role_run.py` does.
- Follow-up: plan-contract-repair

### DE07: Implementer cannot write its Log line
- Incident: 7
- Enforced at: `plugins/task-flow/agents/implementer.md:30`, `plugins/task-flow/scripts/phase_gate.py:1781`, `plugins/task-flow/scripts/phase_gate.py:1553`, `plugins/task-flow/scripts/phase_gate.py:1528`
- How it blocks: the implementer is told to append to `status.md`, but the hook refuses every Edit or Write of a task's `status.md` as a direct status mutation; the orchestrator records the line with `phase_gate.py note`, which calls `authorize` and so works only after approval; the `blocked` transition needs a `BLOCKED:` line in the Log, which only that relay can write.
- Automatic run: partly — the orchestrator relays the line through `note` after approval; a subagent that follows its instructions literally is refused, and a relay before approval is impossible.
- Remedy: change the Claude implementer contract to return its Log or `BLOCKED:` line in the final report (as `implement.py` already writes them for external rounds) and let the orchestrator record it through `note`; keep direct writes of `status.md` refused.
- Follow-up: implementer-log-channel

### DE08: Implementer routing pin refuses after a configuration change
- Incident: 8
- Enforced at: `plugins/task-flow/scripts/models.py:1060`, `plugins/task-flow/scripts/models.py:1090`, `plugins/task-flow/scripts/models.py:1246`
- How it blocks: before 0.19.0 any change to the routing inputs or to the pinned implementer profile made `attempt_record` or `bind_implementer_host` refuse with "restore the pinned route", so the implement phase could not start until the old configuration was restored by hand. Since 0.19.0 a change between implementer rounds is re-pinned and recorded in History (`implementer-route-repinned`); a change during a round (its `impl-<n>` progress or metrics exist), a plan change, a host change and removing routing still refuse. Since 0.20.0 an epic retry moves the old attempt's progress logs into its archive, and metrics identical to the archived copy do not count as a started round, so a retried attempt re-pins at its boundaries too.
- Automatic run: partly — a configuration change between rounds passes since 0.19.0, also after an epic retry since 0.20.0; a change during a round still needs the old configuration restored.
- Remedy: round-boundary re-pin done in 0.19.0, retried attempts in 0.20.0. Remaining: let the `models.py roles` preview report drift without failing for finished tasks.
- Follow-up: routing-pin-repin

### DE09: Approval needs a typed human command within five minutes
- Incident: 9
- Enforced at: `plugins/task-flow/scripts/approval_witness.py:31`, `plugins/task-flow/scripts/approval_witness.py:152`, `plugins/task-flow/scripts/phase_gate.py:1808`, `plugins/task-flow/scripts/phase_gate.py:1296`, `plugins/task-flow/skills/task-approve/SKILL.md:5`, `plugins/task-flow/skills/task-release/SKILL.md:5`
- How it blocks: human approval is evidence issued only by the real prompt hook for the exact text `/task-flow:task-approve <id>`, valid for 300 seconds and single-use; the approve and release skills cannot be invoked by the model; when policy requires human approval, a human away from the machine stops the run.
- Automatic run: partly — a policy with `plan_approval = auto` or `auto-low-risk` approves without a human; release and extra-round grants always need a human.
- Remedy: offer a documented self-hosting policy (auto approval for low-risk plans, human for the rest) and let autopilot continue with independent tasks while one waits; keep the witness lifetime, the exact-command rule and human-only release.
- Follow-up: unattended-authorization

### DE10: Leaked test processes lock the worktree
- Incident: 10
- Enforced at: `plugins/task-flow/tests/test_sandbox.py:650`, `plugins/task-flow/tests/test_sandbox.py:1017`, `plugins/task-flow/scripts/prune_task.py:81`, `plugins/task-flow/skills/workflow/orchestration.md:1033`
- How it blocks: the sandbox timeout tests start a grandchild that loops forever (writing a heartbeat file) or sleeps for ten minutes; when its parent has already exited, nothing reaps it, so `python.exe` keeps files in the worktree open for days; `git worktree remove` fails and `prune_task.py` leaves `worktree/` to the human question.
- Automatic run: no — a human has to find and end the processes, then remove the worktree.
- Remedy: bound every test child (exit when a sentinel file disappears or after a short deadline) and start it in a job object or process group the test kills in cleanup; let finish report the processes holding the worktree instead of failing silently.
- Follow-up: process-tree-cleanup

### DE11: Release refuses a tree dirtied outside a task
- Incident: 11
- Enforced at: `plugins/task-flow/scripts/release.py:613`, `plugins/task-flow/scripts/release.py:618`
- How it blocks: `release.py check` refuses on any `git status --porcelain` output in the root checkout, so a configuration change made outside a task (for example a local `.claude/task-flow.models.toml` edit) blocks the release until it is committed or stashed.
- Automatic run: no — release is human-gated anyway, and the dirty file needs a human decision.
- Remedy: name the dirty paths in the refusal and whether they are inside the target's scope; route configuration changes through a task; keep refusing a dirty tree.
- Follow-up: release-dirty-scope

### DE12: The installed plugin is older than the repository
- Incident: 12
- Enforced at: `plugins/task-flow/hooks/hooks.json:9`, `plugins/task-flow/skills/workflow/orchestration.md:439`, `plugins/task-flow/scripts/models.py:503`, `plugins/task-flow/scripts/models.py:532`, `plugins/task-flow/scripts/doctor.py:721`
- How it blocks: hooks, gates and every orchestration script run from `${CLAUDE_PLUGIN_ROOT}`, the installed copy, which rejects unknown configuration keys and tables; a task that adds a key (`[gates] workers`, `[roles.effort]`) and uses it in the repository configuration is refused by the old copy until a release and a plugin update; the doctor only warns.
- Automatic run: no — the release is human-only and the plugin update is a human action.
- Remedy: record the minimum plugin version a configuration file needs and refuse with an "update the plugin" message instead of an unknown-key error; never adopt new configuration keys in the same task that introduces them; make release-and-update an explicit epic step.
- Follow-up: self-hosting-copy-selection

### DE13: Process-tree kill denied in the Codex sandbox on Windows
- Incident: 13
- Enforced at: `plugins/task-flow/scripts/gates.py:308`, `plugins/task-flow/scripts/cli_driver.py:380`, `plugins/task-flow/tests/test_gates.py:497`, `plugins/task-flow/tests/test_cli_driver.py:376`
- How it blocks: on Windows a timed-out command is killed with `taskkill /F /T`; that sandbox denies it, only the direct child is killed, and the timeout tests that check the whole tree is gone fail there on every run.
- Automatic run: no — the same tests fail deterministically inside that sandbox.
- Remedy: kill trees through a job object the runner owns, with `taskkill` as fallback, and probe the capability so the tests report a clear skip reason where neither is available.
- Follow-up: process-tree-cleanup

### DE14: Read-only shell commands that mention status.md are refused
- Incident: none
- Enforced at: `plugins/task-flow/scripts/phase_gate.py:1790`, `plugins/task-flow/scripts/phase_gate.py:864`
- How it blocks: before 0.19.0 a shell command counted as a status mutation when it named `status.md` and contained any `>` (also `2>&1` or `>/dev/null`) or a writer word, so `cat <task>/status.md 2>&1` was refused; 0.19.0 narrowed the match to real write forms, and since 0.20.0 the hook does not match shell text for `status.md` at all: the Bash and PowerShell checks keep only the witness, recovery, `git commit` finish and role rules, and `tampered` compares `phase`, `round` and `plan-approved` with the last allowed decision of `gates.jsonl` at every transition and protected action.
- Automatic run: yes — fixed in 0.19.0 and removed in 0.20.0; reads and writes through a shell both pass the hook, and a hand-edited header is refused at the next transition with a `recover` inbox item.
- Remedy: done in 0.20.0 (enforcement at transitions). Edit and Write of `status.md` are still refused by path; a shell edit is detectable, not impossible, and `gates.jsonl` stays the authority. Known limits: a header rolled back by exactly one decision is accepted (it is also what a crash between the gate's log append and its status publish leaves), deleting `gates.jsonl` disables the comparison, and an epic retry is evidenced by files only (the status History line, the archived `spend.md` and the epic's History), so a forged retry that writes all three starts a new attempt.
- Follow-up: none — fixed in 0.19.0 by hook-status-read-false-positive and replaced in 0.20.0 by detection at transitions; Edit and Write of status.md stay refused

### DE15: Autonomous preset refuses every gated action
- Incident: none
- Enforced at: `plugins/task-flow/scripts/policy.py:237`, `plugins/task-flow/scripts/phase_gate.py:1326`, `plugins/task-flow/scripts/phase_gate.py:1837`
- How it blocks: `policy.effective` refuses unless it is told that isolation is active when the preset is `autonomous` or `isolation_required` is set, but `phase_gate.py` always calls it without an isolation argument, so every gate decision and every hooked launch is refused with "missing isolation backend" even when a sandbox backend is configured; found by reading, not observed (no test covers the combination).
- Automatic run: no — the preset meant for unattended runs cannot pass the gate at all.
- Remedy: resolve the active isolation backend in `phase_gate.py` from the validated sandbox policy and pass it to `effective`; keep the refusal when no backend is active.
- Follow-up: gate-isolation-backend

### DE16: Interrupted gate log needs human recovery in a separate terminal
- Incident: none
- Enforced at: `plugins/task-flow/scripts/phase_gate.py:310`, `plugins/task-flow/scripts/phase_gate.py:487`, `plugins/task-flow/scripts/phase_gate.py:664`, `plugins/task-flow/scripts/phase_gate.py:1851`
- How it blocks: a `gates.jsonl` whose last line was cut (crash, full disk, killed process) refuses every protected action; recovery needs `recover --source user`, which the hook refuses from model tools, and any read or write error of the evidence refuses the protected operation as well.
- Automatic run: partly — since 0.20.0 a torn final line that is not valid JSON is moved to `gates.jsonl.torn` by trusted code when the project policy sets `auto_torn_tombstone`; anything else, including a torn line that parses as JSON, still needs a human in a separate terminal and is parked with a `recover` inbox item.
- Remedy: done in 0.20.0 for non-JSON fragments under `auto_torn_tombstone`; human recovery stays for anything that could carry authority.
- Follow-up: unattended-authorization

### DE17: Round cap is extended only by a human grant
- Incident: none
- Enforced at: `plugins/task-flow/scripts/phase_gate.py:1472`, `plugins/task-flow/scripts/phase_gate.py:966`
- How it blocks: after the last allowed round without APPROVED the run escalates; `/task-flow:task-grant` typed by a human raises the ceiling, and since 0.20.0 the gate itself adds one round per `auto_extra_rounds` when the failing set of the last round is a strict subset of the round before.
- Automatic run: no — this is an intended stop of every run.
- Remedy: keep it; an automatic driver escalates the task, writes a `grant` inbox item and continues with independent work (0.20.0).
- Follow-up: none — the round cap and its human-only extension are intended stops (SKILL.md, Stops), and removing them would loosen enforcement.

### DE18: Epic retry needs explicit user authorization
- Incident: none
- Enforced at: `plugins/task-flow/skills/workflow/SKILL.md:117`, `plugins/task-flow/skills/workflow/orchestration.md:954`, `plugins/task-flow/scripts/models.py:955`
- How it blocks: a failed epic member is reset to round 0 only with `--authorized`, the user's explicit authorization, and `--auto` never grants it; the routing pin treats only such a reset as a new attempt.
- Automatic run: partly — since 0.20.0 `retry --policy` resets a failed member without a human as often as the project's `auto_epic_retry` allows (default 0), recorded as `authorized by policy`; a member that stopped on no progress still waits for the human.
- Remedy: done in 0.20.0 as the default-off `auto_epic_retry` key; never more than the key allows.
- Follow-up: unattended-authorization

### DE19: Hooks block every tool call when uv is slow
- Incident: none
- Enforced at: `plugins/task-flow/hooks/hooks.json:23`, `plugins/task-flow/hooks/hooks.json:25`, `plugins/task-flow/scripts/guard.py:57`
- How it blocks: a `uv run --script` hook runs before every Edit, Write and shell call with a 15 second timeout and `onFailure: block`; with a cold uv cache (Python 3.14 to download) or a slow machine it times out and the tool call is blocked, including the shell call that would warm the cache; found by reading, not observed. Before 0.19.0 two such processes started per call; since 0.19.0 `phase_gate.py hook` also runs the role rules of `guard.py`, so one process starts.
- Automatic run: partly — a warm cache passes; a cold one blocks until a human warms it.
- Remedy: merging the two PreToolUse hooks is done in 0.19.0; have `task-doctor` warm the cache and report hook latency; keep `onFailure: block`.
- Follow-up: hook-command-precision

## Self-hosting

This audit describes a session using the marketplace-installed copy. For
day-to-day development of agent-workbench, the checkout has
[development entry points for both hosts](../plugins/task-flow/codex/README.md#this-checkout).

When task-flow changes task-flow, three copies exist at once: the installed plugin
(`${CLAUDE_PLUGIN_ROOT}`, the copy Claude Code loaded), the root checkout (the
repository on the base branch, holding `.claude/` configuration and `.work/`), and
the task worktree (the branch being changed).

| Phase | Governing copy | Evidence |
| --- | --- | --- |
| hooks | installed plugin | `plugins/task-flow/hooks/hooks.json:23` |
| plan | installed plugin (agent and runner), root checkout (`.claude/task-flow.md`) | `plugins/task-flow/skills/workflow/orchestration.md:374`, `plugins/task-flow/agents/planner.md:14` |
| approve | installed plugin (hook and gate), root checkout (policy file) | `plugins/task-flow/scripts/phase_gate.py:1808`, `plugins/task-flow/scripts/phase_gate.py:1400` |
| baseline | installed plugin (runner), task worktree (tests at the base) | `plugins/task-flow/skills/workflow/orchestration.md:430`, `plugins/task-flow/skills/workflow/orchestration.md:439` |
| implement | installed plugin (agent, guard), root checkout (routing configuration), task worktree (edits) | `plugins/task-flow/skills/workflow/orchestration.md:457`, `plugins/task-flow/skills/workflow/orchestration.md:475`, `plugins/task-flow/tests/test_implement.py:398` |
| check | installed plugin (`gates.py`), root checkout (`[gates]` configuration), task worktree (the new tests) | `plugins/task-flow/skills/workflow/orchestration.md:511`, `plugins/task-flow/tests/test_models.py:92` |
| review | installed plugin (agent, runner, contract), root checkout (risk configuration at the base), task worktree (diff) | `plugins/task-flow/skills/workflow/orchestration.md:528`, `plugins/task-flow/skills/workflow/orchestration.md:538`, `plugins/task-flow/scripts/role_run.py:352` |
| finish | installed plugin (finish gate, prune), task worktree (commit) | `plugins/task-flow/scripts/phase_gate.py:1902`, `plugins/task-flow/skills/workflow/orchestration.md:1027`, `plugins/task-flow/skills/workflow/orchestration.md:1036` |
| release | installed plugin (`release.py`), root checkout (release configuration, clean tree) | `plugins/task-flow/skills/workflow/orchestration.md:1099`, `plugins/task-flow/scripts/release.py:613` |

The bootstrap problem: every enforcing piece — hooks, `phase_gate.py`, `rules.py`,
`role_contracts.py`, the agent definitions and `gates.py` — runs from the installed
plugin, while the change lives in the task worktree. A task that changes a hook, a
gate, a contract or an agent is therefore planned, checked, reviewed and finished by
the old copy. Its new tests run against the new scripts in the worktree, but the
process around them does not use the new code until the change is merged, released
with `/task-flow:task-release` (human only) and the plugin is updated. Two
consequences follow. First, a fix to a dead end cannot help the task that makes it:
a task that removes DE01 is still refused by DE01 while it runs. Second, a task that
starts using a new configuration key in the root checkout breaks the old copy for
every other task (DE12). The follow-up epic is therefore ordered so that each fix is
released before a later task depends on it, and no task adopts a new configuration
key in the same change that introduces it.

## Follow-up epic

Ordered so that the dead ends that stop an automatic run of task-flow on itself are
removed first: the hook false positives and the Log channel affect every task, the
isolation fix is a precondition of the autonomous preset, and the plan and review
contracts decide whether a round can complete without a human message.

| # | Task | Depends on |
| --- | --- | --- |
| 1 | hook-command-precision | - |
| 2 | implementer-log-channel | hook-command-precision |
| 3 | gate-isolation-backend | - |
| 4 | plan-contract-repair | - |
| 5 | review-input-contract | plan-contract-repair |
| 6 | self-hosting-copy-selection | - |
| 7 | unattended-authorization | gate-isolation-backend |
| 8 | routing-pin-repin | - |
| 9 | process-tree-cleanup | - |
| 10 | release-dirty-scope | - |
| 11 | epic-chained-remove | - |

### hook-command-precision

Make hook start-up reliable (DE19): warm uv's cache from `task-doctor` and report hook
latency. DE01 and the merged PreToolUse process are done in 0.19.0. Must not loosen:
every write, deletion or replacement of the witness root
(`~/.claude/task-flow/approval-witnesses/`) and its near ancestors, and every write
form of a task's `status.md`, stays refused; `onFailure: block` stays.

### implementer-log-channel

Return the Claude implementer's Log and `BLOCKED:` lines in its report and record them
through `phase_gate.py note` (DE07). Must not loosen: agents still cannot write
`status.md`, and `note` still requires the current plan approval.

### gate-isolation-backend

Pass the active isolation backend from the validated sandbox policy to
`policy.effective` in `phase_gate.py` (DE15). Must not loosen: without an active
backend the autonomous preset and `isolation_required` still refuse.

### plan-contract-repair

Accept indented step continuations, validate Claude planner output with one automatic
repair, and lint plans for inputs the implementer cannot produce (DE03, DE06). Must
not loosen: approval stays bound to the plan digest, and a changed plan still needs a
new approval decided by policy.

### review-input-contract

Decide input completeness by provenance rather than marker text and accept an
explained `none` Scope (DE04, DE05). Must not loosen: oversized, binary and
host-truncated inputs stay refused, and any real out-of-scope change still blocks
approval.

### self-hosting-copy-selection

Add a minimum-plugin-version handshake to configuration files and document the
release-then-adopt order for changes to enforcing code (DE12). Must not loosen:
unknown keys remain errors, and the installed copy keeps enforcing hooks and gates.

### unattended-authorization

Provide a documented self-hosting policy for unattended runs, automatic tombstoning of
a non-JSON gate-log fragment, and an opt-in, bounded automatic epic retry (DE09, DE16,
DE18). Must not loosen: the witness lifetime and exact-command rule, human-only
release and grants, and human recovery of any parsable log line stay as they are.

### routing-pin-repin

Report routing drift in the preview and allow a gate-recorded re-pin at a round
boundary (DE08). Must not loosen: the model never changes inside a round, and silent
drift still refuses.

### process-tree-cleanup

Kill process trees through a job object with `taskkill` as fallback, and bound and reap
every test child process (DE10, DE13). Must not loosen: timed-out commands still fail
and their whole tree is still ended.

### release-dirty-scope

Name the dirty paths and their scope in the release refusal (DE11). Must not loosen:
a dirty tree still refuses a release.

### epic-chained-remove

Allow removing a chain of rows together when no remaining row depends on a removed
one (DE02). Must not loosen: started tasks still cannot be removed, and a remaining
row with a removed parent still refuses.
