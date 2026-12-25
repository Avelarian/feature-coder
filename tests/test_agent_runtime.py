import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from mistralai import agents

from feature_coder import gitio
from feature_coder.costing import UsageReporter, UsageSnapshot
from feature_coder.errors import InfraError
from feature_coder.gitio import CoderOutput
from feature_coder.models import AgentRunResult, FileChange, Spec, Ticket
from feature_coder.sandbox_diff import SandboxDiffExtractor

SPEC = Spec(spec_id="001", title="Family bank", status="draft", body="Spec body")
TICKET = Ticket(
    id="T4",
    title="POST transactions",
    scope="backend/src/**",
    checks=("backend",),
    done_when="Authenticated callers receive 201.",
)


def make_agent(output: Any) -> tuple[MagicMock, MagicMock]:
    result = MagicMock()
    result.output = output
    result.session_id = "session-1"
    session = MagicMock()
    session.cancel = AsyncMock()
    agent = MagicMock()
    agent.run = AsyncMock(return_value=result)
    agent.session = MagicMock(return_value=session)
    return agent, session


def make_extractor(
    changes: list[FileChange] | None = None,
    error: str | None = None,
) -> SandboxDiffExtractor:
    ext = SandboxDiffExtractor()
    if error is not None:
        ext.record_error(error)
    else:
        ext.record(changes or [])
    return ext


async def call_runtime(
    agent: MagicMock,
    ticket: Ticket = TICKET,
    attempt: int = 1,
    idempotency_generation: int = 0,
    usage_reporter: UsageReporter | None = None,
    extractor: SandboxDiffExtractor | None = None,
    conventions: str = "",
    file_tree: str = "",
    **kwargs: Any,
) -> tuple[AgentRunResult, MagicMock]:
    ext = extractor or make_extractor()
    with (
        patch("feature_coder.agent.build_coder_agent", return_value=agent) as builder,
        patch("feature_coder.gitio._agent_model_key"),
        patch(
            "feature_coder.sandbox_diff.SandboxDiffExtractor",
            return_value=ext,
        ),
        patch(
            "feature_coder.gitio._final_session_status",
            new_callable=AsyncMock,
            return_value="terminated",
            create=True,
        ),
        patch(
            "feature_coder.gitio.read_text_or_empty",
            new_callable=AsyncMock,
            return_value=conventions,
        ),
        patch(
            "feature_coder.gitio.list_repo_files",
            new_callable=AsyncMock,
            return_value=file_tree,
        ),
    ):
        result = await gitio.run_agent_in_sandbox(
            SPEC,
            ticket,
            f"ticket/001-{ticket.id}-a{attempt}",
            attempt,
            "previous report" if attempt > 1 else "",
            idempotency_generation,
            usage_reporter=usage_reporter,
            **kwargs,
        )
    return result, builder


