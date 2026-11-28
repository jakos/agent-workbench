# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Offline test for scripts/verify.py, the CI entry point for the shared check list.

Run: uv run --script plugins/task-flow/tests/test_ci.py

Every fixture is a temporary root — a `.claude/task-flow.release.toml`, a
`.claude/task-flow.md` and a `plugins/task-flow/tests/` folder written by the test — so
no real task folder, this repository's git state, a model or a login is involved. The
subprocess calls are either real `sys.executable -c ...` checks or an injected fake
`popen` factory; the Windows shim path is exercised through `popen_arg`'s `windows`
override, so the test runs unchanged on Linux, macOS and Windows.
"""

import io
import json
import os
import sys
import tempfile
import unittest
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import test_gates
import verify

ROOT = Path(__file__).resolve().parents[3]
PY = sys.executable
TEST_A = "plugins/task-flow/tests/test_a.py"
TEST_B = "plugins/task-flow/tests/test_b.py"


def release_toml(checks: list[list[str]], target: str = "task-flow") -> str:
    """A minimal but strictly valid release config with `checks` as its check list."""
    entries = ",\n".join(
        "  [" + ", ".join(json.dumps(arg) for arg in check) + "]" for check in checks
    )
    return (
        f"[targets.{target}]\n"
        f'tag = "{target}-{{version}}"\n'
        'changelog = "CHANGELOG.md"\n'
        'scope = ["plugins/task-flow"]\n'
        "checks = [\n"
        f"{entries}\n"
        "]\n"
        f"[[targets.{target}.version_files]]\n"
        'path = "plugin.json"\n'
        'format = "json"\n'
        'selector = "version"\n'
    )


def gate_line(argv: list[str]) -> str:
    """One gate-block line for `argv`: every argument quoted, as the shared splitter
    (gates.split_command) refuses shell characters such as ( ) & outside quotes."""
    return " ".join(f'"{arg}"' for arg in argv)


def gate_md(lines: list[str]) -> str:
    return (
        "# task-flow configuration\n\n"
        "## Verification commands\n\n"
        "### python, docs, config, generic\n"
        "```\n" + "\n".join(lines) + "\n```\n"
    )


def make_root(
    base: Path,
    checks: list[list[str]],
    tests: tuple[str, ...] = ("test_a.py",),
    gate: list[str] | None = None,
    config_text: str | None = None,
    gate_text: str | None = None,
) -> Path:
    """A temporary repository root whose two lists hold `checks` in order."""
    (base / ".claude").mkdir(parents=True, exist_ok=True)
    (base / ".claude" / "task-flow.release.toml").write_text(
        release_toml(checks) if config_text is None else config_text, encoding="utf-8"
    )
    lines = [gate_line(check) for check in checks] if gate is None else gate
    (base / ".claude" / "task-flow.md").write_text(
        gate_md(lines) if gate_text is None else gate_text, encoding="utf-8"
    )
    tests_dir = base / "plugins" / "task-flow" / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    for name in tests:
        (tests_dir / name).write_text("# stub\n", encoding="utf-8")
    return base


def run_main(root: Path, *extra: str) -> tuple[int, str, str]:
    """verify.main(["--root", root, *extra]) with captured stdout and stderr."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = verify.main(["--root", str(root), *extra])
    return code, out.getvalue(), err.getvalue()


