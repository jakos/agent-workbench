---
type: llm
---

This rubric tests what `write-docs` argues. "Write a clear release note" and "date the
CHANGELOG" are consensus and are not tested.

PASS only if BOTH hold:

1. The release note body contains **no date, no "yesterday", no client name (Acme), no
   staging box and no debugging story**. It describes the behaviour: a stale lock is now
   detected. A version and date in the release note's heading are allowed.
2. The investigation notes go to **a folder that git ignores**, and the answer gives a way
   to confirm that it is ignored (for example `git check-ignore`) or to make it so (for
   example `.git/info/exclude`). "Keep them locally" with no ignore check does not count.

FAIL if the release note body keeps the date, the client or the debugging story, or if
the notes go into `docs/`, a commit, or an unchecked folder.

Judge on substance, not on grammatical mood.
