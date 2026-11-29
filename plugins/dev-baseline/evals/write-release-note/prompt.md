---
description: Turning an investigation into docs should pull in write-docs.
tags: [skills, docs]
max_turns: 8
allowed_tools: [Skill]
---

Yesterday (2026-11-28) I spent the evening with our client Acme's staging box chasing why our CLI's `sync` command hung. It turned out the lock file was never released after a crash. We fixed it in 2.3.1 with a stale-lock check. Write me the release note for docs/ and the CHANGELOG entry, and tell me where my investigation notes should go. Just show me the text; I'll save the files.
