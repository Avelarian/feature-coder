# ADR 0004: cost cap and human signals

Status: accepted.

A hard cost cap per run (default 2 EUR, configurable via `cap_eur`) is checked
before every ticket attempt; when reached the run stops with status `capped`.
Cost is estimated from model token usage of the sandbox runs, including completed
infrastructure outcomes (`CODER_PRICE_EUR_PER_1M_TOKENS`, default 3.0 EUR/1M tokens).
Spec ambiguities
pause the run on `specs/<id>/questions.md` and wait for the `answers` signal.
Agent-reported sandbox and tool infrastructure failures never use this path.

Infrastructure failures use durable exponential backoff and do not consume
ticket attempts. Five consecutive failures set `infra_unavailable` and wait for
the `resume` signal; `get_status` exposes the current status. Tickets have a
60-minute deadline, and long activities use 30-second heartbeats with a
90-second heartbeat timeout.
