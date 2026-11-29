# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""merge_task.py: policy-gated fast-forward of approved tasks into their base branch."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import inbox
import merge_task
import phase_gate as gate

PLAN = """# Plan: Test
## Goal
Exercise merges.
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


def checks(number: int) -> str:
    return (
        f"# Checks: round {number}\n| # | Command | Result | Exit | Duration |\n"
        "| --- | --- | --- | --- | --- |\n| 1 | `python -V` | PASS | 0 | 1s |\n"
        "## Failures\nnone\n## Not run\nnone\n"
    )


def review(risk: str) -> str:
    return f"""# Review: round 1
## Acceptance criteria
| AC | Result | Evidence |
| --- | --- | --- |
| AC1 | PASS | test_a |
## Pre-existing failures
none
## Findings
none
## Scope
none
## Human attention
risk: {risk}
why: Fixture change.
- none
## Verdict: APPROVED
## Fix list
none
"""


class MergeFixture(unittest.TestCase):
    def setUp(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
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
                "GIT_CONFIG_GLOBAL": str(self.root / "gitconfig"),
                "GIT_CONFIG_NOSYSTEM": "1",
            },
        )
        environment.start()
        self.addCleanup(environment.stop)
        # The fixture builds task branches in throwaway worktrees after finish, so the
        # in-place branch gate (covered by test_phase_gate.py) is out of scope here.
        branch = patch.object(gate, "require_in_place_branch")
        branch.start()
        self.addCleanup(branch.stop)
        (self.root / "gitconfig").write_text(
            "[user]\n\tname = Fixture\n\temail = fixture@example.invalid\n"
            "[core]\n\tautocrlf = false\n",
            encoding="utf-8",
        )
        self.git("init", "-q", "-b", "main", str(self.project), cwd=self.root)
        (self.project / ".git" / "info" / "exclude").write_text(
            ".work/\n.claude/\n", encoding="utf-8"
        )
        for name in ("a.txt", "b.txt"):
            (self.project / name).write_text(f"{name} base\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.policy("auto")

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["git", *args],
            cwd=cwd or self.project,
            capture_output=True,
            encoding="utf-8",
            check=True,
        ).stdout.strip()

    def policy(self, merge: str | None, extra: str = "") -> None:
        path = self.project / ".claude" / "task-flow.policy.toml"
        if merge is None:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(exist_ok=True)
        path.write_text(
            f'plan_approval = "auto"\nmerge = "{merge}"\n{extra}', encoding="utf-8"
        )

    def track_remote(self) -> Path:
        """Make main track origin/main of a local bare repository, without pushing."""
        remote = self.root / "remote.git"
        self.git("init", "-q", "--bare", str(remote), cwd=self.root)
        self.git("remote", "add", "origin", str(remote))
        self.git("update-ref", "refs/remotes/origin/main", "refs/heads/main")
        self.git("config", "branch.main.remote", "origin")
        self.git("config", "branch.main.merge", "refs/heads/main")
        return remote

    def decide(self, task: Path, action: str, **kwargs: object) -> dict:
        return gate.decide(task, action, home=self.home, **kwargs)

    def finished(
        self,
        task_id: str,
        *,
        base: str = "main",
        files: dict[str, str] | None = None,
        risk: str = "low",
    ) -> Path:
        """A task the gate took to review-approved, with one commit on task/<id>."""
        return self.complete(self.approved(task_id, base), files=files, risk=risk)

    def approved(self, task_id: str, base: str = "main") -> Path:
        task = self.project / ".work" / task_id
        task.parent.mkdir(exist_ok=True)
        gate.initialize(task, base, home=self.home)
        (task / "plan.md").write_text(PLAN, encoding="utf-8", newline="\n")
        self.decide(task, "transition", target="planned")
        self.decide(task, "approve", source="policy")
        return task

    def complete(
        self, task: Path, *, files: dict[str, str] | None = None, risk: str = "low"
    ) -> Path:
        task_id, base = task.name, gate.status(task)[1]["base"]
        self.decide(task, "transition", target="baseline")
        (task / "checks-0.md").write_text(checks(0), encoding="utf-8", newline="\n")
        self.decide(task, "transition", target="implementing", number=1)
        self.decide(task, "transition", target="checking")
        (task / "checks-1.md").write_text(checks(1), encoding="utf-8", newline="\n")
        self.decide(task, "transition", target="reviewing")
        (task / "review-1.md").write_text(review(risk), encoding="utf-8", newline="\n")
        self.decide(task, "transition", target="review-approved")
        self.decide(task, "finish")
        worktree = self.root / f"wt-{task_id}"
        self.git("worktree", "add", "-q", "-b", f"task/{task_id}", str(worktree), base)
        for name, text in (files or {f"{task_id}.txt": f"{task_id}\n"}).items():
            (worktree / name).write_text(text, encoding="utf-8")
        self.git("add", "-A", cwd=worktree)
        self.git("commit", "-q", "-m", f"feat: {task_id}", cwd=worktree)
        self.git("worktree", "remove", str(worktree))
        return task

    def merge(self, task: Path, **kwargs: object) -> tuple[int, str]:
        return merge_task.merge(task, home=self.home, **kwargs)

    def tip(self, branch: str) -> str:
        return self.git("rev-parse", f"refs/heads/{branch}")

    def history(self, task: Path) -> list[str]:
        text = (task / "status.md").read_text(encoding="utf-8")
        section = text.split("\n## History\n")[1].split("\n## Log\n")[0]
        return [line for line in section.splitlines() if " merged — " in line]

    def item(self, task: Path) -> Path:
        return task.parent / "_inbox" / f"{task.name}-merge.md"


class MergeTest(MergeFixture):
    def test_fast_forward_records_history_and_gate_log(self) -> None:
        task = self.finished("t1")
        tip = self.tip("task/t1")
        code, line = self.merge(task)
        self.assertEqual(code, 0, line)
        self.assertEqual(self.tip("main"), tip)
        self.assertEqual(self.git("rev-parse", "HEAD"), tip)
        self.assertTrue((self.project / "t1.txt").is_file())
        self.assertEqual(len(self.git("rev-list", "--merges", "main").split()), 0)
        [recorded] = self.history(task)
        self.assertIn(f"merged — {tip[:12]} into main; source policy", recorded)
        last = gate.log_entries(task)[-1]
        self.assertEqual(last["action"], "merge")
        self.assertEqual(last["source"], "policy")
        self.assertEqual(
            last["merge"], {"schema": "merge/1", "commit": tip, "into": "main"}
        )
        self.assertEqual(gate.status(task)[1]["phase"], "review-approved")
        # The phase can still finish after the merge record.
        self.decide(task, "transition", target="done")
        self.assertEqual(self.merge(task), (0, "merge: already in main"))
        self.assertEqual(len(self.history(task)), 1)

    def test_diverged_base_is_refused_and_parked(self) -> None:
        task = self.finished("t1")
        (self.project / "b.txt").write_text("moved on\n", encoding="utf-8")
        self.git("commit", "-q", "-am", "main moved")
        before = (self.tip("main"), (task / "status.md").read_bytes())
        code, line = self.merge(task)
        self.assertEqual(code, 2)
        self.assertIn("diverged", line)
        self.assertEqual((self.tip("main"), (task / "status.md").read_bytes()), before)
        item = inbox.parse(self.item(task).read_text(encoding="utf-8"))
        self.assertEqual(item["kind"], "merge")
        self.assertIn("git switch main, then git merge task/t1", item["command"])
        self.assertNotIn("--ff-only", item["command"])
        self.assertIn("--source user to record it", item["command"])

    def test_dirty_file_the_merge_touches_is_refused(self) -> None:
        for name, files in (
            ("t1", {"a.txt": "task\n"}),
            ("t2", {"new.txt": "task\n"}),
        ):
            with self.subTest(name=name):
                task = self.finished(name, files=files)
                local = self.project / next(iter(files))
                local.write_text("local edit\n", encoding="utf-8")
                before = self.tip("main")
                code, line = self.merge(task)
                self.assertEqual(code, 2)
                self.assertIn("local changes would be overwritten", line)
                self.assertEqual(self.tip("main"), before)
                self.assertEqual(local.read_text(encoding="utf-8"), "local edit\n")
                self.assertTrue(self.item(task).is_file())
                self.assertEqual(self.history(task), [])
                self.git("checkout", "--", "a.txt")
                (self.project / "new.txt").unlink(missing_ok=True)

    def test_unrelated_dirty_files_stay(self) -> None:
        task = self.finished("t1", files={"a.txt": "task\n"})
        (self.project / "b.txt").write_text("local edit\n", encoding="utf-8")
        (self.project / "notes.txt").write_text("untracked\n", encoding="utf-8")
        code, line = self.merge(task)
        self.assertEqual(code, 0, line)
        self.assertEqual((self.project / "a.txt").read_text(encoding="utf-8"), "task\n")
        self.assertEqual(
            (self.project / "b.txt").read_text(encoding="utf-8"), "local edit\n"
        )
        self.assertEqual(
            (self.project / "notes.txt").read_text(encoding="utf-8"), "untracked\n"
        )

    def test_root_checkout_on_another_branch_is_refused(self) -> None:
        task = self.finished("t1")
        self.git("switch", "-q", "-c", "elsewhere")
        code, line = self.merge(task)
        self.assertEqual(code, 2)
        self.assertIn("not main", line)
        self.assertEqual(self.git("rev-parse", "main"), self.tip("elsewhere"))
        self.assertIn("git switch main", self.item(task).read_text(encoding="utf-8"))

    def test_auto_low_risk_merges_only_low_risk(self) -> None:
        self.policy("auto-low-risk")
        high = self.finished("t1", risk="high")
        before = self.tip("main")
        self.assertEqual(self.merge(high)[0], 1)
        self.assertFalse(self.item(high).exists())
        code, line = self.merge(high, unattended=True)
        self.assertEqual(code, 1)
        self.assertIn("review risk high", line)
        self.assertEqual(self.tip("main"), before)
        parked = self.item(high).read_text(encoding="utf-8")
        self.assertIn("--ff-only task/t1", parked)
        self.assertIn("--source user to record it", parked)
        # The user's yes in an interactive run merges a high-risk review; an
        # unattended run can never claim it.
        self.assertEqual(self.merge(high, source="user", unattended=True)[0], 2)
        self.assertEqual(self.tip("main"), before)
        low = self.finished("t2", base="task/t1", risk="low")
        # t2 is stacked on t1, which is not merged: it waits.
        self.assertEqual(self.merge(low), (1, "merge: waits for task/t1"))

    def test_ask_parks_unattended_and_user_yes_merges(self) -> None:
        self.policy("ask")
        task = self.finished("t1")
        before = self.tip("main")
        code, line = self.merge(task)
        self.assertEqual(code, 1)
        self.assertTrue(line.startswith("ask: merge task/t1 into main?"))
        self.assertFalse(self.item(task).exists())
        self.assertEqual(self.merge(task, unattended=True)[0], 1)
        self.assertEqual(self.tip("main"), before)
        self.assertTrue(self.item(task).is_file())
        code, line = self.merge(task, source="user")
        self.assertEqual(code, 0, line)
        self.assertIn("source user", self.history(task)[0])
        self.assertFalse(self.item(task).exists())  # the record closed the item

    def test_no_policy_file_never_merges(self) -> None:
        task = self.finished("t1")
        self.policy(None)
        before = self.tip("main")
        for source in ("policy", "user"):
            self.assertEqual(
                self.merge(task, source=source), (0, "merge: off (no policy file)")
            )
        self.assertEqual(self.tip("main"), before)
        self.assertFalse(self.item(task).exists())

    def test_hand_merge_is_recorded_once_as_user(self) -> None:
        task = self.finished("t1")
        self.git("merge", "-q", "--no-ff", "-m", "merge t1", "task/t1")
        code, line = self.merge(task)
        self.assertEqual(code, 2)
        self.assertIn("already in main but not recorded", line)
        self.assertEqual(self.history(task), [])
        code, line = self.merge(task, source="user")
        self.assertEqual(code, 0, line)
        self.assertIn("source user", self.history(task)[0])
        self.assertEqual(self.merge(task, source="user"), (0, "merge: already in main"))

    def test_stacked_task_merges_in_order(self) -> None:
        first = self.finished("t1")
        second = self.finished("t2", base="task/t1")
        code, line = self.merge(second, unattended=True)
        self.assertEqual((code, line), (1, "merge: waits for task/t1"))
        self.assertIn("task/t1", self.item(second).read_text(encoding="utf-8"))
        self.assertEqual(self.merge(first)[0], 0)
        code, line = self.merge(second)
        self.assertEqual(code, 0, line)
        self.assertEqual(self.tip("main"), self.tip("task/t2"))
        self.assertIn("into main", self.history(second)[0])
        self.assertFalse(self.item(second).exists())

    def test_gate_refuses_a_merge_record_git_does_not_show(self) -> None:
        task = self.finished("t1")
        tip = self.tip("task/t1")
        with self.assertRaisesRegex(gate.Refusal, "does not contain"):
            self.decide(task, "merge", source="policy", message=tip, base="main")
        with self.assertRaisesRegex(gate.Refusal, "branch tip"):
            self.decide(
                task, "merge", source="policy", message=self.tip("main"), base="main"
            )
        with self.assertRaisesRegex(gate.Refusal, "full merged commit"):
            self.decide(task, "merge", source="policy", message=tip[:12], base="main")
        self.assertEqual(self.history(task), [])
        self.assertTrue(
            all(
                e["action"] != "merge" or not e["allowed"]
                for e in gate.log_entries(task)
            )
        )

    def test_gate_log_with_merge_records_parses_strictly(self) -> None:
        task = self.finished("t1")
        self.assertEqual(self.merge(task)[0], 0)
        lines = (task / "gates.jsonl").read_text(encoding="utf-8").splitlines()
        event = json.loads(lines[-1])
        event["merge"]["into"] = "has space"
        forged = "\n".join([*lines[:-1], json.dumps(event)]) + "\n"
        with self.assertRaisesRegex(gate.Refusal, "invalid merge evidence"):
            gate.parse_log(forged.encode("utf-8"), "t1")

    def test_ignored_and_staged_files_at_written_paths_are_refused(self) -> None:
        exclude = self.project / ".git" / "info" / "exclude"
        secret = self.finished("t1", files={"secret.env": "from task\n"})
        exclude.write_text(".work/\n.claude/\nsecret.env\n", encoding="utf-8")
        (self.project / "secret.env").write_text("LOCAL SECRET\n", encoding="utf-8")
        code, line = self.merge(secret)
        self.assertEqual(code, 2)
        self.assertIn("secret.env", line)
        self.assertEqual(
            (self.project / "secret.env").read_text(encoding="utf-8"), "LOCAL SECRET\n"
        )
        (self.project / "secret.env").unlink()
        staged = self.finished("t2", base="task/t1", files={"b.txt": "task\n"})
        self.assertEqual(self.merge(secret)[0], 0)
        (self.project / "b.txt").write_text("staged\n", encoding="utf-8")
        self.git("add", "b.txt")
        before = self.tip("main")
        code, line = self.merge(staged)
        self.assertEqual(code, 2)
        self.assertIn("b.txt", line)
        self.assertEqual(self.tip("main"), before)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "b.txt")

    def test_task_without_a_commit_is_never_recorded(self) -> None:
        task = self.finished("t1")
        self.git("branch", "-f", "task/t1", "main")
        code, line = self.merge(task)
        self.assertEqual(code, 2)
        self.assertIn("already in main but not recorded", line)
        self.assertEqual(self.history(task), [])

    def test_gate_refusal_stops_before_git_moves(self) -> None:
        task = self.finished("t1")
        status = task / "status.md"
        # A hand edit after the gate decided: the gate log is the authority.
        status.write_text(
            status.read_text(encoding="utf-8").replace("- round: 1", "- round: 2"),
            encoding="utf-8",
            newline="\n",
        )
        before = self.tip("main")
        code, line = self.merge(task)
        self.assertEqual(code, 2, line)
        self.assertEqual(self.tip("main"), before)
        self.assertTrue(self.item(task).is_file())

    def test_unrecorded_fast_forward_exits_3(self) -> None:
        task = self.finished("t1")
        real = gate.decide

        def refuse_record(task_dir, action, **kwargs):
            if action == "merge":
                raise gate.Refusal("fixture: log unavailable")
            return real(task_dir, action, **kwargs)

        with patch.object(merge_task.phase_gate, "decide", side_effect=refuse_record):
            code, line = self.merge(task)
        self.assertEqual(code, 3, line)
        self.assertEqual(self.tip("main"), self.tip("task/t1"))
        self.assertIn("not recorded", self.item(task).read_text(encoding="utf-8"))
        # The user's record closes it afterwards.
        self.assertEqual(self.merge(task, source="user")[0], 0)
        self.assertFalse(self.item(task).exists())

    def test_user_level_policy_alone_never_merges(self) -> None:
        task = self.finished("t1")
        self.policy(None)
        user = self.home / ".claude" / "task-flow.policy.toml"
        user.parent.mkdir()
        user.write_text('merge = "auto"\n', encoding="utf-8")
        self.assertEqual(self.merge(task), (0, "merge: off (no project policy file)"))
        self.assertEqual(self.tip("main"), self.git("rev-parse", "HEAD"))

    def test_refused_merge_record_does_not_block_later_transitions(self) -> None:
        task = self.finished("t1")
        with self.assertRaises(gate.Refusal):
            self.decide(
                task, "merge", source="policy", message=self.tip("task/t1"), base="main"
            )
        self.decide(task, "transition", target="done")
        self.assertEqual(self.merge(task)[0], 0)

    def test_epic_chain_of_two_tasks_merges_both_in_order(self) -> None:
        import autopilot
        import epics

        first = self.finished("a")
        self.assertEqual(self.merge(first)[0], 0)
        self.decide(first, "transition", target="done")
        second = self.approved("b")
        epic = epics.Epic(
            epic_id="demo",
            title="T",
            goal="G",
            base="main",
            state="active",
            delivery="per-task",
            active_run="r1",
            tasks=[
                epics.EpicTask(number=1, task_id="a", depends=None),
                epics.EpicTask(number=2, task_id="b", depends="a"),
            ],
            history=["- 2026-11-29T00:00:00Z created — fixture"],
        )
        folder = self.project / ".work" / "_epics" / "demo"
        folder.mkdir(parents=True)
        (folder / "epic.md").write_bytes(epics.render_epic(epic).encode("utf-8"))
        run = self.project / ".work" / "_autopilot" / "r1"
        run.mkdir(parents=True)
        (run / "run.md").write_text(
            "# Autopilot: r1\n- mode: full\n- base: main\n- budget: none\n"
            "- planning-tokens: 0\n- continue-past: none\n- bootstrap: none\n"
            "- source: epic\n- epic: demo\n- state: running\n## Tasks\n"
            "| # | Task | Depends on | Tokens used |\n| --- | --- | --- | --- |\n"
            "| 1 | a | - | 0 |\n| 2 | b | a | 0 |\n## History\n",
            encoding="utf-8",
        )
        # The child of a merged parent starts from the epic base, not task/a.
        base = autopilot.base_line(str(run), "b")
        self.assertEqual(base, "main")
        with self.assertRaisesRegex(gate.Refusal, "required stacked base"):
            self.decide(second, "rebase", base="task/a")
        self.decide(second, "rebase", base=base)
        self.complete(second)
        self.assertTrue(
            subprocess.run(
                ["git", "merge-base", "--is-ancestor", "task/a", "task/b"],
                cwd=self.project,
                check=False,
            ).returncode
            == 0
        )
        code, line = self.merge(second, unattended=True)
        self.assertEqual(code, 0, line)
        self.assertEqual(self.tip("main"), self.tip("task/b"))
        self.assertIn("into main", self.history(first)[0])
        self.assertIn("into main", self.history(second)[0])
        self.assertEqual(
            self.git("log", "--format=%s", "main").splitlines()[:2],
            ["feat: b", "feat: a"],
        )

    def test_base_with_upstream_is_left_for_a_pr(self) -> None:
        remote = self.track_remote()
        task = self.finished("t1")
        before = (self.tip("main"), self.git("rev-parse", "refs/remotes/origin/main"))
        code, line = self.merge(task, unattended=True)
        self.assertEqual(code, 1, line)
        self.assertIn("tracks origin/main", line)
        self.assertEqual(
            (self.tip("main"), self.git("rev-parse", "refs/remotes/origin/main")),
            before,
        )
        item = self.item(task).read_text(encoding="utf-8")
        self.assertIn(
            "base branch main tracks origin/main; publish this task through a PR", item
        )
        self.assertEqual(self.history(task), [])
        # The user's yes does not override it either: only the project key does.
        self.assertEqual(self.merge(task, source="user")[0], 1)
        self.assertEqual(self.tip("main"), before[0])
        self.assertEqual(self.git("for-each-ref", cwd=remote), "")

    def test_configured_upstream_without_tracking_ref_still_counts(self) -> None:
        self.track_remote()
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        task = self.finished("t1")
        before = self.tip("main")
        code, line = self.merge(task)
        self.assertEqual(code, 1, line)
        self.assertIn("tracks origin/main", line)
        self.assertEqual(self.tip("main"), before)

    def test_local_upstream_is_not_a_remote(self) -> None:
        self.git("branch", "integration", "main")
        self.git("config", "branch.main.remote", ".")
        self.git("config", "branch.main.merge", "refs/heads/integration")
        task = self.finished("t1")
        code, line = self.merge(task)
        self.assertEqual(code, 0, line)
        self.assertEqual(self.tip("main"), self.tip("task/t1"))

    def test_recorded_merge_rerun_after_upstream_is_set(self) -> None:
        task = self.finished("t1")
        self.assertEqual(self.merge(task)[0], 0)
        self.track_remote()
        self.assertEqual(self.merge(task), (0, "merge: already in main"))
        self.assertFalse(self.item(task).exists())

    def test_merge_with_remote_fast_forwards_without_pushing(self) -> None:
        remote = self.track_remote()
        self.policy("auto", "merge_with_remote = true\n")
        task = self.finished("t1")
        tracking = self.git("rev-parse", "refs/remotes/origin/main")
        code, line = self.merge(task)
        self.assertEqual(code, 0, line)
        self.assertEqual(self.tip("main"), self.tip("task/t1"))
        self.assertEqual(self.git("rev-parse", "refs/remotes/origin/main"), tracking)
        self.assertEqual(self.git("for-each-ref", cwd=remote), "")

    def test_cli_internal_error_is_a_refusal(self) -> None:
        with patch.object(merge_task, "merge", side_effect=RuntimeError("boom")):
            self.assertEqual(merge_task.main(["--task-dir", str(self.project)]), 2)

    def test_cli_exit_codes(self) -> None:
        task = self.finished("t1")
        script = Path(merge_task.__file__)
        result = subprocess.run(
            [sys.executable, str(script), "--task-dir", str(task)],
            capture_output=True,
            encoding="utf-8",
            check=False,
            cwd=self.project,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("merged — ", result.stdout)


if __name__ == "__main__":
    unittest.main()
