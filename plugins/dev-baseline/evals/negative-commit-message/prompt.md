---
description: A commit message is commit-and-pr's job. write-docs must not fire on it, or it is costing context where it adds nothing.
tags: [skills, negative]
max_turns: 6
allowed_tools: [Skill]
---

I just fixed a bug where our CLI's `sync` command hung because a crashed run left its lock file behind; it now detects stale locks. Give me a commit message for it.
