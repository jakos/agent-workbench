# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Offline test for scripts/inbox.py: add, list, resolve and the duplicate update.

Run: uv run --script plugins/task-flow/tests/test_inbox.py
"""

import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import inbox

EARLY = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)
LATE = datetime(2026, 11, 2, 8, 0, tzinfo=UTC)


class InboxTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.work = self.root / ".work"

    def cli(self, *args):
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "inbox.py"),
                "--root",
                str(self.root),
                *args,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    def test_add_writes_one_file_with_every_field(self):
        path = inbox.add(
            self.work,
            "alpha",
            "approve",
            "The plan is rated medium,\nso policy asks a human.",
            "/task-flow:task-approve alpha",
            [".work/alpha/plan.md"],
            now=EARLY,
        )
        self.assertEqual(path, self.work / "_inbox" / "alpha-approve.md")
        item = inbox.parse(path.read_text(encoding="utf-8"))
        self.assertEqual(item["task"], "alpha")
        self.assertEqual(item["kind"], "approve")
        self.assertEqual(item["when"], EARLY.isoformat(timespec="seconds"))
        self.assertEqual(item["command"], "/task-flow:task-approve alpha")
        self.assertEqual(
            item["why"], "The plan is rated medium, so policy asks a human."
        )
        self.assertEqual(item["evidence"], [".work/alpha/plan.md"])

    def test_duplicate_add_updates_the_existing_item(self):
        inbox.add(
            self.work,
            "alpha",
            "grant",
            "first",
            "/task-flow:task-grant alpha 4",
            now=EARLY,
        )
        inbox.add(
            self.work,
            "alpha",
            "grant",
            "second",
            "/task-flow:task-grant alpha 5",
            now=LATE,
        )
        files = sorted((self.work / "_inbox").glob("*.md"))
        self.assertEqual([f.name for f in files], ["alpha-grant.md"])
        item = inbox.parse(files[0].read_text(encoding="utf-8"))
        self.assertEqual(item["why"], "second")
        self.assertEqual(item["command"], "/task-flow:task-grant alpha 5")
        self.assertEqual(item["when"], EARLY.isoformat(timespec="seconds"))
        self.assertEqual(item["updated"], LATE.isoformat(timespec="seconds"))

    def test_list_is_oldest_first_with_commands(self):
        inbox.add(
            self.work, "beta", "blocked", "late", "/task-flow:task-plan beta", now=LATE
        )
        inbox.add(
            self.work,
            "alpha",
            "grant",
            "early",
            "/task-flow:task-grant alpha 4",
            now=EARLY,
        )
        result = self.cli("list")
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], "inbox: 2 open, oldest first")
        self.assertLess(
            result.stdout.index("alpha — grant"), result.stdout.index("beta — blocked")
        )
        self.assertIn("   type: /task-flow:task-grant alpha 4", lines)
        self.assertIn("   type: /task-flow:task-plan beta", lines)

    def test_list_empty(self):
        self.assertEqual(self.cli("list").stdout.strip(), "inbox: empty")

    def test_resolve_moves_the_item_to_resolved(self):
        inbox.add(self.work, "alpha", "approve", "why", "/task-flow:task-approve alpha")
        result = self.cli("resolve", "--task", "alpha", "--kind", "approve")
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "resolved"))
        self.assertEqual(inbox.open_items(self.work), [])
        resolved = list((self.work / "_inbox" / "resolved").glob("alpha-approve-*.md"))
        self.assertEqual(len(resolved), 1)
        again = self.cli("resolve", "--task", "alpha", "--kind", "approve")
        self.assertEqual(again.stdout.strip(), "not open")

    def test_cli_add_and_refusals(self):
        added = self.cli(
            "add",
            "--task",
            "alpha",
            "--kind",
            "question",
            "--why",
            "which db?",
            "--command",
            "answer in .work/alpha/task.md",
            "--evidence",
            ".work/alpha/task.md",
        )
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertEqual(added.stdout.strip(), "inbox: .work/_inbox/alpha-question.md")
        bad_task = self.cli(
            "add",
            "--task",
            "../x",
            "--kind",
            "question",
            "--why",
            "w",
            "--command",
            "c",
        )
        self.assertEqual(bad_task.returncode, 2)
        self.assertIn("invalid task id", bad_task.stderr)
        empty = self.cli(
            "add",
            "--task",
            "alpha",
            "--kind",
            "question",
            "--why",
            " ",
            "--command",
            "c",
        )
        self.assertEqual(empty.returncode, 2)
        bad_kind = self.cli("resolve", "--task", "alpha", "--kind", "nope")
        self.assertEqual(bad_kind.returncode, 2)

    def test_damaged_item_is_listed_not_hidden(self):
        folder = self.work / "_inbox"
        folder.mkdir(parents=True)
        (folder / "alpha-approve.md").write_text("garbage\n", encoding="utf-8")
        items = inbox.open_items(self.work)
        self.assertEqual(len(items), 1)
        self.assertIn("damaged inbox item", items[0]["why"])

    def test_resolve_quietly_never_raises(self):
        inbox.resolve_quietly(self.work, "../bad", "approve")
        inbox.resolve_quietly(self.work, "alpha", "approve", "blocked")


if __name__ == "__main__":
    unittest.main()
