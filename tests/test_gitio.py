import base64
import os
import unittest
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from feature_coder import gitio
from feature_coder.activities.git import fast_forward_activity
from feature_coder.errors import (
    GitHubHardError,
    GitHubInfraError,
    GitHubVerificationError,
    MissingGitHubTokenError,
)
from feature_coder.gitio import _rest
from feature_coder.models import IntegrationDiverged, PreparedBranch, Spec, SpecPrUpdate, Ticket


def response(status_code: int, text: str) -> httpx.Response:
    return httpx.Response(
        status_code,
        text=text,
        request=httpx.Request("GET", "https://api.github.com/test"),
    )


def json_response(payload: Any, status_code: int = 200) -> httpx.Response:
    return httpx.Response(
        status_code,
        json=payload,
        request=httpx.Request("GET", "https://api.github.com/test"),
    )


def pr_update(*, create: bool = True) -> SpecPrUpdate:
    return SpecPrUpdate(
        spec_id="001",
        status="paused_max_tickets" if create else "blocked",
        integrated_ticket_ids=("T1",),
        execution_id="run-1",
        run_cost_eur=0.1,
        create=create,
    )


def ref_response(sha: str) -> httpx.Response:
    return json_response({"object": {"sha": sha}})


def hard_error(status_code: int, excerpt: str = "error") -> GitHubHardError:
    return GitHubHardError(
        f"GitHub request failed with {status_code}: {excerpt}",
        status_code=status_code,
        body_excerpt=excerpt,
    )


def client_returning(result: httpx.Response) -> MagicMock:
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.request = AsyncMock(return_value=result)
    return client


class TestRest(unittest.IsolatedAsyncioTestCase):
    async def test_4xx_raises_hard_error_with_status_and_excerpt(self) -> None:
        client = client_returning(response(422, "fast-forward refused"))
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch("feature_coder.gitio.httpx.AsyncClient", return_value=client),
        ):
            with self.assertRaises(GitHubHardError) as raised:
                await _rest("PATCH", "/repos/acme/repo/git/refs/heads/main")

        self.assertEqual(raised.exception.status_code, 422)
        self.assertEqual(raised.exception.body_excerpt, "fast-forward refused")
        self.assertIn("422", str(raised.exception))
        self.assertIn("fast-forward refused", str(raised.exception))

    async def test_5xx_raises_infra_error_with_status_and_excerpt(self) -> None:
        client = client_returning(response(503, "unavailable"))
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch("feature_coder.gitio.httpx.AsyncClient", return_value=client),
        ):
            with self.assertRaises(GitHubInfraError) as raised:
                await _rest("GET", "/repos/acme/repo")

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(raised.exception.body_excerpt, "unavailable")

    async def test_timeout_raises_infra_error(self) -> None:
        client = client_returning(response(200, "unused"))
        client.request = AsyncMock(
            side_effect=httpx.ReadTimeout(
                "slow",
                request=httpx.Request("GET", "https://api.github.com/test"),
            )
        )
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch("feature_coder.gitio.httpx.AsyncClient", return_value=client),
        ):
            with self.assertRaises(GitHubInfraError) as raised:
                await _rest("GET", "/repos/acme/repo")

        self.assertIsNone(raised.exception.status_code)
        self.assertEqual(raised.exception.body_excerpt, "")

    async def test_missing_token_fails_before_http(self) -> None:
        with (
            patch.dict(os.environ, {"GH_TOKEN": "fallback"}, clear=True),
            patch("feature_coder.gitio.httpx.AsyncClient") as client_class,
        ):
            with self.assertRaises(MissingGitHubTokenError) as raised:
                await _rest("GET", "/repos/acme/repo")

        self.assertEqual(str(raised.exception), "GITHUB_TOKEN missing")
        client_class.assert_not_called()

    async def test_success_returns_response(self) -> None:
        expected = response(200, "ok")
        client = client_returning(expected)
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch("feature_coder.gitio.httpx.AsyncClient", return_value=client),
        ):
            actual = await _rest("GET", "/repos/acme/repo")

        self.assertIs(actual, expected)


