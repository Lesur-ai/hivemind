# Choose a path

Pick the row that matches your situation. Every path except the quickstart
leads to the same destination: a working instance, an identity for each
agent, and the [handoff tutorial](../tutorials/share-a-decision.md).

| Your situation | Path |
| --- | --- |
| You want to try Hivemind on your own computer in a few minutes. | The [quickstart on one machine](quickstart-local.md): local mode, no sign-in, SQLite storage. It cannot run the tutorial. |
| You want to try Hivemind on your own computer with real identities. | [Install locally](../install/local.md) with authentication on. |
| A small team evaluates Hivemind on a shared server. | [Deploy a test server](../install/test-server.md). |
| You deploy one instance for a team. | [Install in production](../install/production.md) with authenticated access. |
| An instance already exists and someone gave you access. | Skip installation: run the [readiness checkpoint](#readiness-checkpoint), then [connect your agent](#connect-an-agent). |
| You use Hivemind through Claude, ChatGPT or the Portal, without installing anything. | The [user guide](../use/index.md). |

## Two deployment profiles

Hivemind 1.7.0 stores installation and access state in the Core authority
store. Choose the authentication mode during installation:

| | Authentication on | Authentication off |
| --- | --- | --- |
| Intended for | Teams, production and authenticated local evaluation | A single person's loopback-only local instance |
| People | Sign in through local credentials or a configured organisation identity provider | No individual authentication |
| Agents | Each agent uses its own credential and assigned space permissions | Local programs share access; agent names are self-declared labels |
| Tutorial readiness | Each agent can satisfy the identity checkpoint below | Cannot satisfy the identity checkpoint |
| Install guide | [Install locally](../install/local.md) · [Deploy a test server](../install/test-server.md) · [Install in production](../install/production.md#install-and-start) | [Quickstart on one machine](quickstart-local.md) |

Production uses an external S3-compatible bucket and a durable Core data volume.
See [Local mode](https://github.com/Lesur-ai/hivemind/blob/main/docs/LOCAL_MODE.md)
for local setup and recovery limits.

## Readiness checkpoint

Run this before connecting agents or starting the tutorial.

1. **Service.** `GET /health` on the instance returns HTTP 200. `healthy`
   means the chat and embedding providers are configured; `degraded` with
   "LLMaaS not configured" means short memory works but consolidation and
   long memory cannot run yet.
2. **Identity.** From each agent's client, `system_whoami` returns
   `"status": "ok"`, `auth_type: auth17`, that agent's UUID (its **Agent ID**
   in the Portal) as `client_name`, and the tutorial space under
   `allowed_spaces`. Its `permissions` list is empty: that legacy field does
   not describe 1.7 grants. The agent's rights are its per-space grants,
   shown in the Portal and exercised by the next check. An invalid bearer on
   `/mcp` must be refused with HTTP 401.
3. **Space access.** `space_rules`, `mid_read_all` and `short_read` succeed on
   the tutorial space for both agents, and fail on a space they were not given.
4. **Memory stack.** `long_status` on the new space answers `status: ok`
   with `connected: false`, `bound: false` and `embedded: true`: the embedded
   long runtime is configured and binds on the first `long_push`, which the
   tutorial does not need. An error status, or `embedded` absent, is the
   failure case. A test consolidation job reaches `succeeded` (see the
   tutorial's step 2); `auth17_commit_unqualified` carries the startup witness
   reason. Inspect the Core log for the code and owned probe namespace. A
   restart re-probes; a nonconforming backend must be upgraded or replaced.
   Consolidation needs the chat provider; long memory needs the embedding
   provider.

## Connect an agent

Each agent gets its own identity; never share one between agents, and never
use the operator's credential for daily work.

- [Connect Claude Code](../connect/claude-code.md)
- [Connect Codex](../connect/codex.md)

Both guides end with the same project instruction block, which makes the
agent read the space's rules, memory bank and recent notes before any work.
When both agents pass the checkpoint, go to the
[tutorial](../tutorials/share-a-decision.md).