class TestAgentRuntime(unittest.IsolatedAsyncioTestCase):
    async def test_sandbox_changes_are_returned_without_a_commit_sha(self) -> None:
        output = CoderOutput(report="implemented", questions="Need clarification?")
        agent, session = make_agent(output)
        ext = make_extractor(
            changes=[
                FileChange(path="backend/src/main.rs", content="fn main() {}\n"),
                FileChange(path="backend/src/old.rs", content=None),
            ]
        )

        result, builder = await call_runtime(agent, extractor=ext)

        self.assertEqual(
            result.changes,
            (
                FileChange(path="backend/src/main.rs", content="fn main() {}\n"),
                FileChange(path="backend/src/old.rs", content=None),
            ),
        )
        self.assertEqual(result.report, "implemented")
        self.assertEqual(result.questions, "Need clarification?")
        self.assertEqual(result.cost_eur, 0.0)
        self.assertFalse(hasattr(result, "commit_sha"))

        run_kwargs = agent.run.await_args.kwargs
        self.assertIs(run_kwargs["output_type"], CoderOutput)
        self.assertTrue(
            run_kwargs["idempotency_key"].startswith("feature-coder-agent/001/T4/a1/"),
        )
        builder_kwargs = builder.call_args.kwargs
        self.assertEqual(builder_kwargs["project"], "backend")
        self.assertFalse(builder_kwargs["fix_mode"])
        self.assertIsNotNone(builder_kwargs.get("diff_extractor"))
        setup = builder_kwargs["setup_script"]
        self.assertIn("git clone --depth 1 --branch ticket/001-T4-a1", setup)
        self.assertIn("https://github.com/Avelarian/fambank.git", setup)
        self.assertIn("rustup component add rustfmt clippy", setup)
        self.assertNotIn("git config", setup)

        prompt = agent.run.await_args.args[0]
        self.assertIn("Do not commit or push", prompt)
        self.assertIn("Edit files in place", prompt)
        self.assertIn("pre-installed by the sandbox setup", prompt)
        self.assertIn("CI judges", prompt)
        self.assertIn("infrastructure_error", prompt)
        self.assertIn("questions is only for spec ambiguities", prompt)
        self.assertIn("Done when: Authenticated callers receive 201.", prompt)
        self.assertNotIn("full UTF-8 content", prompt)
        agent.session.assert_called_once_with("session-1")
        session.cancel.assert_awaited_once_with()

    async def test_setup_commands_and_fc_check_installed_in_setup_script(self) -> None:
        import base64

        output = CoderOutput(report="implemented", questions="")
        agent, _session = make_agent(output)

        _result, builder = await call_runtime(
            agent,
            setup_commands=("cargo fetch", "cargo build --workspace"),
            check_commands=("cargo fmt --check", "cargo test --lib"),
            budget_eur=0.6,
        )

        builder_kwargs = builder.call_args.kwargs
        setup = builder_kwargs["setup_script"]
        self.assertIn("cargo fetch\n", setup)
        self.assertIn("cargo build --workspace\n", setup)
        self.assertIn("/usr/local/bin/fc-check", setup)
        self.assertIn("chmod +x /usr/local/bin/fc-check", setup)
        # The fc-check script is base64-embedded; decode and verify content.
        encoded = next(
            line.split("echo ")[1].split(" ")[0]
            for line in setup.splitlines()
            if "base64 -d > /usr/local/bin/fc-check" in line
        )
        script = base64.b64decode(encoded).decode("utf-8")
        self.assertIn("cargo fmt --check", script)
        self.assertIn("cargo test --lib", script)
        # Prompt mentions fc-check; budget flows to the agent builder.
        prompt = agent.run.await_args.args[0]
        self.assertIn("fc-check backend", prompt)
        self.assertEqual(builder_kwargs["budget_eur"], 0.6)
        self.assertIsNotNone(builder_kwargs["budget_tracker"])

    async def test_no_fc_check_without_check_commands(self) -> None:
        output = CoderOutput(report="implemented", questions="")
        agent, _session = make_agent(output)

        _result, builder = await call_runtime(agent)

        setup = builder.call_args.kwargs["setup_script"]
        self.assertNotIn("fc-check", setup)
        prompt = agent.run.await_args.args[0]
        self.assertNotIn("fc-check", prompt)

    async def test_conventions_and_file_tree_in_prompt(self) -> None:
        output = CoderOutput(report="implemented", questions="")
        agent, _session = make_agent(output)

        await call_runtime(
            agent,
            conventions="- Modules register in mod.rs\n- Migrations in backend/migrations/",
            file_tree="backend/src/main.rs\nfrontend/src/app/app.ts",
        )

        prompt = agent.run.await_args.args[0]
        self.assertIn("Repo conventions (from AGENTS.md):", prompt)
        self.assertIn("Modules register in mod.rs", prompt)
        self.assertIn("Repo file map (tracked files):", prompt)
        self.assertIn("backend/src/main.rs", prompt)

    async def test_no_conventions_section_when_empty(self) -> None:
        output = CoderOutput(report="implemented", questions="")
        agent, _session = make_agent(output)

        await call_runtime(agent)

        prompt = agent.run.await_args.args[0]
        self.assertNotIn("Repo conventions", prompt)
        self.assertNotIn("Repo file map", prompt)

    async def test_hook_usage_determines_result_cost(self) -> None:
        output = CoderOutput(report="implemented")
        agent, _ = make_agent(output)
        reporter = UsageReporter("mistral-large-4-0", spent_before_eur=0.25)

        async def run_with_usage(*args: Any, **kwargs: Any) -> Any:
            del args, kwargs
            reporter.report(
                UsageSnapshot.create(
                    "mistral-large-4-0",
                    input_tokens=1_000_000,
                    cached_input_tokens=200_000,
                    output_tokens=500_000,
                )
            )
            return SimpleNamespace(output=output, session_id="session-1")

        agent.run = AsyncMock(side_effect=run_with_usage)

        result, _ = await call_runtime(agent, usage_reporter=reporter)

        self.assertAlmostEqual(result.cost_eur, 1.3804)

    async def test_zero_hook_usage_after_llm_calls_fails_the_run(self) -> None:
        output = CoderOutput(report="implemented")
        agent, session = make_agent(output)
        reporter = UsageReporter("mistral-large-4-0")

        async def run_with_zero_usage(*args: Any, **kwargs: Any) -> Any:
            del args, kwargs
            reporter.report(UsageSnapshot.create("mistral-large-4-0"))
            return SimpleNamespace(output=output, session_id="session-1")

        agent.run = AsyncMock(side_effect=run_with_zero_usage)

        with self.assertRaisesRegex(RuntimeError, "zero token usage"):
            await call_runtime(agent, usage_reporter=reporter)

        session.cancel.assert_awaited_once_with()

    async def test_frontend_fix_attempt_uses_frontend_project_and_attempt_key(self) -> None:
        ticket = Ticket(
            id="T6",
            title="Login",
            scope="frontend/src/**",
            checks=("backend", "frontend"),
        )
        agent, _ = make_agent(CoderOutput(report="fixed"))

        _, builder = await call_runtime(agent, ticket=ticket, attempt=2)

        self.assertEqual(builder.call_args.kwargs["project"], "frontend")
        self.assertNotIn("rustup", builder.call_args.kwargs["setup_script"])
        self.assertTrue(builder.call_args.kwargs["fix_mode"])
        self.assertTrue(
            agent.run.await_args.kwargs["idempotency_key"].startswith(
                "feature-coder-agent/001/T6/a2/"
            ),
        )
        self.assertIn("previous report", agent.run.await_args.args[0])

    async def test_running_turn_is_infra_and_is_cancelled(self) -> None:
        agent, session = make_agent(None)
        agent.run = AsyncMock(
            return_value=agents.Running(
                session_id="session-1",
                turn_id="turn-1",
                cursor="cursor",
                text=None,
            )
        )

        with self.assertRaisesRegex(InfraError, "still running"):
            await call_runtime(agent)

        agent.session.assert_called_once_with("session-1")
        session.cancel.assert_awaited_once_with()

    async def test_infra_exception_cancels_captured_session_and_preserves_error(self) -> None:
        agent, session = make_agent(None)

        async def fail_after_event(*args: Any, **kwargs: Any) -> Any:
            del args
            await kwargs["on_event"](SimpleNamespace(session_id="session-1"))
            raise InfraError("infra: sandbox 500")

        agent.run = AsyncMock(side_effect=fail_after_event)

        with self.assertLogs("feature_coder.gitio", level="INFO") as logs:
            with self.assertRaisesRegex(InfraError, "sandbox 500"):
                await call_runtime(agent)

        agent.session.assert_called_once_with("session-1")
        session.cancel.assert_awaited_once_with()
        self.assertTrue(any("session-1" in line and "terminated" in line for line in logs.output))

    async def test_invalid_output_still_cancels_the_session(self) -> None:
        agent, session = make_agent(None)

        with self.assertRaisesRegex(RuntimeError, "structured output"):
            await call_runtime(agent)

        session.cancel.assert_awaited_once_with()

    async def test_cleanup_failure_does_not_mask_result_or_log_content(self) -> None:
        output = CoderOutput(report="implemented")
        agent, session = make_agent(output)
        session.cancel = AsyncMock(side_effect=RuntimeError("sensitive-cleanup-error"))
        ext = make_extractor(changes=[FileChange(path="a.rs", content="x")])

        with self.assertLogs("feature_coder.gitio", level="WARNING") as logs:
            result, _ = await call_runtime(agent, extractor=ext)

        self.assertEqual(result.report, "implemented")
        self.assertNotIn("sensitive-cleanup-error", "\n".join(logs.output))

    async def test_agent_reported_infrastructure_error_returns_cost_and_cancels(self) -> None:
        output = CoderOutput(
            report="blocked by sandbox",
            questions="This must not become a spec question",
            infrastructure_error="file_system helper invalid syntax",
        )
        agent, session = make_agent(output)
        reporter = UsageReporter("mistral-large-4-0")

        async def run_with_usage(*args: Any, **kwargs: Any) -> Any:
            del args, kwargs
            reporter.report(
                UsageSnapshot.create(
                    "mistral-large-4-0",
                    input_tokens=1_000_000,
                    output_tokens=0,
                )
            )
            return SimpleNamespace(output=output, session_id="session-1")

        agent.run = AsyncMock(side_effect=run_with_usage)

        result, _ = await call_runtime(agent, usage_reporter=reporter)

        self.assertEqual(result.infrastructure_error, "file_system helper invalid syntax")
        self.assertEqual(result.questions, "")
        self.assertEqual(result.changes, ())
        self.assertAlmostEqual(result.cost_eur, 0.595)
        session.cancel.assert_awaited_once_with()

    async def test_extraction_error_is_infrastructure_error(self) -> None:
        output = CoderOutput(report="implemented")
        agent, session = make_agent(output)
        ext = make_extractor(error="sandbox diff extraction failed: git status exited 1")

        result, _ = await call_runtime(agent, extractor=ext)

        self.assertIn("sandbox diff extraction failed", result.infrastructure_error)
        self.assertEqual(result.changes, ())
        session.cancel.assert_awaited_once_with()

    async def test_empty_diff_no_questions_is_code_failure(self) -> None:
        output = CoderOutput(report="did nothing")
        agent, session = make_agent(output)
        ext = make_extractor(changes=[])

        result, _ = await call_runtime(agent, extractor=ext)

        self.assertEqual(result.changes, ())
        self.assertIn("CODE FAILURE", result.report)
        self.assertIn("no file changes", result.report)
        session.cancel.assert_awaited_once_with()

    async def test_empty_diff_with_questions_returns_questions(self) -> None:
        output = CoderOutput(report="need info", questions="What should the API return?")
        agent, session = make_agent(output)
        ext = make_extractor(changes=[])

        result, _ = await call_runtime(agent, extractor=ext)

        self.assertEqual(result.changes, ())
        self.assertEqual(result.questions, "What should the API return?")
        self.assertNotIn("CODE FAILURE", result.report)
        session.cancel.assert_awaited_once_with()

    async def test_failed_tool_unavailable_is_infra_even_when_not_retryable(self) -> None:
        agent, session = make_agent(None)
        agent.run = AsyncMock(
            return_value=agents.Failed(
                session_id="session-1",
                turn_id="turn-1",
                cursor="cursor",
                text=None,
                error=agents.ProtocolError(
                    message="tool unavailable",
                    code="capability_unavailable",
                    retryable=False,
                ),
            )
        )

        result, _ = await call_runtime(agent)

        self.assertIn("tool unavailable", result.infrastructure_error)
        self.assertEqual(result.questions, "")
        session.cancel.assert_awaited_once_with()

    async def test_command_failure_is_not_infrastructure(self) -> None:
        agent, session = make_agent(None)
        agent.run = AsyncMock(
            return_value=agents.Failed(
                session_id="session-1",
                turn_id="turn-1",
                cursor="cursor",
                text=None,
                error=agents.ProtocolError(
                    message="command failed",
                    code="command_failed",
                    retryable=False,
                ),
            )
        )

        with self.assertRaises(RuntimeError) as raised:
            await call_runtime(agent)

        self.assertNotIsInstance(raised.exception, InfraError)
        session.cancel.assert_awaited_once_with()

    async def test_completed_failure_generation_is_in_idempotency_key(self) -> None:
        agent, _ = make_agent(CoderOutput(report="done"))

        await call_runtime(agent, attempt=3, idempotency_generation=2)

        self.assertTrue(
            agent.run.await_args.kwargs["idempotency_key"].startswith(
                "feature-coder-agent/001/T4/a3/i2/"
            ),
        )

    async def test_retry_uses_fresh_idempotency_key(self) -> None:
        """Each invocation gets a unique nonce so the SDK starts a fresh session.

        A deterministic key would return a previously closed session from the
        SDK's in-memory cache (runtime.start_once), raising LocalSessionClosedError.
        """
        agent, session = make_agent(CoderOutput(report="done"))

        await call_runtime(agent, attempt=3)
        await call_runtime(agent, attempt=3)

        keys = [call.kwargs["idempotency_key"] for call in agent.run.await_args_list]
        self.assertEqual(len(keys), 2)
        self.assertNotEqual(keys[0], keys[1])
        for key in keys:
            self.assertTrue(key.startswith("feature-coder-agent/001/T4/a3/"))
        self.assertEqual(session.cancel.await_count, 2)


if __name__ == "__main__":
    unittest.main()
