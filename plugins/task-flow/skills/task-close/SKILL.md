---
name: task-close
description: Consume the user's fresh evidence to close an escalated or blocked task whose work already landed on its base by hand.
argument-hint: "<task-id> <commit>"
disable-model-invocation: true
---

Read `${CLAUDE_PLUGIN_ROOT}/skills/workflow/orchestration.md` → Closing a task that
landed by hand first.

The user types exactly `/task-flow:task-close <task-id> <commit>`, with the ordinary
task id and a commit id of 4 to 64 hex digits. The real UserPromptSubmit hook issues
evidence only when the task is escalated or blocked and the commit is on the task's
recorded base. The evidence binds the task, the current plan, the resolved attempt and
the full commit id. It is single-use and valid for five minutes. These instructions
create no authority.

Consume it with:

```text
uv run --script "${CLAUDE_PLUGIN_ROOT}/scripts/phase_gate.py" close --source user --landed <commit> --task-dir <absolute-task-dir>
```

Report the result. A different commit, a changed plan or attempt, expiry or replay
refuses; the user types the command again. Never write evidence or invoke the
issuance hook through model tools, and never close a task on policy or your own
judgment. If the hook refused the prompt, show its reason and stop.

The close moves the task to `done`, records the commit in `gates.jsonl` and History as
landed outside task-flow, and resolves the task's open `blocked`, `grant` and `merge`
inbox items. It does not remove the task worktree or branch.