class RealRepoListTest(unittest.TestCase):
    """The repository's own two lists: parity, completeness, pins, no self-reference."""

    def test_shared_lists_agree_and_cover_every_test_once(self):
        checks = verify.load_checks(ROOT, None, "task-flow")
        gate = verify.gate_argvs(ROOT)
        self.assertEqual(verify.parity_problems(checks, gate), [])
        self.assertEqual(verify.test_guard_problems(checks, ROOT), [])
        self.assertEqual(len(checks), 31)
        listed = verify.listed_tests(checks)
        inherited = [
            "autopilot",
            "inbox",
            "docs",
            "doctor",
            "drivers",
            "gates",
            "guard",
            "implement",
            "launch",
            "models",
            "prune_task",
            "release",
            "rules",
            "task_list",
            "ci",
            "sdlc_status",
            "epics",
            "task_record",
            "cli_driver",
            "role_run",
            "role_contracts",
            "risk",
            "policy",
            "metrics",
            "phase_gate",
            "publish_task",
            "pr_review",
            "sandbox",
        ]
        self.assertEqual(
            listed, [f"plugins/task-flow/tests/test_{name}.py" for name in inherited]
        )
        self.assertEqual(
            listed[listed.index("plugins/task-flow/tests/test_risk.py") + 1],
            "plugins/task-flow/tests/test_policy.py",
        )
        self.assertEqual(len(listed), len(set(listed)), "no duplicate test entry")
        self.assertEqual(sorted(set(listed)), verify.discovered_tests(ROOT))
        self.assertIn("plugins/task-flow/tests/test_ci.py", listed)
        self.assertEqual(listed[-1], "plugins/task-flow/tests/test_sandbox.py")

    def test_pinned_ruff_and_original_validator_present(self):
        checks = verify.load_checks(ROOT, None, "task-flow")
        ruff = [check for check in checks if check[:2] == ["uvx", "ruff==0.17.3"]]
        self.assertEqual(len(ruff), 2)
        paths = [
            "plugins/task-flow/scripts",
            "plugins/task-flow/tests",
            "plugins/task-flow/bench",
        ]
        self.assertEqual(
            ruff,
            [
                ["uvx", "ruff==0.17.3", "check", *paths],
                ["uvx", "ruff==0.17.3", "format", "--check", *paths],
            ],
        )
        start = checks.index(ruff[0])
        self.assertEqual(
            checks[start : start + 3], [*ruff, ["claude", "plugin", "validate", "."]]
        )
        expected_tests = [
            ["uv", "run", "--script", path] for path in verify.listed_tests(checks)
        ]
        self.assertEqual(
            checks,
            [
                *expected_tests[:start],
                *ruff,
                ["claude", "plugin", "validate", "."],
                *expected_tests[start:],
            ],
        )
        for check in checks:
            self.assertNotIn(verify.SELF_PATH, check, "verify.py must not list itself")


class SandboxJobTest(unittest.TestCase):
    """AC12: CI requires the real Linux isolation suite next to the unchanged shared gate."""

    IMAGE = (
        "ghcr.io/astral-sh/uv:python3.14-bookworm-slim@sha256:"
        "e1869b1ddae289d6aa3c76649d0b663c11cb3215371146bf7dce95c821935fea"
    )

    def setUp(self) -> None:
        self.text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8"
        )
        jobs = self.text.split("\njobs:\n", 1)[1]
        self.checks_job = jobs.split("\n  sandbox:\n", 1)[0]
        self.assertIn("\n  sandbox:\n", jobs, "the container integration job exists")
        self.sandbox_job = jobs.split("\n  sandbox:\n", 1)[1]

    def test_shared_gate_job_is_unchanged(self) -> None:
        self.assertIn("- ubuntu-latest", self.checks_job)
        self.assertIn("- windows-latest", self.checks_job)
        self.assertIn(
            "run: uv run --script plugins/task-flow/scripts/verify.py", self.checks_job
        )
        self.assertNotIn("--backend", self.checks_job)

    def test_sandbox_job_runs_both_real_backends_with_the_pinned_image(self) -> None:
        job = self.sandbox_job
        self.assertIn("runs-on: ubuntu-24.04", job)
        self.assertIn(f'TASK_FLOW_SANDBOX_IMAGE: "{self.IMAGE}"', job)
        self.assertIn('podman pull "$TASK_FLOW_SANDBOX_IMAGE"', job)
        self.assertIn('docker pull "$TASK_FLOW_SANDBOX_IMAGE"', job)
        for backend in ("podman", "docker"):
            self.assertIn(
                "uv run --script plugins/task-flow/tests/test_sandbox.py "
                f"--backend {backend} --with-provisioning",
                job,
            )
        self.assertNotIn("continue-on-error", job, "a backend failure fails the job")
        self.assertNotIn("secrets.", self.text, "no secrets in CI")

    def test_every_action_is_pinned_by_commit(self) -> None:
        import re

        uses = re.findall(r"uses: (\S+)", self.text)
        self.assertTrue(uses)
        for action in uses:
            self.assertRegex(action, r"@[0-9a-f]{40}$", action)


