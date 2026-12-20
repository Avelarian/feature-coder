import hashlib
import unittest
from typing import Any, cast
from unittest.mock import patch

import httpx

from feature_coder import gitio
from feature_coder.errors import GitHubHardError, GitHubInfraError, GitHubVerificationError
from feature_coder.file_changes import FileChangeValidationError
from feature_coder.models import FileChange

BRANCH = "ticket/001-T4-a1"
KEY = "feature-coder/001/T4/a1"
MESSAGE = "Implement T4"


def json_response(payload: Any, status_code: int = 200) -> httpx.Response:
    return httpx.Response(
        status_code,
        json=payload,
        request=httpx.Request("GET", "https://api.github.com/test"),
    )


def hard_error(status_code: int, excerpt: str = "error") -> GitHubHardError:
    return GitHubHardError(
        f"GitHub request failed with {status_code}: {excerpt}",
        status_code=status_code,
        body_excerpt=excerpt,
    )


def blob_sha(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def entry(path: str, content: str, mode: str = "100644") -> dict[str, Any]:
    return {"path": path, "mode": mode, "type": "blob", "sha": blob_sha(content)}


class FakeGitHub:
    def __init__(self) -> None:
        self.head_sha = "base-commit"
        self.commits: dict[str, dict[str, Any]] = {
            "base-commit": {
                "sha": "base-commit",
                "tree": {"sha": "base-tree"},
                "parents": [],
                "message": "base",
            }
        }
        self.trees: dict[str, dict[str, Any]] = {
            "base-tree": {
                "sha": "base-tree",
                "tree": [
                    entry("backend/src/main.rs", "old main", "100755"),
                    entry("backend/src/old.rs", "old"),
                    entry("backend/src/unchanged.rs", "same"),
                ],
                "truncated": False,
            }
        }
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.ref_update_error: Exception | None = None
        self.concurrent_head: str | None = None
        self.mismatch_readback = False
        self.next_ref_read: str | None = None
        self.ref_updates = 0
        self.tree_counter = 0
        self.commit_counter = 0

    async def __call__(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        self.calls.append((method, path, kwargs))
        if "/contents/" in path:
            raise AssertionError("Contents API must not be used for file-change commits")
        if method == "GET" and "/git/ref/heads/" in path:
            sha = self.next_ref_read or self.head_sha
            self.next_ref_read = None
            return json_response({"object": {"sha": sha}})
        if method == "GET" and "/git/commits/" in path:
            sha = path.rsplit("/", 1)[-1]
            return json_response(self.commits[sha])
        if method == "GET" and "/git/trees/" in path:
            sha = path.rsplit("/", 1)[-1]
            return json_response(self.trees[sha])
        if method == "POST" and path.endswith("/git/blobs"):
            payload = cast(dict[str, Any], kwargs["json"])
            content = cast(str, payload["content"])
            return json_response({"sha": blob_sha(content)}, 201)
        if method == "POST" and path.endswith("/git/trees"):
            return self._create_tree(cast(dict[str, Any], kwargs["json"]))
        if method == "POST" and path.endswith("/git/commits"):
            return self._create_commit(cast(dict[str, Any], kwargs["json"]))
        if method == "PATCH" and "/git/refs/heads/" in path:
            return self._update_ref(cast(dict[str, Any], kwargs["json"]))
        raise AssertionError(f"unexpected request: {method} {path}")

    def _create_tree(self, payload: dict[str, Any]) -> httpx.Response:
        base_sha = cast(str, payload["base_tree"])
        entries = {cast(str, item["path"]): dict(item) for item in self.trees[base_sha]["tree"]}
        for raw in cast(list[dict[str, Any]], payload["tree"]):
            item = dict(raw)
            path = cast(str, item["path"])
            if item["sha"] is None:
                entries.pop(path, None)
            else:
                entries[path] = item
        self.tree_counter += 1
        sha = f"tree-{self.tree_counter}"
        self.trees[sha] = {
            "sha": sha,
            "tree": list(entries.values()),
            "truncated": False,
        }
        return json_response({"sha": sha}, 201)

    def _create_commit(self, payload: dict[str, Any]) -> httpx.Response:
        self.commit_counter += 1
        sha = f"commit-{self.commit_counter}"
        self.commits[sha] = {
            "sha": sha,
            "tree": {"sha": payload["tree"]},
            "parents": [{"sha": parent} for parent in payload["parents"]],
            "message": payload["message"],
        }
        return json_response({"sha": sha}, 201)

    def _update_ref(self, payload: dict[str, Any]) -> httpx.Response:
        if self.ref_update_error is not None:
            error = self.ref_update_error
            self.ref_update_error = None
            raise error
        if self.concurrent_head is not None:
            self.head_sha = self.concurrent_head
            self.concurrent_head = None
        sha = cast(str, payload["sha"])
        parents = [item["sha"] for item in self.commits[sha]["parents"]]
        if payload["force"] is not False or parents != [self.head_sha]:
            raise hard_error(422, "fast-forward refused")
        self.head_sha = sha
        self.ref_updates += 1
        if self.mismatch_readback:
            self.next_ref_read = "different-head"
            self.mismatch_readback = False
        return json_response({"object": {"sha": sha}})


async def write_changes(fake: FakeGitHub, changes: list[FileChange]) -> str:
    with patch.object(gitio, "_rest", fake):
        return await gitio.write_file_changes(
            BRANCH,
            changes,
            scope="backend/src/**",
            idempotency_key=KEY,
            message=MESSAGE,
        )


class TestAtomicFileChanges(unittest.IsolatedAsyncioTestCase):
    async def test_create_modify_delete_and_unchanged_use_one_atomic_commit(self) -> None:
        fake = FakeGitHub()
        changes = [
            FileChange("backend/src/new.rs", "new"),
            FileChange("backend/src/main.rs", "new main"),
            FileChange("backend/src/old.rs", None),
            FileChange("backend/src/unchanged.rs", "same"),
        ]

        result = await write_changes(fake, changes)

        self.assertEqual(result, fake.head_sha)
        self.assertNotEqual(result, "base-commit")
        commit = fake.commits[result]
        self.assertEqual(commit["parents"], [{"sha": "base-commit"}])
        self.assertIn(KEY, commit["message"])
        tree_calls = [
            kwargs
            for method, path, kwargs in fake.calls
            if method == "POST" and path.endswith("/git/trees")
        ]
        self.assertEqual(len(tree_calls), 1)
        entries = {item["path"]: item for item in tree_calls[0]["json"]["tree"]}
        self.assertEqual(
            set(entries),
            {"backend/src/new.rs", "backend/src/main.rs", "backend/src/old.rs"},
        )
        self.assertEqual(entries["backend/src/new.rs"]["mode"], "100644")
        self.assertEqual(entries["backend/src/main.rs"]["mode"], "100755")
        self.assertIsNone(entries["backend/src/old.rs"]["sha"])
        commit_calls = [
            kwargs
            for method, path, kwargs in fake.calls
            if method == "POST" and path.endswith("/git/commits")
        ]
        self.assertEqual(len(commit_calls), 1)
        ref_calls = [
            kwargs
            for method, path, kwargs in fake.calls
            if method == "PATCH" and "/git/refs/heads/" in path
        ]
        self.assertEqual(len(ref_calls), 1)
        self.assertIs(ref_calls[0]["json"]["force"], False)

    async def test_unchanged_file_returns_head_without_a_commit(self) -> None:
        fake = FakeGitHub()

        result = await write_changes(
            fake,
            [FileChange("backend/src/unchanged.rs", "same")],
        )

        self.assertEqual(result, "base-commit")
        self.assertEqual(fake.ref_updates, 0)
        self.assertFalse(
            any(
                method == "POST" and path.endswith("/git/commits") for method, path, _ in fake.calls
            )
        )

    async def test_retry_after_ref_failure_then_same_tree_retry_is_idempotent(self) -> None:
        fake = FakeGitHub()
        fake.ref_update_error = GitHubInfraError(
            "infra: GitHub 503",
            status_code=503,
            body_excerpt="unavailable",
        )
        changes = [FileChange("backend/src/main.rs", "new main")]

        with self.assertRaises(GitHubInfraError):
            await write_changes(fake, changes)
        self.assertEqual(fake.head_sha, "base-commit")

        result = await write_changes(fake, changes)
        self.assertEqual(result, fake.head_sha)
        self.assertEqual(fake.commits[result]["parents"], [{"sha": "base-commit"}])
        self.assertEqual(fake.ref_updates, 1)
        commit_count = len(fake.commits)

        retry_result = await write_changes(fake, changes)
        self.assertEqual(retry_result, result)
        self.assertEqual(len(fake.commits), commit_count)
        self.assertEqual(fake.ref_updates, 1)

    async def test_same_attempt_key_with_different_content_is_rejected(self) -> None:
        fake = FakeGitHub()
        first = await write_changes(fake, [FileChange("backend/src/main.rs", "first")])
        commit_count = len(fake.commits)

        with self.assertRaisesRegex(GitHubVerificationError, "idempotency key"):
            await write_changes(fake, [FileChange("backend/src/main.rs", "different")])

        self.assertEqual(fake.head_sha, first)
        self.assertEqual(len(fake.commits), commit_count)
        self.assertEqual(fake.ref_updates, 1)

    async def test_refused_fast_forward_is_a_hard_error_and_is_not_forced(self) -> None:
        fake = FakeGitHub()
        fake.concurrent_head = "other-commit"

        with self.assertRaises(GitHubHardError) as raised:
            await write_changes(fake, [FileChange("backend/src/main.rs", "new")])

        self.assertEqual(raised.exception.status_code, 422)
        self.assertEqual(fake.head_sha, "other-commit")
        ref_call = next(
            kwargs
            for method, path, kwargs in fake.calls
            if method == "PATCH" and "/git/refs/heads/" in path
        )
        self.assertIs(ref_call["json"]["force"], False)

    async def test_readback_head_mismatch_fails_verification(self) -> None:
        fake = FakeGitHub()
        fake.mismatch_readback = True

        with self.assertRaisesRegex(GitHubVerificationError, "head mismatch"):
            await write_changes(fake, [FileChange("backend/src/main.rs", "new")])

    async def test_invalid_changes_fail_before_any_rest_call(self) -> None:
        invalid_changes: list[list[FileChange]] = [
            [FileChange("../outside.rs", "no")],
            [FileChange("frontend/src/app.ts", "no")],
            [FileChange("backend/src/main.rs", cast(Any, b"\xff\x00"))],
        ]

        for changes in invalid_changes:
            with self.subTest(changes=changes):
                fake = FakeGitHub()
                with self.assertRaises(FileChangeValidationError):
                    await write_changes(fake, changes)
                self.assertEqual(fake.calls, [])


if __name__ == "__main__":
    unittest.main()
