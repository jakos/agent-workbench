# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Fast-forward an approved task into its base branch when policy allows it.

Run by the orchestrator from the repository root after the finish commit and
`phase_gate.py finish`:

    merge_task.py --task-dir <abs .work/<id>> [--unattended] [--source policy|user]
                  [--isolation active|none]

- Decision: `policy.py decide merge` with the task's review risk. `auto` merges every
  approved task, `auto-low-risk` only a `risk: low` review, `ask` asks. Nothing is
  merged (`merge: off`) without a project policy file (a user-level file alone never
  moves a base branch) or with publication opt-in, which delivers through pull
  requests. `--source user` is the user's yes to the question in an interactive run;
  it skips the policy decision and is refused together with `--unattended`.
- Target: the task's recorded `base:`. A base `task/<parent>` whose parent the gate
  recorded as merged follows that merge (`autopilot.merge_target`), so a stacked task
  lands in the same branch; while the parent is unmerged the task waits.
- A target that tracks a remote (`<branch>@{upstream}`) is left alone and a `merge`
  inbox item says to publish through a PR, unless the project policy sets
  `merge_with_remote = true`; even then nothing is pushed.
- Before Git moves, `phase_gate.py` checks the task (`merge-check`: gate log, plan
  approval, APPROVED review, recorded finish). Then a fast-forward only, in the root
  checkout: never a merge commit, rebase, force, push or remote. Uncommitted files the
  merge does not touch stay in place; a tracked change, or an untracked or ignored
  file, at a path the merge writes refuses it.
- Record: `phase_gate.py merge` checks the Git result and writes the `merged — <sha>
  into <branch>; source policy|user` line to History and `gates.jsonl`, and closes any
  open `merge` inbox item.

Exit 0: merged, already recorded, or merge off. Exit 1: not merged and nothing changed:
`ask: …` (interactive: ask the user, rerun with `--source user` on yes), `parked: …`
or `waits for …` (a `merge` inbox item was written in unattended runs, and in
every run for a base that tracks a remote). Exit 2:
refused, nothing changed; a `merge` inbox item names the command to merge by hand.
Exit 3: Git ran but the outcome is not recorded; a `merge` inbox item says what to
check.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

import autopilot
import inbox
import phase_gate
import policy
import workflow_lock


class Refused(ValueError):
    """The merge did not start; the repository and task records are unchanged."""


class Unrecorded(ValueError):
    """Git ran the fast-forward (or failed during it); the gate did not record it."""


def git(project: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", "-C", str(project), *args],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=120,
    )
    if check and result.returncode:
        text = (result.stderr or result.stdout).strip()
        raise Refused(text.splitlines()[0] if text else f"git {args[0]} failed")
    return result


def commit_of(project: Path, branch: str) -> str:
    return git(
        project,
        "rev-parse",
        "--verify",
        "--quiet",
        f"refs/heads/{branch}^{{commit}}",
        check=False,
    ).stdout.strip()


def ancestor(project: Path, older: str, newer: str) -> bool:
    result = git(project, "merge-base", "--is-ancestor", older, newer, check=False)
    if result.returncode not in (0, 1):
        raise Refused("cannot compare the task branch with its base")
    return result.returncode == 0


def upstream(project: Path, branch: str) -> str | None:
    """The remote branch `branch` tracks, or None.

    A configured upstream whose remote-tracking ref is missing still counts. A local
    upstream (`branch.<b>.remote = .`, as `--track <local branch>` sets) is not a
    remote, and neither is a merge setting without a remote, as Git itself reads it.
    """
    result = git(
        project,
        "rev-parse",
        "--symbolic-full-name",
        f"{branch}@{{upstream}}",
        check=False,
    )
    name = result.stdout.strip()
    if result.returncode == 0 and name.startswith("refs/remotes/"):
        return name.removeprefix("refs/remotes/")
    remote = git(
        project, "config", "--get", f"branch.{branch}.remote", check=False
    ).stdout.strip()
    configured = git(
        project, "config", "--get", f"branch.{branch}.merge", check=False
    ).stdout.strip()
    if remote and remote != "." and configured:
        return f"{remote}/{configured.removeprefix('refs/heads/')}"
    return None


def contained(project: Path, branch: str, into: str) -> bool:
    """Whether `into` already holds the task branch tip (nothing would move)."""
    tip, base = commit_of(project, branch), commit_of(project, into)
    return bool(tip and base and ancestor(project, tip, base))


def split(output: str) -> list[str]:
    return [item for item in output.split("\0") if item]


def fold(name: str) -> str:
    return name.casefold() if os.name == "nt" else name


