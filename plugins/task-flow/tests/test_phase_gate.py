# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Offline workflow gates: temporary task artifacts, no models or real sessions."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import approval_witness as witness
import codex_hook
import codex_host
import epics
import models
import phase_gate as gate
import workflow_lock

PLAN = """# Plan: Test
## Goal
Exercise gates.
## Context
Temporary fixtures.
## Profiles
python: src/a.py
## Steps
1. Change src/a.py (python).
## Acceptance criteria
AC1: Behaviour works. Verify: test_a
## Verification commands
```
python -V
```
## Project rules
None.
## Out of scope
Other changes.
## Risks / open questions
plan-risk: low
"""

# Documented payload shapes, not recordings of runtime firing.
MAIN_LAUNCH = {
    "hook_event_name": "PreToolUse",
    "tool_name": "Agent",
    "tool_input": {
        "subagent_type": "task-flow:implementer",
        "description": "Implement",
        "prompt": "",
    },
    "session_id": "fixture-session",
}
PROMPT = {
    "hook_event_name": "UserPromptSubmit",
    "session_id": "fixture-session",
    "prompt": "/task-flow:task-run t1",
}

# A changed attempt identity is refused by authorization or, once the log has
# decisions, earlier as a header that differs from the gate log.
IDENTITY_CHANGED = "authorization|attempt not in the log"

UNRELATED_SCRIPT_COMMANDS = (
    "uv run --script plugins/task-flow/tests/test_gates.py",
    "uv run --script plugins/task-flow/tests/test_implement.py",
    "uv run --script plugins/task-flow/tests/test_task_record.py",
    "uv run --script plugins/task-flow/tests/test_prune_task.py",
    "cat plugins/task-flow/scripts/implement.py",
    "git log -- gates.py",
    "echo plugins/task-flow/scripts/task_record.py render",
)


class GateFixture(unittest.TestCase):
    real_branch_check = False

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = self.root / "project"
        self.home = self.root / "home"
        self.home.mkdir()
        environment = patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "USERPROFILE": str(self.home),
                "TASK_FLOW_WITNESS_DIR": str(self.root / "witnesses"),
            },
        )
        environment.start()
        self.addCleanup(environment.stop)
        if not self.real_branch_check:
            # Most fixtures are not Git repositories; InPlaceBranchTest covers the check.
            branch = patch.object(gate, "require_in_place_branch")
            branch.start()
            self.addCleanup(branch.stop)
        self.task = self.project / ".work" / "t1"
        self.task.mkdir(parents=True)
        self.config = self.project / ".claude" / "task-flow.policy.toml"
        self.config.parent.mkdir()
        self.config.write_text('preset = "supervised"\n', encoding="utf-8")
        self.write("plan.md", PLAN)
        self.set_state("planned", 0)

    def write(self, name: str, text: str) -> None:
        (self.task / name).write_text(text, encoding="utf-8", newline="\n")

    def set_state(self, phase: str, number: int, *, logged: bool = True) -> None:
        """Write a status header; once a gate log exists, log a matching decision.

        The fixture shortcut stands for the transitions a real run would record, so
        the transition-time tamper check sees a consistent header. `logged=False`
        writes a hand edit the log does not know about.
        """
        approval = "yes (user, 2025-12-14)"
        path = self.task / "status.md"
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.startswith("- plan-approved: "):
                    approval = line.removeprefix("- plan-approved: ")
        self.write(
            "status.md",
            f"""# Status: t1
- phase: {phase}
- round: {number}
- base: main
- branch: task/t1
- worktree: none
- plan-approved: {approval}
- last-verdict: none
## History
- created
## Log
fixture text that must survive
""",
        )
        if logged and (self.task / "gates.jsonl").exists():
            text, fields = gate.status(self.task)
            entries = gate.log_entries(self.task)
            gate.append(
                self.task,
                {
                    "schema": gate.SCHEMA,
                    "task": "t1",
                    "run": None,
                    "time": datetime.now(UTC).isoformat(),
                    "action": "transition",
                    "before": {"phase": phase, "round": number},
                    "after": {"phase": phase, "round": number},
                    "allowed": True,
                    "reason": "fixture shortcut",
                    "policy": gate.digest(b""),
                    "source": "policy",
                    "plan": gate.digest((self.task / "plan.md").read_bytes()),
                    "attempt": gate.resolved_attempt(text, fields, self.task, entries),
                    "ceiling": 0,
                },
            )

    def call(self, action: str, **kwargs: object) -> dict:
        return gate.decide(self.task, action, home=self.home, **kwargs)

    def approve(self) -> None:
        self.user_action("approve")

    def user_action(self, action: str, ceiling: int = 0) -> dict:
        gate.authorization_request(
            self.task,
            action,
            ceiling,
            session="fixture-session",
            home=self.home,
        )
        return self.call(action, source="user", ceiling=ceiling)

    def evidence(
        self, number: int, result: str = "PASS", detail: str = "ERROR: test_one"
    ) -> None:
        failure = (
            "none" if result == "PASS" else f"### 1. `python -V`\n```\n{detail}\n```"
        )
        code = "0" if result == "PASS" else "1"
        self.write(
            f"checks-{number}.md",
            f"# Checks: round {number}\n| # | Command | Result | Exit | Duration |\n| --- | --- | --- | --- | --- |\n| 1 | `python -V` | {result} | {code} | 1s |\n## Failures\n{failure}\n## Not run\nnone\n",
        )

    def review(
        self,
        number: int,
        verdict: str = "APPROVED",
        failed_ac: bool = False,
        prior: str = "none",
    ) -> None:
        result = "FAIL" if failed_ac else "PASS"
        fixes = "none" if verdict == "APPROVED" else "1. Fix behaviour."
        self.write(
            f"review-{number}.md",
            f"""# Review: round {number}
## Acceptance criteria
| AC | Result | Evidence |
| --- | --- | --- |
| AC1 | {result} | test_a |
## Pre-existing failures
{prior}
## Findings
none
## Scope
none
## Verdict: {verdict}
## Fix list
{fixes}
""",
        )

    def start(self) -> None:
        self.approve()
        self.call("transition", target="baseline")
        self.evidence(0)
        self.call("transition", target="implementing", number=1)


class WitnessStorageTest(GateFixture):
    def test_strict_storage_and_single_use(self) -> None:
        now = datetime(2026, 1, 1, tzinfo=UTC)
        token = gate.digest(PLAN.encode())
        identity = gate.attempt(*gate.status(self.task), self.task)
        witness.issue(
            self.task,
            "approve",
            token,
            identity,
            0,
            channel="user-prompt",
            session="session",
            now=now,
        )
        path = witness.location(self.task, "approve")
        original = path.read_bytes()
        value = json.loads(original)
        for delta in (-1, 301):
            with self.subTest(delta=delta), self.assertRaises(witness.Refusal):
                witness.consume(
                    self.task,
                    "approve",
                    token,
                    identity,
                    0,
                    now=now + timedelta(seconds=delta),
                )
            self.assertEqual(path.read_bytes(), original)
        for key, changed in (
            ("repository", "0" * 64),
            ("task", "other"),
            ("plan", "0" * 64),
            ("attempt", "0" * 64),
            ("action", "grant"),
            ("ceiling", 4),
            ("session", None),
            ("session", ""),
            ("session", "   "),
            ("nonce", "bad"),
            ("extra", "field"),
        ):
            with self.subTest(key=key), self.assertRaises(witness.Refusal):
                path.write_text(json.dumps({**value, key: changed}), encoding="utf-8")
                witness.consume(self.task, "approve", token, identity, 0, now=now)
        path.write_bytes(original)
        reference = witness.consume(self.task, "approve", token, identity, 0, now=now)
        self.assertEqual(reference["channel"], "user-prompt")
        self.assertNotIn(value["nonce"], json.dumps(reference))
        with self.assertRaises(witness.Refusal):
            witness.consume(self.task, "approve", token, identity, 0, now=now)
        path.write_bytes(original)
        with self.assertRaisesRegex(witness.Refusal, "already consumed"):
            witness.consume(self.task, "approve", token, identity, 0, now=now)

    def test_interrupted_storage_does_not_publish(self) -> None:
        with (
            patch.object(witness.os, "replace", side_effect=OSError("interrupted")),
            self.assertRaises(OSError),
        ):
            witness.issue(
                self.task,
                "approve",
                "0" * 64,
                "1" * 64,
                0,
                channel="user-prompt",
                session="fixture-session",
            )
        self.assertFalse(witness.location(self.task, "approve").exists())
        self.assertEqual(
            list(witness.location(self.task, "approve").parent.glob(".witness-*")), []
        )

    def test_malformed_and_duplicate_storage_refuses(self) -> None:
        now = datetime(2026, 1, 1, tzinfo=UTC)
        witness.issue(
            self.task,
            "approve",
            "0" * 64,
            "1" * 64,
            0,
            channel="user-prompt",
            session="fixture-session",
            now=now,
        )
        path = witness.location(self.task, "approve")
        original = path.read_text(encoding="utf-8").strip()
        for raw in (
            "{",
            "[]",
            original[:-1] + ', "ceiling": 0}',
            original.replace('"user-prompt"', '"unknown"'),
        ):
            path.write_text(raw, encoding="utf-8")
            with self.subTest(raw=raw), self.assertRaises(witness.Refusal):
                witness.consume(self.task, "approve", "0" * 64, "1" * 64, 0, now=now)

    def test_storage_lock_is_reserved_and_prevents_concurrent_consumption(self) -> None:
        witness.issue(
            self.task,
            "approve",
            "0" * 64,
            "1" * 64,
            0,
            channel="user-prompt",
            session="fixture-session",
        )
        with witness.locked(self.task), self.assertRaises(witness.Refusal):
            witness.consume(self.task, "approve", "0" * 64, "1" * 64, 0)
        self.assertTrue(
            (witness.location(self.task, "approve").parent / ".lock-t1").is_file()
        )
        witness.consume(self.task, "approve", "0" * 64, "1" * 64, 0)


