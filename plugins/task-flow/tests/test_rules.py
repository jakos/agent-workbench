# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Offline test for scripts/rules.py, the denial rules shared by guard.py and implement.py.

Run: uv run --script plugins/task-flow/tests/test_rules.py
"""

import atexit
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
GUARD = SCRIPTS / "guard.py"
sys.path.insert(0, str(SCRIPTS))
# Witnesses live outside the repository; point the root at a private temp directory
# before any rule reads it (guard.py subprocesses inherit it).
WITNESS_ROOT = Path(tempfile.mkdtemp()) / "witnesses"
WITNESS_ROOT.mkdir()
atexit.register(shutil.rmtree, WITNESS_ROOT.parent, True)
os.environ["TASK_FLOW_WITNESS_DIR"] = str(WITNESS_ROOT)
import guard
import rules

ALL_ROLES = ("planner", "implementer", "checker", "reviewer", "backlog")
READ_ONLY_ROLES = ("planner", "reviewer", "backlog")

# Every shell command used in test_guard.py, with the tool it is run through there.
SHELL_CASES = [
    ("Bash", "git show HEAD:README.md"),
    ("Bash", "git diff main --stat"),
    ("Bash", "git diff main -- plugins/task-flow | head -50"),
    ("Bash", "git status"),
    ("Bash", "git ls-files"),
    ("Bash", "git rev-parse --verify task/x"),
    ("Bash", "git blame README.md"),
    ("Bash", "head -n 20 .work/x/status.md"),
    ("Bash", "cat .gitignore; head .work/x/status.md"),
    ("Bash", "git -C /repo log --oneline -5"),
    ("Bash", 'git log --oneline --grep "add"'),
    ("Bash", "git log --grep 'push'"),
    (
        "Bash",
        'git grep -n -e "worktree add" -- plugins/task-flow/skills/workflow/orchestration.md',
    ),
    ("Bash", 'git log -S "git commit" --oneline'),
    ("Bash", 'head -n 20 .work/x/status.md && git grep -n "worktree add" -- .'),
    ("PowerShell", 'git grep -n -e "worktree add" -- file'),
    ("Bash", "git add ."),
    ("Bash", "git -C /repo checkout main"),
    ("Bash", "git worktree add -b task/x .work/x/worktree main"),
    ("Bash", "git worktree remove p"),
    ("Bash", "git branch -D foo"),
    ("Bash", "git stash"),
    ("Bash", "git reset --hard"),
    ("Bash", "cd /repo && git reset --hard"),
    ("Bash", "git status; git add -A"),
    ("Bash", "ls | xargs git rm"),
    ("Bash", "git switch -c task/x"),
    ("Bash", 'git add "unterminated'),
    ("PowerShell", "git.exe restore file"),
    ("Bash", 'git commit -m "x"'),
    ("Bash", "git -c user.name=x commit -m y"),
    ("Bash", "git push origin main"),
    ("Bash", "git status && git push"),
    ("Bash", "gh pr create --fill"),
    ("Bash", "kubectl apply -f m.yaml"),
    ("Bash", "terraform apply"),
    ("Bash", "git log --grep 'commit'"),
    ("Bash", "git log -S 'push'"),
    ("Bash", "kubectl apply --dry-run=client -f m.yaml"),
    ("Bash", "git worktree add p"),
    ("Bash", "habit-snooze --snooze E501 src/a.py"),
    ("Bash", "habit-snooze --prune"),
    ("Bash", "uvx habit-snooze --snooze x"),
    ("Bash", "git status; habit-snooze --prune"),
    ("Bash", "habit-snooze --list"),
]

# Every write path used in test_guard.py, with the role it is tried with there.
WRITE_CASES = [
    ("/repo/src/a.py", "reviewer"),
    ("/repo/.work/x/review-1.md", "reviewer"),
    ("/repo/src/a.py", "implementer"),
    ("/repo/.work/_autopilot/r/backlog.md", "backlog"),
    ("/repo/src/x.py", "backlog"),
    ("/repo/.habit-hooks/snooze.json", "reviewer"),
    ("/repo/.work/x/worktree/.habit-hooks/snooze.json", "checker"),
    ("C:\\repo\\.habit-hooks\\snooze.json", "planner"),
    ("/repo/.HABIT-HOOKS/Snooze.json", "backlog"),
]


def guard_output(payload: bytes) -> str:
    """Exercise the real entry point with isolated byte input and text output."""
    output = io.StringIO()
    with (
        io.TextIOWrapper(io.BytesIO(payload), encoding="utf-8") as stdin,
        patch.object(guard.sys, "stdin", stdin),
        redirect_stdout(output),
    ):
        try:
            guard.main()
        except SystemExit as exc:
            if exc.code != 0:
                raise AssertionError(f"guard exited {exc.code}") from exc
    return output.getvalue()


def guard_allows(agent_type: str, tool: str, tool_input: dict) -> bool:
    """Run the real guard in-process; subprocess boundaries have separate smoke tests."""
    payload = {"tool_name": tool, "tool_input": tool_input, "agent_type": agent_type}
    output = guard_output(json.dumps(payload).encode("utf-8"))
    if not output.strip():
        return True
    return json.loads(output)["hookSpecificOutput"]["permissionDecision"] == "allow"


class RulesTest(unittest.TestCase):
    def test_removed_terminal_fallback_has_no_witness_rule(self) -> None:
        for command in (
            "python phase_gate.py approve --source user --terminal",
            "python phase_gate.py grant --source user --term --ceiling 4",
            "python -Bm phase_gate approve --source user --terminal",
            "python -Bm phase_gate grant --source user --terminal --ceiling 4",
            'git commit -m "phase_gate --terminal fix"',
            'git commit -m "phase_gate.py --terminal fix"',
            "uv run --script plugins/task-flow/tests/test_phase_gate.py",
            "python -m unittest test_phase_gate",
            "cat plugins/task-flow/scripts/phase_gate.py",
        ):
            with self.subTest(command=command):
                self.assertIsNone(rules.witness_command(command))
                for role in rules.ROLES:
                    if command.startswith("git commit"):
                        self.assertIsNotNone(rules.check_command(command, role))
                    else:
                        self.assertIsNone(rules.check_command(command, role))

    def test_witness_rules_for_every_role(self) -> None:
        for role in rules.ROLES:
            for path in (
                ".work/.approval-witnesses/t1.json",
                r"C:\repo\.WORK.\.approval-witnesses\consumed.json",
                ".work/child/../.approval-witnesses",
                "C:/tmp/fake/.claude/task-flow/approval-witnesses/h/t1-approve.json",
                str(WITNESS_ROOT),
                str(WITNESS_ROOT / "0123456789abcdef" / "t1-approve.json"),
                str(WITNESS_ROOT / "0123456789abcdef" / ".lock-t1"),
            ):
                with self.subTest(role=role, path=path):
                    self.assertIsNotNone(rules.check_write(path, role, "/repo"))
            for command in (
                "mv fake .work/.approval-witnesses",
                "Remove-Item .work/.approval-witnesses -Recurse",
                f'Remove-Item -Recurse "{WITNESS_ROOT}"',
                f"echo forged > {WITNESS_ROOT}/0123456789abcdef/t1-approve.json",
                "rm -rf ~/.claude/task-flow/approval-witnesses",
                r"Remove-Item -Recurse $HOME\.claude\task-flow\approval-witnesses",
                "TASK_FLOW_WITNESS_DIR=/tmp/forged python phase_gate.py approve --source user --task-dir .work/t1",
                "python phase_gate.py hook",
                'python "phase_gate.py" "hook"',
                "py 'phase_gate.py' 'hook'",
                'python phase_gate.py h"oo"k',
                'python -m "phase_gate" "hook"',
                'python -c "from approval_witness import issue"',
            ):
                with self.subTest(role=role, command=command):
                    self.assertIsNotNone(rules.check_command(command, role))
            self.assertIsNone(
                rules.check_command(
                    "python phase_gate.py approve --source user --task-dir .work/t1",
                    role,
                )
            )
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "repository with spaces"
            (project / ".git").mkdir(parents=True)
            (project / ".work" / "t1").mkdir(parents=True)
            # Ordinary commands whose operands are `.`, `.work` or a slash-less glob
            # are no longer refused: no repository path is an ancestor of the root.
            for cwd in (project, project / ".work" / "t1"):
                for command in (
                    "git checkout -b task/click-to-move",
                    "git fetch -q . task/click-to-move:main",
                    "grep -rn 'a.*b' . 2>&1",
                    "sed -n 1,5p *.py",
                    "rm *.tmp",
                    f"gates.py --worktree {project} --round 1",
                    "rm -rf .work/t1/scratch",
                    "cat .work/t1/plan.md",
                ):
                    with self.subTest(cwd=cwd, command=command):
                        self.assertIsNone(rules.witness_command(command, cwd))
            for path in (".", "..", ".work", ".work/t1/notes.md", "src/a.py"):
                with self.subTest(path=path):
                    self.assertIsNone(rules.witness_write(path, project))

    def test_redirect_is_a_mutation_of_its_target_only(self) -> None:
        root = WITNESS_ROOT.as_posix()
        for command in (
            f"ls {root} 2>&1",
            f"ls {root} > out.txt",
            f"cat {root}/x.json 2>/dev/null",
            f'ls "{root}" 2>$null',
            f"ls {root} >&2",
            "ls ~/.claude/task-flow/approval-witnesses 2>&1",
        ):
            with self.subTest(command=command):
                self.assertIsNone(rules.witness_command(command, Path.cwd()))
                for role in rules.ROLES:
                    self.assertIsNone(rules.check_command(command, role))
        for command in (
            f"echo x > {root}/a.json",
            f"echo x >> {root}/a.json",
            f'echo x > "{root}/a.json"',
            f"ls 2> {root}/a.json",
            f"ls &> {root}/a.json",
            f"ls >& {root}/a.json",
            "echo x > ~/.claude/task-flow/approval-witnesses/a.json",
            "echo x > fake/approval-witnesses/h/t1-approve.json",
            f"rm -rf {root}",
            f"mv x {root}",
            f"python {root}/x.py",
            f"ls {root} 2>&1; rm -rf {root}",
            # Indirection: the target is not a literal path, or a literal relative
            # path after a directory change or an assignment.
            f"W={root}; echo x > $W/a.json",
            f"cd {root} && echo x > a.json",
            f"pushd {root} && echo x > a.json",
            f'Set-Location {root}; "x" > a.json',
            f'$p = "{root}/a.json"; "x" > $p',
            f"echo x > $(echo {root})/a.json",
            f"echo x > `echo {root}`/a.json",
            f"echo x > {WITNESS_ROOT.parent.as_posix()}/witn*/a.json",
            f"echo x > {WITNESS_ROOT.parent.as_posix()}/witnesse?/a.json",
            # Another command on the same line can alias a literal target.
            f"ln -s {root} lnk && echo x > lnk/a.json",
            f"ln {root}/h/t1-approve.json f.json && echo x > f.json",
            f"cmd /c mklink /J lnk {root} & echo x > lnk/a.json",
            f"subst W: {root} & echo x > W:/a.json",
            f"New-PSDrive -Name W -PSProvider FileSystem -Root {root}; 'x' > W:/a.json",
            f"ls {root} | sort > out.txt",
            # A line continuation splits the target.
            f"echo x >\\\n{root}/a.json",
            f"echo x > \\\n {root}/a.json",
            # A quoted part followed by an unquoted tail is one shell word.
            f'echo x > "{WITNESS_ROOT.parent.as_posix()}"/witnesses/a.json',
            f'echo x > ""{root}/a.json',
            'echo x > "$HOME"/.claude/task-flow/approval-witnesses/a.json',
            'cmd /c "echo x>"%USERPROFILE%"\\.claude\\task-flow\\approval-witnesses\\a.json"',
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(rules.witness_command(command, Path.cwd()))

    @unittest.skipUnless(sys.platform == "win32", "8.3 short names exist on Windows")
    def test_short_name_spelling_of_witness_root_is_protected(self) -> None:
        import ctypes

        target = WITNESS_ROOT / "0123456789abcdef"
        target.mkdir(exist_ok=True)
        buffer = ctypes.create_unicode_buffer(1024)
        ctypes.windll.kernel32.GetShortPathNameW(str(target), buffer, 1024)
        for spelling in (str(target), buffer.value or str(target)):
            with self.subTest(spelling=spelling):
                self.assertIsNotNone(
                    rules.witness_write(str(Path(spelling) / "t1-approve.json"))
                )
                self.assertIsNotNone(
                    rules.witness_command(f'rm -rf "{spelling}"', Path.cwd())
                )

    def test_default_root_under_home_and_its_near_ancestors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "home"
            claude = home / ".claude"
            (claude / "task-flow" / "approval-witnesses").mkdir(parents=True)
            environment = {"HOME": str(home), "USERPROFILE": str(home)}
            with patch.dict(os.environ, environment):
                os.environ.pop("TASK_FLOW_WITNESS_DIR", None)
                self.assertEqual(
                    rules.approval_witness.root(),
                    claude / "task-flow" / "approval-witnesses",
                )
                for command, cwd in (
                    ("rm -rf ~/.claude/task-flow", home),
                    (f'mv "{claude}" ~/claude-old', home),
                    ("cp -r /tmp/fake ~/.claude/task-flow", home),
                    ("rm -rf .claude", home),
                    (
                        "cp forged.json approval-witnesses/h/t1-approve.json",
                        claude / "task-flow",
                    ),
                    ("rm -rf *", claude / "task-flow"),
                    ("echo forged > t1-approve.json", claude / "task-flow"),
                ):
                    with self.subTest(command=command, cwd=cwd):
                        self.assertIsNotNone(rules.witness_command(command, cwd))
                for command, cwd in (
                    ("rm -rf ~/scratch", home),
                    ("rm -rf ~/.claude/projects/old", home),
                    (
                        "cat ~/.claude/task-flow/approval-witnesses/h/t1-approve.json",
                        home,
                    ),
                    ("ls ~/.claude/task-flow", home),
                ):
                    with self.subTest(command=command, cwd=cwd):
                        self.assertIsNone(rules.witness_command(command, cwd))
            # A relative override is ignored: hook and consumer cwd would disagree.
            with patch.dict(
                os.environ, {**environment, "TASK_FLOW_WITNESS_DIR": "relative/dir"}
            ):
                self.assertEqual(
                    rules.approval_witness.root(),
                    claude / "task-flow" / "approval-witnesses",
                )

    def test_root_variables_are_refused_only_when_assigned(self) -> None:
        for command in (
            "TASK_FLOW_WITNESS_DIR=/tmp/forged uv run --script phase_gate.py approve",
            "HOME=/tmp/h uv run --script phase_gate.py approve --source user",
            "USERPROFILE=C:/tmp/h uv run --script phase_gate.py approve",
            "$env:USERPROFILE = 'C:/tmp/h'; uv run --script phase_gate.py approve",
            "export HOME=/tmp/h",
            "setx USERPROFILE C:/tmp/h",
            "env -u HOME python phase_gate.py approve",
            "Set-Item Env:USERPROFILE C:/tmp/h; uv run --script phase_gate.py approve",
            "Set-Item -Path Env:/USERPROFILE C:/tmp/h",
            "${env:USERPROFILE}='C:/tmp/h'; uv run --script phase_gate.py approve",
            "set USERPROFILE=C:\\tmp\\h",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(rules.witness_command(command))
        for command in (
            "grep -rn TASK_FLOW_WITNESS_DIR plugins/",
            'git commit -m "fix: read TASK_FLOW_WITNESS_DIR"',
            "echo $HOME",
            "echo $env:USERPROFILE",
            "cargo build --home=x",
            "echo ${env:USERPROFILE}",
            'python -c "home = 1; print(home)"',
        ):
            with self.subTest(command=command):
                self.assertIsNone(rules.witness_command(command))

    def test_resolved_witness_descendants_and_siblings(self) -> None:
        reserved = WITNESS_ROOT
        nested = reserved / "nested"
        nested.mkdir(exist_ok=True)
        for cwd in (reserved, nested):
            for path in (
                "t1-approve.json",
                "./t1-approve.json",
                "../consumed.json",
            ):
                if cwd == reserved and path.startswith("../"):
                    continue
                with self.subTest(cwd=cwd, path=path):
                    self.assertIsNotNone(rules.witness_write(path, cwd))
                    for role in rules.ROLES:
                        self.assertIsNotNone(rules.check_write(path, role, cwd))
            for command in (
                "echo forged > t1-approve.json",
                "rm t1-approve.json",
                "mv replacement t1-approve.json",
                "Set-Content t1-approve.json forged",
            ):
                with self.subTest(cwd=cwd, command=command):
                    self.assertIsNotNone(rules.witness_command(command, cwd))
            self.assertIsNone(rules.witness_command("cat t1-approve.json", cwd))
        self.assertIsNone(rules.witness_write("../ordinary.txt", reserved))
        self.assertIsNone(rules.witness_write("../witnesses-other/file.json", reserved))

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "worktree"
        self.root.mkdir()

    def test_parity_with_guard_for_claude_roles(self):
        for tool, command in SHELL_CASES:
            for role in ALL_ROLES:
                with self.subTest(tool=tool, role=role, command=command):
                    expected = guard_allows(
                        f"task-flow:{role}", tool, {"command": command}
                    )
                    self.assertEqual(
                        rules.check_command(command, role) is None,
                        expected,
                        command,
                    )
        for path, _role in WRITE_CASES:
            for role in ALL_ROLES:
                with self.subTest(role=role, path=path):
                    expected = guard_allows(
                        f"task-flow:{role}", "Write", {"file_path": path}
                    )
                    self.assertEqual(
                        rules.check_write(path, role) is None,
                        expected,
                        path,
                    )

    def test_reasons_keep_previous_texts(self):
        leaves = (
            "pushing, opening PRs and deploying are not allowed inside task-flow agents. "
            "Nothing leaves the machine until /task-finish asks the user."
        )
        commits = (
            "task-flow agents do not commit. Leave changes staged; /task-finish commits "
            "once review has approved them."
        )
        for role in ALL_ROLES:
            with self.subTest(role=role, rule="leaves"):
                self.assertEqual(
                    rules.check_command("git push origin main", role), leaves
                )
            with self.subTest(role=role, rule="commits"):
                self.assertEqual(
                    rules.check_command('git commit -m "x"', role), commits
                )
        for role in READ_ONLY_ROLES:
            with self.subTest(role=role, rule="mutates-git"):
                self.assertEqual(
                    rules.check_command("git add .", role),
                    f"the {role} is read-only: this git command changes the tree, "
                    "index or branches.",
                )
        for role in ("planner", "checker", "reviewer", "backlog"):
            with self.subTest(role=role, rule="write"):
                self.assertEqual(
                    rules.check_write("/repo/src/a.py", role),
                    f"the {role} may only write inside .work/<task-id>/; "
                    "'/repo/src/a.py' is outside it. Record findings in the task's "
                    ".work files instead of changing the code.",
                )
        self.assertEqual(
            rules.check_command("git push origin main", "external-implementer"),
            "pushing, opening PRs and deploying are not allowed; "
            "nothing leaves the machine until /task-finish",
        )
        self.assertEqual(
            rules.check_command("git commit -m x", "external-implementer"),
            "do not commit; leave changes in the worktree, the script stages them",
        )
        self.assertEqual(
            rules.check_write("../x", "external-implementer", self.root),
            "../x is outside the worktree",
        )
        self.assertEqual(
            rules.check_write(".git/config", "external-implementer", self.root),
            "writing under .git or .work is not allowed (.git/config)",
        )

    def test_snooze_denied_for_every_role(self):
        commands = [
            "habit-snooze --snooze E501 src/a.py",
            "habit-snooze --prune",
            "uvx habit-snooze --snooze x",
            "git status; habit-snooze --prune",
        ]
        writes = [
            "/repo/.habit-hooks/snooze.json",
            "/repo/.work/x/worktree/.habit-hooks/snooze.json",
            "C:\\repo\\.habit-hooks\\snooze.json",
            "/repo/.HABIT-HOOKS/Snooze.json",
        ]
        for role in rules.ROLES:
            for command in commands:
                with self.subTest(role=role, command=command):
                    self.assertEqual(
                        rules.check_command(command, role), rules.SNOOZE_COMMAND
                    )
        for role in ALL_ROLES:
            for path in writes:
                with self.subTest(role=role, path=path):
                    self.assertEqual(rules.check_write(path, role), rules.SNOOZE_WRITE)
        for path in (
            ".habit-hooks/snooze.json",
            "sub/../.habit-hooks/snooze.json",
            ".habit-hooks/snooze.json.",
        ):
            with self.subTest(role="external-implementer", path=path):
                self.assertEqual(
                    rules.check_write(path, "external-implementer", self.root),
                    rules.SNOOZE_WRITE,
                )

    def test_snooze_neighbours_allowed(self):
        for role in rules.ROLES:
            with self.subTest(role=role, command="habit-snooze --list"):
                self.assertIsNone(rules.check_command("habit-snooze --list", role))
            with self.subTest(role=role, command="git log --grep snooze"):
                self.assertIsNone(rules.check_command("git log --grep snooze", role))
        self.assertIsNone(rules.check_write(".habit-hooks/config.toml", "implementer"))
        self.assertIsNone(
            rules.check_write(
                ".habit-hooks/config.toml", "external-implementer", self.root
            )
        )

    def test_quoted_phrase_false_positive_still_pinned(self):
        for command in (
            'git grep -n -e "worktree add"',
            'git log -S "git commit" --oneline',
        ):
            for role in READ_ONLY_ROLES:
                with self.subTest(role=role, command=command):
                    self.assertIsNotNone(rules.check_command(command, role), command)

    def test_external_implementer_commands(self):
        denied = [
            "git commit -m x",
            "git push origin main",
            "git status && git push",
            "gh pr create --fill",
            "kubectl apply -f m.yaml",
            "terraform apply",
        ]
        allowed = [
            "git add .",
            "git status",
            "kubectl apply --dry-run=client -f m.yaml",
            "git log --grep 'commit'",
        ]
        for command in denied:
            with self.subTest(command=command):
                self.assertIsNotNone(
                    rules.check_command(command, "external-implementer"), command
                )
        for command in allowed:
            with self.subTest(command=command):
                self.assertIsNone(
                    rules.check_command(command, "external-implementer"), command
                )

    def test_external_planner_argv_allowlist(self):
        allowed = [
            ["git", "status"],
            ["git", "status", "--short"],
            ["git", "log", "--oneline", "-5"],
            ["git", "ls-files"],
            ["git", "diff", "main", "--stat"],
            ["git", "show", "HEAD:README.md"],
            ["git", "blame", "README.md"],
            ["git", "rev-parse", "--verify", "HEAD"],
            ["git", "grep", "-n", "x", "--", "."],
            ["git", "--no-pager", "log", "-1"],
            ["git", "--version"],
            ["ls", "-la", "plugins"],
            ["rg", "--files", "plugins/task-flow"],
            ["grep", "-rn", "planner", "docs"],
            ["find", ".", "-name", "*.py"],
            ["find", ".", "-name", "*.py", "-print"],
            ["head", "-n", "20", "README.md"],
            ["cat", ".gitignore"],
            ["C:\\tools\\rg.exe", "--version"],
        ]
        denied = [
            (["python", "-c", "print(1)"], "allowlist"),
            (["python3", "-V"], "allowlist"),
            (["node", "-e", "1"], "allowlist"),
            (["powershell", "-Command", "ls"], "allowlist"),
            (["cmd", "/c", "dir"], "allowlist"),
            (["uv", "run", "x.py"], "allowlist"),
            (["uvx", "ruff", "check", "."], "allowlist"),
            (["env", "X=1", "ls"], "allowlist"),
            (["xargs", "rm"], "allowlist"),
            (["sh", "-c", "git push"], "allowlist"),
            (["git", "commit", "-m", "x"], "read-only"),
            (["git", "push", "origin", "main"], None),
            (["git", "add", "."], "read-only"),
            (["git", "checkout", "main"], "read-only"),
            (["git", "-C", "/etc", "log"], "outside the selected repository"),
            (
                ["git", "--work-tree", "/tmp", "status"],
                "outside the selected repository",
            ),
            (
                ["git", "--git-dir=/etc", "log"],
                "outside the selected repository",
            ),
            (["git", "-C/etc", "log"], "outside the selected repository"),
            (["ls", "a>b"], "shell syntax"),
            (["ls", "$(rm -rf /)"], "shell syntax"),
            (["ls", "a|b"], "shell syntax"),
            (["grep", "-r", "x", ".", ">", "out"], "shell syntax"),
            ([], "non-empty argv"),
            ([""], "non-empty argv"),
        ]
        for argv in allowed:
            with self.subTest(argv=argv):
                self.assertIsNone(rules.check_argv(argv, "external-planner"), argv)
        for argv, needle in denied:
            with self.subTest(argv=argv):
                reason = rules.check_argv(argv, "external-planner")
                self.assertIsNotNone(reason, argv)
                if needle:
                    self.assertIn(needle, reason, argv)
        # other roles are not restricted by check_argv
        self.assertIsNone(
            rules.check_argv(["python", "-c", "x"], "external-implementer")
        )
        self.assertIsNone(rules.check_argv(["python", "-c", "x"], "planner"))
        with self.assertRaises(ValueError):
            rules.check_argv(["ls"], "general-purpose")

    def test_external_planner_argv_read_only_holes_closed(self):
        """The allowlisted programs themselves must not mutate (review round 1, finding 1)."""
        denied = [
            (["find", ".", "-delete"], "-delete"),
            (["find", ".", "-exec", "rm", "{}", "+"], "-exec"),
            (["find", ".", "-execdir", "sh", "-c", "id", "{}", ";"], "-execdir"),
            (["find", ".", "-ok", "rm", "{}"], "-ok"),
            (["find", ".", "-okdir", "rm", "{}"], "-okdir"),
            (["find", ".", "-fprint", "x.txt"], "-fprint"),
            (["find", ".", "-fprint0", "x.txt"], "-fprint0"),
            (["find", ".", "-fprintf", "x.txt", "%p"], "-fprintf"),
            (["find", ".", "-fls", "x"], "-fls"),
            (["rg", "--pre", "python", "x", "."], "--pre"),
            (["rg", "--pre=python", "x", "."], "--pre=python"),
            (["rg", "--pre-glob", "*.py", "--pre", "python", "."], "--pre"),
            (["git", "diff", "--output=out.txt"], "--output=out.txt"),
            (["git", "log", "--output", "o"], "--output"),
            (["git", "grep", "-O", "sh", "x"], "-O"),
            (["git", "--open-files-in-pager", "grep", "x"], "--open-files-in-pager"),
            (["git", "log", "--ext-diff"], "--ext-diff"),
            (["git", "log", "--textconv"], "--textconv"),
            (["git", "--paginate", "log"], "--paginate"),
            (["git", "-ccore.pager=sh", "log"], "-ccore.pager=sh"),
            (["git", "-c", "core.pager=sh", "log"], "-c"),
            (["git", "--config", "core.pager=sh", "log"], "--config"),
            (["git", "log", "-c", "core.pager=sh"], "-c"),
            (["git", "config", "--list"], "'config'"),
            (["git", "remote", "-v"], "'remote'"),
            (["git", "branch", "-a"], "'branch'"),
            (["file", "-C", "x"], "not in the read-only allowlist"),
            (["file", "x"], "not in the read-only allowlist"),
            (["jq", "."], "not in the read-only allowlist"),
            (
                ["jq", "--rawfile", "s", "/etc/passwd", "."],
                "not in the read-only allowlist",
            ),
            (["jq", "-f", "prog.jq", "."], "not in the read-only allowlist"),
        ]
        for argv, needle in denied:
            with self.subTest(argv=argv):
                reason = rules.check_argv(argv, "external-planner")
                self.assertIsNotNone(reason, argv)
                self.assertIn(needle, reason, argv)
        # read-only forms of the same programs stay allowed
        allowed = [
            ["find", ".", "-name", "*.py", "-type", "f"],
            ["rg", "--files", "."],
            ["rg", "-g", "*.py", "planner", "."],
            ["git", "diff", "--stat"],
            ["git", "log", "--no-textconv", "-1"],
            ["git", "grep", "-n", "x", "."],
        ]
        for argv in allowed:
            with self.subTest(allowed=argv):
                self.assertIsNone(rules.check_argv(argv, "external-planner"), argv)

    def test_external_backlog_and_reviewer_boundaries(self) -> None:
        for role in ("external-backlog", "external-reviewer"):
            self.assertIsNone(rules.check_argv(["git", "status"], role))
            self.assertIsNotNone(rules.check_argv(["python", "-c", "print(1)"], role))
            self.assertIsNotNone(rules.check_write(".work/x/output.md", role))
            self.assertIsNotNone(rules.check_argv(["git", "commit"], role))

    def test_external_planner_commands_and_writes(self):
        # the same leaves/commit/snooze denials as the external implementer
        for command in ("git push", "git commit -m x", "habit-snooze --snooze x"):
            self.assertIsNotNone(rules.check_command(command, "external-planner"))
        self.assertIsNone(rules.check_command("git status", "external-planner"))
        # a producer may not write anything: the runner publishes the artifact
        self.assertIsNotNone(rules.check_write("plan.md", "external-planner"))
        self.assertIsNotNone(rules.check_write(".work/x/plan.md", "external-planner"))
        self.assertIn("may not write", rules.check_write("plan.md", "external-planner"))

    def test_external_implementer_writes_confined_to_worktree(self):
        outside = Path(self._tmp.name) / "elsewhere"
        outside.mkdir()
        cases = [
            ("src/a.py", None),
            ("../x", "../x is outside the worktree"),
            (str(outside / "a.py"), f"{outside / 'a.py'} is outside the worktree"),
            (".git", "writing under .git or .work is not allowed (.git)"),
            (
                "sub/.git/config",
                "writing under .git or .work is not allowed (sub/.git/config)",
            ),
            (
                "sub/.git./config",
                "writing under .git or .work is not allowed (sub/.git./config)",
            ),
            (".work./x", "writing under .git or .work is not allowed (.work./x)"),
            (
                ".work/t1/plan.md",
                "writing under .git or .work is not allowed (.work/t1/plan.md)",
            ),
            (".GIT/x", "writing under .git or .work is not allowed (.GIT/x)"),
        ]
        for path, expected in cases:
            with self.subTest(path=path):
                self.assertEqual(
                    rules.check_write(path, "external-implementer", self.root), expected
                )

    def test_claude_role_writes(self):
        for role in ("planner", "checker", "reviewer", "backlog"):
            with self.subTest(role=role):
                self.assertIsNotNone(rules.check_write("/repo/src/a.py", role))
                self.assertIsNone(rules.check_write("/repo/.work/x/review-1.md", role))
                self.assertIsNone(
                    rules.check_write("C:\\repo\\.work\\x\\plan.md", role)
                )
        self.assertIsNone(rules.check_write("/repo/src/a.py", "implementer"))

    def test_unknown_role_and_missing_root_raise(self):
        for role in ("general-purpose", "external", ""):
            with self.subTest(role=role):
                with self.assertRaises(ValueError):
                    rules.check_command("git push", role)
                with self.assertRaises(ValueError):
                    rules.check_write("a.py", role)
        with self.assertRaises(ValueError):
            rules.check_write("a", "external-implementer")

    def test_guard_runs_from_another_cwd(self):
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "git push"},
            "agent_type": "task-flow:planner",
        }
        result = subprocess.run(
            [sys.executable, str(GUARD)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=self._tmp.name,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        decision = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]
        self.assertEqual(decision, "deny")

    def test_guard_runs_under_uv(self):
        if shutil.which("uv") is None:
            self.skipTest("uv is not on PATH")
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "git push"},
            "agent_type": "task-flow:planner",
        }
        result = subprocess.run(
            ["uv", "run", "--quiet", "--script", str(GUARD)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=self._tmp.name,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        decision = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]
        self.assertEqual(decision, "deny")


class PublicationRuleTest(unittest.TestCase):
    def test_all_agent_roles_deny_publisher(self) -> None:
        import rules

        for role in rules.ROLES:
            for command in (
                "uv run --script plugins/task-flow/scripts/publish_task.py publish",
                "python publish_task.py prepare",
                "python autopilot.py delivery .work/t1",
                "gh api repos/owner/repo/pulls --method POST",
                "git push origin task/x",
                "gh pr ready 1",
                "git commit -m x",
            ):
                self.assertIsNotNone(
                    rules.check_command(command, role), (role, command)
                )

    def test_agents_cannot_write_publication_authority(self) -> None:
        import rules

        for role in rules.ROLES:
            for name in (
                "check-1",
                "review-1",
                "approval-1",
                "request",
                "grant-push",
                "grant-pr",
                "receipt",
            ):
                self.assertIsNotNone(
                    rules.check_write(
                        f".work/t1/publication-{name}.md", role, root=Path.cwd()
                    )
                )


if __name__ == "__main__":
    unittest.main()