class TestTokenPreflight(unittest.IsolatedAsyncioTestCase):
    async def test_missing_token_fails_before_http(self) -> None:
        rest = AsyncMock()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(gitio, "_rest", rest),
        ):
            with self.assertRaisesRegex(MissingGitHubTokenError, "GITHUB_TOKEN missing"):
                await gitio.check_github_token()

        rest.assert_not_called()

    async def test_rejected_token_has_clear_hard_error(self) -> None:
        rest = AsyncMock(side_effect=hard_error(401, "Bad credentials"))
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch.object(gitio, "_rest", rest),
        ):
            with self.assertRaises(GitHubHardError) as raised:
                await gitio.check_github_token()

        self.assertEqual(raised.exception.status_code, 401)
        self.assertIn("GITHUB_TOKEN expired, revoked, or invalid", str(raised.exception))

    async def test_other_client_errors_are_not_relabelled_as_token_expiry(self) -> None:
        rest = AsyncMock(side_effect=hard_error(403, "Forbidden"))
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch.object(gitio, "_rest", rest),
        ):
            with self.assertRaises(GitHubHardError) as raised:
                await gitio.check_github_token()

        self.assertEqual(raised.exception.status_code, 403)
        self.assertNotIn("expired", str(raised.exception))

    async def test_valid_token_checks_the_target_repository(self) -> None:
        rest = AsyncMock(return_value=json_response({"full_name": "Avelarian/fambank"}))
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch.object(gitio, "_rest", rest),
        ):
            await gitio.check_github_token()

        rest.assert_awaited_once_with("GET", "/repos/Avelarian/fambank")