class WitnessGateTest(GateFixture):
    def prompt(self, command: str, **changes: object) -> str | None:
        return gate.hook(
            {**PROMPT, "cwd": str(self.project), "prompt": command, **changes},
            home=self.home,
        )

    def test_prompt_approval_grant_action_ceiling_and_replay(self) -> None:
        self.assertIsNone(self.prompt("/task-flow:task-approve t1"))
        with self.assertRaises(gate.Refusal):
            self.call("grant", source="user", ceiling=4)
        approved = self.call("approve", source="user")
        self.assertEqual(approved["authorization"]["channel"], "user-prompt")
        self.assertTrue(
            gate.status(self.task)[1]["plan-approved"].startswith("yes (user,")
        )
        with self.assertRaises(gate.Refusal):
            self.call("approve", source="user")
        self.assertIsNone(self.prompt("/task-flow:task-grant t1 4"))
        with self.assertRaises(gate.Refusal):
            self.call("approve", source="user")
        with self.assertRaises(gate.Refusal):
            self.call("grant", source="user", ceiling=5)
        granted = self.call("grant", source="user", ceiling=4)
        self.assertEqual(granted["authorization"]["channel"], "user-prompt")
        stored = list(witness.location(self.task, "grant").parent.glob("consumed-*"))
        audit = (self.task / "gates.jsonl").read_text(encoding="utf-8")
        for path in stored:
            self.assertNotIn(json.loads(path.read_bytes())["nonce"], audit)
        self.assertNotIn("/task-flow:", audit)

    def test_unrecognized_and_non_user_prompts_never_issue(self) -> None:
        for command in (
            "approve t1",
            "please /task-flow:task-approve t1",
            "`/task-flow:task-approve t1`",
            "/task-flow:task-approve t1 t2",
            "/task-flow:task-grant t1",
            "/task-flow:task-approve t1 4",
            "/task-flow:task-grant t1 0",
            "/task-flow:task-grant t1 -1",
            "/task-flow:task-grant t1 4 extra",
            " /task-flow:task-approve t1",
        ):
            with self.subTest(command=command):
                self.prompt(command)
                self.assertFalse(witness.location(self.task, "approve").exists())
                self.assertFalse(witness.location(self.task, "grant").exists())
        for changes in (
            {"session_id": ""},
            {"session_id": None},
            {"agent_type": "task-flow:implementer"},
            {"tool_name": "Skill"},
            {"tool_input": {"skill": "task-flow:task-approve"}},
        ):
            with self.subTest(changes=changes):
                self.assertIsNotNone(
                    self.prompt("/task-flow:task-approve t1", **changes)
                )
                self.assertFalse(witness.location(self.task, "approve").exists())
        self.assertIsNotNone(self.prompt("/task-flow:task-approve absent"))
        self.write("plan.md", "invalid plan")
        self.assertIsNotNone(self.prompt("/task-flow:task-approve t1"))

    def test_shortcut_changed_plan_attempt_and_expiry_refuse(self) -> None:
        for action, ceiling in (("approve", 0), ("grant", 4)):
            with self.subTest(action=action), self.assertRaises(gate.Refusal):
                self.call(action, source="user", ceiling=ceiling)
        self.prompt("/task-flow:task-approve t1")
        self.write("plan.md", PLAN.replace("Exercise gates.", "Changed scope."))
        with self.assertRaises(gate.Refusal):
            self.call("approve", source="user")
        self.write("plan.md", PLAN)
        self.prompt("/task-flow:task-approve t1")
        text, _ = gate.status(self.task)
        self.write("status.md", text.replace("base: main", "base: other"))
        with self.assertRaises(gate.Refusal):
            self.call("approve", source="user")
        self.write("status.md", text)
        for age in (-1, 301):
            self.prompt("/task-flow:task-approve t1")
            path = witness.location(self.task, "approve")
            data = json.loads(path.read_bytes())
            data["issued"] = (datetime.now(UTC) - timedelta(seconds=age)).isoformat()
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.subTest(age=age), self.assertRaises(gate.Refusal):
                self.call("approve", source="user")

    def test_concurrent_consumers_only_one_authorizes(self) -> None:
        self.prompt("/task-flow:task-approve t1")

        def consume(_: int) -> bool:
            try:
                self.call("approve", source="user")
                return True
            except gate.Refusal:
                return False

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(consume, range(12))), 1)
        self.assertEqual(sum(e["allowed"] for e in gate.log_entries(self.task)), 1)
        # Independent processes exercise the persistent OS lock and atomic burn,
        # beyond the same-process contention above.
        self.prompt("/task-flow:task-approve t1")
        consumers = [
            subprocess.Popen(
                [
                    sys.executable,
                    str(Path(gate.__file__)),
                    "approve",
                    "--source",
                    "user",
                    "--task-dir",
                    str(self.task),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self.project,
            )
            for _ in range(4)
        ]
        try:
            for consumer in consumers:
                consumer.communicate(timeout=30)
            self.assertEqual(sum(p.returncode == 0 for p in consumers), 1)
            self.assertTrue(all(p.returncode in (0, 2) for p in consumers))
            self.assertEqual(sum(e["allowed"] for e in gate.log_entries(self.task)), 2)
        finally:
            for consumer in consumers:
                if consumer.poll() is None:
                    consumer.kill()
                consumer.communicate()

    def test_persistence_failures_burn_evidence_and_preserve_status(self) -> None:
        before = (self.task / "status.md").read_bytes()
        for operation in ("append", "publish"):
            self.prompt("/task-flow:task-approve t1")
            with (
                patch.object(gate, operation, side_effect=OSError("interrupted")),
                self.assertRaises(gate.Refusal),
            ):
                self.call("approve", source="user")
            self.assertEqual((self.task / "status.md").read_bytes(), before)
            with self.assertRaises(gate.Refusal):
                self.call("approve", source="user")
        self.prompt("/task-flow:task-approve t1")
        with (
            patch.object(witness.os, "replace", side_effect=OSError("disk full")),
            self.assertRaises(gate.Refusal),
        ):
            self.call("approve", source="user")
        self.assertFalse(gate.log_entries(self.task)[-1]["allowed"])
        self.assertEqual((self.task / "status.md").read_bytes(), before)
        self.prompt("/task-flow:task-approve t1")
        self.call("approve", source="user")

    def test_interrupted_audit_requires_recovery_and_fresh_authorization(self) -> None:
        self.prompt("/task-flow:task-approve t1")
        before = (self.task / "status.md").read_bytes()

        def interrupted(task: Path, event: dict) -> None:
            with (task / "gates.jsonl").open("ab") as handle:
                handle.write(json.dumps(event).encode()[:40])
            raise OSError("interrupted audit append")

        with (
            patch.object(gate, "append", side_effect=interrupted),
            self.assertRaises(gate.Refusal),
        ):
            self.call("approve", source="user")
        self.assertEqual((self.task / "status.md").read_bytes(), before)
        self.assertFalse(witness.location(self.task, "approve").exists())
        self.assertIsNotNone(self.prompt("/task-flow:task-approve t1"))
        gate.recover(self.task, human=True)
        with self.assertRaises(gate.Refusal):
            self.call("approve", source="user")
        self.prompt("/task-flow:task-approve t1")
        self.call("approve", source="user")

    def test_issuance_failure_and_invalid_phase_never_authorize(self) -> None:
        with patch.object(witness, "issue", side_effect=OSError("disk full")):
            self.assertIsNotNone(self.prompt("/task-flow:task-approve t1"))
        with self.assertRaises(gate.Refusal):
            self.call("approve", source="user")
        self.set_state("implementing", 1)
        self.assertIsNotNone(self.prompt("/task-flow:task-approve t1"))
        self.assertFalse(witness.location(self.task, "approve").exists())
        self.assertIsNotNone(self.prompt("/task-flow:task-grant t1 3"))
        self.set_state("planned", 0)
        self.write(
            "plan.md", PLAN.replace("plan-risk: low", "BLOCKED: yes\nUnresolved.")
        )
        for command in ("/task-flow:task-approve t1", "/task-flow:task-grant t1 4"):
            self.assertIsNotNone(self.prompt(command))
        self.assertFalse(witness.location(self.task, "approve").exists())
        self.assertFalse(witness.location(self.task, "grant").exists())

    def test_tools_allow_consumers_and_deny_issuance_without_policy(self) -> None:
        self.config.unlink()
        self.assertIsNone(self.prompt("/task-flow:task-approve t1"))
        self.assertFalse(witness.location(self.task, "approve").exists())
        for tool in ("Bash", "PowerShell"):
            payload = {"cwd": str(self.project), "tool_name": tool}
            for action in ("approve", "grant"):
                command = f"python plugins/task-flow/scripts/phase_gate.py {action} --source user --task-dir {self.task}"
                self.assertIsNone(
                    gate.hook(
                        {**payload, "tool_input": {"command": command}}, home=self.home
                    )
                )
            for command in (
                "python phase_gate.py hook",
                'python "phase_gate.py" "hook"',
                "py 'phase_gate.py' 'hook'",
                'python phase_gate.py h"oo"k',
                'python -m "phase_gate" "hook"',
            ):
                self.assertIsNotNone(
                    gate.hook(
                        {**payload, "tool_input": {"command": command}}, home=self.home
                    )
                )
        self.assertFalse(witness.location(self.task, "approve").exists())
        self.assertFalse(witness.location(self.task, "grant").exists())

    def test_relative_witness_mutations_refuse_without_policy(self) -> None:
        self.config.unlink()
        (self.project / ".git").mkdir()
        reserved = witness.location(self.task, "approve").parent
        reserved.mkdir(parents=True)
        for agent in (None, "task-flow:implementer", "task-flow:reviewer"):
            payload = {"cwd": str(reserved), "agent_type": agent}
            for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
                key = "notebook_path" if tool == "NotebookEdit" else "file_path"
                with self.subTest(agent=agent, tool=tool):
                    self.assertIsNotNone(
                        gate.hook(
                            {
                                **payload,
                                "tool_name": tool,
                                "tool_input": {key: "t1-approve.json"},
                            },
                            home=self.home,
                        )
                    )
            for tool in ("Bash", "PowerShell"):
                for command in (
                    "echo forged > t1-approve.json",
                    "Remove-Item t1-approve.json",
                ):
                    with self.subTest(agent=agent, tool=tool, command=command):
                        self.assertIsNotNone(
                            gate.hook(
                                {
                                    **payload,
                                    "tool_name": tool,
                                    "tool_input": {"command": command},
                                },
                                home=self.home,
                            )
                        )

    def test_removed_terminal_options_refuse_without_issuance(self) -> None:
        audit = self.task / "gates.jsonl"
        audit.write_bytes(b"")
        before = ((self.task / "status.md").read_bytes(), audit.read_bytes())
        for action, ceiling in (("approve", 0), ("grant", 4)):
            argv = [
                action,
                "--task-dir",
                str(self.task),
                "--source",
                "user",
                "--ceiling",
                str(ceiling),
            ]
            for length in range(1, len("terminal") + 1):
                option = "--" + "terminal"[:length]
                with (
                    self.subTest(action=action, option=option),
                    patch.object(gate, "human_confirmation") as confirm,
                    patch.object(gate, "authorization_request") as issue,
                    patch("builtins.input") as challenge,
                    patch.object(gate.sys, "stderr"),
                    self.assertRaises(SystemExit) as error,
                ):
                    gate.main([*argv, option])
                self.assertEqual(error.exception.code, 2)
                confirm.assert_not_called()
                issue.assert_not_called()
                challenge.assert_not_called()
            # Execute both real entry points from an isolated project. -Bm combines
            # the interpreter flags that bypassed the former text matcher.
            for invocation in ([str(Path(gate.__file__))], ["-Bm", "phase_gate"]):
                with self.subTest(action=action, invocation=invocation):
                    result = subprocess.run(
                        [sys.executable, *invocation, *argv, "--terminal"],
                        input="forged confirmation\n",
                        text=True,
                        capture_output=True,
                        cwd=self.project,
                        env={
                            **os.environ,
                            "PYTHONPATH": str(Path(gate.__file__).parent),
                        },
                        check=False,
                    )
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("unrecognized arguments: --terminal", result.stderr)
                    self.assertEqual(result.stdout, "")
            self.assertFalse(witness.location(self.task, action).exists())
        self.assertFalse(witness.location(self.task, "approve").parent.exists())
        self.assertEqual(
            ((self.task / "status.md").read_bytes(), audit.read_bytes()), before
        )

    def test_bare_consumers_require_prompt_evidence(self) -> None:
        for action, ceiling in (("approve", 0), ("grant", 4)):
            argv = [
                action,
                "--task-dir",
                str(self.task),
                "--source",
                "user",
                "--ceiling",
                str(ceiling),
            ]
            before = (self.task / "status.md").read_bytes()
            for interactive in (False, True):
                with (
                    self.subTest(action=action, interactive=interactive),
                    patch.object(gate.sys.stdin, "isatty", return_value=interactive),
                    patch.object(gate.sys.stdout, "isatty", return_value=interactive),
                    patch.object(gate, "human_confirmation") as confirm,
                    patch.object(gate, "authorization_request") as issue,
                    patch("builtins.input") as challenge,
                    patch.object(gate.sys, "stderr"),
                ):
                    self.assertEqual(gate.main(argv), 2)
                    confirm.assert_not_called()
                    issue.assert_not_called()
                    challenge.assert_not_called()
                self.assertEqual((self.task / "status.md").read_bytes(), before)
                self.assertFalse(witness.location(self.task, action).exists())
            command = f"/task-flow:task-{action} t1" + (
                f" {ceiling}" if ceiling else ""
            )
            self.assertIsNone(self.prompt(command))
            with patch.object(gate.sys, "stdout"):
                self.assertEqual(gate.main(argv), 0)
            self.assertEqual(
                gate.log_entries(self.task)[-1]["authorization"]["channel"],
                "user-prompt",
            )

    def test_terminal_witnesses_refuse_but_audit_remains_readable(self) -> None:
        token = gate.digest(PLAN.encode())
        identity = gate.attempt(*gate.status(self.task), self.task)
        before = (self.task / "status.md").read_bytes()
        for action, ceiling in (("approve", 0), ("grant", 4)):
            for session in (None, "session"):
                with (
                    self.subTest(action=action, session=session),
                    self.assertRaises(witness.Refusal),
                ):
                    witness.issue(
                        self.task,
                        action,
                        token,
                        identity,
                        ceiling,
                        channel="terminal",
                        session=session,
                    )
                self.assertFalse(witness.location(self.task, action).exists())
            for session in (None, "", "   "):
                with self.subTest(session=session), self.assertRaises(witness.Refusal):
                    witness.issue(
                        self.task,
                        action,
                        token,
                        identity,
                        ceiling,
                        channel="user-prompt",
                        session=session,
                    )
            self.assertIsNone(
                self.prompt(
                    f"/task-flow:task-{action} t1" + (f" {ceiling}" if ceiling else "")
                )
            )
            path = witness.location(self.task, action)
            value = json.loads(path.read_bytes())
            value.update(channel="terminal", session=None)
            path.write_text(json.dumps(value), encoding="utf-8")
            legacy_bytes = path.read_bytes()
            with self.assertRaises(gate.Refusal):
                self.call(action, source="user", ceiling=ceiling)
            self.assertEqual(path.read_bytes(), legacy_bytes)
            self.assertEqual((self.task / "status.md").read_bytes(), before)
        self.approve()
        entries = gate.log_entries(self.task)
        entries[-1]["authorization"]["channel"] = "terminal"
        audit = self.task / "gates.jsonl"
        audit.write_text(
            "".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8"
        )
        historical = audit.read_bytes()
        self.assertEqual(gate.log_entries(self.task), entries)
        self.assertEqual(audit.read_bytes(), historical)
        self.call("transition", target="baseline")
        self.assertTrue(audit.read_bytes().startswith(historical))

    def test_recovery_cli_requires_interactive_confirmation_without_issuance(
        self,
    ) -> None:
        audit = self.task / "gates.jsonl"
        audit.write_bytes(b"")
        original = audit.read_bytes()
        before = (self.task / "status.md").read_bytes()
        argv = ["recover", "--source", "user", "--task-dir", str(self.task)]
        token = gate.digest(PLAN.encode())
        identity = gate.attempt(*gate.status(self.task), self.task)
        for stdin, stdout, answer in (
            (False, True, ""),
            (True, False, ""),
            (True, True, "yes"),
            (True, True, f"recover t1 {token} {identity} 0"),
        ):
            accepted = stdin and stdout and answer.startswith("recover ")
            with (
                self.subTest(stdin=stdin, stdout=stdout, answer=answer),
                patch.object(gate.sys.stdin, "isatty", return_value=stdin),
                patch.object(gate.sys.stdout, "isatty", return_value=stdout),
                patch("builtins.input", return_value=answer),
                patch("builtins.print"),
                patch.object(gate, "authorization_request") as issue,
                patch.object(gate, "recover") as recovery,
            ):
                self.assertEqual(gate.main(argv), 0 if accepted else 2)
                issue.assert_not_called()
            self.assertEqual((self.task / "status.md").read_bytes(), before)
            self.assertFalse(witness.location(self.task, "approve").exists())
            self.assertFalse(witness.location(self.task, "grant").exists())
            if not accepted:
                self.assertEqual(audit.read_bytes(), original)
            self.assertEqual(recovery.called, accepted)
        self.assertFalse(witness.location(self.task, "approve").parent.exists())
        self.assertIn(
            "audit recovery",
            gate.hook(
                {
                    "cwd": str(self.project),
                    "tool_name": "Bash",
                    "tool_input": {
                        "command": f"python phase_gate.py recover --source user --task-dir {self.task}"
                    },
                },
                home=self.home,
            )
            or "",
        )

    def test_audit_reference_strictness_and_legacy_readability(self) -> None:
        self.approve()
        event = gate.log_entries(self.task)[0]
        legacy = {k: v for k, v in event.items() if k != "authorization"}
        self.assertEqual(
            gate.parse_log((json.dumps(legacy) + "\n").encode(), "t1"), [legacy]
        )
        for changed in (
            {"channel": "fake", "reference": "0" * 64},
            {"channel": "terminal", "reference": "raw nonce"},
            {},
        ):
            with self.subTest(changed=changed), self.assertRaises(gate.Refusal):
                gate.parse_log(
                    (json.dumps({**event, "authorization": changed}) + "\n").encode(),
                    "t1",
                )
        with self.assertRaisesRegex(gate.Refusal, "authorization reference"):
            gate.parse_log(((json.dumps(event) + "\n") * 2).encode(), "t1")


class PhaseGateTest(GateFixture):
    def test_codex_resume_detects_changed_host_or_profile(self) -> None:
        self.start()
        profiles = {"worker": {"model": "example", "fallback": []}}
        with patch.dict(os.environ, {"TASK_FLOW_HOST": "codex"}):
            models.bind_implementer_host(self.task, "worker", profiles)
            models.bind_implementer_host(self.task, "worker", profiles)
            pin = self.task / ".implementer-host.json"
            original = pin.read_bytes()
            # Mid-round (the round's implementer has started): still refused.
            (self.task / "impl-1.progress.jsonl").write_text("{}\n", encoding="utf-8")
            profiles["worker"]["model"] = "changed"
            with self.assertRaisesRegex(
                models.ConfigError, "during an implementer round"
            ):
                models.bind_implementer_host(self.task, "worker", profiles)
            self.assertEqual(pin.read_bytes(), original)
            # A retry of the round after implement.py exited (metrics written).
            (self.task / "impl-1.progress.jsonl").unlink()
            (self.task / "impl-1.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(
                models.ConfigError, "during an implementer round"
            ):
                models.bind_implementer_host(self.task, "worker", profiles)
            (self.task / "impl-1.json").unlink()
            (self.task / "impl-1.progress.jsonl").write_text("{}\n", encoding="utf-8")
            # At the round boundary: re-pinned, with the change recorded in History.
            (self.task / "impl-1.progress.jsonl").unlink()
            models.bind_implementer_host(self.task, "worker", profiles)
            self.assertNotEqual(pin.read_bytes(), original)
            status = (self.task / "status.md").read_text(encoding="utf-8")
            history = status.split("## History", 1)[1].split("## Log", 1)[0]
            self.assertEqual(history.count(models.REPIN_EVENT), 1)
            self.assertIn(models.REPIN_REASON, history)
            models.bind_implementer_host(self.task, "worker", profiles)
            status = (self.task / "status.md").read_text(encoding="utf-8")
            self.assertEqual(status.count(models.REPIN_EVENT), 1)
            # A plan change is never re-pinned.
            self.write("plan.md", PLAN.replace("Exercise gates.", "Changed goal."))
            with self.assertRaisesRegex(models.ConfigError, "plan or host changed"):
                models.bind_implementer_host(self.task, "worker", profiles)
        with (
            patch.dict(os.environ, {"TASK_FLOW_HOST": "claude"}),
            self.assertRaisesRegex(models.ConfigError, "pinned to another host"),
        ):
            models.check_implementer_host(self.task)

    def test_task_operation_blocks_other_process_and_releases_on_exit(self) -> None:
        other = self.task.with_name("t2")
        other.mkdir()
        code = (
            "from pathlib import Path; import sys; "
            "sys.path.insert(0, sys.argv[1]); import workflow_lock; "
            "manager = workflow_lock.task_operation(Path(sys.argv[2])); "
            "manager.__enter__(); print('locked', flush=True); sys.stdin.read()"
        )
        with subprocess.Popen(
            [
                sys.executable,
                "-c",
                code,
                str(Path(gate.__file__).parent),
                str(self.task),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        ) as process:
            try:
                self.assertEqual(process.stdout.readline().strip(), "locked")
                with self.assertRaisesRegex(
                    gate.Refusal, "another Task Flow operation"
                ):
                    self.call("approve")
                with workflow_lock.task_operation(other):
                    self.assertFalse((self.task / "gates.jsonl").exists())
            finally:
                process.kill()
                process.wait(timeout=10)
        # Windows frees a killed process's locks shortly after it exits, not at once.
        deadline = time.monotonic() + 10
        while True:
            try:
                with workflow_lock.task_operation(self.task):
                    break
            except workflow_lock.Busy:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        self.approve()

    def test_codex_hook_and_shallow_launch_require_fresh_matching_ticket(self) -> None:
        (self.project / ".git").mkdir()
        payload = {
            "cwd": str(self.project),
            "hook_event_name": "PreToolUse",
            "tool_name": "apply_patch",
            "tool_input": {
                "command": "*** Begin Patch\n*** Update File: .work/t1/status.md\n*** End Patch"
            },
        }
        with self.assertRaisesRegex(ValueError, "protected Task Flow state"):
            codex_hook.decision(payload)
        command = (
            f'uv run --quiet --script "{codex_hook.HOST}" models.py roles --project .'
        )
        payload.update(tool_name="Bash", tool_input={"command": command})
        result = codex_hook.decision(payload)
        updated = result["updatedInput"]["command"]
        token = updated.rsplit(" ", 1)[1]
        args = ["models.py", "roles", "--project", "."]
        self.assertEqual(codex_host.main(args), 2)
        codex_host.consume(self.project, args, token)
        with self.assertRaises(FileNotFoundError):
            codex_host.consume(self.project, args, token)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "OpenSSH is unavailable")
    def test_signed_operator_approval_and_grant(self) -> None:
        key = self.root / "approval-key"
        signers = self.root / "allowed_signers"
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
            check=True,
        )
        signers.write_text(
            "task-flow-operator " + key.with_suffix(".pub").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(self.project),
                "config",
                "--local",
                "task-flow.allowedSignersFile",
                str(signers),
            ],
            check=True,
        )

        def sign(
            name: str, ceiling: int = 0, expired: bool = False
        ) -> tuple[Path, Path]:
            payload = self.task / f"{name}.json"
            self.assertEqual(
                gate.main(
                    [
                        "approval-request",
                        "--task-dir",
                        str(self.task),
                        "--output",
                        str(payload),
                        "--ceiling",
                        str(ceiling),
                    ]
                ),
                0,
            )
            if expired:
                request = json.loads(payload.read_bytes())
                request["issued"] = (
                    datetime.now(UTC) - timedelta(minutes=6)
                ).isoformat()
                payload.write_text(json.dumps(request), encoding="utf-8")
            subprocess.run(
                [
                    "ssh-keygen",
                    "-q",
                    "-Y",
                    "sign",
                    "-f",
                    str(key),
                    "-n",
                    "task-flow-approval",
                    str(payload),
                ],
                check=True,
                capture_output=True,
            )
            return payload, payload.with_suffix(".json.sig")

        expired = sign("expired", expired=True)
        with self.assertRaisesRegex(gate.Refusal, "expired"):
            self.call("approve", source="user", signed_proof=expired)
        proof = sign("approve")
        with self.assertRaisesRegex(gate.Refusal, "signature verification failed"):
            self.call("approve", source="user", signed_proof=(proof[0], expired[1]))
        self.write("plan.md", PLAN.replace("Exercise gates.", "Changed plan."))
        with self.assertRaisesRegex(gate.Refusal, "does not match"):
            self.call("approve", source="user", signed_proof=proof)
        self.write("plan.md", PLAN)
        event = self.call("approve", source="user", signed_proof=proof)
        self.assertEqual(event["authorization"]["channel"], "ssh-signature")
        with self.assertRaisesRegex(gate.Refusal, "already consumed"):
            self.call("approve", source="user", signed_proof=proof)
        proof = sign("grant", 5)
        with self.assertRaisesRegex(gate.Refusal, "does not match"):
            self.call("grant", source="user", ceiling=6, signed_proof=proof)
        self.assertEqual(
            self.call("grant", source="user", ceiling=5, signed_proof=proof)["ceiling"],
            5,
        )
        self.call("transition", target="baseline")

    def test_legacy_preserves_old_behaviour(self) -> None:
        self.config.unlink()
        self.write("status.md", "not a valid new status")
        self.assertEqual(self.call("implement")["reason"], "legacy")
        self.assertFalse((self.task / "gates.jsonl").exists())

    def test_initialize_and_plan_confirmation_race(self) -> None:
        (self.task / "status.md").unlink()
        gate.initialize(self.task, "main", home=self.home)
        gate.initialize(self.task, "main", home=self.home)
        self.call("transition", target="planned")
        gate.authorization_request(
            self.task, "approve", 0, session="fixture-session", home=self.home
        )
        self.write("plan.md", PLAN.replace("Exercise gates.", "Changed scope."))
        with self.assertRaisesRegex(gate.Refusal, "does not match"):
            self.call("approve", source="user")
        self.write("plan.md", PLAN)
        self.approve()
        self.call("note", message="round 1 implementer: fixture.py")
        self.assertIn(
            "fixture.py", (self.task / "status.md").read_text(encoding="utf-8")
        )

    def test_full_flow_and_resumes(self) -> None:
        self.start()
        for _ in range(2):
            self.call("implement", number=1)
        self.call("transition", target="checking")
        self.call("check", number=1)
        self.evidence(1)
        self.call("transition", target="reviewing")
        self.review(1)
        self.call("transition", target="review-approved")
        self.call("finish")
        self.call("transition", target="done")
        before = (self.task / "status.md").read_bytes()
        self.call("transition", target="done")
        self.assertEqual((self.task / "status.md").read_bytes(), before)
        self.assertIn(b"fixture text that must survive", before)
        self.assertEqual(gate.status(self.task)[1]["phase"], "done")

    def test_matrix_illegal_jumps_every_declared_phase(self) -> None:
        self.approve()
        for phase in sorted(gate.PHASES):
            for target in sorted(gate.PHASES - gate.EDGES[phase] - {phase}):
                with self.subTest(phase=phase, target=target):
                    self.set_state(
                        phase,
                        0
                        if phase in ("new", "planned", "approved", "baseline", "frozen")
                        else 1,
                    )
                    before = (self.task / "status.md").read_bytes()
                    with self.assertRaises(gate.Refusal):
                        self.call("transition", target=target, message="reason")
                    self.assertEqual((self.task / "status.md").read_bytes(), before)

    def test_freeze_and_unfreeze_a_task_that_has_not_started(self) -> None:
        # From approved: the approval is kept while frozen, cleared on unfreeze.
        self.approve()
        with self.assertRaisesRegex(gate.Refusal, "--message"):
            self.call("transition", target="frozen")
        self.call("transition", target="frozen", message="waiting on upstream")
        text, fields = gate.status(self.task)
        self.assertEqual(fields["phase"], "frozen")
        self.assertIn("frozen: waiting on upstream", text)
        for target in ("baseline", "implementing", "planned", "approved"):
            with self.subTest(target=target), self.assertRaises(gate.Refusal):
                self.call("transition", target=target, message="x", number=1)
        with self.assertRaisesRegex(gate.Refusal, "--message"):
            self.call("transition", target="new")
        self.call("transition", target="new", message="upstream landed")
        text, fields = gate.status(self.task)
        self.assertEqual((fields["phase"], fields["plan-approved"]), ("new", "no"))
        self.assertIn("unfrozen: upstream landed", text)
        # The cleared approval matches the log: the next decision is not tampering,
        # and the old plan approval no longer authorizes work.
        with self.assertRaisesRegex(gate.Refusal, "approval"):
            self.call("baseline", number=0)
        logged = [
            (e["before"]["phase"], e["after"]["phase"])
            for e in gate.log_entries(self.task)
            if e["allowed"] and e["action"] == "transition"
        ]
        self.assertIn(("approved", "frozen"), logged)
        self.assertIn(("frozen", "new"), logged)

    def test_freeze_a_new_task_without_a_plan(self) -> None:
        (self.task / "plan.md").unlink()
        (self.task / "status.md").unlink()
        gate.initialize(self.task, "main", home=self.home)
        self.call("transition", target="frozen", message="parked by hand")
        self.assertEqual(gate.status(self.task)[1]["phase"], "frozen")
        self.call("transition", target="new", message="resumed")
        self.assertEqual(gate.status(self.task)[1]["phase"], "new")
        for phase in ("baseline", "implementing", "done"):
            self.assertNotIn("frozen", gate.EDGES[phase])

    def test_status_malformed_duplicate_missing_identity(self) -> None:
        original = (self.task / "status.md").read_text(encoding="utf-8")
        for text in (
            original + "\n",  # valid control, tested separately below
            original.replace("- round: 0\n", ""),
            original.replace("- round: 0", "- round: 0\n- round: 0"),
            original.replace("- phase: planned", "- phase: surprise"),
            original.replace("- round: 0", "- round: -1"),
            original.replace("# Status: t1", "# Status: other"),
            original.replace("- worktree: none", "- worktree: ../other"),
        ):
            if text == original + "\n":
                continue
            with self.subTest(text=text):
                self.write("status.md", text)
                with self.assertRaises(gate.Refusal):
                    self.call("approve", source="user")
                self.assertEqual(
                    (self.task / "status.md").read_text(encoding="utf-8"), text
                )
        self.assertTrue(all(not e["allowed"] for e in gate.log_entries(self.task)))

    def test_fabricated_status_auto_and_stale_authorization(self) -> None:
        self.set_state("implementing", 1)
        self.evidence(0)
        with self.assertRaisesRegex(gate.Refusal, "authorization"):
            self.call("implement")
        self.set_state("planned", 0)
        for source in ("user", "--auto", "policy"):
            with self.assertRaises(gate.Refusal):
                self.call("approve", source=source)
        self.start()
        self.write("plan.md", PLAN.replace("Exercise gates.", "Changed scope."))
        with self.assertRaisesRegex(gate.Refusal, "authorization"):
            self.call("implement")

    def test_policy_approval_rechecked(self) -> None:
        self.config.write_text('plan_approval = "auto"\n', encoding="utf-8")
        self.call("approve")
        self.evidence(0)
        self.set_state("implementing", 1)
        self.call("implement")
        self.config.write_text('plan_approval = "ask"\n', encoding="utf-8")
        with self.assertRaisesRegex(gate.Refusal, "no longer"):
            self.call("implement")

    def test_missing_and_malformed_baseline(self) -> None:
        self.approve()
        self.set_state("baseline", 0)
        for content in (None, "# Checks: round 0\n", "garbage"):
            if content is not None:
                self.write("checks-0.md", content)
            with self.assertRaises(gate.Refusal):
                self.call("transition", target="implementing", number=1)

    def test_limits_finite_grants_and_attempt_binding(self) -> None:
        self.config.write_text("max_rounds = 1\n", encoding="utf-8")
        self.start()
        self.evidence(1)
        self.review(1, "CHANGES_REQUESTED", failed_ac=True)
        self.set_state("reviewing", 1)
        with self.assertRaisesRegex(gate.Refusal, "round cap"):
            self.call("transition", target="implementing", number=2)
        for args in (
            {"source": "policy", "ceiling": 4},
            {"source": "user", "ceiling": 4},
            {"source": "user", "ceiling": 0},
        ):
            with self.assertRaises(gate.Refusal):
                self.call("grant", **args)
        self.user_action("grant", ceiling=4)
        self.call("transition", target="implementing", number=2)
        self.call("implement", number=2)
        self.set_state("implementing", 5)
        with self.assertRaisesRegex(gate.Refusal, "round cap"):
            self.call("implement", number=5)
        self.set_state("implementing", 2)
        text = (self.task / "status.md").read_text(encoding="utf-8")
        self.write(
            "status.md", text.replace("- created", "- created\n- retry authorized")
        )
        self.call("implement")  # An invocation retry is the same attempt.
        archive = (
            self.project / ".work" / "_epics" / "e1" / "attempts" / "t1" / "attempt-1"
        )
        archive.mkdir(parents=True)
        (archive / "spend.md").write_text("archived evidence", encoding="utf-8")
        self.write(
            "status.md",
            text.replace(
                "- created",
                "- created\n- round reset to 0 for attempt 1 of epic e1 — authorized by the user",
            ),
        )
        with self.assertRaisesRegex(gate.Refusal, IDENTITY_CHANGED):
            self.call("implement")

    def test_prompt_grant_cannot_cross_attempts(self) -> None:
        self.start()
        gate.authorization_request(
            self.task, "grant", 4, session="fixture-session", home=self.home
        )
        text, _ = gate.status(self.task)
        self.write("status.md", text.replace("- base: main", "- base: changed-base"))
        with self.assertRaisesRegex(gate.Refusal, "attempt not in the log"):
            self.call("grant", source="user", ceiling=4)
        self.assertFalse(gate.log_entries(self.task)[-1]["allowed"])

    def test_no_progress_nonempty_only_and_baseline_exclusion(self) -> None:
        commands = ["python -V"]
        self.evidence(0, "FAIL")
        for number in (1, 2):
            self.evidence(number, "FAIL")
            self.review(
                number,
                "CHANGES_REQUESTED",
                prior="python -V matches checks-0: ERROR: test_one",
            )
        self.assertIsNone(gate.stopped(self.task, 2, PLAN, commands, 3))
        for number in (1, 2):
            self.evidence(number, "FAIL", "ERROR: test_new")
            self.review(number, "CHANGES_REQUESTED")
        self.assertEqual(gate.stopped(self.task, 2, PLAN, commands, 3), "no progress")
        self.evidence(2)
        self.review(2, "CHANGES_REQUESTED", failed_ac=True)
        self.assertIsNone(gate.stopped(self.task, 2, PLAN, commands, 3))
        self.evidence(1)
        self.review(1, "CHANGES_REQUESTED", failed_ac=True)
        self.assertEqual(gate.stopped(self.task, 2, PLAN, commands, 3), "no progress")

    def test_finish_requires_complete_review_and_checks(self) -> None:
        self.start()
        self.set_state("review-approved", 1)
        for review_text in (None, "# Review: round 1\n## Verdict: APPROVED\n"):
            if review_text:
                self.write("review-1.md", review_text)
            with self.assertRaises(gate.Refusal):
                self.call("finish")
        self.evidence(1, "FAIL")
        self.review(1)
        with self.assertRaises(gate.Refusal):
            self.call("finish")
        self.evidence(1)
        self.call("finish")

    def test_append_only_repeated_write_failure_and_recovery(self) -> None:
        self.approve()
        path = self.task / "gates.jsonl"
        previous = path.read_bytes()
        self.approve()
        self.assertTrue(path.read_bytes().startswith(previous))
        before = (self.task / "status.md").read_bytes()
        with (
            patch.object(gate, "append", side_effect=OSError("fixture")),
            self.assertRaises(gate.Refusal),
        ):
            self.call("transition", target="baseline")
        self.assertEqual(before, (self.task / "status.md").read_bytes())
        with path.open("ab") as handle:
            handle.write(b'{"incomplete":')
        interrupted = path.read_bytes()
        with self.assertRaises(gate.Refusal):
            self.call("transition", target="baseline")
        with self.assertRaises(gate.Refusal):
            gate.recover(self.task, human=False)
        gate.recover(self.task, human=True)
        self.assertTrue(path.read_bytes().startswith(interrupted))
        self.call("transition", target="baseline")
        self.assertEqual(gate.log_entries(self.task)[-2]["action"], "recover")

    def test_decision_records_authority_and_actual_denied_state(self) -> None:
        self.approve()
        before = (self.task / "status.md").read_bytes()
        with self.assertRaisesRegex(gate.Refusal, "worktree metadata"):
            self.call("transition", target="baseline", worktree="other")
        event = gate.log_entries(self.task)[-1]
        self.assertFalse(event["allowed"])
        self.assertEqual(event["before"], event["after"])
        self.assertEqual(event["source"], "user")
        self.assertEqual((self.task / "status.md").read_bytes(), before)
        self.call("transition", target="baseline")
        self.assertEqual(gate.log_entries(self.task)[-1]["source"], "user")

    def test_status_publication_retries_only_windows_sharing_violations(self) -> None:
        path = self.task / "status.md"
        before = path.read_bytes()
        sharing = OSError("temporary sharing violation")
        sharing.winerror = 32
        for error in (sharing, PermissionError("access denied")):
            replace = unittest.mock.Mock(side_effect=error)
            pause = unittest.mock.Mock()
            with self.assertRaises(OSError):
                gate.publish(path, "replacement", replace=replace, pause=pause)
            self.assertEqual(replace.call_count, 5 if error is sharing else 1)
            self.assertEqual(pause.call_count, 4 if error is sharing else 0)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(list(self.task.glob(".gate-*")), [])
        replace = unittest.mock.Mock(side_effect=[sharing, None])

        def replace_after_sharing(source: str, destination: Path) -> None:
            replace(source, destination)
            os.replace(source, destination)

        gate.publish(path, "replacement", replace=replace_after_sharing, pause=pause)
        self.assertEqual(replace.call_count, 2)
        self.assertEqual(path.read_text(encoding="utf-8"), "replacement")

    def test_malformed_log_and_concurrent_writers(self) -> None:
        self.approve()
        path = self.task / "gates.jsonl"
        prefix = path.read_bytes()

        def write_decision(_: int) -> None:
            for _ in range(100):
                try:
                    self.call("dispatch")
                    return
                except gate.Refusal as exc:
                    if "unavailable" not in str(exc):
                        raise
                    time.sleep(0.005)
            self.fail("writer could not obtain lock")

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(write_decision, range(12)))
        self.assertEqual(len(gate.log_entries(self.task)), 13)
        self.assertTrue(path.read_bytes().startswith(prefix))
        with path.open("ab") as handle:
            handle.write(b"{}\n")
        before = path.read_bytes()
        with self.assertRaises(gate.Refusal):
            self.call("dispatch")
        self.assertEqual(path.read_bytes(), before)

    def test_invalid_requests_keep_parseable_audit_and_duplicate_keys_refuse(
        self,
    ) -> None:
        self.approve()
        for args in (
            {"source": "model"},
            {"source": "user", "ceiling": -1},
        ):
            with self.assertRaises(gate.Refusal):
                self.call("grant", **args)
            self.assertFalse(gate.log_entries(self.task)[-1]["allowed"])
        path = self.task / "gates.jsonl"
        event = json.dumps(gate.log_entries(self.task)[0])
        with path.open("ab") as handle:
            handle.write((event[:-1] + ', "allowed": true}\n').encode())
        with self.assertRaisesRegex(gate.Refusal, "malformed gate log"):
            self.call("dispatch")

    def test_malformed_logged_phase_refuses_without_changing_evidence(self) -> None:
        self.approve()
        path = self.task / "gates.jsonl"
        entry = gate.log_entries(self.task)[0]
        entry["after"]["phase"] = []
        path.write_text(json.dumps(entry) + "\n", encoding="utf-8")
        before = path.read_bytes()
        with self.assertRaisesRegex(gate.Refusal, "invalid logged state"):
            self.call("dispatch")
        self.assertEqual(path.read_bytes(), before)

    def test_checker_launch_is_gated_before_verification(self) -> None:
        self.approve()
        payload = {
            **MAIN_LAUNCH,
            "cwd": str(self.project),
            "tool_input": {
                "subagent_type": "task-flow:checker",
                "prompt": f"Task directory: {self.task}\n",
            },
        }
        self.assertIn("phase", gate.hook(payload, home=self.home))
        self.call("transition", target="baseline")
        self.assertIsNone(gate.hook(payload, home=self.home))
        self.evidence(0)
        self.call("transition", target="implementing", number=1)
        self.assertIn("phase", gate.hook(payload, home=self.home))
        self.call("transition", target="checking")
        self.assertIsNone(gate.hook(payload, home=self.home))

    def test_documented_payloads_context_and_no_prompt_authority(self) -> None:
        payload = json.loads(json.dumps(MAIN_LAUNCH))
        payload["cwd"] = str(self.project)
        self.assertIn("context", gate.hook(payload, home=self.home))
        payload["tool_input"]["prompt"] = f"Task directory: {self.task}\n"
        self.assertIn("authorization", gate.hook(payload, home=self.home))
        prompt = {**PROMPT, "cwd": str(self.project)}
        self.assertIsNone(gate.hook(prompt, home=self.home))
        self.assertFalse(
            any(
                e["allowed"] and e["action"] == "approve"
                for e in gate.log_entries(self.task)
            )
        )
        self.start()
        self.assertIsNone(gate.hook(payload, home=self.home))
        payload["tool_input"]["prompt"] = "Task directory: " + str(
            self.task.with_name("other")
        )
        self.assertIn("ambiguous", gate.hook(payload, home=self.home))
        unrelated = {
            "cwd": str(self.project),
            "tool_name": "Read",
            "tool_input": {"file_path": "README.md"},
        }
        self.assertIsNone(gate.hook(unrelated, home=self.home))

    def test_terminal_stops_grant_resume_and_blocked(self) -> None:
        self.config.write_text("max_rounds = 1\n", encoding="utf-8")
        self.start()
        self.evidence(1)
        self.review(1, "CHANGES_REQUESTED", failed_ac=True)
        self.set_state("reviewing", 1)
        self.call("transition", target="escalated")
        with self.assertRaisesRegex(gate.Refusal, "round cap"):
            self.call("transition", target="implementing", number=2)
        self.user_action("grant", ceiling=3)
        self.call("transition", target="implementing", number=2)
        self.evidence(2)
        self.review(2, "CHANGES_REQUESTED", failed_ac=True)
        self.set_state("reviewing", 2)
        self.call("transition", target="escalated")
        self.user_action("grant", ceiling=4)
        with self.assertRaisesRegex(gate.Refusal, "no progress"):
            self.call("transition", target="implementing", number=3)
        self.set_state("implementing", 2)
        self.call("note", message="BLOCKED: plan is wrong because fixture")
        self.call("transition", target="blocked")
        with self.assertRaises(gate.Refusal):
            self.call("transition", target="implementing", number=3)

    def test_status_mutation_and_context_are_narrow(self) -> None:
        self.start()
        payload = {
            "cwd": str(self.project),
            "session_id": "s1",
            "tool_name": "Write",
            "tool_input": {
                "file_path": str(self.task / "status.md"),
                "content": "fabricated",
            },
        }
        self.assertIn("direct status", gate.hook(payload, home=self.home))
        self.assertEqual(
            gate.log_entries(self.task)[-1]["action"], "direct-status-mutation"
        )
        gate.hook({**PROMPT, "cwd": str(self.project)}, home=self.home)
        gate.hook(
            {**PROMPT, "prompt": "unrelated request", "cwd": str(self.project)},
            home=self.home,
        )
        commit = {
            "cwd": str(self.project),
            "session_id": PROMPT["session_id"],
            "tool_name": "Bash",
            "tool_input": {"command": "git commit -m unrelated"},
        }
        self.assertIsNone(gate.hook(commit, home=self.home))
        worktree = self.task / "worktree"
        worktree.mkdir()
        (worktree / ".git").write_text("fixture", encoding="utf-8")
        launch = {
            **MAIN_LAUNCH,
            "cwd": str(worktree),
            "tool_input": {
                "subagent_type": "task-flow:implementer",
                "prompt": f"Task directory: {self.task}\n",
            },
        }
        self.assertIsNone(gate.hook(launch, home=self.home))

    def test_status_reads_are_not_mutations(self) -> None:
        self.start()
        reads = (
            "cat .work/t1/status.md 2>&1",
            "cat .work/t1/status.md 2>/dev/null",
            "cat .work/t1/status.md >/dev/null",
            "grep phase .work/t1/status.md > out.txt",
            "head -n 5 .work/t1/status.md",
            "tail .work/t1/status.md",
            "Get-Content .work/t1/status.md 2>$null",
            "cat .work/a/status.md .work/b/status.md .work/t1/status.md 2>&1",
            (
                "uv run --script plugins/task-flow/scripts/phase_gate.py initialize"
                " --task-dir .work/t1; cat .work/t1/status.md 2>&1"
            ),
        )
        for with_context in (False, True):
            if with_context:
                gate.hook({**PROMPT, "cwd": str(self.project)}, home=self.home)
            for tool in ("Bash", "PowerShell"):
                for command in reads:
                    payload = {
                        "cwd": str(self.project),
                        "tool_name": tool,
                        "tool_input": {"command": command},
                    }
                    if with_context:
                        payload["session_id"] = PROMPT["session_id"]
                    with self.subTest(tool=tool, context=with_context, command=command):
                        self.assertIsNone(gate.hook(payload, home=self.home))
        self.assertNotIn(
            "direct-status-mutation",
            [entry["action"] for entry in gate.log_entries(self.task)],
        )

    def test_bash_naming_status_is_not_refused_but_hand_edit_is_detected(
        self,
    ) -> None:
        self.start()
        gate.hook({**PROMPT, "cwd": str(self.project)}, home=self.home)
        for tool in ("Bash", "PowerShell"):
            for command in (
                "echo x > .work/t1/status.md",
                "sed -i s/round/x/ .work/t1/status.md",
                "cat .work/t1/status.md 2>&1",
            ):
                payload = {
                    "cwd": str(self.project),
                    "session_id": PROMPT["session_id"],
                    "tool_name": tool,
                    "tool_input": {"command": command},
                }
                with self.subTest(tool=tool, command=command):
                    self.assertIsNone(gate.hook(payload, home=self.home))
        self.assertNotIn(
            "direct-status-mutation",
            [entry["action"] for entry in gate.log_entries(self.task)],
        )
        # An untouched status passes the next transition.
        self.evidence(1)
        self.call("transition", target="checking")
        # A hand-edited phase is refused at the next transition, with an inbox item.
        self.set_state("reviewing", 1, logged=False)
        with self.assertRaisesRegex(gate.Refusal, "differs from the gate log: phase"):
            self.call("transition", target="review-approved")
        item = self.project / ".work" / "_inbox" / "t1-recover.md"
        self.assertIn("phase reviewing (log: checking)", item.read_text("utf-8"))
        self.assertFalse(gate.log_entries(self.task)[-1]["allowed"])
        # A hand edit of the approval source is detected too.
        self.set_state("checking", 1, logged=False)
        text = (self.task / "status.md").read_text(encoding="utf-8")
        self.write(
            "status.md",
            text.replace("plan-approved: yes (user,", "plan-approved: yes (policy,"),
        )
        with self.assertRaisesRegex(gate.Refusal, "plan-approved"):
            self.call("check")
        self.write("status.md", text)
        self.call("check")

    def test_tamper_cases_and_recovery(self) -> None:
        self.config.write_text('plan_approval = "auto"\n', encoding="utf-8")
        self.start()
        item = self.project / ".work" / "_inbox" / "t1-recover.md"
        # A round-only edit is refused.
        self.set_state("implementing", 2, logged=False)
        with self.assertRaisesRegex(gate.Refusal, "round 2 \\(log: 1\\)"):
            self.call("implement")
        self.assertTrue(item.is_file())
        # Restoring the header lets the task resume, and the item closes.
        self.set_state("implementing", 1, logged=False)
        self.call("implement")
        self.assertFalse(item.exists())
        # A forged new attempt (edited base) that no logged attempt explains: refused,
        # even under auto approval, so the round count cannot be reset by hand.
        text = (self.task / "status.md").read_text(encoding="utf-8")
        forged = (
            text.replace("- base: main", "- base: main ")
            .replace("- phase: implementing", "- phase: approved")
            .replace("- round: 1", "- round: 0")
        )
        self.write("status.md", forged)
        with self.assertRaisesRegex(gate.Refusal, "attempt not in the log"):
            self.call("approve")
        self.assertTrue(item.is_file())
        # A forged epic retry (History line plus archived spend, no epic record) and
        # an earlier refused hash do not explain the new attempt either.
        archive = self.project / ".work/_epics/e1/attempts/t1/attempt-2"
        archive.mkdir(parents=True)
        (archive / "spend.md").write_text("forged", encoding="utf-8")
        retried = forged.replace(
            "- created",
            "- created\n- round reset to 0 for attempt 2 of epic e1 (authorized by policy)",
        )
        self.write("status.md", retried)
        with self.assertRaisesRegex(gate.Refusal, "attempt not in the log"):
            self.call("approve")

    def test_header_one_decision_behind_is_accepted_after_a_crash(self) -> None:
        self.start()
        self.evidence(1)
        with (
            patch.object(gate, "publish", side_effect=OSError("crash")),
            self.assertRaises(gate.Refusal),
        ):
            self.call("transition", target="checking")
        # The decision was appended, the header was not published: the repeat completes.
        self.assertEqual(gate.status(self.task)[1]["phase"], "implementing")
        self.call("transition", target="checking")
        self.assertEqual(gate.status(self.task)[1]["phase"], "checking")

    def test_raw_git_commit_in_task_context_keeps_the_finish_gate(self) -> None:
        self.start()
        gate.hook({**PROMPT, "cwd": str(self.project)}, home=self.home)
        commit = {
            "cwd": str(self.project),
            "session_id": PROMPT["session_id"],
            "tool_name": "Bash",
            "tool_input": {"command": "git commit -am wip"},
        }
        self.assertIn("does not match", gate.hook(commit, home=self.home) or "")
        last = gate.log_entries(self.task)[-1]
        self.assertEqual((last["action"], last["allowed"]), ("finish", False))

    def test_record_render_checks_review_itself(self) -> None:
        import task_record

        self.start()
        payload = {
            "cwd": str(self.project),
            "tool_name": "PowerShell",
            "tool_input": {
                "command": f'uv run --script plugins/task-flow/scripts/task_record.py render --repo "{self.project}" --task-dir "{self.task}"'
            },
        }
        self.assertIsNone(gate.hook(payload, home=self.home))
        records = self.project / ".claude" / "task-flow.records.toml"
        records.write_text("[records]\nenabled = true\n", encoding="utf-8")
        argv = ["render", "--repo", str(self.project), "--task-dir", str(self.task)]
        self.assertNotEqual(task_record.main(argv), 0)
        last = gate.log_entries(self.task)[-1]
        self.assertEqual((last["action"], last["allowed"]), ("finish", False))

    def test_script_mentions_are_unrelated_in_configured_repository(self) -> None:
        for context in (False, True):
            if context:
                gate.hook({**PROMPT, "cwd": str(self.project)}, home=self.home)
            for tool in ("Bash", "PowerShell"):
                for command in UNRELATED_SCRIPT_COMMANDS:
                    with self.subTest(context=context, tool=tool, command=command):
                        self.assertIsNone(
                            gate.hook(
                                {
                                    "cwd": str(self.project),
                                    "session_id": PROMPT["session_id"],
                                    "agent_type": "task-flow:implementer",
                                    "tool_name": tool,
                                    "tool_input": {"command": command},
                                },
                                home=self.home,
                            )
                        )
        self.assertFalse((self.task / "gates.jsonl").exists())

    def test_script_invocations_require_context_only_for_workflow_agents(self) -> None:
        commands = (
            "uv run --script plugins/task-flow/scripts/implement.py",
            "python plugins/task-flow/scripts/gates.py",
            "python3 plugins/task-flow/scripts/task_record.py render",
            'uv run --script "plugins/task-flow/scripts/prune_task.py"',
            r"py plugins\task-flow\scripts\implement.py",
            'python "C:/a directory/plugins/task-flow/scripts/task_record.py" render',
            "plugins/task-flow/scripts/gates.py",
        )
        for tool in ("Bash", "PowerShell"):
            for command in commands:
                payload = {
                    "cwd": str(self.project),
                    "tool_name": tool,
                    "tool_input": {"command": command},
                }
                with self.subTest(tool=tool, command=command):
                    # The scripts gate themselves; shell text no longer selects a gate.
                    self.assertIsNone(gate.hook(payload, home=self.home))
                    self.assertIsNone(
                        gate.hook(
                            {**payload, "agent_type": "task-flow:implementer"},
                            home=self.home,
                        )
                    )

    def test_hook_rejects_malformed_payload_objects(self) -> None:
        self.assertIn("object", gate.hook([], home=self.home))
        self.assertIn(
            "object",
            gate.hook({**MAIN_LAUNCH, "tool_input": []}, home=self.home),
        )

    def test_unrelated_prompt_passes_invalid_policy_and_clears_context(self) -> None:
        gate.hook({**PROMPT, "cwd": str(self.project)}, home=self.home)
        self.config.write_text("max_rounds = 0\n", encoding="utf-8")
        self.assertIsNone(
            gate.hook(
                {**PROMPT, "cwd": str(self.project), "prompt": "unrelated request"},
                home=self.home,
            )
        )
        self.assertEqual(list((self.project / ".work").glob(".gate-context-*")), [])


