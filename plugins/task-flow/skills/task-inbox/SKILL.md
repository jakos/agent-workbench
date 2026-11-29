---
name: task-inbox
description: Show the task-flow decision inbox — every item parked for a human (approve, grant, blocked, retry, release, recover, merge, question), oldest first, with the exact command to type for each.
argument-hint: ""
disable-model-invocation: true
---

From the repository root, run:

```
uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/inbox.py" list
```

Then copy its output into your reply, verbatim, inside a plain code block: the tool
output alone is not shown to the user. Do not re-sort, summarise, drop or add items,
and change nothing. If the script exits non-zero, show its stderr.

Each item names one task, why it was parked, the evidence paths, and the exact command
the user types to decide it (`/task-flow:task-approve`, `/task-flow:task-grant`, a
re-plan, an epic retry, a release, a separate-terminal recovery or a `git merge`). The inbox grants
nothing: the item is resolved only when that command's own gate event lands. Never run
those commands for the user, and never move or delete inbox files yourself.