class TestWriteVerification(unittest.IsolatedAsyncioTestCase):
    async def test_ensure_branch_reads_back_created_ref(self) -> None:
        rest = AsyncMock(
            side_effect=[
                hard_error(404, "missing"),
                ref_response("base-sha"),
                json_response({"ref": "refs/heads/ticket/001-T4-a1"}),
                ref_response("base-sha"),
            ]
        )
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch.object(gitio, "_rest", rest),
        ):
            result = await gitio.ensure_branch("main", "ticket/001-T4-a1")

        self.assertEqual(
            result,
            PreparedBranch(name="ticket/001-T4-a1", attempt=1),
        )
        self.assertEqual(rest.await_count, 4)
        self.assertEqual(rest.await_args_list[2].args[0], "POST")

    async def test_ensure_branch_fast_forwards_empty_branch_behind_spec(self) -> None:
        branch = "ticket/001-T4-a1"
        rest = AsyncMock(
            side_effect=[
                json_response({"name": branch}),
                json_response({"status": "behind", "ahead_by": 0, "behind_by": 2}),
                ref_response("spec-sha"),
                json_response({}),
                ref_response("spec-sha"),
            ]
        )

        with patch.object(gitio, "_rest", rest):
            result = await gitio.ensure_branch("spec/001", branch)

        self.assertEqual(result, PreparedBranch(name=branch, attempt=1))
        patch_call = rest.await_args_list[3]
        self.assertEqual(patch_call.args[0], "PATCH")
        self.assertEqual(patch_call.kwargs["json"], {"sha": "spec-sha", "force": False})

    async def test_ensure_branch_starts_new_attempt_for_diverged_branch(self) -> None:
        branch = "ticket/001-T4-a1"
        rest = AsyncMock(
            side_effect=[
                json_response({"name": branch}),
                json_response({"status": "diverged", "ahead_by": 1, "behind_by": 2}),
                json_response([{"name": branch}]),
                ref_response("spec-sha"),
                json_response({}),
                ref_response("spec-sha"),
            ]
        )

        with patch.object(gitio, "_rest", rest):
            result = await gitio.ensure_branch("spec/001", branch)

        self.assertEqual(
            result,
            PreparedBranch(name="ticket/001-T4-a2", attempt=2),
        )
        create_call = rest.await_args_list[4]
        self.assertEqual(create_call.args[0], "POST")
        self.assertEqual(
            create_call.kwargs["json"],
            {"ref": "refs/heads/ticket/001-T4-a2", "sha": "spec-sha"},
        )

    async def test_ensure_branch_does_not_create_over_cap_attempt(self) -> None:
        branch = "ticket/001-T4-a3"
        rest = AsyncMock(
            side_effect=[
                json_response({"name": branch}),
                json_response({"status": "diverged", "ahead_by": 1, "behind_by": 2}),
                json_response(
                    [
                        {"name": "ticket/001-T4-a1"},
                        {"name": "ticket/001-T4-a2"},
                        {"name": branch},
                    ]
                ),
            ]
        )

        with patch.object(gitio, "_rest", rest):
            result = await gitio.ensure_branch("spec/001", branch)

        self.assertEqual(
            result,
            PreparedBranch(name="ticket/001-T4-a4", attempt=4),
        )
        self.assertEqual(rest.await_count, 3)
        self.assertTrue(all(call.args[0] == "GET" for call in rest.await_args_list))

    async def test_ensure_branch_reuses_branch_with_current_spec_base(self) -> None:
        branch = "ticket/001-T4-a1"
        rest = AsyncMock(
            side_effect=[
                json_response({"name": branch}),
                json_response({"status": "ahead", "ahead_by": 1, "behind_by": 0}),
            ]
        )

        with patch.object(gitio, "_rest", rest):
            result = await gitio.ensure_branch("spec/001", branch)

        self.assertEqual(result, PreparedBranch(name=branch, attempt=1))
        self.assertEqual(rest.await_count, 2)

    async def test_fast_forward_refusal_is_hard_error(self) -> None:
        rest = AsyncMock(side_effect=[ref_response("source-sha"), hard_error(422, "refused")])
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch.object(gitio, "_rest", rest),
        ):
            with self.assertRaises(GitHubHardError) as raised:
                await gitio.fast_forward("spec/001", "ticket/001-T4-a1")

        self.assertEqual(raised.exception.status_code, 422)
        self.assertEqual(rest.await_count, 2)

    async def test_fast_forward_detects_target_sha_mismatch(self) -> None:
        rest = AsyncMock(
            side_effect=[
                ref_response("source-sha"),
                json_response({}),
                ref_response("old-sha"),
            ]
        )
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch.object(gitio, "_rest", rest),
        ):
            with self.assertRaises(GitHubVerificationError) as raised:
                await gitio.fast_forward("spec/001", "ticket/001-T4-a1")

        self.assertIn("source-sha", str(raised.exception))
        self.assertIn("old-sha", str(raised.exception))

    async def test_fast_forward_reads_back_expected_sha(self) -> None:
        rest = AsyncMock(
            side_effect=[
                ref_response("source-sha"),
                json_response({}),
                ref_response("source-sha"),
            ]
        )
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch.object(gitio, "_rest", rest),
        ):
            await gitio.fast_forward("spec/001", "ticket/001-T4-a1")

        self.assertEqual(rest.await_count, 3)

    async def test_fast_forward_rejects_source_that_moved_from_written_sha(self) -> None:
        rest = AsyncMock(return_value=ref_response("new-source-sha"))
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch.object(gitio, "_rest", rest),
        ):
            with self.assertRaisesRegex(GitHubVerificationError, "written-sha"):
                await gitio.fast_forward(
                    "spec/001",
                    "ticket/001-T4-a1",
                    "written-sha",
                )

        self.assertEqual(rest.await_count, 1)

    async def test_fast_forward_uses_the_expected_written_sha(self) -> None:
        rest = AsyncMock(
            side_effect=[
                ref_response("written-sha"),
                json_response({}),
                ref_response("written-sha"),
            ]
        )
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch.object(gitio, "_rest", rest),
        ):
            await gitio.fast_forward(
                "spec/001",
                "ticket/001-T4-a1",
                "written-sha",
            )

        patch_call = rest.await_args_list[1]
        self.assertEqual(patch_call.args[0], "PATCH")
        self.assertEqual(
            patch_call.kwargs["json"],
            {"sha": "written-sha", "force": False},
        )

    async def test_fast_forward_activity_returns_divergence_with_both_shas(self) -> None:
        error = GitHubHardError(
            "GitHub PATCH ref failed with 422: Update is not a fast forward",
            status_code=422,
            body_excerpt="Update is not a fast forward",
        )
        with (
            patch.object(gitio, "fast_forward", AsyncMock(side_effect=error)),
            patch.object(
                gitio,
                "commit_sha",
                AsyncMock(side_effect=["spec-sha", "ticket-sha"]),
            ),
        ):
            result = await fast_forward_activity(
                "spec/001",
                "ticket/001-T4-a1",
                "ticket-sha",
            )

        self.assertEqual(
            result,
            IntegrationDiverged(
                target_sha="spec-sha",
                source_sha="ticket-sha",
                message=str(error),
            ),
        )

    async def test_fast_forward_activity_reraises_other_422_errors(self) -> None:
        error = GitHubHardError(
            "GitHub PATCH ref failed with 422: validation failed",
            status_code=422,
            body_excerpt="validation failed",
        )
        with patch.object(gitio, "fast_forward", AsyncMock(side_effect=error)):
            with self.assertRaises(GitHubHardError):
                await fast_forward_activity("spec/001", "ticket/001-T4-a1")

    async def test_write_text_reads_back_commit_head(self) -> None:
        content = base64.b64encode(b"old content").decode()
        rest = AsyncMock(
            side_effect=[
                json_response({"encoding": "base64", "content": content, "sha": "blob-sha"}),
                json_response({"commit": {"sha": "commit-sha"}}),
                ref_response("commit-sha"),
            ]
        )
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch.object(gitio, "_rest", rest),
        ):
            result = await gitio.write_text(
                "specs/001/tickets.md", "new content", "spec/001", "update"
            )

        self.assertEqual(result, "commit-sha")
        self.assertEqual(rest.await_count, 3)

    async def test_write_text_allows_expected_missing_file(self) -> None:
        rest = AsyncMock(
            side_effect=[
                hard_error(404, "missing"),
                json_response({"commit": {"sha": "commit-sha"}}),
                ref_response("commit-sha"),
            ]
        )
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch.object(gitio, "_rest", rest),
        ):
            result = await gitio.write_text("specs/001/new.md", "content", "spec/001", "create")

        self.assertEqual(result, "commit-sha")
        self.assertEqual(rest.await_count, 3)

    async def test_open_pr_updates_existing_pr(self) -> None:
        url = "https://github.com/Avelarian/fambank/pull/7"
        rest = AsyncMock(
            side_effect=[
                json_response([{"number": 7, "html_url": url, "body": "Total cost: EUR 0.2500"}]),
                json_response({"number": 7, "html_url": url}),
            ]
        )
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch.object(gitio, "_rest", rest),
        ):
            result = await gitio.open_pr("spec/001", "main", "title", pr_update())

        self.assertEqual(result, url)
        self.assertEqual(rest.await_count, 2)
        self.assertEqual(rest.await_args_list[1].args[0], "PATCH")
        self.assertTrue(rest.await_args_list[1].args[1].endswith("/pulls/7"))
        body = rest.await_args_list[1].kwargs["json"]["body"]
        self.assertIn("Total recorded cost: EUR 0.3500", body)

    async def test_open_pr_does_not_create_when_update_is_existing_only(self) -> None:
        rest = AsyncMock(side_effect=[json_response([])])
        update = SpecPrUpdate(
            spec_id="001",
            status="blocked",
            integrated_ticket_ids=("T1",),
            execution_id="run-1",
            run_cost_eur=0.1,
            create=False,
        )

        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch.object(gitio, "_rest", rest),
        ):
            result = await gitio.open_pr("spec/001", "main", "title", update)

        self.assertEqual(result, "")
        self.assertEqual(rest.await_count, 1)

    async def test_open_pr_rejects_invalid_url(self) -> None:
        rest = AsyncMock(
            side_effect=[
                json_response([]),
                json_response({"number": 7, "html_url": ""}),
            ]
        )
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch.object(gitio, "_rest", rest),
        ):
            with self.assertRaises(GitHubVerificationError):
                await gitio.open_pr("spec/001", "main", "title", pr_update())

    async def test_repo_url_contains_no_credentials(self) -> None:
        with patch.dict(os.environ, {"GITHUB_TOKEN": "secret-token"}):
            self.assertEqual(gitio._repo_url(), "https://github.com/Avelarian/fambank.git")

    async def test_sandbox_git_fallback_is_removed(self) -> None:
        self.assertFalse(hasattr(gitio, "_run_git_script"))


