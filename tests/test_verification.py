import csv
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from revive_anything.cli import main
from revive_anything.core import image_for, plan, verdict
from revive_anything.report import write_report
from revive_anything.runner import bind_mount, capture, classify, run_trial
from revive_anything.source import git_env, project_root, snapshot


class EvidenceTests(unittest.TestCase):
    def test_setup_errors_do_not_establish_recovery(self):
        for phase in ["setup", "install", "build"]:
            status, _ = classify({}, phase, 1, "")
            self.assertEqual(verdict([{"status": status}, {"status": "passed"}]),
                             "CANDIDATE_PASSES_BASELINE_INCONCLUSIVE")

    def test_test_runner_evidence(self):
        cases = [
            ("pytest", 0, "4 passed in 0.1s", "passed"),
            ("pytest", 0, "4 skipped in 0.1s", "unverified"),
            ("pytest", 5, "no tests ran", "unverified"),
            ("pytest", 1, "/bin/python: No module named pytest", "inconclusive"),
            ("pytest", 1, "1 failed", "failed"),
            ("unittest", 0, "Ran 0 tests in 0.001s\n\nOK", "unverified"),
            ("unittest", 0, "Ran 3 tests in 0.001s\n\nOK (skipped=3)", "unverified"),
            ("unittest", 0, "Ran 3 tests in 0.001s\n\nOK (skipped=1)", "passed"),
        ]
        for runner, code, output, expected in cases:
            with self.subTest(runner=runner, output=output):
                self.assertEqual(classify({"commands": [["python", "-m", runner]]},
                                          "test", code, output)[0], expected)
        self.assertEqual(classify({"commands": [["npm", "test"]]}, "test", 0, "# pass 0\n")[0], "unverified")

    def test_repetitions_require_consistent_outcomes_and_images(self):
        a = {"runtime": "22", "image_id": "aaa", "status": "failed"}
        b = {"runtime": "18", "image_id": "bbb", "status": "passed"}
        self.assertEqual(verdict([a, b, a, b]), "RUNTIME_RECOVERED")
        for changed in [dict(a, status="passed"), dict(a, image_id="ccc")]:
            self.assertEqual(verdict([a, b, changed, b]), "INCONSISTENT_RESULTS")

    def test_historical_images(self):
        for version, suite in [("13", "buster"), ("15", "buster"), ("19", "bullseye")]:
            self.assertEqual(image_for("node", version), f"node:{version}-{suite}")

    def test_bounded_output_and_timeout(self):
        code, tail, clipped, expired = capture([sys.executable, "-c", "print('x' * 10000)"], 10, limit=500)
        self.assertEqual(code, 0)
        self.assertEqual(len(tail), 500)
        self.assertTrue(clipped)
        self.assertFalse(expired)
        self.assertTrue(capture([sys.executable, "-c", "import time; time.sleep(20)"], 1)[3])

    def test_docker_offline_and_image_identity(self):
        p = {"ecosystem": "node", "commands": [["npm", "test"]]}
        image_id = "sha256:" + "a" * 64
        inspect = subprocess.CompletedProcess([], 0, stdout=image_id, stderr="")
        cleanup = subprocess.CompletedProcess([], 0, stdout=b"", stderr=b"")

        def fake_capture(args, timeout):
            name = args[args.index("--name") + 1]
            self.assertEqual(args[args.index("--network") + 1], "none")
            self.assertEqual(args[args.index("--entrypoint") + 2], image_id)
            self.assertIn("--read-only", args)
            self.assertEqual(args[args.index("--pull") + 1], "never")
            return 1, f"\n{name} BEGIN test\nassertion failed\n{name} END test 1\n", False, False

        with patch("revive_anything.runner.subprocess.run", side_effect=[inspect, cleanup]), \
             patch("revive_anything.runner.capture", side_effect=fake_capture):
            trial = run_trial(Path("."), p, "18", 10, False)
        self.assertEqual((trial["phase"], trial["status"], trial["exit_code"]), ("test", "failed", 1))
        self.assertEqual(trial["log_sha256"], hashlib.sha256(trial["log"].encode()).hexdigest())

    def test_missing_image_preserves_diagnostic(self):
        missing = subprocess.CompletedProcess([], 1, stdout="", stderr="No such image")
        with patch("revive_anything.runner.subprocess.run", return_value=missing):
            trial = run_trial(Path("."), {"ecosystem": "node"}, "18", 10, False)
        self.assertEqual(trial["status"], "inconclusive")
        self.assertIsNone(trial["exit_code"])
        self.assertIn("docker pull node:18-bookworm", trial["reason"])
        self.assertIn("No such image", trial["log"])

    def test_mount_paths_with_spaces_and_commas(self):
        path = Path("two, projects")
        self.assertIn("source=" + str(path.resolve()), next(csv.reader([bind_mount(path)])))

    def test_rerun_removes_only_obsolete_unmodified_logs(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            trial = {"log": "some log\n", "image": "example", "attempt": 1, "status": "passed",
                     "phase": "test", "reason": "passed", "exit_code": 0}
            trial["log_sha256"] = hashlib.sha256(trial["log"].encode()).hexdigest()
            report = {"commit": "abc", "trials": [trial, trial], "verdict": "BASELINE_PASSES",
                      "plan": {"warnings": []}, "images": ["example"]}
            write_report(root, report)
            (root / "trial-2.log").write_text("user annotation")
            write_report(root, dict(report, trials=[], verdict="NOT_EXECUTED"))
            self.assertFalse((root / "trial-1.log").exists())
            self.assertEqual((root / "trial-2.log").read_text(), "user annotation")


class SourceTests(unittest.TestCase):
    def test_historical_snapshot_and_nested_project(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo = root / "repo"
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            git = ["git", "-C", str(repo), "-c", "user.name=CI", "-c", "user.email=ci@example.invalid"]
            project = repo / "examples" / "old"
            project.mkdir(parents=True)
            (project / "package.json").write_text('{"scripts":{"test":"node test.js"}}')
            hint = project / ".nvmrc"
            hint.write_text("18")
            subprocess.run([*git, "add", "."], check=True)
            subprocess.run([*git, "commit", "-qm", "old"], check=True)
            old = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
            hint.write_text("20")
            subprocess.run([*git, "commit", "-qam", "new"], check=True)
            out = root / "out"
            self.assertEqual(main([str(repo), "--project-dir", "examples/old", "--revision", old,
                                   "--out", str(out)]), 0)
            report = json.loads((out / "report.json").read_text())
            self.assertEqual(report["commit"], old)
            self.assertEqual(report["plan"]["versions"], ["22", "18"])
            self.assertEqual(report["project_dir"], "examples/old")
            home = root / "home"
            home.mkdir()
            dest = root / "snap"
            snapshot(str(repo), dest, home)
            self.assertFalse((dest / ".git").exists())
            self.assertEqual((dest / "examples/old/.nvmrc").read_text(), "20")

    def test_os_proxy_without_inheriting_git_configuration(self):
        with patch.dict(os.environ, {"HTTPS_PROXY": "http://example.invalid", "GIT_CONFIG_COUNT": "1"}, clear=True):
            env = git_env(Path("."))
        self.assertIn("HTTPS_PROXY", env)
        self.assertNotIn("GIT_CONFIG_COUNT", env)

    def test_invalid_project_paths(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for value in ["../outside", "C:/Windows", "/tmp", ".git", "missing"]:
                with self.subTest(value=value), self.assertRaises(ValueError):
                    project_root(root, value)
            if os.name != "nt":
                (root / "link").symlink_to(root, target_is_directory=True)
                with self.assertRaises(ValueError):
                    project_root(root, "link")

    def test_invalid_revision(self):
        with self.assertRaisesRegex(ValueError, "40-character"):
            snapshot(".", Path("."), Path("."), "main")

    def test_plain_python_suffix_suite_without_install(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tests = root / "tests"
            tests.mkdir()
            (tests / "algorithm_test.py").touch()
            planned = plan(root)
            self.assertEqual(planned["commands"], [
                ["python", "-m", "unittest", "discover", "-v", "-s", "tests", "-p", "*_test.py"]
            ])
            (tests / "test_other.py").touch()
            self.assertEqual(len(plan(root)["commands"]), 2)
            (tests / "test_shared_test.py").touch()
            self.assertEqual(plan(root)["commands"][-1][-1], "algorithm_test.py")
            (root / "requirements.txt").write_text("# pytest is unnecessary here")
            self.assertIn("unittest", plan(root)["commands"][-1])

    def test_manifests_and_test_suite_types(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "requirements.txt").touch()
            (root / "tests").touch()
            self.assertFalse(plan(root)["has_tests"])
            (root / "package.json").write_text('{"scripts":{"build": 5}}')
            with self.assertRaisesRegex(ValueError, "must be strings"):
                plan(root)
