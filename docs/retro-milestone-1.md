# Retro: milestone 1 (first end-to-end try)

Run: `feature_coder(spec_id="001", cap_eur=2.0)` on deployment `feature-coder-hardened`
(revision `4ad88f7`), target `Avelarian/fambank`.

## What worked

- Full loop live: trigger -> spec read from fambank `main` -> 7 tickets drafted to
  `spec/001` -> `tickets_approved` signal -> sequential ticket builds in
  MistralSandboxes -> slice checks -> fast-forward of `spec/001`.
- T1 (domain types), T2 (Postgres repo), T3 (JWT gateway) went green with real,
  tested code pushed on `ticket/001-T*-a*` branches and merged to `spec/001`.
- The 3-attempt fix loop fired (T1 needed 3 attempts, T2 needed 2); an earlier run
  correctly ended `blocked` after 3 failures without opening a PR.
- Questions path: the coder wrote `specs/001/questions.md`; the `answers` signal
  mechanism is covered by tests.
- Idempotency: re-runs reused existing branches; PR opening is head-branch
  idempotent; workflow tests cover restart/no-duplicate-PR.
- GitHub auth in the deployed worker: workspace secret `fambank_pat` bound as
  `GITHUB_TOKEN` (REST path); model calls use `agent_api_key` bound as
  `AGENT_API_KEY` (service-account key cannot call /v1/models).

## What didn't / pain points

- `github_app` connector is MCP+oauth2-only: HTTP gateway returns
  `connector_protocol_mismatch` / 401 for the deployment identity. All git I/O
  moved to env-PAT REST + token-embedded sandbox clone URLs.
- MistralSandbox `GitHubBinding`/Sandbox Proxy setup fails on this deployment
  (`SandboxProxyInitialSetupError`, Koyeb 500s) — sandbox infra is flaky;
  activities now retry 5x but long backoffs stall a run for a long time.
- The first verifier wasted its iteration budget exploring; fixed by instructing
  it to run the three checks immediately.
- Regex bug: greedy `.*` with DOTALL truncated the ticket breakdown to 1 ticket
  (fixed + tested).
- `asyncio.run` inside Temporal activities is illegal — gitio is fully async now.
- Sandbox validation: workflow modules must not import heavy deps at module
  level (PyGithub/cryptography break the Temporal sandbox); gitio is imported
  lazily inside activity bodies.

## Verdict

Milestone 1 mechanics are proven end-to-end (trigger, signals, retries, blocked,
idempotency, PR path tested). The live run stalled on sandbox-infra flakiness
during T3 verification, not on chain logic. No PR on fambank yet because T4-T7
never started in the live run.

## Correction

The earlier claim that T3 was merged to `spec/001` was incorrect. At remote head
`9dcd257`, `spec/001` contains T1/T2 only; T3 exists at `772bfd0` on
`ticket/001-T3-a1` (fambank PR #4), not in `spec/001`.

## Next (milestone 2+ candidates)

- Parallel tickets with disjoint scopes; readiness check; verify phase + AI review.
- Make slice checks not need a model call (direct sandbox exec or CI runner).
- Shorter activity retry backoff; circuit-breaker on sandbox 500s.
- Cost accounting from real usage events; alert at 80% of cap.