def commits_rest(commits: list[dict[str, Any]]) -> AsyncMock:
    """Mock the GitHub commits listing endpoint for trailer-based ticket_integrated."""

    async def fake_rest(method: str, path: str, **kwargs: Any) -> httpx.Response:
        if "/commits" in path and method == "GET":
            return json_response(commits)
        raise AssertionError(f"unexpected call: {method} {path}")

    return AsyncMock(side_effect=fake_rest)


def commit_with_message(message: str, sha: str = "abc123") -> dict[str, Any]:
    return {
        "sha": sha,
        "commit": {
            "message": message,
            "author": {"name": "test", "email": "test@test.com", "date": "2026-01-01T00:00:00Z"},
        },
    }


class TestTicketIntegrated(unittest.IsolatedAsyncioTestCase):
    async def test_trailer_commit_on_spec_branch_is_integrated(self) -> None:
        rest = commits_rest(
            [
                commit_with_message(
                    "feature-coder: 001 T1 attempt 1\n\n"
                    "Idempotency-Key: feature-coder-write/001/T1/a1\n"
                    "Feature-Coder-Ticket: 001-T1"
                ),
                commit_with_message("chore: initial commit", sha="def456"),
            ]
        )
        with patch.object(gitio, "_rest", rest):
            result = await gitio.ticket_integrated("spec/001", "001", "T1")

        self.assertTrue(result)

    async def test_fresh_identical_branch_without_trailer_is_not_integrated(self) -> None:
        """A branch created from spec but never worked on has no trailer commits."""
        rest = commits_rest(
            [
                commit_with_message("fix(spec-002): broaden ticket scopes"),
                commit_with_message("chore: initial commit", sha="def456"),
            ]
        )
        with patch.object(gitio, "_rest", rest):
            result = await gitio.ticket_integrated("spec/001", "001", "T1")

        self.assertFalse(result)

    async def test_trailer_from_different_ticket_is_not_integrated(self) -> None:
        rest = commits_rest(
            [
                commit_with_message(
                    "feature-coder: 001 T2 attempt 1\n\nFeature-Coder-Ticket: 001-T2"
                ),
            ]
        )
        with patch.object(gitio, "_rest", rest):
            result = await gitio.ticket_integrated("spec/001", "001", "T1")

        self.assertFalse(result)

    async def test_trailer_from_different_spec_is_not_integrated(self) -> None:
        rest = commits_rest(
            [
                commit_with_message(
                    "feature-coder: 002 T1 attempt 1\n\nFeature-Coder-Ticket: 002-T1"
                ),
            ]
        )
        with patch.object(gitio, "_rest", rest):
            result = await gitio.ticket_integrated("spec/001", "001", "T1")

        self.assertFalse(result)

    async def test_no_commits_on_spec_branch_is_not_integrated(self) -> None:
        rest = commits_rest([])
        with patch.object(gitio, "_rest", rest):
            result = await gitio.ticket_integrated("spec/001", "001", "T1")

        self.assertFalse(result)

    async def test_trailer_in_middle_of_commit_message_is_integrated(self) -> None:
        """The trailer can appear anywhere in the commit message body."""
        rest = commits_rest(
            [
                commit_with_message(
                    "feature-coder: 001 T3 attempt 2\n\n"
                    "Some description here.\n\n"
                    "Idempotency-Key: feature-coder-write/001/T3/a2\n"
                    "Feature-Coder-Ticket: 001-T3\n"
                    "More text after."
                ),
            ]
        )
        with patch.object(gitio, "_rest", rest):
            result = await gitio.ticket_integrated("spec/001", "001", "T3")

        self.assertTrue(result)

    async def test_partial_trailer_match_is_not_integrated(self) -> None:
        """'001-T1' should not match '001-T10' or '001-T1-extra'."""
        rest = commits_rest(
            [
                commit_with_message(
                    "feature-coder: 001 T10 attempt 1\n\nFeature-Coder-Ticket: 001-T10"
                ),
            ]
        )
        with patch.object(gitio, "_rest", rest):
            result = await gitio.ticket_integrated("spec/001", "001", "T1")

        self.assertFalse(result)


