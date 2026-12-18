# Plan: milestone 1 — tracer bullet

Goal: `feature_coder(spec_id="001")` goes from trigger to an open PR on fambank,
with retry, signals and restart handled.

## Steps

1. Pure logic first (TDD): `models.py`, `parsing.py` (spec front matter,
   tickets.md), `decisions.py` (3-attempt loop, cost cap, cycle check,
   ready-ticket ordering). 22 unit tests, stdlib unittest.
2. SDK compile-and-fix against `mistralai-workflows` 4.3 / `mistralai-agents`
   1.2: `@workflow.define` + `@workflow.entrypoint`, `@workflow.signal`,
   `workflow.wait_condition`, activities called directly from workflow code,
   `run_worker`. Workflow decision logic unchanged by this pass.
3. `gitio.py` real I/O: PyGithub with fine-grained PAT (env `GITHUB_TOKEN`,
   fambank contents+PRs only); coder agent in a fresh `MistralSandbox` per attempt
   (`setup_script` clones the ticket branch); slice checks (boot Postgres, then
   `cargo fmt --all -- --check`, `cargo clippy --workspace --all-targets --
   -D warnings`, `cargo test --workspace`) in a fresh sandbox; protected-path
   check via changed-files comparison; `open_pr` idempotent by head branch.
4. Workflow tests on Temporal's time-skipping test server with mocked
   activities + the SDK's internal activities: happy path, fail→fix→green,
   3 failures→blocked, questions→`answers` signal, cost cap, idempotent PR.
5. Quality gates: `ruff check`, `ruff format`, `mypy --strict`, full test suite.
6. Deploy the managed workflow in Studio and trigger spec 001.

## Hard decisions

See `docs/adr/0001..0004`.
