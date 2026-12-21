import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read_dockerfile(project: str) -> str:
    return (ROOT / "sandbox" / project / "Dockerfile").read_text(encoding="utf-8")


class TestSandboxImages(unittest.TestCase):
    def test_backend_image_has_rust_tools_and_pinned_base(self) -> None:
        dockerfile = read_dockerfile("backend")

        self.assertIn("FROM docker.io/library/rust:1.85-bookworm", dockerfile)
        self.assertIn("rustup component add rustfmt clippy", dockerfile)
        self.assertIn("rustfmt --version", dockerfile)
        self.assertIn("cargo clippy --version", dockerfile)

    def test_frontend_image_has_node_22_and_pinned_base(self) -> None:
        dockerfile = read_dockerfile("frontend")

        self.assertIn("FROM docker.io/library/node:22.14.0-bookworm", dockerfile)
        self.assertIn("node --version", dockerfile)
        self.assertIn("npm --version", dockerfile)

    def test_both_images_are_non_root_with_python_git_and_writable_workspace(self) -> None:
        for project in ("backend", "frontend"):
            with self.subTest(project=project):
                dockerfile = read_dockerfile(project)
                self.assertIn("git python3", dockerfile)
                self.assertIn("python3 --version", dockerfile)
                self.assertIn("git --version", dockerfile)
                self.assertIn("USER appuser", dockerfile)
                self.assertIn("WORKDIR /workspace", dockerfile)
                self.assertIn("chown appuser:appuser /workspace", dockerfile)


if __name__ == "__main__":
    unittest.main()
