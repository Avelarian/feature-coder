# ADR 0001: Mistral Workflows for orchestration

Status: accepted.

The chain's orchestration is a Mistral Workflows workflow (Python SDK
`mistralai-workflows` v4, Temporal-based durable execution), deployed as a managed
workflow in Mistral Cloud. Ticket scheduling, retries, signals
(`tickets_approved`, `answers`) and the 3-attempt fix loop live in workflow code;
all side effects live in activities. No durable agents inside Workflows.
