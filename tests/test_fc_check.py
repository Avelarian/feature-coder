import subprocess
import tempfile
import unittest
from pathlib import Path

from feature_coder.fc_check import render_fc_check_script


class TestRenderFcCheckScript(unittest.TestCase):
    def test_script_contains_commands(self) -> None:
        script = render_fc_check_script(
            "backend",
            ("cargo fmt --check", "cargo clippy -- -D warnings"),
        )
        self.assertIn("cargo fmt --check", script)
        self.assertIn("cargo clippy -- -D warnings", script)
        self.assertIn("backend", script)

    def test_script_quotes_single_quotes(self) -> None:
        script = render_fc_check_script("backend", ("echo 'hi'",))
        self.assertIn("'\\''hi'\\''", script)

    def test_script_cds_to_repo_root(self) -> None:
        script = render_fc_check_script("backend", ("cargo fmt --check",))
        self.assertIn("git rev-parse --show-toplevel", script)

    def test_script_is_valid_bash(self) -> None:
        script = render_fc_check_script("backend", ("cargo fmt --check",))
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
            f.write(script)
            path = f.name
        result = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_script_runs_passing_commands(self) -> None:
        project = "ut-pass"
        script = render_fc_check_script(project, ("echo hello", "true"))
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
            f.write(script)
            path = f.name
        result = subprocess.run(["bash", path, project], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PASS: echo hello", result.stdout)
        self.assertIn("RESULT: PASS", result.stdout)
        log = Path(f"/tmp/fc-check/{project}.log")
        self.assertTrue(log.exists())
        self.assertIn("hello", log.read_text())

    def test_script_runs_failing_commands(self) -> None:
        project = "ut-fail"
        script = render_fc_check_script(
            project,
            ("echo 'error: something broke' && false",),
        )
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
            f.write(script)
            path = f.name
        result = subprocess.run(["bash", path, project], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL:", result.stdout)
        self.assertIn("RESULT: FAIL", result.stdout)
        self.assertIn("error: something broke", result.stdout)

    def test_script_rejects_unknown_project(self) -> None:
        script = render_fc_check_script("backend", ("true",))
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
            f.write(script)
            path = f.name
        result = subprocess.run(["bash", path, "nope"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage: fc-check", result.stderr)


if __name__ == "__main__":
    unittest.main()