class TestCoderPrompt(unittest.TestCase):
    def setUp(self) -> None:
        self.spec = Spec(spec_id="001", title="Family bank", status="draft", body="Spec body")

    def test_prompt_includes_done_when(self) -> None:
        ticket = Ticket(
            id="T4",
            title="POST transactions",
            scope="backend/tests/transactions*.rs",
            done_when="Authenticated callers receive 201.",
        )

        prompt = gitio._coder_prompt(self.spec, ticket, "ticket/001-T4-a1", 1, "")

        self.assertIn("Done when: Authenticated callers receive 201.", prompt)

    def test_prompt_omits_empty_done_when(self) -> None:
        ticket = Ticket(id="T1", title="Domain", scope="backend/src/domain")

        prompt = gitio._coder_prompt(self.spec, ticket, "ticket/001-T1-a1", 1, "")

        self.assertNotIn("Done when:", prompt)

    def test_prompt_includes_conventions_and_file_tree(self) -> None:
        ticket = Ticket(id="T1", title="Domain", scope="backend/src/domain")

        prompt = gitio._coder_prompt(
            self.spec,
            ticket,
            "ticket/001-T1-a1",
            1,
            "",
            conventions="- Modules register in mod.rs",
            file_tree="backend/src/main.rs",
        )

        self.assertIn("Repo conventions (from AGENTS.md):", prompt)
        self.assertIn("Modules register in mod.rs", prompt)
        self.assertIn("Repo file map (tracked files):", prompt)
        self.assertIn("backend/src/main.rs", prompt)

    def test_prompt_omits_empty_conventions_and_tree(self) -> None:
        ticket = Ticket(id="T1", title="Domain", scope="backend/src/domain")

        prompt = gitio._coder_prompt(self.spec, ticket, "ticket/001-T1-a1", 1, "")

        self.assertNotIn("Repo conventions", prompt)
        self.assertNotIn("Repo file map", prompt)


