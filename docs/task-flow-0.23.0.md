# task-flow 0.23.0: in-round fix loop

Before this release, a check that failed after implementation reached the implementer
only through the next round's review. One small error, such as a typo in a browser
test, cost a full round. When a large criterion failed in every round, the no-progress
rule could escalate the task after two rounds even though each round fixed the
previous failure.

Now the implementer gets the failures at once and fixes them in the same round. The
reviewer runs only after that.

```text
implement(n) → check(n)
  no introduced failures              → review(n)
  introduced failures, tries left     → fix(n, k) → check(n) → (repeat)
  introduced failures, no tries left  → review(n)
```

"Introduced" has its usual meaning: Result FAIL or ERROR in `checks-<n>.md` that
`checks-0.md` does not explain. Pre-existing failures never start a fix try.

## The policy key

```toml
fix_attempts = 1 # 0..3 tries per round; 0 turns the loop off
```

The default is 1. The `supervised` and `gated` presets keep 1, and `autonomous` sets 2.
The user file may set the key, and the project file wins. Repositories without a policy
file have no fix loop.

## What the gate checks

`phase_gate.py fix --task-dir <task-dir>` is its own action. A plain `transition` from
`checking` to `implementing` is still refused. `fix` requires all of these:

- phase `checking` at round n ≥ 1, the plan approval and the operation lock
- at least one introduced failure in `checks-<n>.md`, classified by the same parser the
  stop rules use
- fewer than `fix_attempts` tries in this round. The count restarts with each round and
  each re-plan.
- the in-place branch check for `worktree: none`

## What it records

- a `fix` event in `gates.jsonl` with `fix: {schema: fix/1, try, checks}`. `checks` is
  the digest of the moved checks file.
- `checks-<n>.md` moved to `checks-<n>-try<k>.md`, and with publication enabled
  `publication-check-<n>.md` moved to `publication-check-<n>-try<k>.md`
- phase `implementing` at the same round, and the History line
  `implementing — round n, fix k; phase gate`

If the gate stops between the event and `status.md`, the same command completes that
try. It never counts a new one.

## The implementer

- **Claude route:** the launch prompt adds `Fix try: <k>`, the path of the try's
  checks file and the fix-try rules: fix only the introduced failures, run each
  failing command before reporting, and do not widen scope.
- **External route:** `implement.py --fix-try <k>`. The value must match the gate's
  try, and the flag is required while a try runs. The prompt names the introduced
  failures and includes the try's checks file instead of the review. Records go to
  `impl-<n>-fix<k>.json` and `impl-<n>-fix<k>.progress.jsonl`. Spend accounting
  already reads every `impl-*.json`, so a try counts once. A re-plan renames try
  records to `impl-r<rev>-<n>-fix<k>.json`.

## Where you see it

- `/task-flow:task-list` shows the round as `<n>, fix <k>` while the try is
  implemented or checked.
- The doctor's `tasks` row names such a task as `<id> round <n>, fix <k>`, and its
  policy row shows `fix_attempts`.
- The reviewer judges the final `checks-<n>.md`. The try files are listed in its
  inputs as history only.

## Known limits

- The gate accepts a status header that is one decision behind the log, so a crash
  between the log and `status.md` can resume. It cannot tell a hand edit from such a
  crash, so a header set back from `checking` to `implementing` still passes. This is
  not new in this release, and the fix loop does not change it.
- The fix-try rules live in the prompts, not in the implementer agent definition or
  the workflow contract. Both files are embedded whole in the external CLI prompt,
  and a `prompt_via = "arg"` profile on Windows is already close to the 32767-character
  command-line limit.
- The task record's `Task-Implementer` trailer reads `impl-<n>.json` only. A fix try
  runs on the round's pinned implementer, so the pair is the same.
