# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Decision inbox: park what only a human can decide, and keep working.

One Markdown file per open item, `.work/_inbox/<task>-<kind>.md`, with the fields
task, kind, when (first opened), updated, the exact command for the human to type,
a one-paragraph Why and an Evidence list of paths. Kinds: approve, grant, blocked,
retry, release, recover, merge, question.

Subcommands (run from the repository root, or pass `--root`):

- `add --task <id> --kind <kind> --why <text> --command <text> [--evidence <path>]...`:
  write the item. Adding an item that is already open updates it in place and keeps
  its first `when`.
- `list`: the open items, oldest first, each with its command; `inbox: empty` when
  there are none.
- `resolve --task <id> --kind <kind>`: move the open item to `.work/_inbox/resolved/`
  (prints `resolved` or `not open`). The gate calls this itself when the matching
  event lands (approval, grant, re-plan, retry, recovery, recorded merge).

The inbox only collects the commands in one place. It grants nothing: every
authority still needs its own typed command. Stdlib only, started by
`uv run --script`.
"""

import argparse
import os
import re
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

KINDS = (
    "approve",
    "grant",
    "blocked",
    "retry",
    "release",
    "recover",
    "merge",
    "question",
)
IDENTITY = re.compile(r"[a-z0-9][a-z0-9-]*")
FIELDS = ("task", "kind", "when", "updated", "command")


class InboxError(ValueError):
    """An inbox request was refused; nothing was written."""


def folder(work: Path) -> Path:
    return Path(work) / "_inbox"


def item_path(work: Path, task: str, kind: str) -> Path:
    if not IDENTITY.fullmatch(task or ""):
        raise InboxError(f"invalid task id {task!r}")
    if kind not in KINDS:
        raise InboxError(f"kind must be one of {', '.join(KINDS)}, got {kind!r}")
    return folder(work) / f"{task}-{kind}.md"


def one_line(value: str, what: str) -> str:
    value = " ".join((value or "").split())
    if not value:
        raise InboxError(f"{what} must not be empty")
    return value


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".inbox-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def parse(text: str) -> dict:
    """Read an item file back; unknown or missing fields raise InboxError."""
    item: dict = {"evidence": [], "why": ""}
    section = ""
    why: list[str] = []
    for line in text.splitlines():
        if line.startswith("## "):
            section = line[3:].strip().casefold()
            continue
        if section == "why":
            why.append(line)
        elif section == "evidence":
            if line.startswith("- "):
                item["evidence"].append(line[2:].strip())
        elif (match := re.fullmatch(r"- ([a-z]+): (.*)", line)) and match[1] in FIELDS:
            item[match[1]] = match[2].strip()
    item["why"] = " ".join(" ".join(why).split())
    if item.get("command", "").startswith("`") and item["command"].endswith("`"):
        item["command"] = item["command"][1:-1]
    missing = [field for field in FIELDS if not item.get(field)]
    if missing:
        raise InboxError(f"inbox item lacks {', '.join(missing)}")
    return item


def render(item: dict) -> str:
    lines = [
        f"# Inbox: {item['task']} — {item['kind']}",
        f"- task: {item['task']}",
        f"- kind: {item['kind']}",
        f"- when: {item['when']}",
        f"- updated: {item['updated']}",
        f"- command: `{item['command']}`",
        "",
        "## Why",
        item["why"],
        "",
        "## Evidence",
        *(f"- {path}" for path in item["evidence"]),
    ]
    if not item["evidence"]:
        lines.append("- none")
    return "\n".join(lines) + "\n"


def add(
    work: Path,
    task: str,
    kind: str,
    why: str,
    command: str,
    evidence: list[str] | tuple[str, ...] = (),
    *,
    now: datetime | None = None,
) -> Path:
    path = item_path(work, task, kind)
    stamp = (now or datetime.now(UTC)).isoformat(timespec="seconds")
    item = {
        "task": task,
        "kind": kind,
        "when": stamp,
        "updated": stamp,
        "why": one_line(why, "why"),
        "command": one_line(command, "command").strip("`"),
        "evidence": [one_line(e, "evidence path") for e in evidence if e.strip()],
    }
    if path.is_file():
        try:
            item["when"] = parse(path.read_text(encoding="utf-8"))["when"]
        except InboxError:
            pass  # A damaged item is rewritten whole; its first time is lost.
    write_atomic(path, render(item))
    return path


def open_items(work: Path) -> list[dict]:
    """Open items, oldest first; unreadable files are reported as damaged."""
    items = []
    base = folder(work)
    if not base.is_dir():
        return items
    for path in sorted(base.glob("*.md")):
        try:
            item = parse(path.read_text(encoding="utf-8"))
        except (InboxError, OSError, UnicodeError) as error:
            item = {
                "task": path.stem,
                "kind": "question",
                "when": "",
                "updated": "",
                "command": f"inspect {path.as_posix()}",
                "why": f"damaged inbox item: {error}",
                "evidence": [],
            }
        item["path"] = path
        items.append(item)
    return sorted(items, key=lambda item: (item["when"], item["path"].name))


def resolve(work: Path, task: str, kind: str, *, now: datetime | None = None) -> bool:
    """Move an open item to resolved/; False when nothing was open."""
    path = item_path(work, task, kind)
    if not path.is_file():
        return False
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    target = folder(work) / "resolved" / f"{task}-{kind}-{stamp}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(path, target)
    return True


def resolve_quietly(work: Path, task: str, *kinds: str) -> None:
    """Gate-side resolution: never let inbox bookkeeping refuse the gate event."""
    for kind in kinds:
        try:
            resolve(work, task, kind)
        except (InboxError, OSError):
            pass


def listing(work: Path) -> str:
    items = open_items(work)
    if not items:
        return "inbox: empty"
    lines = [f"inbox: {len(items)} open, oldest first"]
    for number, item in enumerate(items, 1):
        lines += [
            "",
            f"{number}. {item['task']} — {item['kind']} (since {item['when'] or 'unknown'})",
            f"   why: {item['why']}",
            f"   type: {item['command']}",
        ]
        if item["evidence"]:
            lines.append(f"   evidence: {', '.join(item['evidence'])}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd())
    sub = parser.add_subparsers(dest="command_name", required=True)
    add_parser = sub.add_parser("add")
    add_parser.add_argument("--task", required=True)
    add_parser.add_argument("--kind", required=True, choices=KINDS)
    add_parser.add_argument("--why", required=True)
    add_parser.add_argument("--command", required=True)
    add_parser.add_argument("--evidence", action="append", default=[])
    sub.add_parser("list")
    resolve_parser = sub.add_parser("resolve")
    resolve_parser.add_argument("--task", required=True)
    resolve_parser.add_argument("--kind", required=True, choices=KINDS)
    args = parser.parse_args(argv)
    work = args.root.resolve() / ".work"
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if args.command_name == "add":
            path = add(
                work, args.task, args.kind, args.why, args.command, args.evidence
            )
            print(f"inbox: {path.relative_to(work.parent).as_posix()}")
        elif args.command_name == "list":
            print(listing(work))
        else:
            print("resolved" if resolve(work, args.task, args.kind) else "not open")
    except (InboxError, OSError) as error:
        print(f"inbox.py: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