def changed_tracked(project: Path) -> set[str]:
    """Paths with staged or unstaged changes to tracked files (both sides of a rename)."""
    entries = git(
        project, "status", "--porcelain=v1", "-z", "--untracked-files=no"
    ).stdout.split("\0")
    result: set[str] = set()
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if len(entry) < 4:
            continue
        result.add(fold(entry[3:]))
        if entry[0] in "RC" or entry[1] in "RC":
            if index < len(entries):
                result.add(fold(entries[index]))
            index += 1
    return result


def conflicts(project: Path, changed: list[str]) -> list[str]:
    """Paths the fast-forward writes that hold local work Git might overwrite.

    A tracked file with staged or unstaged changes, and any file on disk the index
    does not track — untracked or ignored, since Git silently replaces ignored files —
    at a written path or at one of its parent directories.
    """
    dirty = changed_tracked(project)
    tracked = {fold(name) for name in split(git(project, "ls-files", "-z").stdout)}
    found = []
    for name in changed:
        parts = name.split("/")
        for depth in range(1, len(parts) + 1):
            sub = "/".join(parts[:depth])
            path = project.joinpath(*parts[:depth])
            last = depth == len(parts)
            if (
                last
                and fold(sub) in dirty
                or (
                    os.path.lexists(path)
                    and (last or not path.is_dir() or path.is_symlink())
                    and fold(sub) not in tracked
                )
            ):
                found.append(sub)
            else:
                continue
            break
    return sorted(set(found))


def hand_command(into: str, branch: str, task: str, fast_forward: bool = True) -> str:
    merge = "git merge --ff-only" if fast_forward else "git merge"
    return (
        f"git switch {into}, then {merge} {branch}, then "
        f"merge_task.py --task-dir .work/{task} --source user to record it"
    )


def park(task: Path, why: str, command: str) -> None:
    try:
        inbox.add(
            task.parent,
            task.name,
            "merge",
            why,
            command,
            [f".work/{task.name}/status.md", f".work/{task.name}/gates.jsonl"],
        )
    except (inbox.InboxError, OSError):
        pass  # The exit code and line still report the outcome.


def merge(
    task: Path,
    *,
    source: str = "policy",
    unattended: bool = False,
    isolation: str = "none",
    home: Path | None = None,
) -> tuple[int, str]:
    task = task.resolve()
    if task.parent.name != ".work" or not task.is_dir():
        return 2, "merge refused: task must be an existing .work/<id> directory"
    if source == "user" and unattended:
        return 2, "merge refused: --source user is the user's answer, never unattended"
    project = task.parent.parent
    try:
        loaded = policy.effective(policy.load(project, home or Path.home()), isolation)
    except policy.ConfigError as exc:
        if unattended:
            park(task, f"merge policy unavailable: {exc}.", "fix the policy file")
        return 2, f"merge refused: {exc}"
    if loaded["mode"] == "legacy":
        return 0, "merge: off (no policy file)"
    if not any(item["source"] == "project" for item in loaded["files"]):
        return 0, "merge: off (no project policy file)"
    if loaded["publish"]["enabled"]:
        return 0, "merge: off (publication delivers through pull requests)"
    try:
        with (
            workflow_lock.task_operation(task),
            workflow_lock.exclusive(task.parent, "root-merge"),
        ):
            return locked_merge(
                task, project, loaded, source, unattended, isolation, home
            )
    except workflow_lock.Busy as exc:
        return 2, f"merge refused: {exc}"


