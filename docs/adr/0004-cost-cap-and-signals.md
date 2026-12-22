# ADR 0004: cost cap and human signals

Status: accepted; amended by the stability PR.

A hard cost cap per run (default 2 EUR, configurable via `cap_eur`) is checked
before every new ticket attempt or agent session and after reported or recovered
usage; when reached the run stops with status `capped`. The cap uses
API-equivalent EUR, including when Pro-plan usage draws down an included monthly
allowance.

The coder registers a `PostLlmCall` hook and accumulates `agents.TokenUsage` per
LLM call. Agent events are not a usage source. An explicit per-model config table
prices input, cached input, and output tokens separately. Unknown models fail
before the run, and missing or zero usage after LLM calls is an error; neither is
silently priced at zero. Reasoning tokens are not added again to the input/output
totals.

The usage hook publishes attempt and run totals in activity heartbeat details
after each LLM call. A background task also publishes the latest snapshot for
liveness. On activity timeout or retry, the workflow recovers Temporal's last
heartbeat details or the usage snapshot serialized in activity-error details
from the error chain and counts each failed activity attempt once. This includes
failed and timed-out attempts in the cap.

Spec ambiguities pause the run on `specs/<id>/questions.md` and wait for the
`answers` signal. Agent-reported sandbox and tool infrastructure failures never
use this path.

Infrastructure failures use durable exponential backoff and do not consume
ticket attempts. Five consecutive failures set `infra_unavailable` and wait for
the `resume` signal; `get_status` exposes the current status. CI pending/missing
checks wait on a workflow timer and consume no infrastructure retries. CI has its
own configurable timeout, default 30 minutes; CI timeout and GitHub 5xx/timeouts
are infrastructure failures.

Tickets have a 60-minute deadline, but it stops only new branches, attempts, and
sessions. A returned agent result is always written and checked, even when the
deadline expires. Long activities use an immediate heartbeat and 30-second
background heartbeats with a 90-second heartbeat timeout.