class TestReadTextOrEmpty(unittest.IsolatedAsyncioTestCase):
    async def test_returns_content_when_present(self) -> None:
        with patch(
            "feature_coder.gitio.read_text",
            new_callable=AsyncMock,
            return_value="conventions",
        ):
            result = await gitio.read_text_or_empty("AGENTS.md", "main")
        self.assertEqual(result, "conventions")

    async def test_returns_empty_on_404(self) -> None:
        from feature_coder.errors import GitHubHardError

        with patch(
            "feature_coder.gitio.read_text",
            new_callable=AsyncMock,
            side_effect=GitHubHardError("not found", status_code=404, body_excerpt="not found"),
        ):
            result = await gitio.read_text_or_empty("AGENTS.md", "main")
        self.assertEqual(result, "")

    async def test_reraises_other_errors(self) -> None:
        from feature_coder.errors import GitHubHardError

        with patch(
            "feature_coder.gitio.read_text",
            new_callable=AsyncMock,
            side_effect=GitHubHardError("boom", status_code=500, body_excerpt="boom"),
        ):
            with self.assertRaises(GitHubHardError):
                await gitio.read_text_or_empty("AGENTS.md", "main")


class TestListRepoFiles(unittest.IsolatedAsyncioTestCase):
    def _mock_rest(self, paths: list[str]) -> Any:
        responses = [
            MagicMock(json=lambda: {"object": {"sha": "head-sha"}}),
            MagicMock(json=lambda: {"tree": {"sha": "tree-sha"}}),
            MagicMock(
                json=lambda: {
                    "tree": [{"path": p, "type": "blob", "sha": "x"} for p in paths]
                    + [{"path": "adir", "type": "tree", "sha": "y"}]
                }
            ),
        ]
        mock = AsyncMock(side_effect=responses)
        return mock

    async def test_lists_blob_paths_sorted(self) -> None:
        with patch("feature_coder.gitio._rest", self._mock_rest(["b.rs", "a.rs"])):
            result = await gitio.list_repo_files("main")
        self.assertEqual(result, "a.rs\nb.rs")

    async def test_truncates_with_marker(self) -> None:
        paths = [f"file{i}.rs" for i in range(10)]
        with patch("feature_coder.gitio._rest", self._mock_rest(paths)):
            result = await gitio.list_repo_files("main", max_entries=3)
        lines = result.splitlines()
        self.assertEqual(len(lines), 4)
        self.assertIn("7 more files", lines[-1])


