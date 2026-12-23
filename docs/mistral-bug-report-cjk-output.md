# Bug report: Garbled CJK characters in mistral-large-4-0 structured output

**Session ID:** `134976ea-bd88-40b5-a5f4-fd66f15e4aaf`
**Turn ID:** `c8e824d0-7d3f-42c1-b2d9-f0ee61f8cb9f`
**Model:** `mistral-large-4-0`
**Date:** 2026-12-23T16:58:04Z
**SDK:** mistralai-agents (local run via `agent.run()` with `output_type=`)

## Summary

The model produced garbled CJK characters (`刑事诉讼`, U+5211 U+4E8B U+8BC9 U+8BBC U+6CD5,
"criminal procedure" in Chinese) embedded in the middle of a JSON structured output
response. This corrupted the JSON and caused structured output validation to fail.

## Steps to reproduce

1. Start an agent session with `output_type=` set to a Pydantic model
2. The agent uses file_system tools (bash, read_file, write_file, edit) in a
   MistralSandbox to implement a Rust feature (transaction-category foreign key)
3. After ~40 minutes and ~34 LLM calls, the final response contains:

```
...\"infrastructure_error\": \"\"}
刑事诉讼
{\"report\": \"Implemented ticket T2...
```

The CJK characters appear between two JSON objects, corrupting the output.

## Expected behavior

The model returns valid JSON matching the output schema, with no extraneous
characters or text.

## Actual behavior

The response contains unexpected CJK characters that are not present in any input:
- Not in the system prompt or instructions
- Not in the target repository (verified: zero CJK characters in any file, any
  branch, any git history)
- Not in the spec or ticket files
- Not in dependency manifests (Cargo.lock, package-lock.json)

## Additional context

- The response also had a text preamble ("All green: cargo fmt --check clean...")
  before the JSON, despite the SDK instruction to return raw JSON only.
- Input tokens at the final call: 56,967. Output tokens: 3,281.
- Cumulative cost at failure: EUR 0.193.
- The agent was working on a Rust backend task (database migrations, domain types).
- This is not the first occurrence of output corruption — a previous run produced
  a 37,626-token output that was truncated/invalid.

## Impact

Structured output validation fails, crashing the workflow. In an auto-merge
pipeline, corrupted output could potentially bypass validation if the corruption
produces valid-but-malicious JSON. Output integrity is a security concern for
automated code generation pipelines.

## Suggestion

1. Investigate whether the model's training data or tokenizer can produce CJK
   characters in predominantly-English coding contexts.
2. Consider adding output language consistency checks server-side.
3. Document any known issues with structured output reliability for
   `mistral-large-4-0`.
