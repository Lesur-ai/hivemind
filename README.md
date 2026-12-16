<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/brand/hivemind-mark-dark.svg">
  <img alt="Hivemind" src="assets/brand/hivemind-mark.svg" width="92" height="92">
</picture>

# hivemind

***A second brain for you, a meta-brain for your teams.***

Open-source, self-hosted memory and context for AI agents from any vendor.

Agents notice what others are doing, inherit what others have learned, and
understand complex projects together.

[![protocol](https://img.shields.io/badge/protocol-MCP-00A7C7?style=flat-square)](#what-hivemind-is)
[![version](https://img.shields.io/badge/version-1.7.3-9CA3AF?style=flat-square)](https://docs.hivemind.lesur.ai/releases/)
[![CI](https://github.com/Lesur-ai/hivemind/actions/workflows/ci.yml/badge.svg)](https://github.com/Lesur-ai/hivemind/actions/workflows/ci.yml)
[![license](https://img.shields.io/badge/license-Apache--2.0-111827?style=flat-square)](#license)
[![python](https://img.shields.io/badge/python-3.14-F59E0B?style=flat-square)](#i-want-to-try-it-on-my-computer)

Documentation · [docs.hivemind.lesur.ai](https://docs.hivemind.lesur.ai/)

Français · [README.fr.md](README.fr.md)

</div>

<p align="center">
  <img src="assets/readme/personal-space-overview.webp" width="820" alt="The Overview of a personal space in the Hivemind Portal: recent notes from several assistants, counts for the three memory levels, consolidation and the knowledge graph.">
</p>

---

## What Hivemind is

Hivemind gives your AI assistants and agents a memory that lasts beyond the
conversation. They know your projects, your habits, what you decided three
weeks ago and why. You stop explaining everything again, and each new
conversation starts where the last one ended. That memory is your **second
brain**.

Your team needs part of what you know: the answer a customer was given, the
reason a supplier was dropped, the procedure only one person had in mind.
With Hivemind each person keeps a private memory and chooses what to share
from it. What the members share adds up to the team's **meta-brain**, its
collective memory, and every teammate's assistant reads it.

Hivemind is a memory and context layer for AI agents. It does two things:

- **Coordination.** Assistants and agents driven by Claude, ChatGPT, Mistral,
  Qwen or other models connect to the same memory through the
  [Model Context Protocol](https://modelcontextprotocol.io/) (MCP). They write
  down what they learn and decide, and read what the others left, whatever
  their vendor.
- **Long context.** Hivemind ingests your document collections, such as
  specifications, contracts or policies, and connects what they say: the
  entities and relations they mention, and their passages indexed by meaning.
  Every agent searches them in its own words for the context it needs.

The memory runs on a machine you control. When you change assistant, the new
one connects to the same memory.

---

## What you do with Hivemind

- **Record a decision once.** Tell your agent what was decided and why. Every
  other agent on the project reads it in its next session.
- **Hand over between tools.** A task started in Claude Code continues in
  Codex, which reads the notes and the summary Claude Code left.
- **Give your agents your documents.** Every agent searches the
  specifications, contracts or research notes you ingest, by meaning.
- **Keep a private memory.** Only you and the agents you allow use your
  personal space. You publish selected content from it to a team space.
- **See what your agents did.** The Portal shows each space's notes, summary,
  documents and activity.

The [tutorial](https://docs.hivemind.lesur.ai/tutorials/share-a-decision/) hands a decision
from one agent to another, step by step.

<p align="center">
  <img src="assets/readme/oauth-consent.webp" width="420" alt="The Hivemind consent page for connecting ChatGPT: the name of the new agent and a checkbox for each space the assistant may use.">
</p>

<p align="center"><em>When you connect an assistant, you tick the spaces it may use.</em></p>

---

## Who reads what

- **Your personal space is private.** You and the agents you allow read it.
  Nobody else can be invited into it, and operators see that it exists with
  no view of its content.
  [Your personal space](https://docs.hivemind.lesur.ai/use/personal-space/)
  gives the complete rules.
- **A shared space has rights.** Each person, group and agent gets
  **Read**, **Read + write** or **Manage** on it.
- **You choose what each assistant sees.** Each of your agents has its own
  right on each space you use.
- **Operators manage access, not content.** The operator role covers
  accounts, groups and rights and gives no right on the content of spaces.
  Each change they make is recorded in the audit log.

<p align="center">
  <img src="assets/readme/account-agents.webp" width="820" alt="The Account, Agents page of the Hivemind Portal: one agent's panel with its right on each space and its tokens.">
</p>

<p align="center"><em>In your account, each agent has its own right on each space and its own tokens.</em></p>

---

## How memory is organised

Memory is kept in **spaces**, one per project, team or person. Each space has
three levels:

| Level | In plain words | Needs a language model |
| --- | --- | --- |
| `short` | Notes agents write as they work: observations, decisions with their reason, questions, todos. | No |
| `mid` | An organised Markdown summary that Hivemind writes from those notes, for the next session to read. | Yes, a chat model |
| `long` | Connected knowledge built from the documents you ingest and from the summaries, so agents find context by meaning. | Yes, chat and embedding models |

Hivemind uses the chat and embedding models you choose, from frontier models
to open-source models you run on your own hardware with Ollama or any
OpenAI-compatible server.

---

## Works today · Next · Planned

| ✅ Works today (1.7.3) | 🚧 Next (1.8.0) | 💭 Planned (1.8.0) |
| --- | --- | --- |
| Notes, summaries and connected knowledge (`short`, `mid`, `long`) | Dated facts in long memory, so agents can answer when something happened | Projects that people create and manage themselves |
| Document ingestion as background jobs, searched by meaning |  | Agents that resume on their own when an answer lands |
| Claude Code, Codex and other MCP clients, with a token or an OAuth sign-in |  | Durable job queue and several Core replicas |
| Claude.ai, Claude Desktop and ChatGPT connectors through OAuth |  | Production upgrades without service interruption |
| Claude Auto-connect for Claude Team and Enterprise organisations |  | Live Portal updates pushed by the server |
| Local profile on one computer: SQLite storage, no S3, no sign-in |  | Backup and restore with Plakar |
| Team server: local accounts, OpenID Connect sign-in, rights per space for people, groups and agents |  | Connection of MCP clients through the organisation's identity provider (MCP Enterprise-Managed Authorization) |
| Personal spaces and publication to shared spaces |  |  |
| Portal: spaces, notes, summaries, documents, jobs and access |  |  |
| S3-compatible object storage and shared-space backups from the Portal |  |  |
| Portal screen to create OAuth clients and the hosted dynamic-client-registration profile for ChatGPT and Mistral Vibe Work |  |  |

OAuth dynamic client registration for hosted connectors (ChatGPT, Mistral Vibe
Work) is opt-in: it stays off until a registration profile names the clients
allowed to register. Since 1.7.3 an operator sets it up in the Portal (Users &
Groups › OAuth clients): create the connector's client, add it to the profile
and read the callback a refused connector sent. A `dcr` entry in the OAuth
policy file keeps working until a profile is saved in the Portal. Upgrading
from 1.7.2 takes the authority store to schema 7 in one offline command. See [OAuth and MCP](docs/AUTH17_OAUTH_MCP.md#enable-hosted-dynamic-client-registration).

---

## Getting started

Pick the path that matches you.

### I want to try it on my computer

This runs Hivemind on one computer, with SQLite files in Docker volumes for
storage and no domain or S3 bucket.

You need Docker Engine 28 or later with Docker Compose 2.30.1 or later, `git`,
Python 3 and [`uv`](https://docs.astral.sh/uv/), port 8080 free, and time for
the first build. Run every command in the same shell:

```bash
git clone https://github.com/Lesur-ai/hivemind.git
cd hivemind
git checkout <release-tag>

# Private .env with generated passwords and SQLite storage, no S3.
python3 scripts/configure_dev_env.py --backend sqlite --local

# The local profile: no sign-in, published on 127.0.0.1 only.
export COMPOSE_FILE=docker-compose.yml:docker-compose.local.yml

# Build, then pin the image you built.
docker compose --profile sqlite-init --profile operational-init build
export HIVEMIND_PULL_POLICY=never
export HIVEMIND_IMAGE_DIGEST=$(docker image inspect hivemind:latest --format '{{.Id}}')

# Initialise the stores once, then start.
docker compose --profile operational-init run --rm --no-deps hivemind-operational-init
docker compose --profile sqlite-init run --rm --no-deps hivemind-sqlite-init
docker compose --profile sqlite-init run --rm --no-deps graph-sqlite-init
docker compose run --rm --no-deps hivemind \
  python -m live_mem.auth_install_cli --store-path /data/core/authority.sqlite
docker compose up -d --wait
```

Then connect a first agent. Each agent gives itself a name, so its notes are
labelled. For Claude Code:

```bash
claude mcp add --transport http hivemind http://localhost:8080/mcp \
  --header "X-Hivemind-Agent: claude-code"
claude mcp list
```

For Codex, in `~/.codex/config.toml`:

```toml
[mcp_servers.hivemind]
url = "http://localhost:8080/mcp"
http_headers = { "X-Hivemind-Agent" = "codex" }
```

Short notes work without a model. For summaries and `long` memory, set your
chat and embedding models in `.env` before you start the stack, as
[Choose inference providers](https://docs.hivemind.lesur.ai/install/inference-providers/)
explains. The
[local quickstart](https://docs.hivemind.lesur.ai/start/quickstart-local/) has the checks, a
first note from the command line, what works without a provider, how to stop
and remove everything, and troubleshooting. Every setting of this profile is
in [Local mode](docs/LOCAL_MODE.md).

#### Hivemind Portal (`/`)

Open `http://localhost:8080/` in a browser. The navigation offers **Home**
(the Dashboard), **Spaces**, **Consolidation**, **Audit** and **Analytics**.
Each space has tabs for its notes (**Short**), its summary (**Mid**), its
connected knowledge (**Long**), its documents and its activity. On a server
with sign-in, each person sees what their rights allow. A space's **Access**
section lists the people and agents that can use it, and operators also get
**Platform Ops**. On your computer, the Portal shows that it runs in local
mode.

### I want a server for my team

A server for a team uses HTTPS, an external S3-compatible bucket for memory,
sign-in for people (local accounts and an OpenID Connect identity provider
declared in the server's connections file) and, for hosted assistants, the
OAuth connector. Follow
[Install in production](https://docs.hivemind.lesur.ai/install/production/), then the
[production checklist](https://docs.hivemind.lesur.ai/install/production-checklist/) before
handing the instance over. A 1.6 deployment upgrades with the
[1.6 to 1.7 upgrade guide](docs/UPGRADE_1_6_TO_1_7.md).

---

## Documentation

| Need | Start here |
| --- | --- |
| The product documentation, by reader | [docs.hivemind.lesur.ai](https://docs.hivemind.lesur.ai/) |
| Connect an assistant | [Connect](https://docs.hivemind.lesur.ai/connect/) · [Agent memory setup](docs/AGENT_MEMORY_SETUP.md) |
| Use an instance someone else runs | [User guide](https://docs.hivemind.lesur.ai/use/) |
| What Hivemind is for | [Why Hivemind](https://docs.hivemind.lesur.ai/why/) |
| Configure chat and embedding providers | [Inference providers](docs/INFERENCE_PROVIDER_PROFILES.md) |
| Run and recover an instance | [Operate](https://docs.hivemind.lesur.ai/operate/) · [Deployment guide](docs/DEPLOYMENT.md) |
| Releases, upgrades and known limits | [Releases](https://docs.hivemind.lesur.ai/releases/) · [Hivemind 1.7](https://docs.hivemind.lesur.ai/releases/1.7/) |
| Tools and permissions | [MCP tools](https://docs.hivemind.lesur.ai/reference/tools/) · [Permissions](https://docs.hivemind.lesur.ai/reference/permissions/) |
| Architecture | [Positioning](docs/POSITIONING.md) · [Architecture contracts](docs/ARCHITECTURE_CONTRACTS.md) |
| Security model | [Security](docs/SECURITY.md) |
| Questions and help | [FAQ](FAQ.md) · [Support](SUPPORT.md) |

## Contributing and security

Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening an issue or a pull
request. Report a suspected vulnerability privately, as described in
[SECURITY.md](SECURITY.md).

## License

Apache License 2.0. See [LICENSE](LICENSE) and
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

*A second brain for you, a meta-brain for your teams.*