class TestSyncBranch(unittest.IsolatedAsyncioTestCase):
    async def test_merged_on_201(self) -> None:
        response = MagicMock(status_code=201)
        with patch("feature_coder.gitio._rest", new_callable=AsyncMock, return_value=response):
            result = await gitio.sync_branch("spec/001", "main")
        self.assertEqual(result, "merged")

    async def test_up_to_date_on_204(self) -> None:
        response = MagicMock(status_code=204)
        with patch("feature_coder.gitio._rest", new_callable=AsyncMock, return_value=response):
            result = await gitio.sync_branch("spec/001", "main")
        self.assertEqual(result, "up-to-date")

    async def test_conflict_on_409(self) -> None:
        from feature_coder.errors import GitHubHardError

        with patch(
            "feature_coder.gitio._rest",
            new_callable=AsyncMock,
            side_effect=GitHubHardError("conflict", status_code=409, body_excerpt="conflict"),
        ):
            result = await gitio.sync_branch("spec/001", "main")
        self.assertEqual(result, "conflict")

    async def test_missing_on_404(self) -> None:
        from feature_coder.errors import GitHubHardError

        with patch(
            "feature_coder.gitio._rest",
            new_callable=AsyncMock,
            side_effect=GitHubHardError("missing", status_code=404, body_excerpt="missing"),
        ):
            result = await gitio.sync_branch("spec/001", "main")
        self.assertEqual(result, "missing")

    async def test_reraises_other_errors(self) -> None:
        with patch(
            "feature_coder.gitio._rest",
            new_callable=AsyncMock,
            side_effect=GitHubInfraError("infra: boom", status_code=500, body_excerpt="boom"),
        ):
            with self.assertRaises(GitHubInfraError):
                await gitio.sync_branch("spec/001", "main")


class TestSplitPromptConventions(unittest.TestCase):
    def test_conventions_section_included(self) -> None:
        prompt = gitio.build_split_prompt(
            spec_body="spec",
            ticket_id="T5",
            ticket_title="Frontend page",
            ticket_scope="frontend/src/**",
            ticket_zone="frontend-feature",
            ticket_done_when="done",
            ticket_checks="frontend",
            agent_report="partial",
            stop_reason="iteration_limit",
            conventions="- Angular uses .ts/.html/.spec.ts, not .tsx",
        )
        self.assertIn("Repo conventions (from AGENTS.md)", prompt)
        self.assertIn("Angular uses .ts/.html/.spec.ts", prompt)

    def test_conventions_section_omitted_when_empty(self) -> None:
        prompt = gitio.build_split_prompt(
            spec_body="spec",
            ticket_id="T5",
            ticket_title="Frontend page",
            ticket_scope="frontend/src/**",
            ticket_zone="frontend-feature",
            ticket_done_when="done",
            ticket_checks="frontend",
            agent_report="partial",
            stop_reason="iteration_limit",
        )
        self.assertNotIn("Repo conventions", prompt)


if __name__ == "__main__":
    unittest.main()