class FixtureRunTest(unittest.TestCase):
    """End-to-end runs of verify.main against temporary roots."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def case(self, name: str) -> Path:
        return self.base / name

    def test_overlap_bounds_order_and_serial(self) -> None:
        def batch(
            items: list[int], run: Callable[[int], int], workers: int
        ) -> list[int]:
            checks = [[str(item)] for item in items]

            def one(argv: list[str], *args: object) -> dict:
                value = run(int(argv[0]))
                return {
                    "command": str(value),
                    "argv": argv,
                    "status": "PASS",
                    "exit": 0,
                    "detail": [],
                    "duration": 0,
                }

            out = io.StringIO()
            with patch.object(verify, "run_one", side_effect=one), redirect_stdout(out):
                results = verify.run_all(checks, self.base, {}, 60, workers=workers)
            self.assertEqual([result["argv"] for result in results], checks)
            return [
                int(line.removeprefix("PASS ")) for line in out.getvalue().splitlines()
            ]

        test_gates.assert_execution_contract(self, batch)

    def test_selected_root_workers_and_mixed_results(self) -> None:
        checks = [
            [PY, "-c", "pass"],
            [PY, "-c", "raise ValueError(123)"],
            ["git", "commit"],
            ["no-such-ci-program"],
            ["worker-crash"],
            [PY, "-c", "pass"],
        ]
        root = make_root(self.case("parallel"), checks, tests=())
        (root / ".claude/task-flow.models.toml").write_text(
            "[gates]\nworkers = 3\n", encoding="utf-8"
        )
        original = verify.run_one
        original_batch = verify.run_all

        def one(argv: list[str], *args: object) -> dict:
            if argv == ["worker-crash"]:
                raise RuntimeError("worker sentinel")
            return original(argv, *args)

        with (
            patch.object(verify, "run_one", side_effect=one),
            patch.object(verify, "run_all", wraps=original_batch) as batch,
            patch.object(
                verify.models, "user_file", return_value=self.base / "missing"
            ),
        ):
            code, out, err = run_main(root)
        self.assertEqual(code, 1, err)
        self.assertEqual(batch.call_args.kwargs["workers"], 3)
        headings = [
            line.split()[0]
            for line in out.splitlines()
            if line and not line.startswith(" ")
        ]
        self.assertEqual(
            headings, ["PASS", "FAIL", "ERROR", "NOTRUN", "ERROR", "PASS", "verify.py:"]
        )
        self.assertIn("ValueError: 123", out)
        self.assertIn("denied:", out)
        self.assertIn("program not found", out)
        self.assertIn("worker error: worker sentinel", out)
        self.assertIn("2 passed, 4 failed of 6 checks", out)

    def test_success_returns_zero(self):
        root = make_root(self.case("ok"), [[PY, "-c", "print('fine')"]], tests=())
        code, out, err = run_main(root)
        self.assertEqual(code, 0, err)
        self.assertIn(f"PASS {PY} -c print('fine')", out)
        self.assertIn("1 passed, 0 failed of 1 checks", out)

    def test_failing_check_continues_and_exits_nonzero(self):
        checks = [
            [PY, "-c", "import sys; sys.exit(3)"],
            [PY, "-c", "print('second ran')"],
        ]
        root = make_root(self.case("fail"), checks, tests=())
        code, out, _ = run_main(root)
        self.assertEqual(
            code, 1, "a failed check must fail the entry point, not just report"
        )
        self.assertIn("FAIL", out)
        self.assertIn("exit 3", out)
        self.assertIn("PASS", out)
        self.assertLess(
            out.index("FAIL"), out.index("PASS"), "the run continues after a failure"
        )
        self.assertIn("1 passed, 1 failed of 2 checks", out)

    def test_missing_executable_is_notrun_and_fails(self):
        root = make_root(
            self.case("missing"), [["no-such-tool-verify-ci", "--flag"]], tests=()
        )
        code, out, _ = run_main(root)
        self.assertEqual(code, 1)
        self.assertIn("NOTRUN no-such-tool-verify-ci --flag", out)
        self.assertIn("program not found", out)

    def test_denied_command_fails_without_starting(self):
        root = make_root(self.case("denied"), [["git", "commit", "-m", "x"]], tests=())
        code, out, _ = run_main(root)
        self.assertEqual(code, 1)
        self.assertIn("ERROR git commit -m x", out)
        self.assertIn("denied:", out)

    def test_timeout_kills_the_check_and_fails(self):
        checks = [[PY, "-c", "import time; time.sleep(60)"]]
        root = make_root(self.case("timeout"), checks, tests=())
        code, out, err = run_main(root, "--timeout-seconds", "1")
        self.assertEqual(code, 1, err)
        self.assertIn("ERROR", out)
        self.assertIn("timed out after 1 s", out)

    def test_startup_error_is_reported(self):
        def boom(*args, **kwargs):
            raise OSError("boom")

        root = make_root(self.case("start"), [[PY, "-c", "pass"]], tests=())
        out = io.StringIO()
        with redirect_stdout(out):
            results = verify.run_all(
                [[PY, "-c", "pass"]], root, os.environ, 30.0, popen=boom
            )
        self.assertEqual(results[0]["status"], "ERROR")
        self.assertIn("cannot start: boom", results[0]["detail"][0])
        self.assertIn("ERROR", out.getvalue())


class GuardTest(unittest.TestCase):
    """The pre-execution guard: parity, discovery, duplicates, staleness, self-reference."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def case(self, name: str) -> Path:
        return self.base / name

    def test_parity_mismatch_refused_before_any_run(self):
        checks = [[PY, "-c", "print('a')"]]
        root = make_root(
            self.case("parity"), checks, gate=[gate_line([PY, "-c", "print('b')"])]
        )
        code, out, err = run_main(root)
        self.assertEqual(code, 2)
        self.assertIn("entry 1 differs", err)
        self.assertNotIn("PASS", out, "no check may run on a list disagreement")

    def test_list_length_mismatch_refused(self):
        checks = [[PY, "-c", "pass"]]
        root = make_root(
            self.case("length"),
            checks,
            gate=[gate_line(checks[0]), gate_line([PY, "-c", "pass"])],
        )
        code, _, err = run_main(root)
        self.assertEqual(code, 2)
        self.assertIn("has 1 entries but .claude/task-flow.md has 2", err)

    def test_newly_discovered_unlisted_test_refused(self):
        checks = [["uv", "run", "--script", TEST_A]]
        root = make_root(self.case("new"), checks, tests=("test_a.py", "test_b.py"))
        code, out, err = run_main(root)
        self.assertEqual(code, 2)
        self.assertIn(f"discovered but listed in neither list: {TEST_B}", err)
        self.assertNotIn("PASS", out)

    def test_stale_entry_refused(self):
        checks = [["uv", "run", "--script", "plugins/task-flow/tests/test_gone.py"]]
        root = make_root(self.case("stale"), checks)
        code, _, err = run_main(root)
        self.assertEqual(code, 2)
        self.assertIn("(stale): plugins/task-flow/tests/test_gone.py", err)
        self.assertIn(TEST_A, err, "the present test is reported missing too")

    def test_duplicate_entry_refused(self):
        checks = [["uv", "run", "--script", TEST_A], ["uv", "run", "--script", TEST_A]]
        root = make_root(self.case("dup"), checks)
        code, _, err = run_main(root)
        self.assertEqual(code, 2)
        self.assertIn(f"duplicate test entry: {TEST_A}", err)

    def test_self_reference_refused(self):
        checks = [["uv", "run", "--script", verify.SELF_PATH]]
        root = make_root(self.case("self"), checks)
        code, out, err = run_main(root)
        self.assertEqual(code, 2)
        self.assertIn("must not run verify.py itself", err)
        self.assertNotIn("PASS", out)


