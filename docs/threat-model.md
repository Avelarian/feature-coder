# Threat Model — feature-coder chain

One page. Scaled to auto-merge. Covers the current chain and the future MCP entry point.

## Assets

1. **Target repo integrity** — code merged to main must be correct and safe
2. **CI/CD pipeline** — gates must not be bypassable
3. **Secrets** — GitHub PAT, model API keys, any secrets in target repo
4. **Cost** — LLM API spend must be capped
5. **Audit trail** — who/what/why for every merge decision

## Attackers

| Attacker | Capability | Motivation |
|---|---|---|
| Repo writer (human) | Push branches, open PRs, edit files | Introduce malicious code via the chain |
| Malicious dependency | Publish compromised crate/npm package | Supply chain attack through dependency update |
| Corrupted model output | LLM produces garbled/malicious output | Bypass validation, inject content |
| Prompt injection (repo content) | Malicious instructions in repo files the agent reads | Manipulate agent behavior |
| Prompt injection (chat/MCP) | Malicious instructions in chat messages | Trigger unauthorized tool calls |
| Network attacker | Intercept sandbox network traffic | Exfiltrate secrets, inject content |

## Entry points

1. **Spec/ticket files** — read from target repo, parsed by workflow
2. **Agent sandbox** — agent reads/writes files, runs bash, network access
3. **Worker** — validates changes, commits via GitHub API
4. **CI gates** — deterministic checks on every push/PR
5. **AI review** — judge, reviewers, approver (advisory)
6. **Future: MCP server** — chat-triggered spec submission

## Threat → Gate mapping

| Threat | Deterministic gate / trigger | AI advisory | Residual risk |
|---|---|---|---|
| Malicious code in diff | Semgrep SAST, gitleaks, clippy, diff policy (non-ASCII, base64, minified) | Standards review | Medium — novel attack patterns may evade SAST |
| Secret exfiltration | gitleaks, sandbox network restrictions | — | Low — gitleaks catches committed secrets |
| Dependency supply chain | cargo-deny, npm audit, dependency review, human trigger on manifest changes | — | Low — multiple layers |
| Destructive migration | Human trigger on DROP/TRUNCATE/ALTER, CI migration tests | Spec review | Low — explicit trigger + CI |
| CI bypass | Branch protection (required checks, no admin bypass) | — | Low — enforced by GitHub |
| Corrupted model output | StructuredOutputHook repair, diff policy (non-ASCII, base64) | All AI agents | Medium — novel corruption patterns |
| Prompt injection (repo) | Diff policy (non-ASCII outside i18n), human trigger on config changes | Spec review | **High — no input sanitization on agent reads** |
| Prompt injection (MCP/chat) | Allow-list of repos, cost cap per request, confirmation step, separate credential | — | **High — not yet implemented** |
| Cost overrun | cap_eur per run, per-request cap (future MCP) | — | Low — hard cap enforced |
| Scope violation | validate_file_changes, diff policy | Spec review | Low — deterministic |
| Protected path touch | validate_file_changes, human trigger | — | Low — deterministic block |

## Remaining gaps (ranked)

1. **Prompt injection from repo content (HIGH)** — the agent reads arbitrary repo
   files. A malicious file could contain instructions that manipulate the agent.
   Mitigation: diff policy catches non-ASCII and obfuscated content in *outputs*,
   but not in *inputs*. Future: input scanning, instruction hierarchy in system
   prompt, sandbox network restrictions.

2. **MCP entry point (HIGH, future)** — chat-triggered development with auto-merge.
   Needs: repo allow-list, per-request cost cap, confirmation step in calling chat,
   separate MCP credential with minimum rights, audit of who requested what.

3. **Novel SAST evasion (MEDIUM)** — Semgrep rules are known-pattern based.
   Zero-day patterns may evade. Mitigation: defense in depth (multiple gates),
   human triggers on high-risk changes.

4. **Model output corruption (MEDIUM)** — garbled output (e.g., CJK characters)
   can break validation. Mitigation: StructuredOutputHook repair, diff policy
   non-ASCII check. Bug report filed with Mistral.

5. **Coverage baseline (LOW)** — coverage comparison depends on a baseline file
   on main. If missing, the check is skipped. Mitigation: publish baseline
   as part of CI.

## MCP entry point controls (future)

When the MCP server front door is built:

- **Allow-list**: only approved target repos, configured server-side
- **Cost cap**: per-request cap, separate from per-run cap
- **Confirmation**: the calling chat must confirm before the chain starts
- **Credential**: separate MCP token with minimum rights (no admin, no bypass)
- **Audit**: log who requested what, when, and the outcome
- **Rate limit**: max requests per user per day