class RecoveryPolicyTest(GateFixture):
    """Bounded automatic recovery: extra round, re-plan and torn-line tombstone."""

    def policy(self, text: str) -> None:
        self.config.write_text(text, encoding="utf-8")

    def two_rounds(self, first: tuple[bool, bool], second: tuple[bool, bool]) -> None:
        """Run rounds 1 and 2 to a CHANGES_REQUESTED review at round 2.

        Each tuple is (command fails, AC1 fails) for that round.
        """
        self.start()
        command, criterion = first
        self.evidence(1, "FAIL" if command else "PASS")
        self.review(1, "CHANGES_REQUESTED", failed_ac=criterion)
        self.set_state("reviewing", 1)
        self.call("transition", target="implementing", number=2)
        command, criterion = second
        self.evidence(2, "FAIL" if command else "PASS")
        self.review(2, "CHANGES_REQUESTED", failed_ac=criterion)
        self.set_state("reviewing", 2)

    def test_policy_grant_when_converging(self) -> None:
        self.policy("max_rounds = 2\nauto_extra_rounds = 1\n")
        self.two_rounds((True, True), (False, True))
        self.call("transition", target="implementing", number=3)
        grant, transition = gate.log_entries(self.task)[-2:]
        self.assertEqual(
            (grant["action"], grant["source"], grant["ceiling"], grant["allowed"]),
            ("grant", "policy", 3, True),
        )
        self.assertNotIn("authorization", grant)
        self.assertEqual(transition["after"], {"phase": "implementing", "round": 3})
        history = (self.task / "status.md").read_text(encoding="utf-8")
        self.assertIn("grant — ceiling 3; source policy (failing set shrank)", history)
        self.call("implement", number=3)
        # The allowance is used up: a further shrink at round 3 is not granted.
        self.evidence(3)
        self.review(3, "CHANGES_REQUESTED")
        self.set_state("reviewing", 3)
        with self.assertRaisesRegex(gate.Refusal, "round cap"):
            self.call("transition", target="implementing", number=4)

    def test_no_policy_grant_when_sets_are_equal_or_larger(self) -> None:
        self.policy("max_rounds = 2\nauto_extra_rounds = 2\n")
        self.two_rounds((False, True), (False, True))
        commands = ["python -V"]
        self.assertEqual(gate.stopped(self.task, 2, PLAN, commands, 2), "no progress")
        with self.assertRaisesRegex(gate.Refusal, "round cap"):
            self.call("transition", target="implementing", number=3)
        self.evidence(2, "FAIL")
        self.review(2, "CHANGES_REQUESTED", failed_ac=True)
        with self.assertRaisesRegex(gate.Refusal, "round cap"):
            self.call("transition", target="implementing", number=3)
        # A different failure is not convergence either, even if no larger.
        self.evidence(1)
        self.review(1, "CHANGES_REQUESTED", failed_ac=True)
        self.evidence(2, "FAIL")
        self.review(2, "CHANGES_REQUESTED")
        with self.assertRaisesRegex(gate.Refusal, "round cap"):
            self.call("transition", target="implementing", number=3)
        self.assertFalse(
            any(
                e["action"] == "grant" and e["allowed"]
                for e in gate.log_entries(self.task)
            )
        )

    def test_no_policy_grant_when_key_is_zero(self) -> None:
        self.policy("max_rounds = 2\n")
        self.two_rounds((True, True), (False, True))
        with self.assertRaisesRegex(gate.Refusal, "round cap"):
            self.call("transition", target="implementing", number=3)

    def test_forged_policy_grants_never_exceed_the_allowance(self) -> None:
        loaded = {"values": {"max_rounds": 2, "auto_extra_rounds": 1}}
        base = {"action": "grant", "allowed": True, "attempt": "a", "plan": "p"}
        entries = [
            dict(base, source="policy", ceiling=3),
            dict(base, source="policy", ceiling=4),
            dict(base, source="policy", ceiling=9),
        ]
        self.assertEqual(gate.round_limit(entries, "a", "p", loaded), (3, 1))
        forged = [dict(base, source="policy", ceiling=9), *entries]
        self.assertEqual(gate.round_limit(forged, "a", "p", loaded), (2, 1))
        # Policy grants count per attempt: one for an earlier plan uses the allowance.
        earlier = [dict(base, plan="q", source="policy", ceiling=3), *entries]
        self.assertEqual(gate.round_limit(earlier, "a", "p", loaded), (2, 1))
        loaded["values"]["auto_extra_rounds"] = 0
        self.assertEqual(gate.round_limit(entries, "a", "p", loaded), (2, 0))
        user = [dict(base, source="user", ceiling=5), *entries]
        self.assertEqual(gate.round_limit(user, "a", "p", loaded), (5, 0))

    def blocked_implementer(self) -> None:
        self.write("task.md", "# Task: t1\nDo the thing.\n")
        self.start()
        self.call("note", message="BLOCKED: plan names a module that does not exist")
        self.call("transition", target="blocked")

    def git_project(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        exclude = self.project / ".git" / "info" / "exclude"
        exclude.write_text(".work/\n.claude/\n", encoding="utf-8")

    def test_replan_needs_a_clean_tree_after_implementation(self) -> None:
        self.git_project()
        self.policy("auto_replan = 1\n")
        self.blocked_implementer()
        # An untracked new file (BLOCKED stops before `git add -A`) is not clean.
        (self.project / "src.py").write_text("abandoned\n", encoding="utf-8")
        with self.assertRaisesRegex(gate.Refusal, "clean tree"):
            self.call("replan", message="r")
        subprocess.run(["git", "-C", str(self.project), "add", "src.py"], check=True)
        with self.assertRaisesRegex(gate.Refusal, "clean tree"):
            self.call("replan", message="r")
        self.assertEqual(gate.status(self.task)[1]["phase"], "blocked")
        self.assertTrue((self.task / "checks-0.md").is_file())

    def test_replan_after_implementer_blocked(self) -> None:
        self.git_project()
        self.policy('preset = "gated"\nauto_replan = 1\n')
        self.blocked_implementer()
        self.write("impl-1.json", "{}")
        self.write("impl-1-fix1.json", "{}")
        self.write("impl-1.progress.jsonl", "{}\n")
        inbox = self.project / ".work" / "_inbox"
        inbox.mkdir()
        (inbox / "t1-blocked.md").write_text("open", encoding="utf-8")
        for refused in (
            {"source": "user", "message": "r"},
            {"source": "policy", "message": ""},
        ):
            with self.assertRaises(gate.Refusal):
                self.call("replan", **refused)
        self.call("replan", message="the module is called b, not a")
        text, state = gate.status(self.task)
        self.assertEqual(
            (state["phase"], state["round"], state["plan-approved"]), ("new", 0, "no")
        )
        self.assertIn("replan — round reset; source policy (revision 1)", text)
        self.assertEqual(gate.current_log(text).strip(), "")
        request = (self.task / "task.md").read_text(encoding="utf-8")
        self.assertIn("## Revision 1\n", request)
        self.assertIn("Reason: the module is called b, not a", request)
        archive = self.task / "replans" / "revision-1"
        self.assertTrue((archive / "checks-0.md").is_file())
        self.assertTrue((archive / "impl-1.progress.jsonl").is_file())
        self.assertFalse((self.task / "checks-0.md").exists())
        self.assertFalse((self.task / "impl-1.progress.jsonl").exists())
        # Old metrics stay in spend accounting under a name no new round reuses.
        self.assertFalse((self.task / "impl-1.json").exists())
        self.assertTrue((self.task / "impl-r1-1.json").is_file())
        self.assertFalse((self.task / "impl-1-fix1.json").exists())
        self.assertTrue((self.task / "impl-r1-1-fix1.json").is_file())
        # The blocked item stays open until the new plan is approved.
        self.assertIn(
            "Re-plan 1 by policy is pending",
            (inbox / "t1-blocked.md").read_text("utf-8"),
        )
        event = gate.log_entries(self.task)[-1]
        self.assertEqual(
            (event["action"], event["source"], event["after"]),
            ("replan", "policy", {"phase": "new", "round": 0}),
        )
        # The new plan is approved as policy says, then runs from round 0.
        self.call("transition", target="planned")
        with self.assertRaisesRegex(gate.Refusal, "plan it replaced"):
            self.call("approve", source="policy")
        self.write("plan.md", PLAN.replace("src/a.py", "src/b.py"))
        self.call("approve", source="policy")
        self.assertFalse((inbox / "t1-blocked.md").exists())
        self.call("transition", target="baseline")
        # The allowance is used up: the next BLOCKED parks the task.
        self.evidence(0)
        self.call("transition", target="implementing", number=1)
        with self.assertRaisesRegex(gate.Refusal, "blocked requires"):
            self.call("transition", target="blocked")
        self.call("note", message="BLOCKED: still wrong")
        self.call("transition", target="blocked")
        with self.assertRaisesRegex(gate.Refusal, "auto_replan"):
            self.call("replan", message="again")

    def test_replan_after_planner_blocked_and_refusals(self) -> None:
        blocked = PLAN.replace(
            "## Risks / open questions\n",
            "## Risks / open questions\nBLOCKED: yes\n- Which database?\n",
        )
        self.write("plan.md", blocked)
        self.write("task.md", "# Task: t1\n")
        self.set_state("new", 0)
        with self.assertRaisesRegex(gate.Refusal, "auto_replan"):
            self.call("replan", message="pick the default database")
        self.policy("auto_replan = 1\n")
        (self.task / "replans" / "revision-1").mkdir(parents=True)
        self.call("replan", message="pick the default database")
        # An existing archive (an earlier attempt's) is never reused.
        self.assertIn("## Revision 2", (self.task / "task.md").read_text("utf-8"))
        self.assertTrue((self.task / "replans" / "revision-2").is_dir())
        self.write(
            "plan.md",
            blocked.replace(
                "- Which database?", "- enforcement change; do it outside task-flow"
            ),
        )
        self.policy("auto_replan = 2\n")
        with self.assertRaisesRegex(gate.Refusal, "enforcement change"):
            self.call("replan", message="again")
        self.write("plan.md", PLAN)
        self.policy("auto_replan = 2\n")
        with self.assertRaisesRegex(gate.Refusal, "BLOCKED evidence"):
            self.call("replan", message="nothing is blocked")

    def torn(self, fragment: bytes) -> None:
        with (self.task / "gates.jsonl").open("ab") as handle:
            handle.write(fragment)

    def test_tombstone_moves_a_torn_non_json_line(self) -> None:
        self.policy("auto_torn_tombstone = 1\n")
        self.approve()
        self.torn(b'{"incomplete":')
        self.call("transition", target="baseline")
        self.assertEqual(
            (self.task / "gates.jsonl.torn").read_bytes(), b'{"incomplete":\n'
        )
        entries = gate.log_entries(self.task)
        recovered = entries[-2]
        self.assertEqual(
            (recovered["action"], recovered["source"]), ("recover", "policy")
        )
        self.assertTrue(recovered["reason"].startswith("torn:"))
        self.assertIn(
            gate.TOMBSTONE_HISTORY,
            (self.task / "status.md").read_text(encoding="utf-8"),
        )
        # The allowance is used up: the next torn line parks the task.
        self.torn(b"garbage")
        with self.assertRaisesRegex(gate.Refusal, "interrupted gate log"):
            self.call("transition", target="implementing", number=1)
        self.assertTrue((self.project / ".work" / "_inbox" / "t1-recover.md").is_file())

    def test_tombstone_never_touches_a_parsable_line_or_runs_when_zero(self) -> None:
        self.policy("auto_torn_tombstone = 2\n")
        self.approve()
        self.torn(b'{"action": "grant"}')
        before = (self.task / "gates.jsonl").read_bytes()
        with self.assertRaisesRegex(gate.Refusal, "interrupted gate log"):
            self.call("transition", target="baseline")
        self.assertEqual((self.task / "gates.jsonl").read_bytes(), before)
        self.assertFalse((self.task / "gates.jsonl.torn").exists())
        item = self.project / ".work" / "_inbox" / "t1-recover.md"
        self.assertIn("recover --task-dir .work/t1", item.read_text("utf-8"))
        # A damaged earlier line: no tombstone, and the recover item is written.
        item.unlink()
        lines = before.split(b"\n")
        (self.task / "gates.jsonl").write_bytes(b"garbage\n" + lines[0] + b"\n{")
        with self.assertRaises(gate.Refusal):
            self.call("transition", target="baseline")
        self.assertTrue(item.is_file())
        self.assertFalse((self.task / "gates.jsonl.torn").exists())
        self.policy("auto_torn_tombstone = 0\n")
        (self.task / "gates.jsonl").write_bytes(before[: before.rindex(b"\n") + 1])
        self.torn(b"{")
        with self.assertRaisesRegex(gate.Refusal, "interrupted gate log"):
            self.call("transition", target="baseline")
        self.assertFalse((self.task / "gates.jsonl.torn").exists())


class RebaseTest(GateFixture):
    def setUp(self) -> None:
        super().setUp()
        self.refs = {"main", "task/parent", "task/sibling", "epic-base"}
        self.git_calls = []
        fake = patch("phase_gate.subprocess.run", side_effect=self.git)
        fake.start()
        self.addCleanup(fake.stop)
        self.run = self.project / ".work" / "_autopilot" / "r1"
        self.run.mkdir(parents=True)
        self.link_run()

    def git(self, argv: list[str], **kwargs: object) -> object:
        self.git_calls.append((argv, kwargs))
        self.assertEqual(argv[0], "git")
        self.assertTrue(argv[-1].startswith("refs/heads/"))
        exists = argv[-1].removeprefix("refs/heads/") in self.refs
        return gate.subprocess.CompletedProcess(
            argv, 0 if argv[1] == "check-ref-format" or exists else 1
        )

    def parent(self, task_id: str, phase: str) -> None:
        directory = self.task.parent / task_id
        directory.mkdir(exist_ok=True)
        (directory / "status.md").write_text(
            f"# Status: {task_id}\n- phase: {phase}\n## History\n", encoding="utf-8"
        )
        (directory / "plan.md").write_text(PLAN, encoding="utf-8")

    def link_run(
        self, *, epic: bool = False, root: bool = False, parent_phase: str = "done"
    ) -> None:
        self.parent("parent", parent_phase)
        self.parent("sibling", "done")
        deps = "-" if root else "parent"
        source = "- source: epic\n- epic: demo\n" if epic else ""
        (self.run / "run.md").write_text(
            f"# Autopilot: r1\n- mode: full\n- base: main\n- budget: none\n- planning-tokens: 0\n- continue-past: none\n- bootstrap: none\n{source}- state: running\n## Tasks\n| # | Task | Depends on | Tokens used |\n| --- | --- | --- | --- |\n| 1 | parent | - | 0 |\n| 2 | sibling | - | 0 |\n| 3 | t1 | {deps} | 0 |\n## History\n- fixture\n",
            encoding="utf-8",
        )
        if epic:
            directory = self.task.parent / "_epics" / "demo"
            directory.mkdir(parents=True, exist_ok=True)
            value = epics.Epic(
                epic_id="demo",
                title="T",
                goal="G",
                base="epic-base",
                state="active",
                delivery="per-task",
                active_run="r1",
                tasks=[
                    epics.EpicTask(number=1, task_id="parent", depends=None),
                    epics.EpicTask(number=2, task_id="sibling", depends=None),
                    epics.EpicTask(
                        number=3, task_id="t1", depends=None if root else "parent"
                    ),
                ],
                history=["- 2020-01-05T00:00:00Z created — fixture"],
            )
            (directory / "epic.md").write_text(
                epics.render_epic(value), encoding="utf-8", newline="\n"
            )

    def test_start_approval_survives_stack_and_epic_dispatch(self) -> None:
        for epic, root, expected in (
            (False, False, "task/sibling"),
            (True, False, "task/parent"),
            (True, True, "epic-base"),
        ):
            with self.subTest(epic=epic, root=root):
                (self.task / "gates.jsonl").unlink(missing_ok=True)
                self.set_state("planned", 0)
                self.link_run(epic=epic, root=root, parent_phase="approved")
                self.approve()
                original = gate.log_entries(self.task)[-1]["attempt"]
                self.parent("parent", "done")
                self.user_action("grant", ceiling=4)
                self.call("rebase", base=expected)
                before = (self.task / "status.md").read_bytes()
                repeat = self.call("rebase", base=expected)
                self.assertEqual(before, (self.task / "status.md").read_bytes())
                self.assertEqual(repeat["attempt"], original)
                self.assertEqual(gate.status(self.task)[1]["base"], expected)
                self.call("transition", target="baseline", worktree=".work/t1/worktree")
                self.call("baseline", number=0)
                self.evidence(0)
                self.call("prepare", number=1)
                self.call("transition", target="implementing", number=1)
                self.call("implement", number=1)
                self.call("transition", target="checking")
                self.call("check", number=1)
                self.evidence(1)
                self.call("transition", target="reviewing")
                self.review(1)
                self.call("transition", target="review-approved")
                self.call("finish")
                snapshot = gate.record_digest(self.task)
                self.call("finish")
                self.assertEqual(snapshot, gate.record_digest(self.task))
                self.assertEqual(
                    sum(e["action"] == "approve" for e in gate.log_entries(self.task)),
                    1,
                )
                self.assertIn(b"fixture text that must survive", before)

    def test_cli_rebase_checks_explicit_local_refs(self) -> None:
        self.approve()
        with patch("builtins.print"):
            self.assertEqual(
                gate.main(
                    ["rebase", "--task-dir", str(self.task), "--base", "task/sibling"]
                ),
                0,
            )
        self.assertEqual(
            [call[0] for call in self.git_calls],
            [
                ["git", "check-ref-format", "refs/heads/task/t1"],
                ["git", "show-ref", "--verify", "--quiet", "refs/heads/task/t1"],
                ["git", "check-ref-format", "refs/heads/task/sibling"],
                ["git", "show-ref", "--verify", "--quiet", "refs/heads/task/sibling"],
            ],
        )
        for _, kwargs in self.git_calls:
            # Windows runners expose temp dirs by 8.3 short name; compare resolved paths.
            self.assertEqual(Path(kwargs["cwd"]).resolve(), self.project.resolve())
            self.assertFalse(kwargs.get("shell", False))

    def test_new_prompt_grant_after_rebase_uses_resolved_attempt(self) -> None:
        self.approve()
        identity = gate.log_entries(self.task)[-1]["attempt"]
        self.call("rebase", base="task/sibling")
        self.assertIsNone(
            gate.hook(
                {
                    **PROMPT,
                    "cwd": str(self.project),
                    "prompt": "/task-flow:task-grant t1 4",
                },
                home=self.home,
            )
        )
        pending = json.loads(witness.location(self.task, "grant").read_bytes())
        self.assertEqual(pending["attempt"], identity)
        self.assertEqual(
            self.call("grant", source="user", ceiling=4)["attempt"], identity
        )

    def test_git_verification_errors_refuse_without_status_mutation(self) -> None:
        self.approve()
        before = (self.task / "status.md").read_bytes()
        for code in (1, 128):
            with (
                self.subTest(code=code),
                patch(
                    "phase_gate.subprocess.run",
                    return_value=gate.subprocess.CompletedProcess([], code),
                ),
            ):
                with self.assertRaisesRegex(gate.Refusal, "verify local branch"):
                    self.call("rebase", base="task/sibling")
                self.assertEqual(before, (self.task / "status.md").read_bytes())

    def test_refusals_preserve_status(self) -> None:
        self.approve()
        status = (self.task / "status.md").read_bytes()
        log = (self.task / "gates.jsonl").read_bytes()
        run = (self.run / "run.md").read_bytes()
        cases = (
            "approval",
            "base",
            "branch-missing",
            "membership",
            "ambiguous",
            "paused",
            "stopped",
            "parent",
            "breaker",
            "phase",
            "round",
            "metadata",
            "directory",
            "task-branch",
            "plan",
            "branch",
            "unrecorded-base",
            "retry",
        )
        for case in cases:
            with self.subTest(case=case):
                self.write("plan.md", PLAN)
                (self.task / "status.md").write_bytes(status)
                (self.task / "gates.jsonl").write_bytes(log)
                (self.run / "run.md").write_bytes(run)
                self.parent("parent", "done")
                self.refs.add("task/sibling")
                self.refs.discard("task/t1")
                other = self.run.parent / "r2"
                if other.exists():
                    (other / "run.md").unlink()
                    other.rmdir()
                if case == "approval":
                    (self.task / "gates.jsonl").write_bytes(b"")
                elif case == "branch-missing":
                    self.refs.remove("task/sibling")
                elif case == "membership":
                    (self.run / "run.md").write_text(
                        run.decode()
                        .replace("\r\n", "\n")
                        .replace("| 3 | t1 | parent | 0 |\n", ""),
                        encoding="utf-8",
                    )
                elif case == "ambiguous":
                    other.mkdir()
                    (other / "run.md").write_bytes(run)
                elif case in ("paused", "stopped", "breaker"):
                    change = (
                        run.decode()
                        .replace("\r\n", "\n")
                        .replace("state: running", f"state: {case}")
                        if case != "breaker"
                        else run.decode()
                        .replace("\r\n", "\n")
                        .replace("budget: none", "budget: 1")
                    )
                    (self.run / "run.md").write_text(change, encoding="utf-8")
                elif case == "parent":
                    self.parent("parent", "approved")
                elif case in (
                    "phase",
                    "round",
                    "metadata",
                    "branch",
                    "unrecorded-base",
                ):
                    old, new = {
                        "phase": ("phase: approved", "phase: baseline"),
                        "round": ("round: 0", "round: 1"),
                        "metadata": ("worktree: none", "worktree: .work/t1/worktree"),
                        "branch": ("branch: task/t1", "branch: task/other"),
                        "unrecorded-base": ("base: main", "base: task/parent"),
                    }[case]
                    self.write("status.md", status.decode().replace(old, new))
                elif case == "directory":
                    (self.task / "worktree").mkdir()
                elif case == "task-branch":
                    self.refs.add("task/t1")
                elif case == "plan":
                    self.write(
                        "plan.md", PLAN.replace("Exercise gates.", "Changed plan.")
                    )
                elif case == "retry":
                    archive = (
                        self.task.parent
                        / "_epics"
                        / "demo"
                        / "attempts"
                        / "t1"
                        / "attempt-1"
                    )
                    archive.mkdir(parents=True)
                    (archive / "spend.md").write_text("fixture", encoding="utf-8")
                    self.write(
                        "status.md",
                        status.decode().replace(
                            "- created",
                            "- created\n- round reset to 0 for attempt 1 of epic demo — authorized by the user ",
                        ),
                    )
                before = (self.task / "status.md").read_bytes()
                with self.assertRaises(gate.Refusal):
                    self.call(
                        "rebase", base="wrong" if case == "base" else "task/sibling"
                    )
                self.assertEqual(before, (self.task / "status.md").read_bytes())
                if (self.task / "worktree").exists():
                    (self.task / "worktree").rmdir()

    def test_append_failure_and_exact_publication_replay(self) -> None:
        self.approve()
        before = (self.task / "status.md").read_bytes()
        with (
            patch.object(gate, "append", side_effect=OSError("disk full")),
            self.assertRaises(gate.Refusal),
        ):
            self.call("rebase", base="task/sibling")
        self.assertEqual(before, (self.task / "status.md").read_bytes())
        with (
            patch.object(gate, "publish", side_effect=OSError("sharing")),
            self.assertRaises(gate.Refusal),
        ):
            self.call("rebase", base="task/sibling")
        self.assertEqual(before, (self.task / "status.md").read_bytes())
        pending = gate.log_entries(self.task)[-1]
        with self.assertRaises(gate.Refusal):
            self.call("transition", target="baseline")
        with self.assertRaises(gate.Refusal):
            self.call("rebase", base="task/parent")
        self.call("rebase", base="task/sibling")
        self.assertIn(pending["time"], gate.read(self.task / "status.md"))
        self.assertEqual(sum("rebase" in e for e in gate.log_entries(self.task)), 1)

    def test_tampered_links_and_identity_cannot_authorize(self) -> None:
        self.approve()
        self.call("rebase", base="task/sibling")
        status = (self.task / "status.md").read_bytes()
        original = gate.log_entries(self.task)
        for key, value in (
            ("new_attempt", "0" * 64),
            ("schema", "base-change/2"),
            ("branch", "task/other"),
        ):
            with self.subTest(key=key):
                entries = json.loads(json.dumps(original))
                entries[-1]["rebase"][key] = value
                self.write(
                    "gates.jsonl", "".join(json.dumps(e) + "\n" for e in entries)
                )
                with self.assertRaises(gate.Refusal):
                    self.call("transition", target="baseline")
                self.assertEqual(status, (self.task / "status.md").read_bytes())
        self.write("gates.jsonl", json.dumps(original[-1]) + "\n")
        with self.assertRaisesRegex(gate.Refusal, "disconnected"):
            self.call("baseline")
        self.write("gates.jsonl", "".join(json.dumps(e) + "\n" for e in original))
        self.write("plan.md", PLAN + "\nchanged plan bytes\n")
        with self.assertRaises(gate.Refusal):
            self.call("transition", target="baseline")
        self.write("plan.md", PLAN)
        for old, new in (
            ("base: task/sibling", "base: main"),
            ("base: task/sibling", "base: unrelated"),
            ("branch: task/t1", "branch: other"),
        ):
            self.write(
                "status.md",
                status.decode().replace(old, new) + "fabricated rebase History\n",
            )
            with self.assertRaises(gate.Refusal):
                self.call("transition", target="baseline")
            with self.assertRaises(gate.Refusal):
                self.call("rebase", base="task/sibling")

    def test_baseline_evidence_and_legacy_rebase(self) -> None:
        self.approve()
        self.call("transition", target="baseline")
        text = gate.read(self.task / "status.md").replace(
            "phase: baseline", "phase: approved"
        )
        self.write("status.md", text)
        with self.assertRaisesRegex(gate.Refusal, "baseline has already"):
            self.call("rebase", base="task/sibling")
        self.config.unlink()
        before = (self.task / "status.md").read_bytes()
        self.assertEqual(self.call("rebase", base="anything")["reason"], "legacy")
        self.assertEqual(before, (self.task / "status.md").read_bytes())

    def test_pending_change_revalidates_run_plan_and_identity(self) -> None:
        self.approve()
        with (
            patch.object(gate, "publish", side_effect=OSError("interrupted")),
            self.assertRaises(gate.Refusal),
        ):
            self.call("rebase", base="task/sibling")
        status = gate.read(self.task / "status.md")
        run = gate.read(self.run / "run.md")
        for case in ("plan", "branch", "retry", "base", "run", "missing-ref"):
            with self.subTest(case=case):
                self.write("plan.md", PLAN)
                self.write("status.md", status)
                (self.run / "run.md").write_text(run, encoding="utf-8")
                self.refs.add("task/sibling")
                if case == "plan":
                    self.write("plan.md", PLAN + "\nchanged\n")
                elif case == "branch":
                    self.write(
                        "status.md",
                        status.replace("branch: task/t1", "branch: changed"),
                    )
                elif case == "retry":
                    archive = (
                        self.task.parent
                        / "_epics"
                        / "demo"
                        / "attempts"
                        / "t1"
                        / "attempt-1"
                    )
                    archive.mkdir(parents=True, exist_ok=True)
                    (archive / "spend.md").write_text("fixture", encoding="utf-8")
                    self.write(
                        "status.md",
                        status.replace(
                            "- created",
                            "- created\n- round reset to 0 for attempt 1 of epic demo — authorized by the user ",
                        ),
                    )
                elif case == "base":
                    self.write(
                        "status.md", status.replace("base: main", "base: unrelated")
                    )
                elif case == "run":
                    (self.run / "run.md").write_text(
                        run.replace("state: running", "state: paused"), encoding="utf-8"
                    )
                else:
                    self.refs.remove("task/sibling")
                before = (self.task / "status.md").read_bytes()
                with self.assertRaises(gate.Refusal):
                    self.call("rebase", base="task/sibling")
                self.assertEqual(before, (self.task / "status.md").read_bytes())

    def test_changed_identity_refuses_baseline_and_protected_execution(self) -> None:
        self.approve()
        self.call("rebase", base="task/sibling")
        approved = gate.read(self.task / "status.md")
        self.evidence(0)
        archive = self.task.parent / "_epics" / "demo" / "attempts" / "t1" / "attempt-1"
        archive.mkdir(parents=True)
        (archive / "spend.md").write_text("fixture", encoding="utf-8")
        for case in ("plan", "branch", "retry", "base", "history"):
            with self.subTest(case=case):
                self.write("plan.md", PLAN + ("\nchanged\n" if case == "plan" else ""))
                text = approved
                if case == "branch":
                    text = text.replace("branch: task/t1", "branch: other")
                elif case == "retry":
                    text = text.replace(
                        "- created",
                        "- created\n- round reset to 0 for attempt 1 of epic demo — authorized by the user ",
                    )
                elif case in ("base", "history"):
                    text = text.replace("base: task/sibling", "base: unrelated")
                    if case == "history":
                        text = text.replace(
                            "\n## Log\n",
                            "\n- 2020-01-05T00:00:00Z rebase — task/sibling → unrelated; phase gate\n## Log\n",
                        )
                self.write("status.md", text)
                for action, kwargs in (
                    ("rebase", {"base": "task/sibling"}),
                    ("transition", {"target": "baseline"}),
                ):
                    before = (self.task / "status.md").read_bytes()
                    with self.assertRaisesRegex(gate.Refusal, IDENTITY_CHANGED):
                        self.call(action, **kwargs)
                    self.assertEqual(before, (self.task / "status.md").read_bytes())
                self.write(
                    "status.md",
                    text.replace("phase: approved", "phase: implementing").replace(
                        "round: 0", "round: 1"
                    ),
                )
                with self.assertRaisesRegex(gate.Refusal, IDENTITY_CHANGED):
                    self.call("implement", number=1)

    def test_human_tokens_grant_ceiling_and_multiple_links(self) -> None:
        self.approve()
        original = gate.log_entries(self.task)[-1]["attempt"]
        self.user_action("grant", ceiling=4)
        self.call("rebase", base="task/sibling")
        # A later dispatch may change the ordinary stack again before isolation.
        self.parent("sibling", "approved")
        # To keep dispatch eligible, remove the now-unfinished unrelated row.
        path = self.run / "run.md"
        path.write_text(
            gate.read(path)
            .replace("| 2 | sibling | - | 0 |\n", "")
            .replace("| 3 | t1", "| 2 | t1"),
            encoding="utf-8",
        )
        self.call("rebase", base="task/parent")
        text, fields = gate.status(self.task)
        self.assertEqual(
            gate.resolved_attempt(text, fields, self.task, gate.log_entries(self.task)),
            original,
        )
        # An old-base rollback cannot select an earlier link for replay.
        completed = gate.read(self.task / "status.md")
        self.write("status.md", completed.replace("base: task/parent", "base: main"))
        with self.assertRaises(gate.Refusal):
            self.call("rebase", base="task/sibling")
        self.write("status.md", completed)
        self.call("transition", target="baseline")
        self.evidence(0)
        self.call("transition", target="implementing", number=1)
        for number in range(1, 4):
            self.call("transition", target="checking")
            self.evidence(number)
            self.call("transition", target="reviewing")
            self.review(number, "CHANGES_REQUESTED")
            self.call("transition", target="implementing", number=number + 1)
        self.call("implement", number=4)
        self.call("transition", target="checking")
        self.evidence(4)
        self.call("transition", target="reviewing")
        self.review(4, "CHANGES_REQUESTED")
        with self.assertRaisesRegex(gate.Refusal, "round cap"):
            self.call("transition", target="implementing", number=5)


class PublicationSnapshotTest(GateFixture):
    def test_opt_in_snapshots_before_review_and_refuses_capture_failure(self) -> None:
        self.start()
        self.evidence(1)
        self.call("transition", target="checking")
        self.config.write_text(
            'preset = "supervised"\n[publish]\nenabled = true\nrepository = "owner/repo"\nremote = "origin"\ncredential_env = "TASK_FLOW_PUBLISH_TOKEN"\n',
            encoding="utf-8",
        )
        with patch(
            "publish_task.capture_review", side_effect=ValueError("source changed")
        ) as capture:
            with self.assertRaisesRegex(gate.Refusal, "source changed"):
                self.call("transition", target="reviewing")
            capture.assert_called_once()
        self.assertEqual(gate.status(self.task)[1]["phase"], "checking")
        with patch("publish_task.capture_review") as capture:
            self.call("transition", target="reviewing")
            capture.assert_called_once()


@unittest.skipIf(shutil.which("git") is None, "git is not installed")
class InPlaceBranchTest(GateFixture):
    """`worktree: none` tasks run only on task/<id>, checked out in the root."""

    real_branch_check = True

    def setUp(self) -> None:
        super().setUp()
        self.git("init", "-q", "-b", "main")
        for key, value in (
            ("user.name", "t"),
            ("user.email", "t@example.com"),
            ("commit.gpgsign", "false"),
            ("core.autocrlf", "false"),
        ):
            self.git("config", key, value)
        (self.project / ".git" / "info" / "exclude").write_text(
            ".work/\n", encoding="utf-8"
        )
        (self.project / "a.txt").write_text("base\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.approve()

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.project), *args],
            capture_output=True,
            encoding="utf-8",
            check=True,
        ).stdout.strip()

    def head(self) -> str:
        return self.git("symbolic-ref", "--short", "HEAD")

    def phase(self) -> str:
        return gate.status(self.task)[1]["phase"]

    def test_create_branch_records_baseline_and_is_reusable(self) -> None:
        self.assertEqual(gate.main(["create-branch", "--task-dir", str(self.task)]), 0)
        self.assertEqual(self.head(), "task/t1")
        self.assertEqual(
            self.git("rev-parse", "task/t1"), self.git("rev-parse", "main")
        )
        self.assertEqual(self.phase(), "baseline")
        last = gate.log_entries(self.task)[-1]
        self.assertEqual((last["action"], last["allowed"]), ("transition", True))
        self.assertEqual(last["after"], {"phase": "baseline", "round": 0})
        # Re-entry at baseline switches back to the existing branch, never re-creates it.
        (self.project / "a.txt").write_text("task\n", encoding="utf-8")
        self.git("commit", "-q", "-am", "task work")
        tip = self.git("rev-parse", "task/t1")
        self.git("switch", "-q", "main")
        self.assertEqual(gate.create_branch(self.task), "task/t1")
        self.assertEqual(
            (self.head(), self.git("rev-parse", "task/t1")), ("task/t1", tip)
        )
        self.evidence(0)
        self.call("transition", target="implementing", number=1)
        self.call("implement", number=1)
        self.assertEqual(self.phase(), "implementing")

    def test_missing_branch_refused(self) -> None:
        with self.assertRaisesRegex(gate.Refusal, "task/t1 does not exist"):
            self.call("transition", target="baseline")
        self.assertEqual(self.phase(), "approved")
        self.assertFalse(gate.log_entries(self.task)[-1]["allowed"])
        # The gate refuses later phases too when the branch disappears mid-task.
        gate.create_branch(self.task)
        self.evidence(0)
        self.git("switch", "-q", "main")
        self.git("branch", "-D", "task/t1")
        with self.assertRaisesRegex(gate.Refusal, "task/t1 does not exist"):
            self.call("transition", target="implementing", number=1)
        self.assertEqual(self.phase(), "baseline")

    def test_wrong_branch_checked_out_refused(self) -> None:
        gate.create_branch(self.task)
        self.evidence(0)
        self.git("switch", "-q", "main")
        with self.assertRaisesRegex(gate.Refusal, "checked out"):
            self.call("transition", target="implementing", number=1)
        self.git("switch", "-q", "--detach", "task/t1")
        with self.assertRaisesRegex(gate.Refusal, "checked out"):
            self.call("baseline", number=0)
        self.git("switch", "-q", "task/t1")
        self.call("transition", target="implementing", number=1)
        self.git("switch", "-q", "main")
        with self.assertRaisesRegex(gate.Refusal, "checked out"):
            self.call("implement", number=1)
        self.git("switch", "-q", "task/t1")
        self.call("transition", target="checking")
        self.git("switch", "-q", "main")
        with self.assertRaisesRegex(gate.Refusal, "checked out"):
            self.call("check", number=1)

    def test_dirty_root_refused(self) -> None:
        (self.project / "a.txt").write_text("uncommitted\n", encoding="utf-8")
        with self.assertRaisesRegex(gate.Refusal, "uncommitted changes .*a.txt"):
            gate.create_branch(self.task)
        (self.project / "a.txt").write_text("base\n", encoding="utf-8")
        (self.project / "new.txt").write_text("untracked\n", encoding="utf-8")
        self.assertEqual(gate.main(["create-branch", "--task-dir", str(self.task)]), 2)
        self.assertEqual(self.head(), "main")
        self.assertFalse(gate.local_branch(self.task, "task/t1"))
        self.assertEqual(self.phase(), "approved")

    def test_existing_branch_off_the_base_refused(self) -> None:
        self.git("branch", "task/t1")
        (self.project / "a.txt").write_text("main moved\n", encoding="utf-8")
        self.git("commit", "-q", "-am", "main moved")
        self.git("switch", "-q", "task/t1")
        (self.project / "a.txt").write_text("elsewhere\n", encoding="utf-8")
        self.git("commit", "-q", "-am", "diverged")
        self.git("switch", "-q", "main")
        with self.assertRaisesRegex(gate.Refusal, "does not descend from main"):
            gate.create_branch(self.task)
        self.assertEqual(self.head(), "main")