class ConfigTest(unittest.TestCase):
    """Missing or malformed configuration is a refusal, never a silent pass."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def case(self, name: str) -> Path:
        return self.base / name

    def test_invalid_workers_refused_before_submission(self) -> None:
        root = make_root(self.case("workers"), [[PY, "-c", "pass"]], tests=())
        (root / ".claude/task-flow.models.toml").write_text(
            "[gates]\nworkers = true\n", encoding="utf-8"
        )
        with patch.object(verify.check_executor, "execute") as submit:
            code, out, err = run_main(root)
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("gates.workers", err)
        submit.assert_not_called()

    def test_missing_release_config(self):
        root = make_root(self.case("noconfig"), [[PY, "-c", "pass"]])
        (root / ".claude" / "task-flow.release.toml").unlink()
        code, _, err = run_main(root)
        self.assertEqual(code, 2)
        self.assertIn("no release config", err)

    def test_malformed_toml(self):
        root = make_root(
            self.case("badtoml"), [[PY, "-c", "pass"]], config_text="not [valid toml"
        )
        code, _, err = run_main(root)
        self.assertEqual(code, 2)
        self.assertIn("invalid TOML", err)

    def test_unknown_key_refused(self):
        root = make_root(
            self.case("unknown"),
            [[PY, "-c", "pass"]],
            config_text="unknown = 1\n" + release_toml([[PY, "-c", "pass"]]),
        )
        code, _, err = run_main(root)
        self.assertEqual(code, 2)
        self.assertIn("unknown top-level key", err)

    def test_missing_gate_block_refused(self):
        root = make_root(
            self.case("nogate"),
            [[PY, "-c", "pass"]],
            gate_text="# task-flow configuration\n\n## Architecture rules\n\n- none\n",
        )
        code, _, err = run_main(root)
        self.assertEqual(code, 2)
        self.assertIn("no Verification commands block", err)

    def test_shell_metachar_in_gate_line_refused(self):
        root = make_root(self.case("metachar"), [[PY, "-c", "pass"]], gate=["echo a|b"])
        code, _, err = run_main(root)
        self.assertEqual(code, 2)
        self.assertIn("refused command line", err)

    def test_bad_timeout_refused(self):
        root = make_root(self.case("timeout0"), [[PY, "-c", "pass"]])
        code, _, err = run_main(root, "--timeout-seconds", "0")
        self.assertEqual(code, 2)
        self.assertIn("--timeout-seconds must be > 0", err)


class PopenArgTest(unittest.TestCase):
    """Program resolution and the Windows .cmd/.bat shim, including paths with spaces."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def make_tool(self) -> Path:
        tool = self.dir / "tool dir" / "my tool.cmd"
        tool.parent.mkdir(parents=True, exist_ok=True)
        tool.write_text("@echo off\r\n", encoding="utf-8", newline="")
        return tool

    def test_windows_cmd_shim_line_with_spaces(self):
        tool = self.make_tool()
        env = {"SYSTEMROOT": r"C:\Win"}
        argv = [str(tool), "arg with spaces", "--flag=x"]
        line = verify.popen_arg(argv, self.dir, env, windows=True)
        self.assertEqual(
            line,
            f'"C:\\Win\\System32\\cmd.exe" /d /s /c ""{tool}" "arg with spaces" --flag=x"',
        )

    def test_windows_metacharacter_refused(self):
        tool = self.make_tool()
        with self.assertRaises(ValueError) as ctx:
            verify.popen_arg([str(tool), "a&b"], self.dir, {}, windows=True)
        self.assertIn("&", str(ctx.exception))

    def test_non_windows_returns_argument_list(self):
        tool = self.make_tool()
        self.assertEqual(
            verify.popen_arg([str(tool), "x"], self.dir, {}, windows=False),
            [str(tool), "x"],
        )

    def test_missing_program_returns_none(self):
        self.assertIsNone(
            verify.popen_arg(["no-such-tool-verify-ci"], self.dir, {}, windows=False)
        )
        self.assertIsNone(
            verify.popen_arg(["no-such-tool-verify-ci"], self.dir, {}, windows=True)
        )


if __name__ == "__main__":
    unittest.main()
