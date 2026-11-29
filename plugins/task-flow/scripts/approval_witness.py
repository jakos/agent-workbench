# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Private, action-bound authorization evidence. Callers hold the task gate lock.

This is a hook/tool boundary for a private session, not an OS security boundary.
Witnesses live outside every repository, under the witness root
(`$TASK_FLOW_WITNESS_DIR`, else `~/.claude/task-flow/approval-witnesses`), in one directory per
repository named by the first 16 hex digits of the hash of its resolved root. The
entire witness root, including temporary, lock and consumed files, is reserved for
trusted user-prompt hooks.
"""

import hashlib
import json
import os
import re
import secrets
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = "approval-witness/1"
# Legacy in-repository directory name (`.work/.approval-witnesses/`). Nothing reads
# or writes it any more: pending witnesses live VALID_SECONDS, so it is ignored.
DIRECTORY = ".approval-witnesses"
ROOT_VARIABLE = "TASK_FLOW_WITNESS_DIR"
VALID_SECONDS = 300
ACTIONS = ("approve", "grant", "close")
COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class Refusal(ValueError):
    """Missing or unusable evidence never supplies authority."""


def repository(project: Path) -> str:
    return hashlib.sha256(os.path.normcase(str(project.resolve())).encode()).hexdigest()


def root() -> Path:
    """The witness root: an absolute `$TASK_FLOW_WITNESS_DIR`, else under the home.

    A relative value is ignored: hook and consumer run with different working
    directories and would otherwise disagree about the root.
    """
    configured = os.environ.get(ROOT_VARIABLE, "")
    if configured and Path(configured).is_absolute():
        return Path(os.path.abspath(configured))
    return Path(
        os.path.abspath(Path.home() / ".claude" / "task-flow" / "approval-witnesses")
    )


def location(task: Path, action: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", task.name) or action not in ACTIONS:
        raise Refusal("invalid witness task or action")
    project = task.parent.parent
    return root() / repository(project)[:16] / f"{task.name}-{action}.json"


def unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise Refusal("duplicate witness key")
        result[key] = value
    return result


@contextmanager
def locked(task: Path) -> Iterator[None]:
    """Keep the shared lock inode in protected storage, including after crashes."""
    directory = location(task, "approve").parent
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / f".lock-{task.name}").open("a+b") as handle:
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


def validate(value: object, *, now: datetime) -> dict:
    keys = {
        "schema",
        "repository",
        "task",
        "plan",
        "attempt",
        "action",
        "ceiling",
        "channel",
        "session",
        "issued",
        "nonce",
    }
    # A close witness also binds the full id of the commit that landed by hand.
    if isinstance(value, dict) and value.get("action") == "close":
        keys.add("commit")
    if not isinstance(value, dict) or set(value) != keys:
        raise Refusal("malformed authorization witness")
    if (
        value["schema"] != SCHEMA
        or not all(isinstance(value[k], str) for k in keys - {"ceiling", "session"})
        or not all(
            re.fullmatch(r"[a-f0-9]{64}", value[k])
            for k in (
                "repository",
                "plan",
                "attempt",
                "nonce",
            )
        )
        or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", value["task"])
        or value["action"] not in ACTIONS
        or type(value["ceiling"]) is not int
        or (
            value["ceiling"] < 1
            if value["action"] == "grant"
            else value["ceiling"] != 0
        )
        or value["action"] == "close"
        and not COMMIT.fullmatch(value["commit"])
        or value["channel"] != "user-prompt"
        or not isinstance(value["session"], str)
        or not value["session"].strip()
    ):
        raise Refusal("invalid authorization witness")
    try:
        stamp = datetime.fromisoformat(value["issued"])
        if stamp.utcoffset() is None or stamp.utcoffset().total_seconds() != 0:
            raise ValueError("not UTC")
        age = (now - stamp).total_seconds()
    except (ValueError, TypeError) as exc:
        raise Refusal("invalid witness UTC time") from exc
    if not 0 <= age <= VALID_SECONDS:
        raise Refusal(
            "authorization witness expired or future-dated; repeat the user command"
        )
    return value


def issue(
    task: Path,
    action: str,
    plan: str,
    attempt: str,
    ceiling: int,
    *,
    channel: str,
    session: str | None,
    commit: str | None = None,
    now: datetime | None = None,
) -> None:
    """Publish a fresh witness atomically while the caller holds the task lock."""
    instant = now if now is not None else datetime.now(UTC)
    bound = {"commit": commit} if action == "close" else {}
    value = validate(
        {
            **bound,
            "schema": SCHEMA,
            "repository": repository(task.parent.parent),
            "task": task.name,
            "plan": plan,
            "attempt": attempt,
            "action": action,
            "ceiling": ceiling,
            "channel": channel,
            "session": session,
            "issued": instant.isoformat(),
            "nonce": secrets.token_hex(32),
        },
        now=instant,
    )
    with locked(task):
        path = location(task, action)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".witness-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(value, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)


def consume(
    task: Path,
    action: str,
    plan: str,
    attempt: str,
    ceiling: int,
    *,
    commit: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Burn before audit/status publication. A failed operation needs fresh evidence."""
    path = location(task, action)
    try:
        with locked(task):
            value = validate(
                json.loads(path.read_bytes(), object_pairs_hook=unique_object),
                now=now if now is not None else datetime.now(UTC),
            )
            expected = {
                "repository": repository(task.parent.parent),
                "task": task.name,
                "action": action,
                "plan": plan,
                "attempt": attempt,
                "ceiling": ceiling,
            }
            if action == "close":
                expected["commit"] = commit
            if any(value[key] != wanted for key, wanted in expected.items()):
                raise Refusal(
                    "authorization witness does not match current task, plan, attempt, "
                    "action, ceiling or commit"
                )
            consumed = path.parent / ("consumed-" + value["nonce"] + ".json")
            if consumed.exists():
                raise Refusal("authorization witness already consumed")
            os.replace(path, consumed)
            return {
                "channel": value["channel"],
                "reference": hashlib.sha256(value["nonce"].encode()).hexdigest(),
            }
    except Refusal:
        raise
    except (OSError, UnicodeError, ValueError) as exc:
        raise Refusal(
            "authorization evidence unavailable; repeat the user command"
        ) from exc
