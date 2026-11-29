# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Offline policy fixtures; no real home, repository state, model or login."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import policy


class PolicyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name) / "project"
        self.home = Path(self.tmp.name) / "home"
        self.project.mkdir()
        self.home.mkdir()
        self.plan = self.project / "plan.md"
        self.task = self.project / "task"
        self.task.mkdir()
        self.set_plan()

    def write(self, text: str, user: bool = False) -> None:
        path = (self.home if user else self.project) / policy.CONFIG
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def set_plan(
        self,
        rating: str = "plan-risk: low",
        profiles: str = "python: src/a.py",
        steps: str = "1. Change `src/a.py` (python).",
    ) -> None:
        self.plan.write_text(
            f"# Plan: Test\n## Profiles\n{profiles}\n## Steps\n{steps}\n## Risks / open questions\n{rating}\n",
            encoding="utf-8",
        )

    def load(self) -> dict:
        return policy.load(self.project, self.home)

    def cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(Path, "home", return_value=self.home),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = policy.main([*args, "--project", str(self.project)])
        return code, out.getvalue(), err.getvalue()

    def test_publish_requires_complete_project_opt_in(self) -> None:
        config = '[publish]\nenabled = true\nrepository = "owner/repo"\nremote = "origin"\ncredential_env = "TASK_FLOW_PUBLISH_TOKEN"\n'
        self.assertEqual(self.load()["publish"], {"enabled": False})
        self.write(config, user=True)
        self.assertEqual(self.load()["publish"], {"enabled": False})
        self.write(config)
        self.assertTrue(self.load()["publish"]["enabled"])
        for bad in (
            config.replace("enabled = true", 'enabled = "true"'),
            config.replace(
                "owner/repo", "https://sentinel-secret@github.com/owner/repo"
            ),
            config.replace("TASK_FLOW_PUBLISH_TOKEN", "GH_TOKEN"),
            config.replace("origin", "--all"),
            config.replace('remote = "origin"\n', ""),
            config + 'unknown = "sentinel-secret"\n',
        ):
            self.write(bad)
            with self.assertRaises(policy.ConfigError) as caught:
                self.load()
            self.assertNotIn("sentinel-secret", str(caught.exception))

    def test_legacy(self) -> None:
        loaded = self.load()
        self.assertEqual(loaded["mode"], "legacy")
        self.assertTrue(policy.allow_auto(loaded, "high"))
        for action in ("plan-approval", "push", "pr", "merge", "release"):
            self.assertFalse(policy.decide(action, loaded, self.project)["allowed"])
        settings = self.project / ".claude/task-flow.md"
        settings.parent.mkdir()
        settings.write_text("## Finish\n- push: yes\n- pr: ask\n", encoding="utf-8")
        self.assertTrue(policy.decide("push", loaded, self.project)["allowed"])
        self.assertFalse(policy.decide("pr", loaded, self.project)["allowed"])
        for args in (
            ("show",),
            ("validate",),
            ("plan-risk", "--plan", str(self.plan)),
            ("allow-auto", "--scope", "plan-approval", "--plan-risk", "high"),
            ("decide", "push"),
        ):
            code, out, _ = self.cli(*args)
            self.assertEqual(code, 0)
            self.assertIn("legacy", out)

    def test_exact_presets_and_sources(self) -> None:
        expected = {
            "supervised": ("ask", "ask", "ask", "ask", False, "semi"),
            "gated": ("auto-low-risk", "auto", "auto", "ask", False, "semi"),
            "autonomous": ("auto", "auto", "auto", "auto-low-risk", True, "full"),
        }
        for preset, row in expected.items():
            with self.subTest(preset=preset):
                self.write(f'preset = "{preset}"')
                loaded = policy.effective(self.load(), "active")
                values = loaded["values"]
                self.assertEqual(
                    tuple(
                        values[k]
                        for k in (
                            "plan_approval",
                            "push",
                            "pr",
                            "merge",
                            "isolation_required",
                            "autopilot.mode",
                        )
                    ),
                    row,
                )
                self.assertEqual(values["release"], "ask")
                self.assertEqual(values["max_rounds"], 3)
                self.assertIs(values["no_progress_stop"], True)
                self.assertIsNone(values["budget_tokens"])
                self.assertIsNone(values["budget_usd"])
                self.assertEqual(values["risk_paths"], [])
                self.assertEqual(set(loaded["sources"].values()), {f"preset:{preset}"})
                self.assertFalse(
                    policy.decide("release", loaded, self.project, isolation="active")[
                        "allowed"
                    ]
                )

    def test_all_overrides(self) -> None:
        self.write("""preset = "gated"
plan_approval = "auto"
max_rounds = 2
no_progress_stop = true
push = "ask"
pr = "ask"
merge = "auto"
merge_with_remote = true
release = "auto"
isolation_required = true
budget_tokens = 100
budget_usd = 2.5
risk_paths = ["src/private/*"]
auto_replan = 1
auto_extra_rounds = 2
auto_epic_retry = 0
auto_torn_tombstone = 1
fix_attempts = 3
[autopilot]
mode = "full"
""")
        loaded = self.load()
        self.assertEqual(set(loaded["sources"].values()), {"project"})
        self.assertEqual(
            loaded["values"],
            {
                "plan_approval": "auto",
                "max_rounds": 2,
                "no_progress_stop": True,
                "push": "ask",
                "pr": "ask",
                "merge": "auto",
                "merge_with_remote": True,
                "release": "auto",
                "isolation_required": True,
                "budget_tokens": 100,
                "budget_usd": 2.5,
                "risk_paths": ["src/private/*"],
                "auto_replan": 1,
                "auto_extra_rounds": 2,
                "auto_epic_retry": 0,
                "auto_torn_tombstone": 1,
                "fix_attempts": 3,
                "autopilot.mode": "full",
            },
        )
        result = policy.decide("release", loaded, self.project, isolation="active")
        self.assertEqual(result["decision"], "auto (explicit)")

    def test_recovery_keys_default_zero_bounded_and_project_only(self) -> None:
        values = self.load()["values"]
        for key in policy.RECOVERY_KEYS:
            self.assertEqual(values[key], 0)
        for preset in policy.PRESETS:
            self.write(f'preset = "{preset}"\n')
            values = self.load()["values"]
            self.assertEqual([values[k] for k in policy.RECOVERY_KEYS], [0, 0, 0, 0])
        for key in policy.RECOVERY_KEYS:
            for bad in ("-1", "3", "true", '"1"', "1.0"):
                with self.subTest(key=key, value=bad):
                    self.write(f"{key} = {bad}\n")
                    with self.assertRaisesRegex(policy.ConfigError, key):
                        self.load()
            self.write(f"{key} = 2\n")
            self.assertEqual(self.load()["values"][key], 2)
            self.assertEqual(self.load()["sources"][key], "project")
        self.write("")
        self.write("auto_replan = 1\n", user=True)
        with self.assertRaisesRegex(policy.ConfigError, "auto_replan: project-only"):
            self.load()

    def test_fix_attempts_default_presets_bounds_and_scope(self) -> None:
        loaded = self.load()
        self.assertEqual(loaded["values"]["fix_attempts"], 1)
        self.assertEqual(loaded["sources"]["fix_attempts"], "default")
        for preset, expected in (("supervised", 1), ("gated", 1), ("autonomous", 2)):
            with self.subTest(preset=preset):
                self.write(f'preset = "{preset}"\n')
                values = self.load()["values"]
                self.assertEqual(values["fix_attempts"], expected)
        for bad in ("-1", "4", "true", '"1"', "1.0"):
            with self.subTest(value=bad):
                self.write(f"fix_attempts = {bad}\n")
                with self.assertRaisesRegex(policy.ConfigError, "fix_attempts"):
                    self.load()
        for good in (0, 3):
            self.write(f"fix_attempts = {good}\n")
            self.assertEqual(self.load()["values"]["fix_attempts"], good)
            self.assertEqual(self.load()["sources"]["fix_attempts"], "project")
        # Not project-only: the user file may set it, and the project file wins.
        self.write("fix_attempts = 2\n", user=True)
        self.write("")
        self.assertEqual(self.load()["values"]["fix_attempts"], 2)
        self.assertEqual(self.load()["sources"]["fix_attempts"], "user")
        self.write("fix_attempts = 0\n")
        self.assertEqual(self.load()["values"]["fix_attempts"], 0)
        self.assertIn("fix_attempts = 0 [project]", policy.table(self.load()))

    def test_merge_and_sources(self) -> None:
        self.write(
            'push = "auto"\npr = "auto"\nmax_rounds = 1\nisolation_required = true\nbudget_tokens = 100\nbudget_usd = 2',
            user=True,
        )
        self.write(
            'push = "ask"\nmax_rounds = 2\nisolation_required = false\nbudget_tokens = 200\nbudget_usd = 3'
        )
        loaded = self.load()
        self.assertEqual(loaded["values"]["push"], "ask")
        self.assertEqual(loaded["sources"]["push"], "project")
        self.assertEqual(loaded["sources"]["pr"], "user")
        self.assertEqual(loaded["sources"]["merge"], "default")
        for key, value in (
            ("max_rounds", 1),
            ("isolation_required", True),
            ("budget_tokens", 100),
            ("budget_usd", 2),
        ):
            self.assertEqual(loaded["values"][key], value)
            self.assertEqual(loaded["sources"][key], "user")
        self.write(
            "max_rounds = 1\nisolation_required = true\nbudget_tokens = 50\nbudget_usd = 1"
        )
        self.write(
            "max_rounds = 3\nisolation_required = false\nbudget_tokens = 200\nbudget_usd = 3",
            user=True,
        )
        for key in ("max_rounds", "isolation_required", "budget_tokens", "budget_usd"):
            self.assertEqual(self.load()["sources"][key], "project")

    def test_invalid_cli(self) -> None:
        cases = {
            "unknown": "unknown = true",
            "table": "[table]\nx = 1",
            "preset": 'preset = "other"',
            "plan_approval": 'plan_approval = "yes"',
            "push": "push = true",
            "pr": 'pr = "yes"',
            "merge": 'merge = "later"',
            "release": "release = 1",
            "isolation_required": "isolation_required = 1",
            "budget_tokens": "budget_tokens = true",
            "budget_usd": "budget_usd = inf",
            "risk_paths": 'risk_paths = "src/*"',
            "autopilot": "[autopilot]\nother = true",
            "autopilot.mode": '[autopilot]\nmode = "auto"',
        }
        for key, text in cases.items():
            with self.subTest(key=key):
                self.write(text)
                code, _, err = self.cli("validate")
                self.assertEqual(code, 2)
                self.assertIn(key, err)
        for key, values in {
            "max_rounds": ("0", "4", "true", "2.5"),
            "no_progress_stop": ("false", "1"),
            "budget_tokens": ("0", "-1", "1.5"),
            "budget_usd": ("0", "-1", "nan", "true"),
        }.items():
            for value in values:
                self.write(f"{key} = {value}")
                code, _, err = self.cli("validate")
                self.assertEqual(code, 2)
                self.assertIn(key, err)
        for path in (
            "/etc/*",
            "../src/*",
            "src/../../x",
            "C:/x",
            "~/.ssh/*",
            "src/./x",
            "src//x",
            "",
        ):
            self.write("risk_paths = " + json.dumps([path]))
            code, _, err = self.cli("validate")
            self.assertEqual(code, 2, path)
            self.assertIn("risk_paths", err)

    def test_preset_merge_retains_stricter_user_limits(self) -> None:
        self.write('preset = "gated"\nmax_rounds = 1\nbudget_usd = 2', user=True)
        self.write('preset = "supervised"')
        loaded = self.load()
        self.assertEqual(loaded["values"]["max_rounds"], 1)
        self.assertEqual(loaded["sources"]["max_rounds"], "user")
        self.assertEqual(loaded["values"]["budget_usd"], 2)
        self.assertEqual(loaded["values"]["push"], "ask")
        self.assertEqual(loaded["sources"]["push"], "preset:supervised")

    def test_explicit_user_release_and_project_override(self) -> None:
        self.write('release = "auto"', user=True)
        self.assertEqual(
            policy.decide("release", self.load(), self.project)["decision"],
            "auto (explicit)",
        )
        self.assertEqual(self.load()["sources"]["release"], "user")
        self.write('release = "ask"')
        self.assertFalse(policy.decide("release", self.load(), self.project)["allowed"])

    def test_isolation(self) -> None:
        for text in (
            'preset = "autonomous"',
            "isolation_required = true",
            'preset = "autonomous"\nisolation_required = false',
        ):
            self.write(text)
            for args in (
                ("validate",),
                ("show",),
                ("decide", "push"),
                ("allow-auto", "--scope", "plan-approval", "--plan-risk", "low"),
            ):
                code, _, err = self.cli(*args)
                self.assertEqual(code, 2)
                self.assertIn("missing isolation backend", err)
                self.assertIn(self.cli(*args, "--isolation", "active")[0], (0, 1))

    def test_plan_risk(self) -> None:
        for line in ("", "plan-risk: low\nplan-risk: low", "plan-risk: unknown"):
            self.set_plan(line)
            self.assertEqual(policy.plan_risk(self.plan, self.load()), "high")
        for rating in policy.risk.LEVELS:
            self.set_plan(f"plan-risk: {rating}")
            self.assertEqual(policy.plan_risk(self.plan, self.load()), rating)
        self.set_plan(steps="1. Explain " + " ".join(f"`word{n}`" for n in range(20)))
        self.assertEqual(policy.plan_risk(self.plan, self.load()), "low")
        self.set_plan(steps="\n".join(f"{n}. Change it" for n in range(1, 11)))
        self.assertEqual(policy.plan_risk(self.plan, self.load()), "medium")
        self.set_plan(profiles="python: " + ", ".join(f"src/{n}.py" for n in range(15)))
        self.assertEqual(policy.plan_risk(self.plan, self.load()), "medium")
        for path in (
            "src/auth/check.py",
            "plugins/task-flow/hooks/x.py",
            "scripts/rules.py",
            ".github/workflows/check.yml",
            "src/migrations/x.sql",
            ".claude/task-flow.md",
            "deploy/x.yaml",
            "scripts/release.py",
        ):
            self.set_plan(profiles="python: " + path)
            self.assertEqual(policy.plan_risk(self.plan, self.load()), "high", path)
        self.set_plan(steps="1. Change `src/private/a.py`.")
        self.assertEqual(policy.plan_risk(self.plan, self.load()), "low")
        self.write('risk_paths = ["src/private/*"]')
        self.assertEqual(policy.plan_risk(self.plan, self.load()), "high")
        self.write("risk_paths = []")
        self.set_plan(profiles="config: .claude/task-flow.md")
        self.assertEqual(policy.plan_risk(self.plan, self.load()), "high")

    def test_auto_clamp(self) -> None:
        for preset, answers in (
            ("gated", (True, False, False)),
            ("supervised", (False, False, False)),
            ("autonomous", (True, True, True)),
        ):
            self.write(f'preset = "{preset}"')
            for rating, allowed in zip(policy.risk.LEVELS, answers):
                self.set_plan(f"plan-risk: {rating}")
                code, _, _ = self.cli(
                    "allow-auto",
                    "--scope",
                    "plan-approval",
                    "--plan",
                    str(self.plan),
                    "--isolation",
                    "active",
                )
                self.assertEqual(code, 0 if allowed else 1)
                result = policy.decide(
                    "plan-approval",
                    self.load(),
                    self.project,
                    self.plan,
                    isolation="active",
                )
                self.assertEqual(result["allowed"], allowed)

    def test_merge_uses_shared_final_review_parser(self) -> None:
        self.write('merge = "auto-low-risk"')
        (self.task / "status.md").write_text("- round: 2\n", encoding="utf-8")
        review = self.task / "review-2.md"
        for rating in ("unavailable", "invalid", "low", "medium", "high"):
            text = (
                "# Review\n"
                if rating == "unavailable"
                else f"# Review\n## Human attention\nrisk: {rating}\nwhy: Fixture\n- none\n## Verdict: APPROVED\n"
            )
            review.write_text(text, encoding="utf-8")
            with patch.object(
                policy.risk, "parse_attention", wraps=policy.risk.parse_attention
            ) as shared:
                result = policy.decide(
                    "merge", self.load(), self.project, task_dir=self.task
                )
                self.assertEqual(result["allowed"], rating == "low")
                shared.assert_called_once_with(text)
        self.assertFalse(policy.decide("merge", self.load(), self.project)["allowed"])

    def test_merge_with_remote_is_a_project_only_boolean(self) -> None:
        self.assertIs(self.load()["values"]["merge_with_remote"], False)
        for preset in policy.PRESETS.values():
            self.assertNotIn("merge_with_remote", preset)
        for bad in ('"true"', "1", "[]"):
            with self.subTest(value=bad):
                self.write(f"merge_with_remote = {bad}")
                with self.assertRaisesRegex(policy.ConfigError, "merge_with_remote"):
                    self.load()
        self.write('preset = "autonomous"\nmerge_with_remote = true')
        loaded = self.load()
        self.assertIs(loaded["values"]["merge_with_remote"], True)
        self.assertEqual(loaded["sources"]["merge_with_remote"], "project")
        self.assertIn("merge_with_remote = true [project]", policy.table(loaded))
        (self.project / policy.CONFIG).unlink()
        self.write("merge_with_remote = true", user=True)
        with self.assertRaisesRegex(policy.ConfigError, "project-only"):
            self.load()

    def test_merge_settings_and_legacy_never_merge(self) -> None:
        (self.task / "status.md").write_text("- round: 1\n", encoding="utf-8")
        (self.task / "review-1.md").write_text(
            "# Review\n## Human attention\nrisk: low\nwhy: Fixture\n- none\n## Verdict: APPROVED\n",
            encoding="utf-8",
        )
        # No policy file: Finish has no merge key, so merge is never automatic.
        finish = self.project / ".claude" / "task-flow.md"
        finish.parent.mkdir(parents=True, exist_ok=True)
        finish.write_text("## Finish\n- push: yes\n- pr: yes\n", encoding="utf-8")
        legacy = policy.decide("merge", self.load(), self.project, task_dir=self.task)
        self.assertEqual(self.load()["mode"], "legacy")
        self.assertFalse(legacy["allowed"])
        for setting, allowed in (("ask", False), ("auto", True)):
            with self.subTest(setting=setting):
                self.write(f'merge = "{setting}"')
                result = policy.decide(
                    "merge", self.load(), self.project, task_dir=self.task
                )
                self.assertEqual((result["allowed"], result["risk"]), (allowed, None))

    def test_invalid_status_never_uses_a_stale_low_review(self) -> None:
        self.write('merge = "auto-low-risk"')
        (self.task / "review-2.md").write_text(
            "# Review\n## Human attention\nrisk: low\nwhy: Fixture\n- none\n## Verdict: APPROVED\n",
            encoding="utf-8",
        )
        for status in (
            "",
            "- round: 0\n",
            "- round: 4\n",
            "- round: 2\n- round: invalid\n",
        ):
            with self.subTest(status=status):
                (self.task / "status.md").write_text(status, encoding="utf-8")
                self.assertFalse(
                    policy.decide(
                        "merge", self.load(), self.project, task_dir=self.task
                    )["allowed"]
                )

    def test_removed_metrics_table_is_refused_with_a_hint(self) -> None:
        self.write("[metrics]\nenabled = false\n")
        with self.assertRaisesRegex(policy.ConfigError, "removed in task-flow 0.20.0"):
            self.load()

    def test_output_is_versioned_and_safe(self) -> None:
        self.write('preset = "gated"\nrelease = "auto"')
        secret = "sensitive-value-for-test"
        with patch.dict("os.environ", {"POLICY_TEST_SECRET": secret}):
            code, out, err = self.cli("show", "--format", "json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["schema"], "policy/1")
        self.assertNotIn(secret, out + err)
        self.assertNotIn(str(self.home), out)
        self.assertEqual(
            data["files"][0]["path"], str((self.project / policy.CONFIG).resolve())
        )
        self.assertIn("auto (explicit)", self.cli("show")[1])
        self.write('push = "' + secret + '"')
        self.assertNotIn(secret, self.cli("validate")[2])


if __name__ == "__main__":
    unittest.main()
