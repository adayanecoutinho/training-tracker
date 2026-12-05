# 0007. No coach prompt: the MCP serves context, not a persona

Status: proposed. Merging accepts it. Supersedes the coach part of [0006](0006-read-only-mcp-server.md): decision 4 and "one coach prompt" in its consequences.

## Context

ADR 0006 planned to serve the coach prompt (`agents/coach.md`) as an MCP prompt. Current general-purpose assistants already answer training questions well without a persona. What they lack is the right input: the numbers from the views, the methodology rules and the operational restrictions. A persona adds one more text to keep in sync and ties the answers to one bot.

## Decision

1. **The server exposes no coach prompt.** There is no MCP prompt and no persona.
2. **What the prompt did that was useful becomes input.** The methodology rules and operational restrictions are MCP resources (0006, decision 2), and each tool describes what its view shows, its units, where the data comes from and when it was last updated. Any chat connected to the server can then answer from the same sources.
3. **`agents/coach.md` stays as history.** It is not read or served by the server. The guardrails it fixed in 0004 (cite sources, no diagnosis, no rule change without confirmation) are now the caller's job and are checked by the evaluation in step 7 of [next-steps](../next-steps.md).
4. **The evaluation targets "any chat with the MCP"** instead of "the coach": the same synthetic weeks, answered by a chat that only has the server's tools and resources.

## Alternatives considered

- **Keep the coach as an MCP prompt (0006, decision 4).** Rejected: one more versioned text that drifts from the notes, for no gain in answer quality.
- **Put the persona in the tool descriptions.** Rejected: tool descriptions should describe data, not behaviour.

## Consequences

- Positive: one less artifact to maintain; the server works the same for any MCP client; the rules have one source, the notes.
- Negative: guardrails are no longer pinned to a prompt, so a careless client can ignore them.
- Risk, answers without citations: mitigated by resources and tool results that carry their source and update time, and by the step 7 evaluation.