class LandedCloseTest(GateFixture):
    """`close --landed`: a stopped task whose work was merged by hand becomes done."""

    def setUp(self) -> None:
        super().setUp()
        git = [
            "git",
            "-C",
            str(self.project),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "core.autocrlf=false",
        ]
        subprocess.run(
            ["git", "init", "-q", "-b", "main", str(self.project)], check=True
        )
        (self.project / "a.txt").write_bytes(b"a\n")
        subprocess.run([*git, "add", "a.txt"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "landed"], check=True)
        self.landed = self.rev("HEAD")
        subprocess.run([*git, "switch", "-q", "-c", "side"], check=True)
        subprocess.run(
            [*git, "commit", "-q", "--allow-empty", "-m", "side"], check=True
        )
        self.side = self.rev("HEAD")
        subprocess.run([*git, "switch", "-q", "main"], check=True)

    def rev(self, name: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.project), "rev-parse", name],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def escalate(self) -> None:
        self.config.write_text("max_rounds = 1\n", encoding="utf-8")
        self.start()
        self.evidence(1)
        self.review(1, "CHANGES_REQUESTED", failed_ac=True)
        self.set_state("reviewing", 1)
        self.call("transition", target="escalated")

    def prompt(self, commit: str, **changes: object) -> str | None:
        return gate.hook(
            {
                **PROMPT,
                "cwd": str(self.project),
                "prompt": f"/task-flow:task-close t1 {commit}",
                **changes,
            },
            home=self.home,
        )

    def close(self, commit: str, source: str = "user") -> dict:
        return self.call("close", source=source, landed=commit)

    def test_happy_path_records_landed_commit(self) -> None:
        import doctor
        import task_list

        self.escalate()
        self.assertIsNone(self.prompt(self.landed[:12]))
        event = self.close(self.landed[:12])
        self.assertEqual(
            event["landed"],
            {"schema": "landed/1", "commit": self.landed, "into": "main"},
        )
        self.assertEqual(event["authorization"]["channel"], "user-prompt")
        self.assertEqual(event["after"], {"phase": "done", "round": 1})
        text, fields = gate.status(self.task)
        self.assertEqual((fields["phase"], fields["round"]), ("done", 1))
        self.assertIn(
            f"landed outside task-flow — {self.landed[:12]} on main; closed by user",
            text,
        )
        self.assertIn("fixture text that must survive", text)
        self.assertEqual(gate.log_entries(self.task)[-1]["landed"], event["landed"])
        shown = task_list.load_task(self.task / "status.md", {})
        self.assertEqual(shown["shown"], "done (landed by hand)")
        row = doctor.check_tasks(self.project)
        self.assertEqual(row.result, "PASS")
        self.assertIn("1 landed by hand: t1", row.detail)
        # The evidence is single use, and a done task cannot be closed again.
        with self.assertRaises(gate.Refusal):
            self.close(self.landed)

    def test_close_from_blocked_round_zero(self) -> None:
        self.approve()
        self.set_state("blocked", 0)
        self.assertIsNone(self.prompt(self.landed))
        self.close(self.landed)
        fields = gate.status(self.task)[1]
        self.assertEqual((fields["phase"], fields["round"]), ("done", 0))

    def test_refused_without_user_evidence(self) -> None:
        self.escalate()
        before = (self.task / "status.md").read_bytes()
        with self.assertRaisesRegex(gate.Refusal, "authorization"):
            self.close(self.landed)
        self.assertFalse(gate.log_entries(self.task)[-1]["allowed"])
        self.assertIsNone(self.prompt(self.landed))
        for source in ("policy", "--auto"):
            with self.assertRaisesRegex(gate.Refusal, "user's prompt evidence"):
                self.close(self.landed, source=source)
        with patch("sys.stdout"), patch("sys.stderr"):
            self.assertEqual(
                gate.main(["close", "--task-dir", str(self.task), "--source", "user"]),
                2,
            )
        self.assertEqual((self.task / "status.md").read_bytes(), before)
        # A prompt from a subagent never issues evidence.
        witness.location(self.task, "close").unlink()
        self.assertIsNotNone(
            self.prompt(self.landed, agent_type="task-flow:implementer")
        )
        self.assertFalse(witness.location(self.task, "close").exists())

    def test_refused_with_commit_not_on_base(self) -> None:
        self.escalate()
        before = (self.task / "status.md").read_bytes()
        for commit in (self.side, "deadbeef"):
            self.assertIsNotNone(self.prompt(commit))
            self.assertFalse(witness.location(self.task, "close").exists())
        # A ref name is not the command: an ordinary prompt, and no evidence.
        self.assertIsNone(self.prompt("main"))
        self.assertFalse(witness.location(self.task, "close").exists())
        with self.assertRaisesRegex(gate.Refusal, "not on the recorded base"):
            self.close(self.side)
        # Evidence for one commit does not close the task with another.
        self.assertIsNone(self.prompt(self.landed))
        subprocess.run(
            [
                "git",
                "-C",
                str(self.project),
                "update-ref",
                "refs/heads/main",
                self.side,
            ],
            check=True,
        )
        with self.assertRaisesRegex(gate.Refusal, "commit"):
            self.close(self.side)
        self.assertEqual((self.task / "status.md").read_bytes(), before)

    def test_refused_from_other_phases(self) -> None:
        for phase, number in (
            ("planned", 0),
            ("approved", 0),
            ("implementing", 1),
            ("reviewing", 1),
            ("review-approved", 1),
            ("done", 1),
            ("frozen", 0),
        ):
            with self.subTest(phase=phase):
                self.set_state(phase, number, logged=False)
                (self.task / "gates.jsonl").unlink(missing_ok=True)
                self.assertIsNotNone(self.prompt(self.landed))
                with self.assertRaisesRegex(gate.Refusal, "escalated or blocked"):
                    self.close(self.landed)
                self.assertEqual(gate.status(self.task)[1]["phase"], phase)

    def test_close_resolves_open_inbox_items(self) -> None:
        import inbox

        self.escalate()
        work = self.project / ".work"
        for kind in ("blocked", "grant", "merge", "question"):
            inbox.add(work, "t1", kind, "why", "command", [])
        self.assertIsNone(self.prompt(self.landed))
        self.close(self.landed)
        remaining = {i["kind"] for i in inbox.open_items(work) if i["task"] == "t1"}
        self.assertEqual(remaining, {"question"})
        self.assertEqual(len(list((work / "_inbox" / "resolved").glob("t1-*"))), 3)

    def test_forged_landed_evidence_refuses(self) -> None:
        self.escalate()
        self.assertIsNone(self.prompt(self.landed))
        self.close(self.landed)
        path = self.task / "gates.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines()
        forged = json.loads(lines[-1])
        forged["landed"]["schema"] = "landed/2"
        path.write_text(
            "\n".join([*lines[:-1], json.dumps(forged)]) + "\n", encoding="utf-8"
        )
        with self.assertRaisesRegex(gate.Refusal, "landed evidence"):
            gate.log_entries(self.task)


