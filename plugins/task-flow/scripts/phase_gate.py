# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Opt-in workflow transitions and audit evidence."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import approval_witness
import inbox
import policy
import role_contracts
import signed_approval
import workflow_lock
from guard import role_denial
from rules import witness_command, witness_write

PHASES = {
    "new",
    "planned",
    "approved",
    "baseline",
    "implementing",
    "checking",
    "reviewing",
    "review-approved",
    "blocked",
    "escalated",
    "done",
    "frozen",
}
EDGES = {
    "new": {"planned", "frozen"},
    "planned": {"approved", "blocked", "frozen"},
    "approved": {"baseline", "frozen"},
    "baseline": {"implementing"},
    "implementing": {"checking", "blocked"},
    "checking": {"reviewing"},
    "reviewing": {"implementing", "review-approved", "escalated"},
    "review-approved": {"done"},
    # `close --landed` moves blocked and escalated to done only, with the user's
    # evidence and a commit on the base; no ordinary transition takes these edges.
    "blocked": set(),
    "escalated": {"implementing"},
    "done": set(),
    # A task that has not started can be set aside; unfreezing clears plan approval,
    # because a frozen plan may be stale.
    "frozen": {"new"},
}
FIELDS = {
    "phase",
    "round",
    "base",
    "branch",
    "worktree",
    "plan-approved",
    "last-verdict",
}
SCHEMA = "phase-gate/1"
# Phases a task closed by hand may leave: stopped tasks whose work landed elsewhere.
CLOSABLE = ("escalated", "blocked")
LANDED = "landed outside task-flow"
# An in-round fix try: `fix` moves checking back to implementing at the same round.
FIX_HISTORY = "implementing — round {round}, fix {attempt}; phase gate"
FIX_MAX = 3


class Refusal(ValueError):
    """A protected operation did not start; resumption remains possible."""


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise Refusal(f"cannot read {path.name}") from exc


def status(task: Path) -> tuple[str, dict]:
    text = read(task / "status.md")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", task.name):
        raise Refusal("invalid task identity")
    if not text.startswith(f"# Status: {task.name}\n"):
        raise Refusal("status task identity mismatch")
    if text.count("\n## History\n") != 1 or text.count("\n## Log\n") != 1:
        raise Refusal("status requires unique History and Log sections")
    header, rest = text.split("\n## History\n")
    if "\n## Log\n" not in rest or "\n## " in header:
        raise Refusal("invalid status sections")
    fields = {}
    for line in header.splitlines()[1:]:
        if not line:
            continue
        match = re.fullmatch(r"- ([a-z-]+): (\S.*)", line)
        if not match or match[1] in fields or match[1] not in FIELDS:
            raise Refusal("invalid or duplicate status field")
        fields[match[1]] = match[2]
    if set(fields) != FIELDS:
        raise Refusal("missing status field")
    if fields["phase"] not in PHASES or not re.fullmatch(
        r"0|[1-9]\d*", fields["round"]
    ):
        raise Refusal("invalid status phase or round")
    if fields["last-verdict"] not in ("none", "APPROVED", "CHANGES_REQUESTED"):
        raise Refusal("invalid status verdict")
    if not re.fullmatch(
        r"no|yes \((user|policy|--auto), [^\n]+\)", fields["plan-approved"]
    ):
        raise Refusal("invalid status approval")
    fields["round"] = int(fields["round"])
    if (
        fields["phase"] in ("new", "planned", "approved", "baseline", "frozen")
        and fields["round"] != 0
    ) or (
        fields["phase"]
        in (
            "implementing",
            "checking",
            "reviewing",
            "review-approved",
            "escalated",
        )
        and fields["round"] < 1
    ):
        raise Refusal("phase and round contradict one another")
    expected = f".work/{task.name}/worktree"
    if fields["worktree"].replace("\\", "/") not in ("none", expected):
        raise Refusal("ambiguous task worktree")
    return text, fields


def initialize(task: Path, base: str, *, home: Path | None = None) -> None:
    """Create the initial unapproved header through the same audit boundary."""
    task = task.resolve()
    if (
        task.parent.name != ".work"
        or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", task.name)
        or not base
        or any(c.isspace() for c in base)
    ):
        raise Refusal("invalid task identity or base")
    loaded = policy.effective(policy.load(task.parent.parent, home or Path.home()))
    task.mkdir(exist_ok=True)
    with locked(task):
        entries = log_entries(task)
        path = task / "status.md"
        text = f"# Status: {task.name}\n- phase: new\n- round: 0\n- base: {base}\n- branch: task/{task.name}\n- worktree: none\n- plan-approved: no\n- last-verdict: none\n## History\n- initialized\n## Log\n"
        if path.exists() and read(path) != text:
            raise Refusal("initialize cannot replace an existing status")
        event = {
            "schema": SCHEMA,
            "task": task.name,
            "run": None,
            "time": datetime.now(UTC).isoformat(),
            "action": "initialize",
            "before": None if not path.exists() else {"phase": "new", "round": 0},
            "after": {"phase": "new", "round": 0},
            "allowed": True,
            "reason": "allowed" if not entries else "repeated initialization",
            "policy": digest(json.dumps(loaded, sort_keys=True).encode()),
            "source": "policy",
            "plan": digest(b""),
            "attempt": digest(json.dumps([base, f"task/{task.name}", []]).encode()),
            "ceiling": 0,
        }
        if loaded["mode"] != "legacy":
            append(task, event)
        publish(path, text)


def attempt(text: str, fields: dict, task: Path | None = None) -> str:
    return digest(json.dumps(attempt_inputs(text, fields, task)).encode())


def attempt_inputs(text: str, fields: dict, task: Path | None = None) -> list:
    history = text.split("\n## History\n")[1].split("\n## Log\n")[0]
    retries = []
    for line in history.splitlines():
        match = re.search(r"round reset to 0 for attempt (\d+) of epic ([\w-]+) ", line)
        if match and (
            "authorized by the user" in line or "authorized by policy" in line
        ):
            if task is not None:
                archive = (
                    task.parent
                    / "_epics"
                    / match[2]
                    / "attempts"
                    / task.name
                    / f"attempt-{match[1]}"
                    / "spend.md"
                )
                if not archive.is_file():
                    raise Refusal("retry has no archived spend evidence")
            retries.append(f"{match[2]}/{match[1]}")
    return [fields["base"], fields["branch"], retries]


@contextmanager
def locked(task: Path) -> Iterator[None]:
    """OS locks release after crashes. Never unlink the shared lock inode."""
    with (task.parent / f".gate-lock-{task.name}").open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            if handle.read(1) == b"":
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def log_entries(task: Path) -> list[dict]:
    path = task / "gates.jsonl"
    if not path.exists():
        return []
    return parse_log(path.read_bytes(), task.name)


def resolved_attempt(
    text: str,
    fields: dict,
    task: Path,
    entries: list[dict],
    *,
    pending_base: str | None = None,
) -> str:
    """Resolve raw identity through validated links, without reading the log again."""
    raw = attempt(text, fields, task)
    # A `new` task may have no plan yet (freezing it is allowed); no link matches.
    path = task / "plan.md"
    plan = digest(read(path).encode("utf-8") if path.exists() else b"")
    links = [e for e in entries if e.get("rebase") and e["plan"] == plan]
    seen = set()
    for event in reversed(links):
        if event["attempt"] in seen:
            continue
        seen.add(event["attempt"])
        link = event["rebase"]
        if raw == link["new_attempt"]:
            return event["attempt"]
        if raw == link["old_attempt"]:
            if pending_base == link["new_base"]:
                history = text.split("\n## History\n")[1].split("\n## Log\n")[0]
                if rebase_history(event) in history.splitlines():
                    raise Refusal("completed base change was edited outside the gate")
                return event["attempt"]
            raise Refusal("base change publication is pending; repeat exact rebase")
        if any(
            raw in (e["rebase"]["old_attempt"], e["rebase"]["new_attempt"])
            for e in links
            if e["attempt"] == event["attempt"]
        ):
            raise Refusal("base does not match latest controlled change")
    return raw


def record_digest(task: Path) -> str:
    """Digest a validated canonical snapshot, stable across repeated finish requests.

    The caller holds the task lock. The complete log is still validated and retained.
    """
    entries = log_entries(task)
    text, fields = status(task)
    plan_hash = digest(read(task / "plan.md").encode("utf-8"))
    attempt_hash = resolved_attempt(text, fields, task, entries)
    for index, event in enumerate(entries):
        if (
            event["allowed"]
            and event["action"] == "finish"
            and event["plan"] == plan_hash
            and event["attempt"] == attempt_hash
            and event["before"]
            == {"phase": "review-approved", "round": fields["round"]}
        ):
            entries = entries[: index + 1]
            break
    return digest(
        json.dumps(
            entries, sort_keys=True, ensure_ascii=True, separators=(",", ":")
        ).encode("utf-8")
    )


def unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise Refusal("duplicate gate-log key")
        result[key] = value
    return result


