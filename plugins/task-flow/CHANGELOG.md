# Changelog

## 0.23.1 - 2026-11-30

### Fixes

- fix(task-flow): after the baseline, accept a failing check whose excerpt has no recognised error line (a formatter's warnings, say); the gate refused such `checks-<n>.md` files that `gates.py` wrote itself, leaving fix, review and escalation all refused
- fix(task-flow): `gates.py` picks `[warn]` and `[error]` lines (Prettier) as the failure excerpt

### Other

- docs: describe task-flow 0.23.1 in `docs/task-flow-0.23.1.md`

## 0.23.0 - 2026-11-29

### Features

- feat(task-flow): in-round fix loop: after a check with introduced failures, `phase_gate.py fix` sends the implementer back within the same round, before the review; the try's checks move to `checks-<n>-try<k>.md` and it counts neither as a round nor as a no-progress point
- feat(task-flow): policy key `fix_attempts` (0 to 3, default 1, autonomous preset 2; 0 turns the loop off)
- feat(task-flow): `implement.py --fix-try <k>` gives the external implementer the try's introduced failures instead of the review Fix list and writes `impl-<n>-fix<k>.json`; the Claude implementer gets the same rules in its launch prompt
- feat(task-flow): task-list and doctor show `round <n>, fix <k>` while a fix try runs; the reviewer gets the try files as history only

### Other

- docs: describe task-flow 0.23.0 in `docs/task-flow-0.23.0.md`

## 0.22.0 - 2026-11-29

### Features

- feat(task-flow): close an escalated or blocked task whose work landed by hand with `/task-flow:task-close <id> <commit>` and `phase_gate.py close --landed`; the gate requires user prompt evidence and a commit on the recorded base, and resolves the task's `blocked`, `grant` and `merge` inbox items
- feat(task-flow): task-list shows such a task as `done (landed by hand)`, and doctor has a `tasks` row that names it

### Other

- docs: describe task-flow 0.22.0 in `docs/task-flow-0.22.0.md`

## 0.21.1 - 2026-11-29

### Fixes

- fix(task-flow): gate in-place tasks on their own task branch; new `phase_gate.py create-branch` and doctor `in-place tasks` row (1e42d77)

### Other

- docs: describe task-flow 0.21.1 in `docs/task-flow-0.21.1.md`

## 0.21.0 - 2026-11-29

### Features

- feat(task-flow): fast-forward approved tasks into their base when policy allows (97ade95)

- feat(task-flow): start the next stacked task from the updated base (aa37571)

- feat(task-flow): doctor's policy.toml row says whether merge is active (9889f96)

- feat(task-flow): leave a base that tracks a remote to a pull request; `merge_with_remote = true` in the project policy allows the local fast-forward (71521f0)

### Other

- docs(task-flow): run the merge step in finish, autopilot and epics (9fdbffd)

- docs: describe task-flow 0.21.0 in `docs/task-flow-0.21.0.md`

## 0.20.1 - 2026-11-29

### Features

- feat(task-flow): freeze and unfreeze a task that has not started (6c8552c)

### Fixes

- fix(task-flow): let read-only commands name the witness folder (bdacb55)

- fix(task-flow): epics.py validate reports every error in one run (ca5d6fd)

- fix(task-flow): accept common hand edits in epic.md (9f8b2ef)

### Other

- docs: describe task-flow 0.20.1 in `docs/task-flow-0.20.1.md`

## 0.20.0 - 2026-11-28

### Breaking changes

- chore(task-flow)!: remove metrics, PR review and SDLC status; freeze sandbox and publication (a33d26b)

### Features

- feat(task-flow): plans state their known limits; reviewers judge against them (a0e3436)

- feat(task-flow): bounded automatic recovery under policy keys (3bbbd05)

- feat(task-flow): park human decisions in a decision inbox (de167f0)

### Fixes

- fix(task-flow): the implementer reports its Log line, it does not write it (7a22509)

### Removed

- `scripts/metrics.py` and the `[metrics]` policy table; a policy file that still has
  the table is refused with a hint to delete it.
- `scripts/pr_review.py`, `scripts/pr_review_anthropic.py`, the `bench/` harness,
  `.github/workflows/pr-review.yml`, `.claude/task-flow.pr-review.toml` and `REVIEW.md`.
- `scripts/sdlc_status.py` and the optional SDLC status refresh step of
  `/task-flow:task-finish`.
- The shell-text matching of `status.md` writes and script invocations in the
  `phase_gate.py` hook; a hand-edited status header is now detected at the next
  transition.
- Frozen, not removed: `scripts/sandbox.py` and `scripts/publish_task.py` take fixes
  only.

### Other

- refactor(task-flow): enforce status at transitions, not on shell text (6b80565)

- docs: describe task-flow 0.20.0, carry on, record, ask later (86fa9bf)

- docs(task-flow): make enforcement changes outside task-flow (956e506)

## 0.19.0 - 2026-11-28

### Features

- feat(task-flow): coordinate Claude and Codex hosts (7d827d9)

- feat(task-flow): support Codex workflows (838ab17)

- feat(task-flow): support OpenAI per-token API billing (c081510)

### Fixes

- fix(task-flow): accept baseline failures without parseable detail (bea43b6)

- fix(task-flow): re-pin the implementer route at a round boundary (b680898)

- fix(task-flow): compact the reviewer diff before refusing on size (490e58d)

- fix(task-flow): accept annotated empty scope and indented step continuations (d083a6a)

- fix(task-flow): stop refusing native Claude roles in dual-host projects (e59bee2)

- fix(task-flow): run the role rules inside the single PreToolUse hook (1870279)

- fix(task-flow): move approval witnesses out of the repository (36583fa)

- fix(task-flow): stop the status hook refusing read-only commands (59755c6)

### Other

- test(task-flow): isolate the doctor snapshot from Git maintenance (0c7ef74)

- docs: audit task-flow dead ends and blocking paths (d2d1c32)

## 0.18.0 - 2026-11-21

### Features

- feat(task-flow): set reasoning effort per Claude subagent role (92ffc9d)

### Fixes

- fix(task-flow): isolate the CLI scratch-cleanup test from parallel checks (536bc4d)

## 0.17.0 - 2026-11-20

### Breaking changes

- chore(task-flow)!: remove the benchmark harness (#3) (1831b1b)

### Features

- feat(task-flow): approve plans and grant rounds in session (#2) (1ad9bee)

### Other

- perf(task-flow): run gate checks in parallel and speed up implement tests (2e73020)

- docs: rebuild README and add a short how-to with a roadmap graph (2abd426)

## 0.16.0 - 2026-11-15

### Features

- feat(task-flow): warn instead of refusing a release while tasks are in flight (018f42e)

- feat(task-flow): allow a reasoning-effort override in a read-only command (4389d3a)

- feat(task-flow): run model-influenced commands in an opt-in container sandbox (b03eaa3)

- feat(task-flow): keep a start-gate approval valid across a controlled stacked base change (72197e3)

### Other

- test(task-flow): drop the setup-page permissions test and tidy formatting (342960c)

- test(task-flow): compare resolved paths in the rebase git-call test (c918ea7)

## 0.15.0 - 2026-11-09

### Features

- feat(task-flow): add an advisory AI review for every same-repository PR (c5f6e86d9573)

- feat(task-flow): publish approved task branches through protected PRs (574f3d1820ab)

## 0.14.0 - 2026-11-08

### Features

- feat(task-flow): add delivery metrics with a reproducible baseline (b8df2c5129ce)

- feat(task-flow): enforce the key gates with shared checks and hooks (55df8fb8b048)

- feat(task-flow): add a per-repository autonomy policy (a70ec0ed763b)

- feat(task-flow): add risk flags to reviews for review by exception (9e7e15a37bfe)

## 0.13.0 - 2026-11-06

### Features

- feat(bench): publish run time next to cost and quality (edb589043f8e)

- feat(bench): run agent command-line tools in the benchmark (8a9ab5a1b32f)

- feat(bench): add a repeatable benchmark protocol with per-round hidden probes (75faea38eca0)

- feat(task-flow): run the backlog and reviewer roles through an external profile (f344a8959d4c)

- feat(task-flow): choose the implementer per task by plan size (4426ff497e8a)

- feat(task-flow): run the planner role through an external profile (0e274f40556b)

- feat(task-flow): add a generic cli driver to implement.py (eb50a6dedbf6)

- feat(task-flow): add task epics to group, run and inspect related tasks (3762010cc962)

- feat(task-flow): add an opt-in finish record and commit trailers (db4c4b2b5616)

- feat(task-flow): publish notes for merged runs and mixed turn limits (375b2f822572)

- feat(task-flow): add bench.py merge and fill the All table in report.md (596565f690db)

### Fixes

- fix(task-flow): make two tests independent of the host (8518e8381b15)

- fix(task-flow): make the doctor and cli driver tests independent of the host (5070d8e1fa63)

- fix(task-flow): make the test suite portable across Windows, Linux and drives (2b01f58b6a0d)

### Other

- docs: state the AI-native SDLC purpose and generate the stage status view (b65d89da0836)

- ci: run the task-flow gates on GitHub Actions (a200303d5265)

- docs(task-flow): save the first benchmark runs (383d3414bf2e)

## 0.12.0 - 2026-11-02

### Features

- feat(task-flow): add bench.py publish for the results page, chart and history (8940cea6a727)

- feat(task-flow): add the first benchmark cases, check-case and a results log (ead1a2b9a854)

- feat(task-flow): add bench.py to compare implementer profiles on frozen cases (1bfb6e35580f)

- feat(task-flow): add task-doctor, a read-only environment and configuration check (01089de5aec9)

- feat(task-flow): post-edit feedback and prompt extras for the external implementer (b066e5e0cdfa)

- feat(task-flow): add an Anthropic Messages driver for the external implementer (9776b9896b44)

- feat(task-flow): add gates.py to run plan verification commands without a model (4ae798fa7aea)

- feat(task-flow): run Windows .cmd and .bat tools from the external implementer (be22872dbbc9)

- feat(task-flow): run existing tasks as a stack with task-autopilot --tasks (c06ee48dd802)

### Fixes

- fix(task-flow): accept scientific-notation costs in autopilot and tighten its docs and tests (d10cc1ffd455)

### Other

- docs: rewrite the README as a short task-flow front page (74238543f90d)

- docs: add Mermaid diagrams, a full setup guide and diagram checks (bb9117e1f763)

- docs: move the detailed task-flow documentation into docs/ subpages (59296249b790)

## 0.11.0 - 2026-11-01

### Features

- feat(task-flow): add /task-flow:task-release with a script-computed release (3e60b338fe64)

- feat(task-flow): account Claude tokens and external USD separately in the autopilot (6e92f7a97e40)

- feat(task-flow): choose each Claude role's model from models.toml (1987abbbdab9)

- feat(task-flow): implement.py reports per-turn timing, a heartbeat, retries and a progress trail (321402bd3d15)

- feat(task-flow): route the implementer role to implement.py when models.toml names a profile (8d33a2bbdf66)

- feat(task-flow): implement.py runs one implementer round on a non-Claude model (7ba81430147c)

### Fixes

- fix(task-flow): implement.py stages only what the round produced (d4471da80409)

### Other

- test(task-flow): make test_child_env_is_allowlisted deterministic (36d1cae69c99)

- docs: refresh task-flow, root and getting-started docs for the release (522d86d045fc)

- refactor(task-flow): one set of denial rules in rules.py for guard and implement.py (a69400fa1f36)