class FixLoopTest(GateFixture):
    """The in-round fix loop: `fix` moves checking back to implementing at one round."""

    def policy(self, text: str) -> None:
        self.config.write_text('preset = "supervised"\n' + text, encoding="utf-8")

    def checked(self, number: int = 1, result: str = "FAIL") -> None:
        """Implement and check round `number` (round 1 starts the task)."""
        if number == 1:
            self.start()
        self.call("implement", number=number)
        self.call("transition", target="checking")
        self.evidence(number, result, "ERROR: test_new")

    def state(self) -> tuple[str, int]:
        fields = gate.status(self.task)[1]
        return fields["phase"], fields["round"]

    def test_fix_after_an_introduced_failure_keeps_the_round(self) -> None:
        self.checked()
        raw = (self.task / "checks-1.md").read_bytes()
        self.call("fix")
        self.assertEqual(self.state(), ("implementing", 1))
        self.assertFalse((self.task / "checks-1.md").exists())
        self.assertEqual((self.task / "checks-1-try1.md").read_bytes(), raw)
        text = (self.task / "status.md").read_text(encoding="utf-8")
        self.assertIn("implementing — round 1, fix 1; phase gate", text)
        self.assertIn("fixture text that must survive", text)
        event = gate.log_entries(self.task)[-1]
        self.assertEqual(event["action"], "fix")
        self.assertEqual(
            event["fix"], {"schema": "fix/1", "try": 1, "checks": gate.digest(raw)}
        )
        self.assertEqual(event["before"], {"phase": "checking", "round": 1})
        self.assertEqual(event["after"], {"phase": "implementing", "round": 1})
        self.assertEqual(gate.fix_try(self.task), 1)
        import doctor
        import task_list

        shown = task_list.load_task(self.task / "status.md", {})
        self.assertEqual((shown["round"], shown["shown_round"]), ("1", "1, fix 1"))
        self.assertIn(
            "1 implementing (t1 round 1, fix 1)",
            doctor.check_tasks(self.project).detail,
        )
        # The fix try implements and checks with the same evidence as a round.
        self.call("implement", number=1)
        self.call("transition", target="checking")
        self.assertEqual(gate.fix_try(self.task), 1)
        self.evidence(1)
        self.call("transition", target="reviewing")
        self.assertEqual(gate.fix_try(self.task), 0)
        self.review(1)
        # stopped() reads only the round-end checks-1.md, never the try file.
        self.assertEqual(gate.stopped(self.task, 1, PLAN, ["python -V"], 3), "APPROVED")
        self.call("transition", target="review-approved")
        self.assertEqual(self.state(), ("review-approved", 1))

    def test_no_or_only_pre_existing_failures_refuse(self) -> None:
        self.checked(result="PASS")
        before = (self.task / "status.md").read_bytes()
        with self.assertRaisesRegex(gate.Refusal, "introduced failure"):
            self.call("fix")
        self.assertEqual((self.task / "status.md").read_bytes(), before)
        refused = gate.log_entries(self.task)[-1]
        self.assertEqual((refused["action"], refused["allowed"]), ("fix", False))
        self.assertNotIn("fix", refused)
        # A failure that already failed on the base is pre-existing: no fix try.
        self.evidence(0, "FAIL", "ERROR: test_one")
        self.evidence(1, "FAIL", "ERROR: test_one")
        with self.assertRaisesRegex(gate.Refusal, "pre-existing failures never"):
            self.call("fix")
        self.assertEqual(self.state(), ("checking", 1))
        self.assertTrue((self.task / "checks-1.md").is_file())

    def test_fix_attempts_bound_each_round(self) -> None:
        self.checked()
        self.call("fix")
        self.call("implement", number=1)
        self.call("transition", target="checking")
        self.evidence(1, "FAIL", "ERROR: test_other")
        with self.assertRaisesRegex(gate.Refusal, "no further fix try in round 1"):
            self.call("fix")
        self.assertEqual(self.state(), ("checking", 1))
        # A higher limit allows a second try, then refuses the third.
        self.policy("fix_attempts = 2\n")
        self.call("fix")
        self.assertTrue((self.task / "checks-1-try2.md").is_file())
        self.call("implement", number=1)
        self.call("transition", target="checking")
        self.evidence(1, "FAIL", "ERROR: test_third")
        with self.assertRaisesRegex(gate.Refusal, "no further fix try"):
            self.call("fix")
        # The tries never count as rounds: round 2 starts its own allowance.
        self.call("transition", target="reviewing")
        self.review(1, "CHANGES_REQUESTED")
        self.call("transition", target="implementing", number=2)
        self.checked(2)
        self.call("fix")
        self.assertEqual(self.state(), ("implementing", 2))
        self.assertTrue((self.task / "checks-2-try1.md").is_file())
        self.assertEqual(gate.fix_try(self.task), 1)

    def test_zero_turns_the_loop_off_and_legacy_refuses(self) -> None:
        self.policy("fix_attempts = 0\n")
        self.checked()
        with self.assertRaisesRegex(gate.Refusal, "fix_attempts is 0"):
            self.call("fix")
        self.assertEqual(self.state(), ("checking", 1))
        self.config.unlink()
        with self.assertRaisesRegex(gate.Refusal, "requires configured policy"):
            self.call("fix")

    def test_refused_from_other_phases_and_plain_transition_still_refused(
        self,
    ) -> None:
        self.start()
        self.evidence(1, "FAIL", "ERROR: test_new")
        for phase in ("implementing", "reviewing"):
            with self.subTest(phase=phase):
                self.set_state(phase, 1)
                with self.assertRaisesRegex(gate.Refusal, "phase checking"):
                    self.call("fix")
        self.set_state("checking", 1)
        with self.assertRaisesRegex(gate.Refusal, "current round"):
            self.call("fix", number=2)
        for number in (1, 2):
            with self.assertRaisesRegex(gate.Refusal, "illegal phase jump"):
                self.call("transition", target="implementing", number=number)
        self.assertEqual(self.state(), ("checking", 1))
        self.assertEqual(gate.fix_try(self.task), 0)

    def test_resume_after_a_crash_completes_the_same_try(self) -> None:
        self.policy("fix_attempts = 2\n")
        self.checked()
        with (
            patch.object(gate, "move_fix_evidence", side_effect=OSError("crash")),
            self.assertRaises(gate.Refusal),
        ):
            self.call("fix")
        # The decision is logged; the checks file and status.md are untouched.
        self.assertEqual(self.state(), ("checking", 1))
        self.assertTrue((self.task / "checks-1.md").is_file())
        self.call("fix")
        self.assertEqual(self.state(), ("implementing", 1))
        self.assertTrue((self.task / "checks-1-try1.md").is_file())
        self.assertEqual(gate.fix_try(self.task), 1)
        # A crash after the move and before status.md completes without a new try.
        self.call("implement", number=1)
        self.call("transition", target="checking")
        self.evidence(1, "FAIL", "ERROR: test_other")
        with (
            patch.object(gate, "publish", side_effect=OSError("crash")),
            self.assertRaises(gate.Refusal),
        ):
            self.call("fix")
        self.assertEqual(self.state(), ("checking", 1))
        self.assertFalse((self.task / "checks-1.md").exists())
        self.call("fix")
        self.assertEqual(self.state(), ("implementing", 1))
        self.assertEqual(gate.fix_try(self.task), 2)
        tries = gate.fix_events(
            gate.log_entries(self.task), gate.log_entries(self.task)[-1]["attempt"], 1
        )
        self.assertEqual(sorted({e["fix"]["try"] for e in tries}), [1, 2])

    def test_crash_then_a_check_still_completes_the_same_try(self) -> None:
        self.policy("fix_attempts = 2\n")
        self.checked()
        with (
            patch.object(gate, "move_fix_evidence", side_effect=OSError("crash")),
            self.assertRaises(gate.Refusal),
        ):
            self.call("fix")
        # A check action in between logs a checking decision; still the same try.
        self.call("check", number=1)
        self.call("fix")
        self.assertEqual(self.state(), ("implementing", 1))
        tries = gate.fix_events(
            gate.log_entries(self.task), gate.log_entries(self.task)[-1]["attempt"], 1
        )
        self.assertEqual({e["fix"]["try"] for e in tries}, {1})

    def test_changed_checks_after_a_crash_refuse_before_logging(self) -> None:
        self.checked()
        with (
            patch.object(gate, "move_fix_evidence", side_effect=OSError("crash")),
            self.assertRaises(gate.Refusal),
        ):
            self.call("fix")
        self.evidence(1, "FAIL", "ERROR: test_rewritten")
        allowed = sum(e["allowed"] for e in gate.log_entries(self.task))
        with self.assertRaisesRegex(gate.Refusal, "changed before it was completed"):
            self.call("fix")
        # Refused as a decision: no further allowed fix event, nothing moved.
        self.assertEqual(
            sum(e["allowed"] for e in gate.log_entries(self.task)), allowed
        )
        self.assertFalse((self.task / "checks-1-try1.md").exists())
        self.assertEqual(self.state(), ("checking", 1))

    def test_publication_snapshot_moves_aside_even_over_a_stale_copy(self) -> None:
        self.checked()
        raw = (self.task / "checks-1.md").read_bytes()
        self.write("publication-check-1.md", "current snapshot\n")
        self.write("publication-check-1-try1.md", "stale copy\n")
        gate.move_fix_evidence(self.task, 1, 1, gate.digest(raw))
        self.assertFalse((self.task / "publication-check-1.md").exists())
        self.assertEqual(
            (self.task / "publication-check-1-try1.md").read_text(encoding="utf-8"),
            "current snapshot\n",
        )
        self.assertTrue((self.task / "checks-1-try1.md").is_file())

    def test_fix_count_restarts_with_each_round_start(self) -> None:
        def entry(action, before, after, **extra):
            return {
                "action": action,
                "allowed": True,
                "attempt": "a",
                "before": {"phase": before[0], "round": before[1]},
                "after": {"phase": after[0], "round": after[1]},
                **extra,
            }

        fix = {"fix": {"schema": "fix/1", "try": 1, "checks": "0" * 64}}
        start = entry("transition", ("baseline", 0), ("implementing", 1))
        tried = entry("fix", ("checking", 1), ("implementing", 1), **fix)
        resumed = entry("transition", ("implementing", 1), ("implementing", 1))
        # A re-plan restarts at baseline round 0, so round 1 starts again.
        restart = entry("transition", ("baseline", 0), ("implementing", 1))
        self.assertEqual(gate.fix_events([start, tried, resumed], "a", 1), [tried])
        self.assertEqual(gate.fix_events([start, tried, restart], "a", 1), [])
        self.assertEqual(gate.fix_events([start, tried], "other", 1), [])

    def test_tamper_and_forged_fix_evidence_are_detected(self) -> None:
        self.checked()
        self.call("fix")
        # A hand edit past the fix try is refused and parked.
        self.set_state("reviewing", 1, logged=False)
        with self.assertRaisesRegex(
            gate.Refusal, "phase reviewing \\(log: implementing\\)"
        ):
            self.call("implement")
        self.set_state("implementing", 1, logged=False)
        self.call("implement")
        path = self.task / "gates.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines()
        index = max(i for i, line in enumerate(lines) if '"action": "fix"' in line)
        original = json.loads(lines[index])
        for change in (
            lambda e: e["fix"].update(attempt=4) or e["fix"].pop("try"),
            lambda e: e["fix"].update({"try": 4}),
            lambda e: e.pop("fix"),
            lambda e: e.update(after={"phase": "implementing", "round": 2}),
            lambda e: e.update(allowed=False),
        ):
            forged = json.loads(json.dumps(original))
            change(forged)
            lines[index] = json.dumps(forged, sort_keys=True)
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(gate.Refusal, "fix evidence"):
                gate.log_entries(self.task)

    def test_cli_names_the_fix_action(self) -> None:
        self.checked()
        with (
            patch.object(Path, "home", return_value=self.home),
            patch.object(gate, "print", create=True) as printed,
        ):
            code = gate.main(["fix", "--task-dir", str(self.task)])
        self.assertIn('"action": "fix"', printed.call_args.args[0])
        self.assertEqual(code, 0)
        self.assertEqual(self.state(), ("implementing", 1))


if __name__ == "__main__":
    unittest.main()
