# task-flow 0.23.1: failures without a recognised error line

The gate reads `checks-<n>.md` for every step that follows a check: the in-round
`fix`, the move to `reviewing`, and escalation. After the baseline it required each
failing command's excerpt to hold a line it recognised as an error, such as a test
name, `SomethingError`, `path:line:` or `error:`.

Some tools fail without such a line. `prettier --check` prints only `[warn]` lines.
When no excerpt pattern matches, `gates.py` keeps the output's last lines, and the gate
then refused the file that `gates.py` had written. Every next step read that file, so
the task had no legal move left.

## What changed

- After the baseline, any failure excerpt counts if it is non-empty, at most 35
  lines, and not marked as truncated. The no-progress rule compares failing commands,
  and the pre-existing check compares excerpt lines, so neither needs a recognised line.
- The baseline is unchanged: a failure there without a recognised line is still kept
  as an unparsed pre-existing failure, which the reviewer judges.
- `gates.py` now picks `[warn] …` and `[error] …` lines as the excerpt.

## Unblocking a task stuck on this

Update the plugin, then resume the task with `/task-flow:task-run <id>`. Its checks run
again and the gate reads them under the new rule.