def parse_log(raw: bytes, task_id: str) -> list[dict]:
    if raw and not raw.endswith(b"\n"):
        raise Refusal("interrupted gate log; restore complete evidence before resuming")
    entries = []
    lines = raw.splitlines()
    for index, line in enumerate(lines):
        if index + 1 < len(lines):
            try:
                following = json.loads(
                    lines[index + 1], object_pairs_hook=unique_object
                )
            except (ValueError, UnicodeError):
                following = {}
            if (
                isinstance(following, dict)
                and following.get("action") == "recover"
                and following.get("reason") == "interrupted:" + digest(line)
            ):
                continue  # This fragment never supplies authority, even if valid JSON.
        try:
            event = json.loads(line, object_pairs_hook=unique_object)
        except (ValueError, UnicodeError) as exc:
            raise Refusal("malformed gate log") from exc
        required = {
            "schema",
            "task",
            "run",
            "time",
            "action",
            "before",
            "after",
            "allowed",
            "reason",
            "policy",
            "source",
            "plan",
            "attempt",
            "ceiling",
        }
        if (
            not isinstance(event, dict)
            or set(event)
            not in (
                required,
                required | {"rebase"},
                required | {"authorization"},
                required | {"authorization", "landed"},
                required | {"merge"},
                required | {"fix"},
            )
            or event["schema"] != SCHEMA
            or event["task"] != task_id
            or type(event["allowed"]) is not bool
            or event["source"] not in ("user", "policy", "--auto")
            or not all(
                isinstance(event[k], str)
                for k in ("time", "action", "reason", "policy", "plan", "attempt")
            )
            or not all(
                re.fullmatch(r"[a-f0-9]{64}", event[k])
                for k in ("plan", "attempt", "policy")
            )
            or type(event["ceiling"]) is not int
            or event["ceiling"] < 0
            or event["run"] is not None
            and (
                not isinstance(event["run"], str)
                or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", event["run"])
            )
        ):
            raise Refusal("invalid gate evidence")
        try:
            stamp = datetime.fromisoformat(event["time"])
            if stamp.utcoffset() is None or stamp.utcoffset().total_seconds() != 0:
                raise ValueError("not UTC")
        except ValueError as exc:
            raise Refusal("invalid gate UTC time") from exc
        for state in (event["before"], event["after"]):
            if state is not None and (
                not isinstance(state, dict)
                or set(state) != {"phase", "round"}
                or not isinstance(state["phase"], str)
                or state["phase"] not in PHASES
                or type(state["round"]) is not int
                or state["round"] < 0
            ):
                raise Refusal("invalid logged state")
        if "authorization" in event:
            evidence = event["authorization"]
            if (
                not isinstance(evidence, dict)
                or set(evidence) != {"channel", "reference"}
                or evidence["channel"]
                not in ("user-prompt", "terminal", "ssh-signature")
                or not isinstance(evidence["reference"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", evidence["reference"])
                or event["source"] != "user"
                or not event["allowed"]
                or event["action"] not in ("approve", "grant", "close")
                or any(
                    e.get("authorization", {}).get("reference") == evidence["reference"]
                    for e in entries
                )
            ):
                raise Refusal("invalid authorization reference")
        if event["action"] == "close" and event["allowed"] != ("landed" in event):
            raise Refusal("invalid landed evidence")
        if (event["action"] == "fix" and event["allowed"]) != ("fix" in event):
            raise Refusal("invalid fix evidence")
        if "fix" in event:
            fix = event["fix"]
            before = event["before"]
            if (
                not isinstance(fix, dict)
                or set(fix) != {"schema", "try", "checks"}
                or fix["schema"] != "fix/1"
                or type(fix["try"]) is not int
                or not 1 <= fix["try"] <= FIX_MAX
                or not isinstance(fix["checks"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", fix["checks"])
                or before is None
                or before["phase"] != "checking"
                or before["round"] < 1
                or event["after"] != {"phase": "implementing", "round": before["round"]}
            ):
                raise Refusal("invalid fix evidence")
        if "landed" in event:
            landed = event["landed"]
            if (
                not isinstance(landed, dict)
                or set(landed) != {"schema", "commit", "into"}
                or landed["schema"] != "landed/1"
                or event["action"] != "close"
                or "authorization" not in event
                or event["before"] is None
                or event["before"]["phase"] not in CLOSABLE
                or event["after"]
                != {"phase": "done", "round": event["before"]["round"]}
                or not isinstance(landed["commit"], str)
                or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", landed["commit"])
                or not isinstance(landed["into"], str)
                or not landed["into"]
                or any(c.isspace() for c in landed["into"])
            ):
                raise Refusal("invalid landed evidence")
        if "merge" in event:
            merged = event["merge"]
            if (
                not isinstance(merged, dict)
                or set(merged) != {"schema", "commit", "into"}
                or merged["schema"] != "merge/1"
                or event["action"] != "merge"
                or not event["allowed"]
                or event["source"] not in ("user", "policy")
                or event["after"] != event["before"]
                or not isinstance(merged["commit"], str)
                or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", merged["commit"])
                or not isinstance(merged["into"], str)
                or not merged["into"]
                or any(c.isspace() for c in merged["into"])
            ):
                raise Refusal("invalid merge evidence")
        if "rebase" in event:
            link = event["rebase"]
            keys = {
                "schema",
                "old_base",
                "new_base",
                "old_attempt",
                "new_attempt",
                "branch",
                "retries",
            }
            if (
                not isinstance(link, dict)
                or set(link) != keys
                or link["schema"] != "base-change/1"
                or event["action"] != "rebase"
                or not event["allowed"]
                or event["run"] is None
                or event["before"] != {"phase": "approved", "round": 0}
                or event["after"] != event["before"]
                or not all(
                    isinstance(link[k], str)
                    and link[k]
                    and not any(c.isspace() for c in link[k])
                    for k in ("old_base", "new_base", "branch")
                )
                or link["old_base"] == link["new_base"]
                or not isinstance(link["retries"], list)
                or not all(
                    isinstance(r, str) and re.fullmatch(r"[\w-]+/\d+", r)
                    for r in link["retries"]
                )
                or any(
                    link[f"{side}_attempt"]
                    != digest(
                        json.dumps(
                            [link[f"{side}_base"], link["branch"], link["retries"]]
                        ).encode()
                    )
                    for side in ("old", "new")
                )
            ):
                raise Refusal("invalid base-change evidence")
            prior = [
                e
                for e in entries
                if e["allowed"]
                and e["plan"] == event["plan"]
                and e["attempt"] == event["attempt"]
            ]
            approvals = [e for e in prior if e["action"] == "approve"]
            changes = [e for e in prior if e.get("rebase")]
            previous = (
                changes[-1]["rebase"]["new_attempt"] if changes else event["attempt"]
            )
            started = any(
                e["action"] == "baseline"
                or e["action"] == "transition"
                and e["after"] == {"phase": "baseline", "round": 0}
                for e in prior
            )
            if (
                not approvals
                or started
                or previous != link["old_attempt"]
                or event["source"] != approvals[-1]["source"]
            ):
                raise Refusal("disconnected base-change evidence")
            if changes and (
                changes[-1]["run"] != event["run"]
                or any(
                    link[k] != changes[-1]["rebase"][k] for k in ("branch", "retries")
                )
            ):
                raise Refusal("base change changed task identity")
        entries.append(event)
    return entries


def recover(task: Path, *, human: bool) -> None:
    """Preserve incomplete bytes, append a delimiter and a fragment tombstone."""
    if not human:
        raise Refusal("recovery requires separate-terminal human confirmation")
    with locked(task):
        raw = (task / "gates.jsonl").read_bytes()
        if not raw or raw.endswith(b"\n"):
            raise Refusal("no incomplete final log entry")
        prefix, _, fragment = raw.rpartition(b"\n")
        parse_log(prefix + b"\n" if prefix else b"", task.name)
        event = {
            "schema": SCHEMA,
            "task": task.name,
            "run": None,
            "time": datetime.now(UTC).isoformat(),
            "action": "recover",
            "before": None,
            "after": None,
            "allowed": True,
            "reason": "interrupted:" + digest(fragment),
            "policy": digest(b""),
            "source": "user",
            "plan": digest(b""),
            "attempt": digest(b""),
            "ceiling": 0,
        }
        with (task / "gates.jsonl").open("ab", buffering=0) as handle:
            data = b"\n" + (json.dumps(event, sort_keys=True) + "\n").encode()
            if handle.write(data) != len(data):
                raise Refusal("incomplete recovery write")
            os.fsync(handle.fileno())


REPLAN_HISTORY = "replan — round reset; source policy"
REPLAN_LOG = "replan {number} — earlier BLOCKED lines are answered"
REPLAN_ARCHIVE = ("checks-*.md", "review-*.md", "summary.md", "impl-*.progress.jsonl")
ROUND_METRICS = re.compile(r"impl-(\d+(?:-fix\d+)?)\.json")
TOMBSTONE_HISTORY = "recovered — torn final line; source policy"


def current_log(text: str) -> str:
    """The status Log after the last re-plan marker: older BLOCKED lines are answered."""
    log = text.split("\n## Log\n", 1)[1]
    marker = re.compile(
        r"^replan \d+ — earlier BLOCKED lines are answered$", re.MULTILINE
    )
    found = list(marker.finditer(log))
    return log[found[-1].end() :] if found else log


def history_line(text: str | None, note: str) -> str | None:
    if text is None:
        return None
    stamp = datetime.now(UTC).isoformat()
    return text.replace("\n## Log\n", f"\n- {stamp} {note}\n## Log\n", 1)


def replan(
    task: Path,
    text: str,
    state: dict,
    entries: list[dict],
    event: dict,
    loaded: dict,
    validated: role_contracts.Validation,
    message: str | None,
) -> str:
    """Bounded automatic re-plan after BLOCKED, under the project's `auto_replan`.

    The reason is appended to task.md as an audited revision, the previous rounds'
    evidence is moved under `replans/revision-<n>/`, the round metrics are renamed
    `impl-r<n>-<round>.json` (fix tries `impl-r<n>-<round>-fix<k>.json`) in place
    (they stay in spend accounting), and the task
    returns to phase `new`, round 0, unapproved. The new plan is approved as policy
    says, never here, and never the same plan again (see `decide` → approve). After
    implementation started, the tree must be clean: a new baseline taken on top of
    abandoned changes would hide their regressions as pre-existing failures. The
    attempt identity is unchanged, so the count holds across re-plans.
    """
    if event["source"] != "policy":
        raise Refusal("replan is policy recovery; a human re-plans with task-plan")
    if not message or "\n" in message or "\r" in message:
        raise Refusal("replan requires one non-empty reason line")
    used = sum(
        1
        for e in entries
        if e["allowed"] and e["action"] == "replan" and e["attempt"] == event["attempt"]
    )
    if used >= loaded["values"].get("auto_replan", 0):
        raise Refusal("auto_replan allows no further re-plan; park the task")
    implementer_blocked = state["phase"] == "blocked" and re.search(
        r"^BLOCKED: \S", current_log(text), re.MULTILINE
    )
    planner_blocked = (
        state["phase"] in ("new", "planned")
        and state["round"] == 0
        and validated.blocked
    )
    if not (implementer_blocked or planner_blocked):
        raise Refusal(
            "replan requires BLOCKED evidence from the planner or implementer"
        )
    if planner_blocked and "enforcement change" in "\n".join(validated_risks(task)):
        raise Refusal("an enforcement change is done outside task-flow; park the task")
    if implementer_blocked and state["round"] >= 1:
        tree = (
            task.parent.parent
            if state["worktree"] == "none"
            else task.parent.parent / state["worktree"]
        )
        # Untracked files count: a BLOCKED implementer stops before `git add -A`.
        if git_output(tree, "status", "--porcelain", "--untracked-files=all"):
            raise Refusal(
                "replan needs a clean tree; the abandoned changes are left to a human"
            )
    existing = [
        int(path.name.removeprefix("revision-"))
        for path in (task / "replans").glob("revision-*")
        if path.name.removeprefix("revision-").isdigit()
    ]
    number = max(existing, default=0) + 1
    archive = task / "replans" / f"revision-{number}"
    archive.mkdir(parents=True)
    for pattern in (*REPLAN_ARCHIVE, ".implementer-host.json"):
        for path in sorted(task.glob(pattern)):
            if path.is_file():
                (archive / path.name).write_bytes(path.read_bytes())
                path.unlink()
    for path in sorted(task.glob("impl-*.json")):
        match = ROUND_METRICS.fullmatch(path.name)
        if match and path.is_file():
            os.replace(path, task / f"impl-r{number}-{match[1]}.json")
    request = task / "task.md"
    body = read(request) if request.exists() else ""
    stamp = datetime.now(UTC).isoformat()
    revision = (
        f"\n## Revision {number}\n"
        f"Re-planned by policy (auto_replan) at {stamp}. Reason: {message}\n"
    )
    publish(
        request, body + ("" if body.endswith("\n") or not body else "\n") + revision
    )
    event["after"] = {"phase": "new", "round": 0}
    event["ceiling"] = 0
    updated = text
    for field, value in (
        ("phase", "new"),
        ("round", "0"),
        ("plan-approved", "no"),
        ("last-verdict", "none"),
    ):
        current = state[field]
        updated = updated.replace(f"- {field}: {current}\n", f"- {field}: {value}\n", 1)
    updated = history_line(updated, f"{REPLAN_HISTORY} (revision {number})")
    marker = REPLAN_LOG.format(number=number)
    try:
        inbox.add(
            task.parent,
            task.name,
            "blocked",
            f"Re-plan {number} by policy is pending: {message}. If no run is planning "
            "it, run the planner; the item closes when the new plan is approved.",
            f"/task-flow:task-plan {task.name}",
            [f".work/{task.name}/task.md"],
        )
    except (inbox.InboxError, OSError):
        pass
    return updated + ("" if updated.endswith("\n") else "\n") + marker + "\n"


def validated_risks(task: Path) -> list[str]:
    try:
        sections, _ = role_contracts._sections(read(task / "plan.md"))
    except Refusal:
        return []
    return sections.get("Risks / open questions", [])


def tombstone(task: Path, loaded: dict) -> bool:
    """Move a torn, non-JSON final gate-log line aside under `auto_torn_tombstone`.

    Only a final fragment without its newline that does not parse as JSON qualifies:
    a torn line that parses could carry authority and still needs the human `recover`.
    Every earlier line must parse. The fragment is appended to `gates.jsonl.torn`
    before the log is rewritten without it plus a policy `recover` event.
    """
    if loaded.get("mode") == "legacy":
        return False
    path = task / "gates.jsonl"
    raw = path.read_bytes()
    if not raw or raw.endswith(b"\n"):
        return False
    prefix, _, fragment = raw.rpartition(b"\n")
    try:
        json.loads(fragment)
        return False  # Parsable: only a human may decide whether it carried authority.
    except (ValueError, UnicodeError):
        pass
    allowance = loaded["values"].get("auto_torn_tombstone", 0)
    if allowance <= 0:
        return False
    kept = prefix + b"\n" if prefix else b""
    try:
        entries = parse_log(kept, task.name)
    except Refusal:
        return False  # An earlier line is damaged too: a human recovers.
    used = sum(
        1
        for e in entries
        if e["action"] == "recover"
        and e["source"] == "policy"
        and e["reason"].startswith("torn:")
    )
    if used >= allowance:
        return False
    event = {
        "schema": SCHEMA,
        "task": task.name,
        "run": None,
        "time": datetime.now(UTC).isoformat(),
        "action": "recover",
        "before": None,
        "after": None,
        "allowed": True,
        "reason": "torn:" + digest(fragment),
        "policy": digest(json.dumps(loaded, sort_keys=True).encode()),
        "source": "policy",
        "plan": digest(b""),
        "attempt": digest(b""),
        "ceiling": 0,
    }
    with (task / "gates.jsonl.torn").open("ab", buffering=0) as handle:
        handle.write(fragment + b"\n")
        os.fsync(handle.fileno())
    data = kept + (json.dumps(event, sort_keys=True, ensure_ascii=True) + "\n").encode()
    fd, name = tempfile.mkstemp(prefix=".gates-", dir=task)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
    try:
        text, _ = status(task)
        publish(task / "status.md", history_line(text, TOMBSTONE_HISTORY))
    except (Refusal, OSError):
        pass  # The gate log records the recovery; History is a courtesy copy.
    return True


def gate_log_or_inbox(task: Path, loaded: dict | None = None) -> list[dict]:
    """Read the gate log; policy may tombstone a torn tail, else park with `recover`."""
    try:
        return log_entries(task)
    except Refusal as exc:
        try:
            if (
                loaded is not None
                and str(exc).startswith("interrupted gate log")
                and tombstone(task, loaded)
            ):
                return log_entries(task)
        except (Refusal, OSError):
            pass  # Fall through: park the task with a recover item.
        try:
            inbox.add(
                task.parent,
                task.name,
                "recover",
                f"The gate log refused: {exc}. Only a human may recover gate evidence; "
                "the task is parked until then.",
                "uv run --script <plugin>/scripts/phase_gate.py recover "
                f"--task-dir .work/{task.name} --source user  (in a separate terminal)",
                [f".work/{task.name}/gates.jsonl"],
            )
        except (inbox.InboxError, OSError):
            pass
        raise


def append(task: Path, event: dict) -> None:
    data = (json.dumps(event, sort_keys=True, ensure_ascii=True) + "\n").encode("utf-8")
    with (task / "gates.jsonl").open("ab", buffering=0) as handle:
        if handle.write(data) != len(data):
            raise Refusal("incomplete gate log write")
        os.fsync(handle.fileno())


def checks(
    task: Path, number: int, commands: list[str]
) -> role_contracts.CheckEvidence:
    return role_contracts.parse_checks(
        read(task / f"checks-{number}.md"), round_number=number, commands=commands
    )


def review(task: Path, number: int, plan: str, commands: list[str]) -> tuple[str, set]:
    baseline = checks(task, 0, commands)
    current = checks(task, number, commands)
    text = read(task / f"review-{number}.md")
    validated = role_contracts.validate_review(
        text, round_number=number, plan=plan, current=current, baseline=baseline
    )
    if not validated.ok:
        raise Refusal("invalid review: " + "; ".join(validated.reasons))
    verdict = re.search(r"^## Verdict: (\w+)$", text, re.MULTILINE)[1]
    introduced = role_contracts.classify_checks(current, baseline)[1]
    failures = {"command:" + json.dumps(command) for command in introduced}
    failures.update(re.findall(r"^\| (AC\d+) \| FAIL \|", text, re.MULTILINE))
    return verdict, failures


def stopped(
    task: Path, number: int, plan: str, commands: list[str], ceiling: int
) -> str | None:
    verdict, failures = review(task, number, plan, commands)
    if verdict == "APPROVED":
        return "APPROVED"
    if (
        number >= 2
        and failures
        and failures == review(task, number - 1, plan, commands)[1]
    ):
        return "no progress"
    if number >= ceiling:
        return "round cap"
    return None


def fix_events(entries: list[dict], attempt_hash: str, number: int) -> list[dict]:
    """The allowed `fix` decisions of round `number` since that round started.

    A round starts at the last allowed transition into implementing `number` from
    the round before (baseline counts as round 0), so a re-plan, which restarts at
    round 1, never inherits the fix tries of an earlier plan's round.
    """
    start = -1
    for index, entry in enumerate(entries):
        if (
            entry["allowed"]
            and entry["attempt"] == attempt_hash
            and entry["action"] == "transition"
            and entry["after"] == {"phase": "implementing", "round": number}
            and entry["before"] is not None
            and entry["before"]["round"] == number - 1
        ):
            start = index
    return [
        entry
        for entry in entries[start + 1 :]
        if entry["allowed"]
        and entry["attempt"] == attempt_hash
        and entry["action"] == "fix"
        and entry["before"]["round"] == number
    ]


def fix_try(task: Path) -> int:
    """The fix try the current round is on: 0 for the round's own implementation.

    Read-only, for implement.py, task_list.py and the doctor. Phases other than
    implementing and checking, an unreadable status and legacy repositories give 0.
    """
    try:
        text, state = status(task)
        if state["phase"] not in ("implementing", "checking"):
            return 0
        entries = log_entries(task)
        attempt_hash = resolved_attempt(text, state, task, entries)
    except (Refusal, OSError):
        return 0
    tries = fix_events(entries, attempt_hash, state["round"])
    return tries[-1]["fix"]["try"] if tries else 0


def fix_status(text: str, state: dict, number: int, attempt: int) -> str:
    """checking -> implementing at the same round, with the fix try's History line."""
    text = text.replace("- phase: checking\n", "- phase: implementing\n", 1)
    return history_line(text, FIX_HISTORY.format(round=number, attempt=attempt))


def move_fix_evidence(task: Path, number: int, attempt: int, recorded: str) -> None:
    """Keep the try's checks as `checks-<n>-try<k>.md`; called under the task lock.

    Runs after the `fix` decision is logged and before status.md is published, so a
    repeated request after a crash completes it: an already moved file is left as it
    is, and only the checks file the decision recorded is ever moved. With
    publication enabled the try's source snapshot moves aside too, so the next check
    of the round captures a fresh one.
    """
    source = task / f"checks-{number}.md"
    target = task / f"checks-{number}-try{attempt}.md"
    if not target.exists():
        if not source.is_file() or digest(source.read_bytes()) != recorded:
            raise Refusal(f"checks-{number}.md is not the checks the fix recorded")
        os.replace(source, target)
    snapshot = task / f"publication-check-{number}.md"
    moved = task / f"publication-check-{number}-try{attempt}.md"
    if snapshot.is_file():
        # Always set the snapshot aside, replacing a copy a crashed try left: a
        # snapshot left in place would bind the next check to the old source.
        os.replace(snapshot, moved)


def fix_checked(entries: list[dict], last: dict) -> bool:
    """Whether the fix try `last` went back to checking after it was decided."""
    number = last["before"]["round"]
    index = max(i for i, entry in enumerate(entries) if entry is last)
    return any(
        entry["allowed"]
        and entry["attempt"] == last["attempt"]
        and entry["action"] == "transition"
        and entry["before"] == {"phase": "implementing", "round": number}
        and entry["after"] == {"phase": "checking", "round": number}
        for entry in entries[index + 1 :]
    )


def fix_decision(
    task: Path,
    text: str,
    state: dict,
    entries: list[dict],
    event: dict,
    loaded: dict,
    commands: list[str],
    number: int | None,
) -> str:
    """Permit one in-round fix try after a check with introduced failures.

    A try needs phase checking at round n >= 1, the round's `checks-<n>.md` with at
    least one introduced failure (the same classification the no-progress rule
    uses; pre-existing failures never start a try) and fewer than `fix_attempts`
    tries in this round. It changes neither the round nor the round cap. A repeated
    request after a crash between the logged decision and status.md completes the
    same try instead of counting a new one.
    """
    current = state["round"]
    if number is not None and number != current:
        raise Refusal("a fix try stays in the current round")
    tries = fix_events(entries, event["attempt"], current)
    if tries and state["phase"] == "checking" and not fix_checked(entries, tries[-1]):
        # The last try was logged but never went back to checking: its status.md
        # was not published (a crash), so this request completes that same try,
        # even when a check ran in between. It never counts a new try.
        last = tries[-1]
        tried = task / f"checks-{current}-try{last['fix']['try']}.md"
        source = task / f"checks-{current}.md"
        if not tried.exists() and (
            not source.is_file() or digest(source.read_bytes()) != last["fix"]["checks"]
        ):
            raise Refusal(
                f"fix try {last['fix']['try']} of round {current} was logged but "
                f"checks-{current}.md changed before it was completed; review the round"
            )
        if state["worktree"] == "none":
            require_in_place_branch(task, state["branch"])
        event["run"] = run_context(task, entries)
        event["fix"] = dict(last["fix"])
        event["after"] = {"phase": "implementing", "round": current}
        return fix_status(text, state, current, last["fix"]["try"])
    if state["phase"] != "checking" or current < 1:
        raise Refusal("fix requires phase checking in round 1 or later")
    allowance = loaded["values"].get("fix_attempts", 0)
    used = len({entry["fix"]["try"] for entry in tries})
    if allowance <= 0:
        raise Refusal("fix_attempts is 0: the in-round fix loop is off")
    if used >= allowance:
        raise Refusal(
            f"fix_attempts allows no further fix try in round {current}; review it"
        )
    baseline = checks(task, 0, commands)
    path = task / f"checks-{current}.md"
    raw = path.read_bytes() if path.is_file() else b""
    try:
        # Parse the same bytes the decision records, never a second read.
        evidence = role_contracts.parse_checks(
            raw.decode("utf-8"), round_number=current, commands=commands
        )
    except UnicodeError as exc:
        raise Refusal(f"cannot read checks-{current}.md") from exc
    if not role_contracts.classify_checks(evidence, baseline)[1]:
        raise Refusal(
            f"fix requires an introduced failure in checks-{current}.md; "
            "pre-existing failures never start a fix try"
        )
    attempt = used + 1
    if (task / f"checks-{current}-try{attempt}.md").exists():
        raise Refusal(f"checks-{current}-try{attempt}.md already exists")
    if state["worktree"] == "none":
        require_in_place_branch(task, state["branch"])
    event["run"] = run_context(task, entries)
    event["fix"] = {"schema": "fix/1", "try": attempt, "checks": digest(raw)}
    event["after"] = {"phase": "implementing", "round": current}
    return fix_status(text, state, current, attempt)


def recorded_header(entries: list[dict], attempt_hash: str) -> dict:
    """phase, round and plan-approved as the last allowed decisions of this attempt left them.

    `pending` is the state before the last state-bearing decision: the gate appends
    its decision before it publishes status.md, so a crash in between leaves the
    header one decision behind, and the repeated request completes it. Empty when
    the attempt has no state-bearing decision yet (a fresh epic retry).
    """
    expected: dict = {}
    for entry in entries:
        if not entry["allowed"] or entry["attempt"] != attempt_hash:
            continue
        if entry["after"] is not None:
            expected["state"] = (entry["after"]["phase"], entry["after"]["round"])
            expected["pending"] = (
                (entry["before"]["phase"], entry["before"]["round"])
                if entry["before"] is not None
                else expected["state"]
            )
        if entry["action"] == "approve":
            expected["plan-approved"] = f"yes ({entry['source']}, "
        elif entry["action"] == "replan" or (
            entry["action"] == "transition"
            and entry["before"] == {"phase": "frozen", "round": 0}
            and entry["after"] == {"phase": "new", "round": 0}
        ):
            expected["plan-approved"] = "no"
    return expected


def known_attempt(text: str, state: dict, entries: list[dict], task: Path) -> bool:
    """Whether an attempt without decisions is a real retry of a logged attempt.

    An epic retry adds one History line to the attempt's inputs; dropping that last
    retry must give an attempt an allowed decision of the log knows (or a base-change
    link names), and the epic itself must record that retry in its History. Anything
    else, such as a hand-edited base or branch, is a forged new attempt.
    """
    try:
        base, branch, retries = attempt_inputs(text, state, task)
    except Refusal:
        return False
    if not retries:
        return False
    epic, number = retries[-1].split("/")
    try:
        record = (task.parent / "_epics" / epic / "epic.md").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    if f" retry {task.name} — attempt {number} archived" not in record:
        return False
    previous = digest(json.dumps([base, branch, retries[:-1]]).encode())
    known = {e["attempt"] for e in entries if e["allowed"]}
    for e in entries:
        if e.get("rebase"):
            known.update((e["rebase"]["old_attempt"], e["rebase"]["new_attempt"]))
    return previous in known


def tampered(
    task: Path, text: str, state: dict, entries: list[dict], attempt_hash: str
) -> None:
    """Refuse when status.md's protected header differs from the gate log.

    `gates.jsonl` stays the authority: a hand edit of phase, round or plan-approved is
    not prevented by a shell hook any more, it is detected here, at the next
    transition or protected action, and parked with a `recover` inbox item.
    """
    expected = recorded_header(entries, attempt_hash)
    differing = []
    decided = any(e["allowed"] and e["after"] is not None for e in entries)
    if decided and not expected and not known_attempt(text, state, entries, task):
        differing.append("base, branch or retry History (attempt not in the log)")
    current = (state["phase"], state["round"])
    if "state" in expected and current not in (expected["state"], expected["pending"]):
        for index, field in enumerate(("phase", "round")):
            if current[index] != expected["state"][index]:
                differing.append(
                    f"{field} {current[index]} (log: {expected['state'][index]})"
                )
    approval = expected.get("plan-approved")
    published = "state" not in expected or current == expected["state"]
    if (
        published
        and approval is not None
        and not (
            state["plan-approved"] == approval
            if approval == "no"
            else state["plan-approved"].startswith(approval)
        )
    ):
        logged = "no" if approval == "no" else approval.rstrip(", ") + " …)"
        differing.append(f"plan-approved {state['plan-approved']} (log: {logged})")
    if not differing:
        return
    reason = "status.md differs from the gate log: " + "; ".join(differing)
    try:
        inbox.add(
            task.parent,
            task.name,
            "recover",
            f"{reason}. The header was changed outside phase_gate.py; the gate log "
            "is the authority, so the task is parked until a human restores it.",
            f"restore the listed fields in .work/{task.name}/status.md to the logged "
            "values, then resume the task",
            [f".work/{task.name}/status.md", f".work/{task.name}/gates.jsonl"],
        )
    except (inbox.InboxError, OSError):
        pass
    raise Refusal(reason)


def round_limit(
    entries: list[dict], attempt_hash: str, plan_hash: str, loaded: dict
) -> tuple[int, int]:
    """The round ceiling of this plan and attempt, and the policy grants it used.

    A user grant of this plan raises the ceiling to its value. Policy grants are
    counted per attempt, across re-plans: each one uses the project's
    `auto_extra_rounds` allowance, and one of this plan raises the ceiling only while
    the allowance lasts and only by exactly one round, so a forged log line can never
    add more than the policy itself permits.
    """
    limit = loaded["values"]["max_rounds"]
    allowance = loaded["values"].get("auto_extra_rounds", 0)
    used = 0
    for entry in entries:
        if not (
            entry["action"] == "grant"
            and entry["allowed"]
            and entry["attempt"] == attempt_hash
        ):
            continue
        if entry["source"] == "user":
            if entry["plan"] == plan_hash:
                limit = max(limit, entry["ceiling"])
        elif entry["source"] == "policy" and used < allowance:
            used += 1
            if entry["plan"] == plan_hash and entry["ceiling"] == limit + 1:
                limit = entry["ceiling"]
    return limit, used


def converging(task: Path, number: int, plan: str, commands: list[str]) -> bool:
    """Whether round `number` failed on strictly fewer criteria than the round before.

    Strictly fewer means a proper subset: every failure of round `number` also failed
    in round `number - 1`, and at least one of those is fixed. Equal sets are the
    no-progress stop, which no grant overrides.
    """
    if number < 2:
        return False
    try:
        verdict, current = review(task, number, plan, commands)
        if verdict != "CHANGES_REQUESTED":
            return False
        return current < review(task, number - 1, plan, commands)[1]
    except Refusal:
        return False


def policy_round(
    task: Path,
    entries: list[dict],
    event: dict,
    loaded: dict,
    plan: str,
    commands: list[str],
    limit: int,
    used: int,
    new_round: int,
) -> dict | None:
    """A bounded policy grant of one more round at the cap, recorded like a user grant."""
    if (
        used >= loaded["values"].get("auto_extra_rounds", 0)
        or new_round != limit + 1
        or not converging(task, limit, plan, commands)
    ):
        return None
    grant = dict(
        event,
        action="grant",
        source="policy",
        ceiling=limit + 1,
        allowed=True,
        reason="allowed: failing set shrank at the round cap (auto_extra_rounds)",
    )
    grant.pop("authorization", None)
    return grant


def run_context(
    task: Path, entries: list[dict] | None = None, *, pending_base: str | None = None
) -> str | None:
    """Resolve membership from persisted run tables, never a model-supplied flag."""
    import autopilot

    matches = []
    for path in sorted((task.parent / "_autopilot").glob("*/run.md")):
        rows = re.findall(r"^\| \d+ \| ([a-z0-9-]+) \|", read(path), re.MULTILINE)
        if task.name in rows:
            fields = autopilot.header_fields(autopilot.sections(read(path))[""])
            if fields.get("state") != "done":
                if fields.get("state") not in ("ready", "running"):
                    raise Refusal("autopilot is paused, stopped or not ready")
                matches.append(path.parent)
    if len(matches) > 1:
        raise Refusal("ambiguous autopilot membership")
    if not matches:
        return None
    try:
        run = autopilot.load_run(str(matches[0]), True)
    except autopilot.Refusal as exc:
        raise Refusal("autopilot state: " + str(exc)) from exc
    # A fabricated in-progress status must not bypass the between-task breaker.
    # Resumes are permitted only after an audited start for this attempt.
    text, fields = status(task)
    entries = log_entries(task) if entries is None else entries
    identity = resolved_attempt(text, fields, task, entries, pending_base=pending_base)
    started = any(
        e["allowed"]
        and e["attempt"] == identity
        and (
            e["action"] == "baseline"
            or e["action"] == "transition"
            and e["after"]["phase"] == "baseline"
        )
        for e in entries
    )
    if not started:
        for row in run["tasks"]:
            if row["id"] == task.name:
                row["phase"] = "approved"
    decision = autopilot.next_step(run)
    if decision != f"run {task.name}":
        raise Refusal("autopilot: " + decision)
    return matches[0].name


def authorize(entries: list[dict], event: dict, loaded: dict, task: Path) -> None:
    if not status(task)[1]["plan-approved"].startswith("yes ("):
        raise Refusal("status does not carry current plan approval")
    matches = [
        e
        for e in entries
        if e["allowed"]
        and e["action"] == "approve"
        and e["attempt"] == event["attempt"]
        and e["plan"] == event["plan"]
    ]
    if not matches:
        raise Refusal("missing current plan authorization; use approve")
    approval = matches[-1]
    event["source"] = approval["source"]
    if (
        approval["source"] != "user"
        and not policy.decide(
            "plan-approval", loaded, task.parent.parent, task / "plan.md"
        )["allowed"]
    ):
        raise Refusal("policy no longer authorizes this plan")


def local_branch(task: Path, branch: str) -> bool:
    """Check exact local refs, never revision expressions or shell command text."""
    ref = "refs/heads/" + branch
    for args in (["check-ref-format", ref], ["show-ref", "--verify", "--quiet", ref]):
        result = subprocess.run(
            ["git", *args], cwd=task.parent.parent, capture_output=True, check=False
        )
        if result.returncode:
            if args[0] == "show-ref" and result.returncode == 1:
                return False
            raise Refusal("cannot verify local branch")
    return True


def git_output(directory: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(directory), *args],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=45,
    )
    if result.returncode:
        raise Refusal(result.stderr.strip() or "Git operation refused")
    return result.stdout.strip()


def validate_worktree(task: Path, worktree: Path, branch: str) -> None:
    project = task.parent.parent
    if (
        worktree.is_symlink()
        or worktree.is_junction()
        or worktree.resolve() != task / "worktree"
    ):
        raise Refusal("task worktree path must not be linked")
    common_flags = ("rev-parse", "--path-format=absolute", "--git-common-dir")
    if (
        Path(git_output(worktree, "rev-parse", "--show-toplevel")).resolve() != worktree
        or Path(git_output(project, *common_flags)).resolve()
        != Path(git_output(worktree, *common_flags)).resolve()
        or git_output(worktree, "symbolic-ref", "--short", "HEAD") != branch
    ):
        raise Refusal(
            "existing task worktree belongs to a different branch or repository"
        )


@workflow_lock.task_locked(Refusal)
def create_worktree(task: Path) -> Path:
    """Authorize allocation and verify the branch and repository before reuse."""
    task = task.resolve()
    project = task.parent.parent
    _, state = status(task)
    if state["phase"] not in ("approved", "baseline") or state["round"] != 0:
        raise Refusal("task worktree allocation requires approved or baseline round 0")
    if state["branch"] != f"task/{task.name}" or not local_branch(task, state["base"]):
        raise Refusal("invalid recorded task branch or base")
    project_rules = project / ".claude" / "task-flow.md"
    if project_rules.is_file() and re.search(
        r"(?mi)^\s*-\s*worktree:\s*no\b", read(project_rules)
    ):
        raise Refusal("project rules disable task worktrees")
    worktree = task / "worktree"
    if worktree.is_symlink() or worktree.is_junction():
        raise Refusal("task worktree path must not be linked")
    if worktree.exists():
        validate_worktree(task, worktree, state["branch"])
    recorded = f".work/{task.name}/worktree"
    event = decide(task, "transition", target="baseline", worktree=recorded)
    if event["reason"] == "legacy":
        raise Refusal("shared worktree allocation requires configured policy")
    if not worktree.exists():
        git_output(
            project,
            "worktree",
            "add",
            "-b",
            state["branch"],
            str(worktree),
            state["base"],
        )
    return worktree


def checked_out_branch(project: Path) -> str | None:
    """The full ref HEAD names in the root checkout, or None when HEAD is detached."""
    result = subprocess.run(
        ["git", "-C", str(project), "symbolic-ref", "--quiet", "HEAD"],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=45,
    )
    if result.returncode == 1:
        return None
    if result.returncode:
        raise Refusal("cannot read the checked-out branch")
    return result.stdout.strip()


def require_in_place_branch(task: Path, branch: str) -> None:
    """An in-place task works only on its own branch, checked out in the root."""
    if not local_branch(task, branch):
        raise Refusal(
            f"in-place task branch {branch} does not exist; run create-branch"
        )
    if checked_out_branch(task.parent.parent) != "refs/heads/" + branch:
        raise Refusal(
            f"in-place task requires {branch} checked out in the repository root; "
            "run create-branch"
        )


def uncommitted_outside_work(project: Path) -> list[str]:
    """Paths with uncommitted changes, ignoring the task-flow `.work/` folder."""
    # Not git_output: stripping would eat the leading status column of the first entry.
    result = subprocess.run(
        [
            "git",
            "-C",
            str(project),
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
        ],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=45,
    )
    if result.returncode:
        raise Refusal(result.stderr.strip() or "cannot read the working tree status")
    paths, fields = [], result.stdout.split("\0")
    index = 0
    while index < len(fields):
        entry = fields[index]
        index += 1
        if len(entry) < 4:
            continue
        if entry[0] in "RC":
            index += 1  # the rename or copy source follows as its own field
        path = entry[3:]
        if not (path == ".work" or path.startswith(".work/")):
            paths.append(path)
    return paths


@workflow_lock.task_locked(Refusal)
def create_branch(task: Path) -> str:
    """Create or reuse `task/<id>` in the root checkout for an in-place task."""
    task = task.resolve()
    project = task.parent.parent
    _, state = status(task)
    if state["phase"] not in ("approved", "baseline") or state["round"] != 0:
        raise Refusal("task branch creation requires approved or baseline round 0")
    if not state["plan-approved"].startswith("yes ("):
        raise Refusal("status does not carry current plan approval")
    branch, base = state["branch"], state["base"]
    if branch != f"task/{task.name}" or not local_branch(task, base):
        raise Refusal("invalid recorded task branch or base")
    worktree = task / "worktree"
    if state["worktree"] != "none" or worktree.exists() or worktree.is_symlink():
        raise Refusal("task has a worktree; in-place branch creation does not apply")
    dirty = uncommitted_outside_work(project)
    if dirty:
        raise Refusal(
            "repository root has uncommitted changes outside .work/: "
            + ", ".join(dirty[:5])
            + (" …" if len(dirty) > 5 else "")
        )
    if local_branch(task, branch):
        result = subprocess.run(
            [
                "git",
                "-C",
                str(project),
                "merge-base",
                "--is-ancestor",
                "refs/heads/" + base,
                "refs/heads/" + branch,
            ],
            capture_output=True,
            check=False,
            timeout=45,
        )
        if result.returncode:
            raise Refusal(f"existing {branch} does not descend from {base}")
        if checked_out_branch(project) != "refs/heads/" + branch:
            git_output(project, "switch", "--no-guess", branch)
    else:
        git_output(
            project,
            "switch",
            "--no-guess",
            "--no-track",
            "-c",
            branch,
            "refs/heads/" + base,
        )
    decide(task, "transition", target="baseline", worktree="none")
    return branch


@workflow_lock.task_locked(Refusal)
def finish_commit(task: Path, message: Path) -> str:
    task = task.resolve()
    event = decide(task, "finish")
    if event["reason"] == "legacy":
        raise Refusal("shared finish commit requires configured policy")
    _, state = status(task)
    if state["worktree"] == "none":
        raise Refusal("shared finish requires a registered task worktree")
    worktree = task / "worktree"
    validate_worktree(task, worktree, state["branch"])
    for root in (task.parent.parent, worktree):
        config = root / ".claude" / "task-flow.md"
        if config.is_file() and re.search(r"(?mi)^\s*-\s*commit:\s*no\b", read(config)):
            raise Refusal("project rules disable task commits")
    if not git_output(worktree, "diff", "--cached", "--name-only"):
        raise Refusal("no staged task changes to commit")
    return git_output(worktree, "commit", "-F", str(message.resolve()))


def merged_evidence(
    task: Path, branch: str, commit: str | None, into: str | None
) -> dict:
    """Check that `into` contains the task branch tip `commit`, using exact local refs."""
    if not isinstance(commit, str) or not re.fullmatch(
        r"[0-9a-f]{40}|[0-9a-f]{64}", commit
    ):
        raise Refusal("merge record requires the full merged commit id")
    if not into or not local_branch(task, into) or not local_branch(task, branch):
        raise Refusal("merge record requires existing local task and base branches")
    project = task.parent.parent
    tip = git_output(
        project, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}"
    )
    if tip != commit:
        raise Refusal("merged commit is not the task branch tip")
    result = subprocess.run(
        [
            "git",
            "-C",
            str(project),
            "merge-base",
            "--is-ancestor",
            commit,
            f"refs/heads/{into}",
        ],
        capture_output=True,
        check=False,
        timeout=45,
    )
    if result.returncode:
        raise Refusal(f"{into} does not contain the task branch tip")
    return {"schema": "merge/1", "commit": commit, "into": into}


def landed_commit(task: Path, commit: str | None) -> str:
    """Resolve the commit a user named for `close --landed` to its full id."""
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-fA-F]{4,64}", commit):
        raise Refusal("close requires --landed with a commit id (4 to 64 hex digits)")
    try:
        return git_output(
            task.parent.parent,
            "rev-parse",
            "--verify",
            "--quiet",
            "--end-of-options",
            f"{commit.lower()}^{{commit}}",
        )
    except Refusal as exc:
        raise Refusal(f"landed commit {commit} does not exist") from exc


def landed_evidence(task: Path, base: str, commit: str) -> dict:
    """Check that the recorded base branch contains `commit`, using exact local refs."""
    if not local_branch(task, base):
        raise Refusal(f"close requires the recorded base {base} as a local branch")
    result = subprocess.run(
        [
            "git",
            "-C",
            str(task.parent.parent),
            "merge-base",
            "--is-ancestor",
            commit,
            f"refs/heads/{base}",
        ],
        capture_output=True,
        check=False,
        timeout=45,
    )
    if result.returncode:
        raise Refusal(f"landed commit {commit[:12]} is not on the recorded base {base}")
    return {"schema": "landed/1", "commit": commit, "into": base}


def landed_plan(task: Path) -> str:
    """The plan a close binds to; a blocked or missing plan does not stop a close."""
    path = task / "plan.md"
    return read(path) if path.exists() else ""


def rebase_history(event: dict) -> str:
    link = event["rebase"]
    return f"- {event['time']} rebase — {link['old_base']} → {link['new_base']}; phase gate"


def rebase_status(
    task: Path,
    text: str,
    state: dict,
    entries: list[dict],
    event: dict,
    base: str | None,
) -> str | None:
    """Validate dispatch-time base selection before recording or publishing metadata."""
    import autopilot

    if state["phase"] != "approved" or state["round"] != 0:
        raise Refusal("rebase requires approved round 0")
    if state["worktree"] != "none" or (task / "worktree").exists():
        raise Refusal("rebase requires no task isolation")
    if any(
        e["allowed"]
        and e["attempt"] == event["attempt"]
        and (
            e["action"] == "baseline"
            or e["action"] == "transition"
            and e["after"] == {"phase": "baseline", "round": 0}
        )
        for e in entries
    ):
        raise Refusal("baseline has already started")
    if local_branch(task, state["branch"]):
        raise Refusal("task branch already exists")
    run = run_context(task, entries, pending_base=base)
    if run is None:
        raise Refusal("rebase requires one eligible linked run")
    event["run"] = run
    try:
        required = autopilot.base_line(str(task.parent / "_autopilot" / run), task.name)
    except autopilot.Refusal as exc:
        raise Refusal("autopilot base: " + str(exc)) from exc
    if base != required:
        raise Refusal("requested base differs from required stacked base")
    if not local_branch(task, required):
        raise Refusal("required local base branch does not exist")
    changes = [
        e
        for e in entries
        if e.get("rebase")
        and e["plan"] == event["plan"]
        and e["attempt"] == event["attempt"]
    ]
    if changes and changes[-1]["run"] != run:
        raise Refusal("linked run changed after controlled base selection")
    if base == state["base"]:
        return None
    raw = attempt(text, state, task)
    pending = (
        changes[-1] if changes and changes[-1]["rebase"]["old_attempt"] == raw else None
    )
    if pending is None:
        new_state = {**state, "base": base}
        event["rebase"] = {
            "schema": "base-change/1",
            "old_base": state["base"],
            "new_base": base,
            "old_attempt": raw,
            "new_attempt": attempt(text, new_state, task),
            "branch": state["branch"],
            "retries": attempt_inputs(text, state, task)[2],
        }
    else:
        if pending["rebase"]["new_base"] != base:
            raise Refusal("only the exact pending base change may resume")
    result = text.replace(f"- base: {state['base']}\n", f"- base: {base}\n", 1)
    return result.replace(
        "\n## Log\n",
        f"\n{rebase_history(pending or event)}\n## Log\n",
        1,
    )


def authorization_request(
    task: Path,
    action: str,
    ceiling: int,
    *,
    session: str,
    home: Path | None = None,
    signed: bool = False,
    commit: str | None = None,
) -> dict | None:
    """Issue a prompt witness or prepare an unsigned request for the operator."""
    task = task.resolve()
    if task.parent.name != ".work" or not task.is_dir():
        raise Refusal("task must be an existing ordinary .work directory")
    loaded = policy.effective(policy.load(task.parent.parent, home or Path.home()))
    if loaded["mode"] == "legacy":
        if signed:
            raise Refusal("signed approval requires configured policy")
        return
    with locked(task):
        text, state = status(task)
        entries = log_entries(task)
        identity = resolved_attempt(text, state, task, entries)
        if action == "close":
            if signed:
                raise Refusal("close takes the user's prompt evidence only")
            if state["phase"] not in CLOSABLE or ceiling != 0:
                raise Refusal("close requires an escalated or blocked task")
            full = landed_commit(task, commit)
            landed_evidence(task, state["base"], full)
            approval_witness.issue(
                task,
                action,
                digest(landed_plan(task).encode("utf-8")),
                identity,
                0,
                channel="user-prompt",
                session=session,
                commit=full,
            )
            return
        plan = read(task / "plan.md")
        validated = role_contracts.validate_plan(plan)
        if not validated.ok or validated.blocked:
            raise Refusal("invalid or blocked plan")
        token = digest(plan.encode("utf-8"))
        limit = round_limit(entries, identity, token, loaded)[0]
        if action == "approve":
            if (
                state["phase"] not in ("planned", "approved")
                or state["round"] != 0
                or ceiling != 0
            ):
                raise Refusal("approval requires planned round 0")
        elif action != "grant" or type(ceiling) is not int or ceiling <= limit:
            raise Refusal("grant needs a finite ceiling above the current limit")
        if signed:
            return signed_approval.request(
                signed_approval.scope(task, action, token, identity, ceiling)
            )
        approval_witness.issue(
            task,
            action,
            token,
            identity,
            ceiling,
            channel="user-prompt",
            session=session,
        )


@workflow_lock.task_locked(Refusal)
def decide(
    task: Path,
    action: str,
    *,
    number: int | None = None,
    target: str | None = None,
    source: str = "policy",
    ceiling: int = 0,
    home: Path | None = None,
    worktree: str | None = None,
    message: str | None = None,
    base: str | None = None,
    signed_proof: tuple[Path, Path] | None = None,
    landed: str | None = None,
) -> dict:
    """Record before returning permission; legacy repositories retain existing behaviour."""
    task = task.resolve()
    if task.parent.name != ".work" or not task.is_dir():
        raise Refusal("task must be an existing ordinary .work directory")
    loaded = policy.effective(policy.load(task.parent.parent, home or Path.home()))
    if loaded["mode"] == "legacy":
        if signed_proof is not None:
            raise Refusal("signed approval requires configured policy")
        if action == "fix":
            raise Refusal("the in-round fix loop requires configured policy")
        return {"allowed": True, "reason": "legacy"}
    try:
        with locked(task):
            entries = gate_log_or_inbox(task, loaded)
            event = {
                "schema": SCHEMA,
                "task": task.name,
                "run": None,
                "time": datetime.now(UTC).isoformat(),
                "action": action,
                "before": None,
                "after": None,
                "allowed": False,
                "reason": "refused",
                "policy": digest(json.dumps(loaded, sort_keys=True).encode()),
                "source": source
                if source in ("user", "policy", "--auto")
                else "policy",
                "plan": digest(b""),
                "attempt": digest(b""),
                "ceiling": ceiling if type(ceiling) is int and ceiling >= 0 else 0,
            }
            result_text = None
            policy_grant = None
            try:
                text, state = status(task)
                before = {k: state[k] for k in ("phase", "round")}
                event["before"] = event["after"] = before
                event["attempt"] = resolved_attempt(
                    text,
                    state,
                    task,
                    entries,
                    pending_base=base if action == "rebase" else None,
                )
                tampered(task, text, state, entries, event["attempt"])
                # Freezing and unfreezing a task that has not started need no plan:
                # a `new` task has none, and a frozen plan may be stale or blocked.
                freezing = action == "transition" and "frozen" in (
                    target,
                    state["phase"],
                )
                if action == "close" or freezing and not (task / "plan.md").exists():
                    plan = landed_plan(task)
                else:
                    plan = read(task / "plan.md")
                event["plan"] = digest(plan.encode("utf-8"))
                validated = role_contracts.validate_plan(plan)
                if (
                    action not in ("replan", "close")
                    and not freezing
                    and (not validated.ok or validated.blocked)
                ):
                    raise Refusal("invalid or blocked plan")
                commands = validated.commands
                if source not in ("user", "policy", "--auto"):
                    raise Refusal("invalid authorization source")
                limit, policy_used = round_limit(
                    entries, event["attempt"], event["plan"], loaded
                )
                if action == "replan":
                    result_text = replan(
                        task, text, state, entries, event, loaded, validated, message
                    )
                elif action in ("approve", "grant"):
                    if action == "grant":
                        if (
                            source != "user"
                            or type(ceiling) is not int
                            or ceiling <= limit
                        ):
                            raise Refusal(
                                "grant needs a human and finite ceiling above the current limit"
                            )
                    elif (
                        source != "user"
                        and not policy.decide(
                            "plan-approval",
                            loaded,
                            task.parent.parent,
                            task / "plan.md",
                        )["allowed"]
                    ):
                        raise Refusal("approval gate: policy requires human approval")
                    elif source != "user" and any(
                        e["allowed"]
                        and e["action"] == "replan"
                        and e["attempt"] == event["attempt"]
                        and e["plan"] == event["plan"]
                        for e in entries
                    ):
                        raise Refusal(
                            "approval gate: a re-plan returned the plan it replaced; "
                            "a human decides"
                        )
                    if action == "approve":
                        if (
                            state["phase"] not in ("planned", "approved")
                            or state["round"] != 0
                        ):
                            raise Refusal("approval requires planned round 0")
                        event["after"] = {"phase": "approved", "round": 0}
                        result_text = replace_status(text, state, "approved", 0, source)
                    if source == "user":
                        if signed_proof is not None:
                            binding = signed_approval.scope(
                                task, action, event["plan"], event["attempt"], ceiling
                            )
                            event["authorization"] = signed_approval.consume(
                                binding, task, *signed_proof
                            )
                        else:
                            event["authorization"] = approval_witness.consume(
                                task, action, event["plan"], event["attempt"], ceiling
                            )
                elif action == "close":
                    # Work finished and merged by hand: only the user closes the task,
                    # and only with a commit the recorded base already contains.
                    if source != "user" or signed_proof is not None:
                        raise Refusal("close requires the user's prompt evidence")
                    if state["phase"] not in CLOSABLE:
                        raise Refusal("close requires an escalated or blocked task")
                    event["ceiling"] = 0
                    commit = landed_commit(task, landed)
                    proof = landed_evidence(task, state["base"], commit)
                    event["authorization"] = approval_witness.consume(
                        task, action, event["plan"], event["attempt"], 0, commit=commit
                    )
                    event["landed"] = proof
                    event["after"] = {"phase": "done", "round": state["round"]}
                    result_text = history_line(
                        replace_status(text, state, "done", state["round"]),
                        f"{LANDED} — {commit[:12]} on {state['base']}; closed by user",
                    )
                elif action == "rebase":
                    authorize(entries, event, loaded, task)
                    event["ceiling"] = 0
                    result_text = rebase_status(task, text, state, entries, event, base)
                elif action == "transition":
                    if target not in PHASES:
                        raise Refusal("unknown target phase")
                    new_round = state["round"] if number is None else number
                    if target != "implementing" and new_round != state["round"]:
                        raise Refusal("round changes only when implementation starts")
                    if target == state["phase"] and new_round == state["round"]:
                        # A repeated request still appends a decision, then revalidates protected evidence.
                        pass
                    elif target not in EDGES[state["phase"]]:
                        raise Refusal("illegal phase jump")
                    if target == "approved":
                        raise Refusal("use approve for the approval transition")
                    if target == "implementing":
                        expected = state["round"] + 1
                        if state["phase"] == "implementing":
                            expected = state["round"]
                        if new_round != expected:
                            raise Refusal(
                                "implementation must use the next round or resume the current round"
                            )
                        authorize(entries, event, loaded, task)
                        checks(task, 0, commands)
                        if new_round > limit:
                            policy_grant = policy_round(
                                task,
                                entries,
                                event,
                                loaded,
                                plan,
                                commands,
                                limit,
                                policy_used,
                                new_round,
                            )
                            if policy_grant is None:
                                raise Refusal("round cap")
                            limit = policy_grant["ceiling"]
                        if new_round > 1:
                            reason = stopped(task, new_round - 1, plan, commands, limit)
                            if reason:
                                raise Refusal(reason)
                        if state["worktree"] == "none":
                            require_in_place_branch(task, state["branch"])
                        event["run"] = run_context(task, entries)
                    elif target in (
                        "baseline",
                        "checking",
                        "reviewing",
                        "review-approved",
                        "done",
                    ):
                        authorize(entries, event, loaded, task)
                        if new_round != state["round"]:
                            raise Refusal(
                                "round changes only when implementation starts"
                            )
                        if target == "baseline" and new_round != 0:
                            raise Refusal("baseline requires round 0")
                        if target in (
                            "checking",
                            "reviewing",
                            "review-approved",
                            "done",
                        ):
                            checks(task, 0, commands)
                        if target == "checking" and loaded["publish"]["enabled"]:
                            import publish_task

                            publish_task.capture_check(task, home=home or Path.home())
                        if target == "reviewing":
                            checks(task, new_round, commands)
                            if loaded["publish"]["enabled"]:
                                import publish_task

                                publish_task.capture_review(
                                    task, home=home or Path.home()
                                )
                        if (
                            target in ("review-approved", "done")
                            and review(task, new_round, plan, commands)[0] != "APPROVED"
                        ):
                            raise Refusal("finish requires APPROVED review")
                        if target == "review-approved" and loaded["publish"]["enabled"]:
                            import publish_task

                            publish_task.seal_review(task, home=home or Path.home())
                        if target == "baseline":
                            if (worktree or state["worktree"]) == "none":
                                require_in_place_branch(task, state["branch"])
                            event["run"] = run_context(task, entries)
                    elif target == "escalated":
                        if new_round != state["round"] or not stopped(
                            task, new_round, plan, commands, limit
                        ) in ("round cap", "no progress"):
                            raise Refusal("escalation requires a mandatory stop")
                    elif target == "frozen" or state["phase"] == "frozen":
                        if target != state["phase"] and (
                            not message or "\n" in message or "\r" in message
                        ):
                            raise Refusal(
                                f"{'freeze' if target == 'frozen' else 'unfreeze'} "
                                "requires --message with one reason line"
                            )
                    elif target == "blocked":
                        if not re.search(
                            r"^BLOCKED: \S", current_log(text), re.MULTILINE
                        ):
                            raise Refusal(
                                "blocked requires implementer evidence of a wrong plan"
                            )
                    elif new_round != state["round"]:
                        raise Refusal("round changes only when implementation starts")
                    event["after"] = {"phase": target, "round": new_round}
                    result_text = replace_status(text, state, target, new_round)
                    if state["phase"] == "frozen" and target == "new":
                        result_text = result_text.replace(
                            f"- plan-approved: {state['plan-approved']}\n",
                            "- plan-approved: no\n",
                            1,
                        )
                    if target != state["phase"] and "frozen" in (
                        target,
                        state["phase"],
                    ):
                        verb = "frozen" if target == "frozen" else "unfrozen"
                        result_text = history_line(result_text, f"{verb}: {message}")
                    if worktree is not None:
                        if (
                            state["round"] != 0
                            or target != "baseline"
                            or worktree not in ("none", f".work/{task.name}/worktree")
                        ):
                            raise Refusal(
                                "worktree metadata can only be set at baseline round 0"
                            )
                        result_text = result_text.replace(
                            f"- worktree: {state['worktree']}\n",
                            f"- worktree: {worktree}\n",
                            1,
                        )
                elif action == "fix":
                    authorize(entries, event, loaded, task)
                    result_text = fix_decision(
                        task, text, state, entries, event, loaded, commands, number
                    )
                elif action == "note":
                    authorize(entries, event, loaded, task)
                    if not message or "\n" in message or "\r" in message:
                        raise Refusal("note requires one non-empty message line")
                    result_text = (
                        text + ("" if text.endswith("\n") else "\n") + message + "\n"
                    )
                elif action in ("merge-check", "merge"):
                    # merge_task.py asks `merge-check` before Git moves and `merge`
                    # after; `merge` also checks the Git state, so a forged request
                    # cannot record a merge that did not happen. The phase does not
                    # change.
                    import autopilot

                    authorize(entries, event, loaded, task)
                    event["source"] = source
                    if source not in ("user", "policy"):
                        raise Refusal("merge source must be user or policy")
                    if (
                        state["phase"] not in ("review-approved", "done")
                        or state["last-verdict"] != "APPROVED"
                        or state["round"] < 1
                        or review(task, state["round"], plan, commands)[0] != "APPROVED"
                    ):
                        raise Refusal("merge requires a finished, APPROVED task")
                    if not any(
                        e["allowed"]
                        and e["action"] == "finish"
                        and e["attempt"] == event["attempt"]
                        and e["plan"] == event["plan"]
                        for e in entries
                    ):
                        raise Refusal("merge requires the recorded finish")
                    try:
                        into, waiting = autopilot.merge_target(
                            task.parent, state["base"]
                        )
                    except ValueError as exc:
                        raise Refusal(str(exc)) from exc
                    if waiting is not None or base != into:
                        raise Refusal("merge target is not the task's resolved base")
                    if action == "merge":
                        event["merge"] = merged_evidence(
                            task, state["branch"], message, base
                        )
                        result_text = history_line(
                            text,
                            f"merged — {message[:12]} into {base}; source {source}",
                        )
                elif action == "dispatch":
                    authorize(entries, event, loaded, task)
                    event["run"] = run_context(task, entries)
                elif action == "direct-status-mutation":
                    raise Refusal(
                        "use phase_gate.py transition; direct status mutation is refused"
                    )
                elif action in (
                    "implement",
                    "prepare",
                    "baseline",
                    "check",
                    "review",
                    "finish",
                    "prune",
                ):
                    authorize(entries, event, loaded, task)
                    requested = state["round"] if number is None else number
                    if action == "prepare":
                        if (
                            state["phase"] not in ("approved", "baseline")
                            or state["round"] != 0
                            or requested != 1
                        ):
                            raise Refusal(
                                "routing preparation requires approved baseline round 0"
                            )
                        checks(task, 0, commands)
                    else:
                        expected_phase = {
                            "implement": "implementing",
                            "baseline": "baseline",
                            "check": "checking",
                            "review": state["phase"]
                            if state["phase"] in ("checking", "reviewing")
                            else "",
                            "finish": "review-approved",
                            "prune": "done",
                        }[action]
                        if (
                            state["phase"] != expected_phase
                            or requested != state["round"]
                        ):
                            raise Refusal(
                                "operation does not match current phase and round"
                            )
                        if action == "baseline":
                            if requested != 0:
                                raise Refusal("baseline requires round 0")
                        else:
                            if requested < 1 or requested > limit:
                                raise Refusal("round cap or invalid round")
                            checks(task, 0, commands)
                        if action == "review":
                            checks(task, requested, commands)
                        if action == "check" and loaded["publish"]["enabled"]:
                            import publish_task

                            publish_task.capture_check(task, home=home or Path.home())
                        if action == "implement" and requested > 1:
                            reason = stopped(task, requested - 1, plan, commands, limit)
                            if reason:
                                raise Refusal(reason)
                        if (
                            action in ("finish", "prune")
                            and review(task, requested, plan, commands)[0] != "APPROVED"
                        ):
                            raise Refusal("finish requires APPROVED review")
                    if (
                        action in ("baseline", "implement", "check", "finish")
                        and state["worktree"] == "none"
                    ):
                        require_in_place_branch(task, state["branch"])
                    event["run"] = (
                        run_context(task, entries)
                        if action not in ("finish", "prune")
                        else None
                    )
                else:
                    raise Refusal("unsupported gate action")
                event.update(allowed=True, reason="allowed")
            except (ValueError, OSError) as exc:
                event.pop("rebase", None)
                event.pop("merge", None)
                event.pop("landed", None)
                event.pop("authorization", None)
                event.pop("fix", None)
                event["reason"] = str(exc)
                event["after"] = event["before"]
                policy_grant = None
            if policy_grant is not None:
                append(task, policy_grant)
                result_text = history_line(
                    result_text,
                    f"grant — ceiling {policy_grant['ceiling']}; source policy "
                    "(failing set shrank)",
                )
            append(task, event)
            if not event["allowed"]:
                raise Refusal(event["reason"])
            if action == "fix":
                move_fix_evidence(
                    task,
                    event["after"]["round"],
                    event["fix"]["try"],
                    event["fix"]["checks"],
                )
            if result_text is not None:
                publish(task / "status.md", result_text)
            if action == "approve":
                inbox.resolve_quietly(task.parent, task.name, "approve", "blocked")
            elif action == "grant":
                inbox.resolve_quietly(task.parent, task.name, "grant")
            elif action == "merge":
                inbox.resolve_quietly(task.parent, task.name, "merge")
            elif action == "close":
                inbox.resolve_quietly(
                    task.parent, task.name, "blocked", "grant", "merge"
                )
            if policy_grant is not None:
                inbox.resolve_quietly(task.parent, task.name, "grant")
            # The log parsed and the header matched it: any recover item is settled.
            inbox.resolve_quietly(task.parent, task.name, "recover")
            return event
    except (OSError, policy.ConfigError) as exc:
        raise Refusal("gate evidence unavailable; protected operation refused") from exc


def replace_status(
    text: str, fields: dict, phase: str, number: int, source: str | None = None
) -> str:
    before = text
    text = text.replace(f"- phase: {fields['phase']}\n", f"- phase: {phase}\n", 1)
    text = text.replace(f"- round: {fields['round']}\n", f"- round: {number}\n", 1)
    if source:
        text = text.replace(
            f"- plan-approved: {fields['plan-approved']}\n",
            f"- plan-approved: yes ({source}, {datetime.now(UTC).date()})\n",
            1,
        )
    if phase == "review-approved":
        text = text.replace(
            f"- last-verdict: {fields['last-verdict']}\n",
            "- last-verdict: APPROVED\n",
            1,
        )
    elif fields["phase"] in ("reviewing", "escalated") and phase != fields["phase"]:
        text = text.replace(
            f"- last-verdict: {fields['last-verdict']}\n",
            "- last-verdict: CHANGES_REQUESTED\n",
            1,
        )
    if text != before:
        stamp = datetime.now(UTC).isoformat()
        text = text.replace(
            "\n## Log\n",
            f"\n- {stamp} {phase} — round {number}; phase gate\n## Log\n",
            1,
        )
    return text


def publish(
    path: Path,
    text: str,
    *,
    replace: Callable[[str, Path], None] = os.replace,
    pause: Callable[[float], None] = time.sleep,
) -> None:
    fd, name = tempfile.mkstemp(prefix=".gate-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        for retry in range(5):
            try:
                replace(name, path)
                break
            except OSError as exc:
                if getattr(exc, "winerror", None) not in (32, 33) or retry == 4:
                    raise
                pause(0.01 * 2**retry)
    finally:
        Path(name).unlink(missing_ok=True)


def human_confirmation(task: Path, action: str, ceiling: int) -> tuple[str, str]:
    """Only called by the CLI; hooks never obtain authority from model command text."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise Refusal("run human authorization in a separate interactive terminal")
    token = digest((task / "plan.md").read_bytes())
    text, fields = status(task)
    attempt_token = resolved_attempt(text, fields, task, log_entries(task))
    challenge = f"{action} {task.name} {token} {attempt_token} {ceiling}"
    print(f"Review {task / 'plan.md'}; type exactly: {challenge}")
    if input().strip() != challenge:
        raise Refusal("human authorization was not confirmed")
    return token, attempt_token


def project_from_cwd(cwd: Path) -> Path:
    for parent in (cwd, *cwd.parents):
        if parent.name == "worktree" and parent.parent.parent.name == ".work":
            return parent.parent.parent.parent
    for parent in (cwd, *cwd.parents):
        if parent.name == ".work":
            return parent.parent
        if (parent / ".git").exists():
            return parent
    return cwd


def hook(payload: dict, *, home: Path | None = None) -> str | None:
    """Recognize exact real user commands; other prompts only select context."""
    if not isinstance(payload, dict):
        return "workflow hook payload must be an object"
    if not isinstance(payload.get("tool_input", {}), dict):
        return "workflow hook tool_input must be an object"
    cwd = Path(str(payload.get("cwd") or Path.cwd())).resolve()
    project = project_from_cwd(cwd)
    event = payload.get("hook_event_name", "PreToolUse")
    tool = payload.get("tool_name")
    inputs = payload.get("tool_input") or {}
    prompt = str(inputs.get("prompt") or "")
    command = str(inputs.get("command") or "")
    if event != "UserPromptSubmit":
        denial = None
        if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            denial = witness_write(
                str(inputs.get("file_path") or inputs.get("notebook_path") or ""), cwd
            )
        elif tool in ("Bash", "PowerShell"):
            denial = witness_command(command, cwd)
        if denial:
            return "workflow gate: " + denial
    launch_role = inputs.get("subagent_type")
    launch = tool in ("Agent", "Task") and launch_role in (
        "task-flow:implementer",
        "task-flow:checker",
    )
    skill = tool == "Skill" and inputs.get("skill") == "task-flow:task-finish"
    path = str(inputs.get("file_path") or "").replace("\\", "/")
    mutation = tool in ("Edit", "Write", "MultiEdit") and bool(
        re.search(r"(?:^|/)\.work/[^/]+/status\.md$", path)
    )
    shell = tool in ("Bash", "PowerShell")
    # Shell text is no longer matched for status writes or script phase actions (D3):
    # the scripts gate themselves, and a hand-edited status header is detected at the
    # next transition (`tampered`). Shell commands keep the witness checks above, the
    # human-only recovery check below, the finish gate on a raw `git commit` in task
    # context, and the role rules of guard.py.
    phase_cli = shell and "phase_gate.py" in command
    finish = shell and bool(
        re.search(r"\bgit\s+(?:-[^\s]+\s+[^\s]+\s+)*commit\b", command)
    )
    if event != "UserPromptSubmit" and not any(
        (launch, skill, mutation, phase_cli, finish)
    ):
        return None
    try:
        session = str(payload.get("session_id") or "")
        context_file = (
            project / ".work" / (".gate-context-" + digest(session.encode()) + ".json")
        )
        match = re.fullmatch(
            r"/task-flow:task-(?:run|check|finish) ([a-z0-9][a-z0-9-]*)",
            str(payload.get("prompt") or "").strip(),
        )
        authorization = re.fullmatch(
            r"/task-flow:task-(approve|grant) ([a-z0-9][a-z0-9-]*)(?: ([1-9][0-9]*))?",
            str(payload.get("prompt") or ""),
        )
        closing = re.fullmatch(
            r"/task-flow:task-close ([a-z0-9][a-z0-9-]*) ([0-9a-fA-F]{4,64})",
            str(payload.get("prompt") or ""),
        )
        if event == "UserPromptSubmit" and closing:
            if (
                not isinstance(payload.get("session_id"), str)
                or not session.strip()
                or payload.get("agent_type")
                or tool
                or inputs
            ):
                return "workflow gate: authorization requires an exact real user command and session"
            authorization_request(
                project / ".work" / closing[1],
                "close",
                0,
                session=session,
                home=home,
                commit=closing[2],
            )
            return None
        if event == "UserPromptSubmit" and authorization:
            action, task_id, raw_ceiling = authorization.groups()
            if (
                (action == "grant") != (raw_ceiling is not None)
                or not isinstance(payload.get("session_id"), str)
                or not session.strip()
                or payload.get("agent_type")
                or tool
                or inputs
            ):
                return "workflow gate: authorization requires an exact real user command and session"
            authorization_request(
                project / ".work" / task_id,
                action,
                int(raw_ceiling) if raw_ceiling else 0,
                session=session,
                home=home,
            )
            return None
        if event == "UserPromptSubmit" and not match:
            if session:
                context_file.unlink(missing_ok=True)
            return None
        loaded = policy.load(project, home or Path.home())
        if loaded["mode"] == "legacy":
            return None
        policy.effective(loaded)
        if event == "UserPromptSubmit":
            # Context is not authority: even an automatically submitted command can only
            # select a task whose approval is independently verified by the gate.
            if match and session and (project / ".work" / match[1]).is_dir():
                publish(context_file, json.dumps({"task": match[1]}) + "\n")
            elif session:
                context_file.unlink(missing_ok=True)
            return None
        if phase_cli:
            if re.search(r"\brecover\b", command) and re.search(
                r"--source(?:=|\s+)[\"']?user\b", command
            ):
                raise Refusal(
                    "audit recovery must run in a separate terminal, outside model tools"
                )
            if not mutation:
                return None  # The CLI itself checks and records each transition.
        candidates = set()
        for value in re.findall(r"(?im)^Task directory:\s*(.+?)\s*$", prompt):
            candidates.add(Path(value.strip().strip('"')).resolve())
        for value in re.findall(
            r"--task-dir(?:=|\s+)(\"[^\"]+\"|'[^']+'|[^\s;]+)", command
        ):
            candidate = Path(value.strip("\"'"))
            candidates.add(
                (cwd / candidate).resolve()
                if not candidate.is_absolute()
                else candidate.resolve()
            )
        if mutation:
            candidate = Path(path)
            candidates.add(
                ((cwd / candidate) if not candidate.is_absolute() else candidate)
                .resolve()
                .parent
            )
        if skill:
            argument = str(inputs.get("args") or "").strip()
            if re.fullmatch(r"[a-z0-9][a-z0-9-]*", argument):
                candidates.add(project / ".work" / argument)
        if session and context_file.exists():
            context = json.loads(read(context_file))
            candidates.add(project / ".work" / context["task"])
        if (
            finish
            and not (launch or skill or mutation)
            and not candidates
            and not str(payload.get("agent_type") or "").startswith("task-flow:")
        ):
            return None
        if len(candidates) != 1:
            raise Refusal("missing or ambiguous explicit task context")
        task = candidates.pop()
        if task.parent != project / ".work":
            raise Refusal("task context is outside the workflow repository")
        if mutation:
            # Record the scoped refusal; transitions own status, preserving all other text.
            try:
                decide(task, "direct-status-mutation", home=home)
            except Refusal:
                pass
            raise Refusal(
                "use phase_gate.py transition; direct status mutation is refused"
            )
        action = "implement" if launch else "finish"
        if launch and launch_role == "task-flow:checker":
            action = "baseline" if status(task)[1]["round"] == 0 else "check"
        if action == "implement":
            import models

            try:
                models.check_implementer_host(task)
            except models.ConfigError as exc:
                raise Refusal(str(exc)) from exc
        decide(task, action, home=home)
        return None
    except (Refusal, ValueError, OSError, KeyError, TypeError) as exc:
        return f"workflow gate: {exc}"


def hook_main() -> int:
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        reason = hook(payload)
        if (
            reason is None
            and isinstance(payload, dict)
            and payload.get("hook_event_name", "PreToolUse") != "UserPromptSubmit"
        ):
            # The one PreToolUse process also applies the role rules of guard.py.
            denial = role_denial(payload)
            reason = f"task-flow: {denial}" if denial else None
    except (ValueError, TypeError, OSError):
        reason = "workflow hook payload unavailable"
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "action",
        choices=(
            "initialize",
            "approval-request",
            "create-worktree",
            "create-branch",
            "finish-commit",
            "rebase",
            "transition",
            "approve",
            "grant",
            "close",
            "recover",
            "note",
            "fix",
            "replan",
            "implement",
            "prepare",
            "baseline",
            "check",
            "finish",
        ),
    )
    parser.add_argument("--task-dir", required=True, type=Path)
    parser.add_argument("--round", type=int)
    parser.add_argument("--to", choices=sorted(PHASES))
    parser.add_argument(
        "--source", choices=("user", "policy", "--auto"), default="policy"
    )
    parser.add_argument("--ceiling", type=int, default=0)
    parser.add_argument("--base")
    parser.add_argument("--worktree")
    parser.add_argument("--message")
    parser.add_argument("--request-file", type=Path)
    parser.add_argument("--signature", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--message-file", type=Path)
    parser.add_argument("--landed", help="close: the commit the base already contains")
    args = parser.parse_args(argv)
    try:
        if (args.landed is not None) != (args.action == "close"):
            raise Refusal("--landed goes with close, and close requires --landed")
        proof = None
        if args.request_file is not None or args.signature is not None:
            if (
                args.request_file is None
                or args.signature is None
                or args.action not in ("approve", "grant")
                or args.source != "user"
            ):
                raise Refusal(
                    "signed approval requires approve or grant, --source user, and both proof files"
                )
            proof = (args.request_file, args.signature)
        if args.action == "approval-request":
            result = authorization_request(
                args.task_dir,
                "grant" if args.ceiling else "approve",
                args.ceiling,
                session="",
                signed=True,
            )
            text = json.dumps(result, sort_keys=True) + "\n"
            if args.output is None:
                print(text, end="")
            else:
                with args.output.open("xb") as handle:
                    handle.write(text.encode("utf-8"))
                print(f"wrote approval request to {args.output}")
            return 0
        if args.output is not None:
            raise Refusal("--output is only valid for approval-request")
        if args.action == "initialize":
            initialize(args.task_dir, args.base or "")
            print("initialized unapproved task")
            return 0
        if args.action == "create-worktree":
            print(create_worktree(args.task_dir))
            return 0
        if args.action == "create-branch":
            print(create_branch(args.task_dir))
            return 0
        if args.action == "finish-commit":
            if args.message_file is None:
                raise Refusal("finish-commit requires --message-file")
            print(finish_commit(args.task_dir, args.message_file))
            return 0
        human = args.source == "user" and args.action == "recover"
        if human:
            human_confirmation(args.task_dir, args.action, args.ceiling)
        if args.action == "recover":
            recover(args.task_dir, human=human)
            inbox.resolve_quietly(
                args.task_dir.resolve().parent, args.task_dir.resolve().name, "recover"
            )
            print("recovered interrupted tail; retry the original operation")
            return 0
        result = decide(
            args.task_dir,
            args.action,
            number=args.round,
            target=args.to,
            source=args.source,
            ceiling=args.ceiling,
            worktree=args.worktree,
            message=args.message,
            base=args.base,
            signed_proof=proof,
            landed=args.landed,
        )
        print(json.dumps(result, sort_keys=True))
        return 0
    except (
        Refusal,
        policy.ConfigError,
        workflow_lock.Busy,
        OSError,
        subprocess.TimeoutExpired,
    ) as exc:
        print(f"phase gate refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(hook_main() if sys.argv[1:] == ["hook"] else main())
