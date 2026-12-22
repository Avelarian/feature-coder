# Plan: stability PR

Goal: make the next controlled T6 run safe to measure and recover. This PR changes
only `Avelarian/feature-coder`; it does not deploy, execute, resume, or push to
fambank.

## 1. Usage and cost

- Accumulate `agents.TokenUsage` in a `PostLlmCall` hook, not from agent events.
- Price input, cached input, and output tokens per explicitly configured model in
  API-equivalent EUR. Unknown models and missing/zero usage after LLM calls fail
  loudly. Reasoning tokens are not added a second time.
- Publish attempt and run totals in heartbeat details after every LLM call and
  from the background liveness heartbeat. Recover Temporal's
  `last_heartbeat_details` or serialized activity-error details on timeout/retry
  and count every activity attempt once.
- Enforce the existing cap before new work and after reported/recovered usage.
- Defer the optional billing-budget endpoint. Historical T1-T5 usage is
  unmetered and cannot be reconstructed.

## 2. CI waiting

- Poll once per workflow timer instead of treating pending/missing checks as
  infrastructure failures.
- Add `ci_timeout_seconds`, default 1800. Only CI timeout and GitHub 5xx/timeouts
  use infrastructure backoff; none consumes a coding attempt.

## 3. Heartbeats

- Reproduce the live heartbeat failure with an unmocked Temporal activity test.
- Keep a background liveness task, emit an immediate heartbeat, and use a live
  details provider shared with the usage hook.

## 4. Finished results and deadline

- The 60-minute ticket deadline stops only new branches, attempts, and sessions.
- Once an agent returns changes, deadline expiry never prevents their write, CI,
  protected-path check, or integration.

## 5. Session cleanup and tool logs

- Capture session IDs and cancel on every exit path, including infrastructure
  exceptions and running/busy outcomes. Log ID and actual final status.
- Emit one content-free log line per completed tool call: name, duration, and
  ok/error.

## 6. Spec PR body

- List every ticket integrated on `spec/<id>`, not only tickets from this run.
- Keep one cost-ledger entry per stable workflow execution ID in the PR body.
  Re-processing an execution replaces its entry, so retries do not double-count
  or duplicate the PR.
- Update an existing PR on every run; create one only for `completed` or
  `paused_max_tickets`. Label the cumulative value as recorded cost and mark
  pre-stability usage as unmetered.

## Verification

Each slice has failing-then-passing tests. Final gates:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy --strict src tests
uv run pytest -q
```

After those gates and diff review, push the task branch and open a draft PR.
Deployment and the controlled T6 run require separate explicit approval naming
the exact SHA and input.