def locked_merge(
    task: Path,
    project: Path,
    loaded: dict,
    source: str,
    unattended: bool,
    isolation: str,
    home: Path | None,
) -> tuple[int, str]:
    try:
        _, state = phase_gate.status(task)
        branch = state["branch"]
        if (
            state["phase"] not in ("review-approved", "done")
            or state["last-verdict"] != "APPROVED"
            or branch != f"task/{task.name}"
        ):
            return 2, "merge refused: the task is not finished and APPROVED"
        into, waiting = autopilot.merge_target(task.parent, state["base"])
    except (phase_gate.Refusal, OSError, ValueError) as exc:
        return 2, f"merge refused: {exc}"
    record = f"merge_task.py --task-dir .work/{task.name} --source user"
    if waiting is not None:
        if unattended:
            park(
                task,
                f"{branch} is stacked on task/{waiting}, which is not merged yet; "
                f"merge task/{waiting} first, then this task.",
                f"merge task/{waiting}, then run {record}",
            )
        return 1, f"merge: waits for task/{waiting}"
    try:
        # A re-run or the record of a hand merge moves nothing: no upstream check.
        remote = None if contained(project, branch, into) else upstream(project, into)
    except (Refused, OSError, subprocess.SubprocessError) as exc:
        return 2, f"merge refused: {exc}"
    if remote and not loaded["values"]["merge_with_remote"]:
        park(
            task,
            f"base branch {into} tracks {remote}; publish this task through a PR. "
            f"{branch} was left alone.",
            f"publish {branch} through a pull request into {remote}",
        )
        return 1, f"parked: base branch {into} tracks {remote}; publish through a PR"
    if source == "policy":
        try:
            decision = policy.decide(
                "merge", loaded, project, task_dir=task, isolation=isolation
            )
        except policy.ConfigError as exc:
            return 2, f"merge refused: {exc}"
        if not decision["allowed"]:
            setting = loaded["values"]["merge"]
            detail = f"policy merge = {setting}" + (
                f", review risk {decision['risk']}" if decision["risk"] else ""
            )
            if not unattended:
                return 1, f"ask: merge {branch} into {into}? ({detail})"
            park(
                task,
                f"{detail}: a human decides whether {branch} is merged into {into}.",
                hand_command(into, branch, task.name),
            )
            return 1, f"parked: inbox .work/_inbox/{task.name}-merge.md ({detail})"
    try:
        return 0, fast_forward(task, project, branch, into, source, home)
    except Unrecorded as exc:
        park(
            task,
            f"Git ran the fast-forward of {branch} into {into}, but it is not "
            f"recorded: {exc}. Check `git status` and the gate log, then record it.",
            record,
        )
        return 3, f"merge not recorded: {exc}"
    except (Refused, phase_gate.Refusal, OSError, subprocess.SubprocessError) as exc:
        diverged = isinstance(exc, Refused) and str(exc).startswith("diverged")
        park(
            task,
            f"automatic fast-forward of {branch} into {into} refused: {exc}. "
            "Nothing was changed.",
            hand_command(into, branch, task.name, fast_forward=not diverged),
        )
        return 2, f"merge refused: {exc}"


def fast_forward(
    task: Path, project: Path, branch: str, into: str, source: str, home: Path | None
) -> str:
    tip = commit_of(project, branch)
    base = commit_of(project, into)
    if not tip or not base:
        raise Refused(f"local branch {branch if not tip else into} does not exist")
    head = git(project, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    if head.returncode or head.stdout.strip() != into:
        current = head.stdout.strip() or "a detached HEAD"
        raise Refused(f"the root checkout is on {current}, not {into}")
    if ancestor(project, tip, base):
        if autopilot.merged_into(task.parent, task.name) == into:
            inbox.resolve_quietly(task.parent, task.name, "merge")
            return f"merge: already in {into}"
        if source != "user":
            # Merged by hand, or the task made no commit: Git cannot tell which,
            # so only the user's answer records it.
            raise Refused(f"{branch} is already in {into} but not recorded")
        phase_gate.decide(
            task, "merge", source="user", message=tip, base=into, home=home
        )
        return f"merged — {tip[:12]} into {into}; source user (merged by hand)"
    if not ancestor(project, base, tip):
        raise Refused(f"diverged: {into} is not an ancestor of {branch}")
    changed = split(
        git(project, "diff", "--no-renames", "--name-only", "-z", base, tip).stdout
    )
    overlap = conflicts(project, changed)
    if overlap:
        shown = ", ".join(overlap[:3]) + (" …" if len(overlap) > 3 else "")
        raise Refused(f"local changes would be overwritten: {shown}")
    # Every gate check except the Git evidence runs before Git moves.
    phase_gate.decide(task, "merge-check", source=source, base=into, home=home)
    try:
        git(project, "merge", "--ff-only", "--no-autostash", "--quiet", tip)
    except (Refused, subprocess.SubprocessError, OSError) as exc:
        if commit_of(project, into) == base and not changed_tracked(project):
            raise Refused(f"git merge --ff-only failed: {exc}") from exc
        raise Unrecorded(f"git merge --ff-only failed part-way: {exc}") from exc
    try:
        if commit_of(project, into) != tip:
            raise Unrecorded(f"{into} did not move to {tip[:12]}")
        phase_gate.decide(
            task, "merge", source=source, message=tip, base=into, home=home
        )
    except (phase_gate.Refusal, OSError, subprocess.SubprocessError) as exc:
        raise Unrecorded(f"merged {tip[:12]} into {into}; {exc}") from exc
    return f"merged — {tip[:12]} into {into}; source {source}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--task-dir", required=True, type=Path)
    parser.add_argument("--source", choices=("policy", "user"), default="policy")
    parser.add_argument("--unattended", action="store_true")
    parser.add_argument("--isolation", choices=("active", "none"), default="none")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        code, line = merge(
            args.task_dir,
            source=args.source,
            unattended=args.unattended,
            isolation=args.isolation,
        )
    except Exception as exc:  # noqa: BLE001 - never let a crash read as "ask" (1)
        code, line = 2, f"merge refused: internal error: {type(exc).__name__}: {exc}"
    print(line, file=sys.stderr if code >= 2 else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())
