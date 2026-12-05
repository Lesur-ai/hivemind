---
hide:
  - navigation
---

<div class="hm-hero" markdown>

# A second brain for you, a meta-brain for your teams.

Agents notice what others are doing, inherit what others have learned, and
understand complex projects together.

Documented product version: **1.7.2** · [Release status](releases/index.md)

[Why Hivemind](why/index.md){ .md-button .md-button--primary }
[Get started](start/index.md){ .md-button }

</div>

## What Hivemind is

Hivemind is a vendor-neutral, open-source memory service for AI agents. It
runs as one service that any MCP-capable agent can connect to with its own
identity. Agents working on the same project share one memory space and leave
useful context for the next agent, whatever tool or vendor that agent uses.

| Horizon | Think of it as | What it does |
| --- | --- | --- |
| **short** | A shared scratchpad | Captures what agents are doing now: observations, decisions, questions and todos. |
| **mid** | The project handbook | Turns those notes into organised Markdown that another agent picks up later. |
| **long** | Connected knowledge | Links people, decisions, systems and ideas so agents find relevant context even when they ask in different words. |

For example, an agent in one tool records a scoped decision, and a fresh
agent in another tool resumes it correctly, limits included.

## Connect without tokens

<div class="grid cards" markdown>

-   **OAuth sign-in for Anthropic and OpenAI assistants**

    A member adds the Hivemind URL in Claude Code, Claude.ai, Codex or
    ChatGPT, signs in to Hivemind and approves the connection. Each client
    identifies itself with a Client ID Metadata Document (CIMD), so nobody
    copies a client ID or a token, and the administrator allows each client
    by name.

    [Set up the OAuth MCP connector](install/oauth-connector.md)

-   **Claude Auto-connect for a whole organization**

    A Claude Team or Enterprise organization connects all its members at once.
    Claude vouches for the member, Hivemind returns a short-lived token, and
    Claude reads and writes the member's private space in each conversation.
    Members install nothing, create no token and see no consent screen.

    [Connect a Claude organization](connect/claude-organization.md)

</div>

## When to use it

- Several agents, several tools or several people work on one project and
  keep re-explaining the same context.
- A decision made with one assistant must still be known, with its scope and
  its author, when a different assistant takes over.
- The project's knowledge must stay in storage you operate, not in a vendor's
  chat history.

## Find your way

| You want to | Go to |
| --- | --- |
| Understand what Hivemind is for | [Why Hivemind](why/index.md) |
| Pick an installation or join an existing instance | [Choose a path](start/index.md) |
| Try it on your computer in a few minutes | [Quickstart on one machine](start/quickstart-local.md) |
| Install on your computer for evaluation | [Install locally](install/local.md) |
| Let a small team evaluate it on a shared server | [Deploy a test server](install/test-server.md) |
| Deploy one instance for a team | [Install in production](install/production.md) |
| Connect your agent | [Claude Code](connect/claude-code.md) · [Codex](connect/codex.md) · [all assistants](connect/index.md) |
| Use the instance your organization runs | [User guide](use/index.md) · [Guide utilisateur](fr/use/index.md) |
| Administer people, spaces and memory | [Identity and access](administer/identity-access.md) |
| See the handoff work end to end | [Share a decision](tutorials/share-a-decision.md) |
| Learn the vocabulary | [Concepts](concepts/index.md) |
| Do routine memory tasks | [Guides](guides/index.md) |
| Maintain, upgrade, back up, diagnose | [Operate](operate/index.md) |
| Look up tools, permissions, configuration | [Reference](reference/index.md) |

## Version and source

The [releases page](releases/index.md) gives the documented version, the
latest public release and the source revision. The source code is at
[Lesur-ai/hivemind](https://github.com/Lesur-ai/hivemind) (Apache License 2.0).
