# ADR 0001: Mistral Workflows for orchestration

Status: accepted.

The chain's orchestration is a Mistral Workflows workflow (Python SDK
`mistralai-workflows` v4, Temporal-based durable execution), deployed as a managed
workflow in Mistral Cloud. Ticket scheduling, retries, signals
(`tickets_approved`, `answers`) and the 3-attempt fix loop live in workflow code;
all side effects live in activities. No durable agents inside Workflows.

## Managed-worker scope for the personal test

For the personal test on `Avelarian/fambank` only, the managed Mistral Cloud
worker is accepted and supersedes the original own-machine worker requirement.
Any work repository, or any repository with sensitive code or data, requires a
self-hosted worker decided in a new ADR before that repository's first run.

The GitHub PAT must remain fine-grained to `Avelarian/fambank` only, with only
contents and pull-request permissions and an expiry of 30 days or less. It is
stored only in Studio Secrets Manager, never in code, logs, prompts, commits, or
the coding sandbox. The run must fail clearly before model execution when the
token is missing, expired, revoked, or invalid.

This records the current reality: at revision
`77433bbdf30de28c7ca45ce7f1046461a17f6002`, `feature-coder-hardened` already
runs as a managed deployment with the Studio secret `fambank_pat` bound as
`GITHUB_TOKEN`.

The coding-agent rule is unchanged: coding happens only in a fresh, throwaway
`MistralSandbox`, with no GitHub token inside it.

Revisit this decision if a self-hosted worker becomes necessary for sensitive
repositories, network constraints, or sandbox/worker issues that only
self-hosting fixes.
