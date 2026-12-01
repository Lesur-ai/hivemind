# Inference providers and configuration

Hivemind separates chat (mid consolidation and long extraction) from embeddings
(long ingestion and semantic query). Choose one complete configuration for each
role. Anthropic does not provide native embeddings; its native chat adapter
must be paired with a separate embedding provider.

The four reference profiles introduced in Hivemind 1.4 remain the compatibility
baseline for 1.5. They are exact, frozen examples, not a recommendation to change
a working deployment or a claim about every model a provider offers. The
deployment example in `.env.example` is a separate profile; see
[Exact split configuration](#exact-split-configuration) before copying settings.

## Current evidence snapshot

The evidence states are `compatible`, `live-verified`, and `blocked`.
Deterministic tests establish compatibility with Hivemind's shared inference
boundary; they do not call a hosted provider. Live verification, when available,
is separate and applies only to its exact source, models and configuration.
This guide does not imply certification, provider availability or account
entitlement merely because a profile appears in the table.

| Reference profile | Deterministic capability | Live evidence |
| --- | --- | --- |
| `cloud-temple-reference` | compatible | separate exact-release evidence required for a live claim |
| `openai-reference` | compatible | no live claim in this guide |
| `anthropic-cloud-temple-reference` | compatible | no live claim in this guide |
| `gemini-reference` | compatible | no live claim in this guide |

Check the provider's current model availability and pricing for your account.
Use non-sensitive data to verify your configured chat and embedding roles
before entrusting a project to them. Keep credentials out of logs and support
reports.

## Functional parity ledger

Every `compatible` cell means the production consumer path and the exact
profile's deterministic fixture pass together. It does not mean a real provider
was called. Health remains discovery-only; a live smoke checks hosted
reachability and response normalization, not the complete functional matrix.

| Reference profile | Mid consolidation | Long extraction | Embeddings/query | Probes/health | Proxy + safe errors | Model/usage/correlation observability | Active live verification |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `cloud-temple-reference` | compatible | compatible | compatible, 1024 dimensions | compatible | compatible | compatible | separate exact-release evidence required for a live claim |
| `openai-reference` | compatible | compatible | compatible, 1536 dimensions | compatible | compatible | compatible | no live claim in this guide |
| `anthropic-cloud-temple-reference` | compatible, native Anthropic chat | compatible, native Anthropic chat | compatible, Cloud Temple, 1024 dimensions | compatible per role | compatible per role | compatible per role | no live claim in this guide |
| `gemini-reference` | compatible | compatible | compatible, 3072 dimensions | compatible | compatible | compatible | no live claim in this guide |

The composite's separate embedding credential/provider is required, not a
fallback. A missing role becomes `unsupported`. The deterministic journey
covers `short_note` → `mid_consolidate` → `long_push` → `long_query`;
two direct role checks alone do not establish that complete compatibility.

## Exact profiles

| Profile | Provider / adapter | Chat | Embeddings | Dimensions | Endpoint |
| --- | --- | --- | --- | ---: | --- |
| `cloud-temple-reference` | `cloud-temple` / `openai-compatible` | `Qwen/Qwen3.6-27B-FP8` | `bge-m3:567m` | 1024 | `https://api.ai.cloud-temple.com/v1` |
| `openai-reference` | `openai` / `openai-compatible` | `gpt-5.6-luna` | `text-embedding-3-small` | 1536 | `https://api.openai.com/v1` |
| `anthropic-cloud-temple-reference` | chat: `anthropic` / `anthropic`; embedding: `cloud-temple` / `openai-compatible` | `claude-sonnet-5` | `bge-m3:567m` | 1024 | chat: `https://api.anthropic.com`; embedding: `https://api.ai.cloud-temple.com/v1` |
| `gemini-reference` | `gemini` / `openai-compatible` | `gemini-3.6-flash` | `gemini-embedding-001` | 3072 | `https://generativelanguage.googleapis.com/v1beta/openai` |

All four profiles use the common operational ceiling of 131,072 total context
tokens and 16,384 output tokens. These are Hivemind request ceilings, not
claims about the providers' full model capacities. Temperature is omitted so
the upstream default applies.

The selected model ids are exact. Hivemind does not substitute a `latest`
alias, successor, or fallback. Relevant upstream references:

- [OpenAI GPT-5.6 Luna](https://developers.openai.com/api/docs/models/gpt-5.6-luna)
- [OpenAI text-embedding-3-small](https://developers.openai.com/api/docs/models/text-embedding-3-small)
- [Anthropic Messages API](https://platform.claude.com/docs/en/api/messages/create)
- [Anthropic Models API](https://platform.claude.com/docs/en/api/models/list)
- [Claude Sonnet 5 exact API id](https://platform.claude.com/docs/en/about-claude/models/whats-new-sonnet-5)
- [Anthropic embeddings boundary](https://platform.claude.com/docs/en/build-with-claude/embeddings)
- [Cloud Temple LLMaaS model catalogue](https://www.cloud-temple.com/en/products/large-language-model-as-a-service-llmaas/)
- [Cloud Temple live identity for the `qwen3.6:27b` catalogue id](https://llmaas.status.cloud-temple.app/api/platform-status?model=qwen3.6%3A27b)
- [Cloud Temple public rates](https://www.cloud-temple.com/en/our-public-rates/)
- [Gemini OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai)
- [Gemini 3.6 Flash](https://ai.google.dev/gemini-api/docs/models/gemini-3.6-flash)
- [Gemini embeddings](https://ai.google.dev/gemini-api/docs/embeddings)
- [Gemini model lifecycle](https://ai.google.dev/gemini-api/docs/deprecations)
- [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing)
- [Gemini logs policy](https://ai.google.dev/gemini-api/docs/logs-policy)
- [Gemini API terms](https://ai.google.dev/gemini-api/terms)

## MID generation freshness and response-cache diagnostics

In 1.6.1, MID consolidation, compaction and maintenance chat calls append a
fresh opaque request nonce to the last user message. This protects new jobs
and the existing corrective generation from gateways that replay cached,
unusable completions. It applies at the MID chat seam with the configured
provider, without changing model, temperature, retry policy or public
configuration. Original source messages stay unchanged, and the output-budget
heuristic includes the suffix for normal consolidation. Compaction and dedup
retain their stricter pre-suffix admission estimate; their boundary allowance
does not include metadata, and a provider context refusal still fails closed.
A returned nonce is rejected before any MID application; it is never removed from
a plan to make that plan acceptable.

The common prompt prefix stays identical, allowing engine KV-prefix reuse
where available. This is distinct from replaying a complete cached response;
KV reuse and hosted cache bypass still require provider-specific validation.
LONG extraction/construction and embeddings do not receive the MID suffix.

OpenAI-compatible chat response logs report only `cache=hit`, `cache=miss` or
`cache=unknown`, based on the response's `x-cache` header. Other header values,
cache fingerprints, prompts and reasoning are not logged. A stopped response
with null content, nonblank reasoning and zero visible completion tokens is
diagnosed as `reasoning_only`; it remains `invalid_response`, never a usable
completion. Tool-call responses and provider refusals retain their existing
classification. A cache hit's reported usage must not be interpreted as fresh
generation or billing evidence.

### Structured normal consolidation output

Normal SHORT→MID consolidation requests a server-owned JSON Schema on the
initial call and its single correction when the chat adapter exposes the
`supports_response_schema` capability:

- The generic `openai-compatible` profile sends `response_format: json_schema`
  with `strict: true`. Legacy `LLMAAS_*` configuration resolves to this profile.
- Native `anthropic` sends `output_config.format` with `type: json_schema`.
  Its schema uses Anthropic's supported subset: non-empty text and positive
  note indices remain mandatory local validation rules, since Anthropic does
  not accept `minLength` or numeric `minimum` constraints.

Both variants describe the existing operations and note dispositions, without
bank text or dynamic target addresses. Other named profiles, including
`cloud-temple` and `openai`, keep their existing generation mode. Compaction
and text merging do not request the normal-plan schema. This capability is
configured by the adapter; Hivemind does not probe endpoints or infer support
from a successful HTTP response.

The endpoint must support the requested schema. A refusal stops the batch
without a silent free-form fallback and preserves its source notes. Acceptance
by a gateway alone does not prove that it enforces the grammar. Strict parsing,
completion and complete pre-write checks still decide whether the plan may be
applied; structural conformance does not prove summary accuracy. The nonce,
existing correction and transient-retry limits remain in effect. Native
Anthropic effort settings are unchanged.

## Strict migration from `LLMAAS_*`

The legacy family remains supported through the 1.x line, but it is one
generic OpenAI-compatible endpoint shared by both roles. Migration is an
atomic environment replacement, never field-by-field fallback.

On the legacy unified `LLMAAS_*` path, one provider must expose both
`/chat/completions` and `/embeddings`. Split `INFERENCE_*` profiles configure
each role separately; native Anthropic chat uses its own Messages API. The v1.4
Cloud Temple reference chat model is `Qwen/Qwen3.6-27B-FP8` (the
`cloud-temple-reference` profile above).

| Legacy variable | Mechanical split replacement |
| --- | --- |
| `LLMAAS_API_URL` | copy to both `INFERENCE_CHAT_API_URL` and `INFERENCE_EMBEDDING_API_URL` |
| `LLMAAS_API_KEY` | copy to both role keys only when the same credential is valid for both roles |
| `LLMAAS_MODEL` | `INFERENCE_CHAT_MODEL` |
| `LLMAAS_CONTEXT_WINDOW` | `INFERENCE_CHAT_CONTEXT_WINDOW` |
| `LLMAAS_MAX_TOKENS` | `INFERENCE_CHAT_MAX_OUTPUT_TOKENS` |
| `LLMAAS_TEMPERATURE` | optional `INFERENCE_CHAT_TEMPERATURE` |
| `LLMAAS_EMBEDDING_MODEL` | `INFERENCE_EMBEDDING_MODEL` |
| `LLMAAS_EMBEDDING_DIMENSIONS` | `INFERENCE_EMBEDDING_DIMENSIONS` |
| `LLMAAS_EMBEDDING_MAX_INPUT_BYTES` | `INFERENCE_EMBEDDING_MAX_INPUT_BYTES` |

Both token variables are provider generation budgets and may include hidden
reasoning. Hivemind accepts values through **1,000,000**, provided the selected
value remains strictly below the matching context window. Higher values fail
startup during configuration resolution. This does not raise the
provider-response memory boundary: chat bodies are still streamed with identity
encoding and capped independently at 8 MiB before JSON parsing.

Add `INFERENCE_CHAT_PROVIDER=openai-compatible` and
`INFERENCE_EMBEDDING_PROVIDER=openai-compatible` for an identity-preserving
mechanical migration. Then remove **every** `LLMAAS_*` assignment, including
empty, differently cased, or misspelled variants. Hivemind deliberately fails
startup on a mixed family, an unknown inference variable, a partial role, or a
case-colliding spelling; it never fills a split field from legacy values.

Use this maintenance sequence:

1. Stop writers and preserve a mode-`0600` copy of the complete current
   environment outside the repository.
2. Create both complete split-role blocks in a new secret/config revision.
   Validate that the URL and credential really serve each role; a native
   Anthropic composite is not a one-key mechanical migration.
3. Remove all legacy assignments and atomically activate the new revision.
4. Run startup validation, authenticated `system_health`, then the manage-only
   `inference_self_test`. Health discovery never spends chat or embedding
   tokens; self-test is the explicit bounded readiness operation.
5. Run `long_status` for every existing space before allowing writes. If the
   embedding identity changed, keep writers stopped and follow
   [Embedding identity and bounded reindex](#embedding-identity-and-bounded-reindex).
6. Exercise mid consolidation, long extraction/push, and semantic query with
   non-sensitive test data before reopening normal traffic.

Changing from legacy `openai-compatible` identity to the named
`cloud-temple` profile is **not** mechanical, even when URL, model and
dimensions stay the same. Provider identity participates in the Qdrant
fingerprint, so existing collections correctly become `reindex_required`.
Likewise, switching any embedding provider, endpoint, model, evidence, or
dimension requires the explicit maintenance path. Hivemind never rewrites,
truncates, pads, adopts, or deletes vectors automatically.

Rollback before any split-profile vector write may restore the complete legacy
family while the service is stopped. After new writes or a reindex, an
environment-only rollback can itself create identity drift: keep writers
stopped, inspect `long_status`, and use the same bounded procedure. Never mix
families as a temporary rollback technique.

## Exact split configuration

Remove every active `LLMAAS_*` assignment before using one of these blocks.
The legacy and split families intentionally fail when they coexist.

OpenAI:

```dotenv
INFERENCE_CHAT_PROVIDER=openai
INFERENCE_CHAT_API_URL=https://api.openai.com/v1
INFERENCE_CHAT_API_KEY=<secret>
INFERENCE_CHAT_MODEL=gpt-5.6-luna
INFERENCE_CHAT_CONTEXT_WINDOW=131072
INFERENCE_CHAT_MAX_OUTPUT_TOKENS=16384
INFERENCE_EMBEDDING_PROVIDER=openai
INFERENCE_EMBEDDING_API_URL=https://api.openai.com/v1
INFERENCE_EMBEDDING_API_KEY=<secret>
INFERENCE_EMBEDDING_MODEL=text-embedding-3-small
INFERENCE_EMBEDDING_DIMENSIONS=1536
```

Cloud Temple frozen reference:

The named reference below retains its frozen Qwen3.6 model. The deployment
recipe in `.env.example` instead selects Qwen3.8-27B with low effort and its
operator-selected limits. Its split chat block uses `openai-compatible`, because
the named `cloud-temple` provider does not advertise reasoning-effort support.
This deployment example does not redefine or certify the named reference.

```dotenv
INFERENCE_CHAT_PROVIDER=cloud-temple
INFERENCE_CHAT_API_URL=https://api.ai.cloud-temple.com/v1
INFERENCE_CHAT_API_KEY=<secret>
INFERENCE_CHAT_MODEL=Qwen/Qwen3.6-27B-FP8
INFERENCE_CHAT_CONTEXT_WINDOW=131072
INFERENCE_CHAT_MAX_OUTPUT_TOKENS=16384
INFERENCE_EMBEDDING_PROVIDER=cloud-temple
INFERENCE_EMBEDDING_API_URL=https://api.ai.cloud-temple.com/v1
INFERENCE_EMBEDDING_API_KEY=<same-secret>
INFERENCE_EMBEDDING_MODEL=bge-m3:567m
INFERENCE_EMBEDDING_DIMENSIONS=1024
```

Gemini exact stable reference:

```dotenv
INFERENCE_CHAT_PROVIDER=gemini
INFERENCE_CHAT_API_URL=https://generativelanguage.googleapis.com/v1beta/openai
INFERENCE_CHAT_API_KEY=<secret>
INFERENCE_CHAT_MODEL=gemini-3.6-flash
INFERENCE_CHAT_CONTEXT_WINDOW=131072
INFERENCE_CHAT_MAX_OUTPUT_TOKENS=16384
INFERENCE_EMBEDDING_PROVIDER=gemini
INFERENCE_EMBEDDING_API_URL=https://generativelanguage.googleapis.com/v1beta/openai
INFERENCE_EMBEDDING_API_KEY=<same-secret>
INFERENCE_EMBEDDING_MODEL=gemini-embedding-001
INFERENCE_EMBEDDING_DIMENSIONS=3072
```

Native Anthropic chat plus Cloud Temple embeddings:

```dotenv
INFERENCE_CHAT_PROVIDER=anthropic
INFERENCE_CHAT_API_URL=https://api.anthropic.com
INFERENCE_CHAT_API_KEY=<anthropic-secret>
INFERENCE_CHAT_MODEL=claude-sonnet-5
INFERENCE_CHAT_CONTEXT_WINDOW=131072
INFERENCE_CHAT_MAX_OUTPUT_TOKENS=16384
INFERENCE_EMBEDDING_PROVIDER=cloud-temple
INFERENCE_EMBEDDING_API_URL=https://api.ai.cloud-temple.com/v1
INFERENCE_EMBEDDING_API_KEY=<cloud-temple-secret>
INFERENCE_EMBEDDING_MODEL=bge-m3:567m
INFERENCE_EMBEDDING_DIMENSIONS=1024
```

The Anthropic role uses the native Messages API directly: `POST /v1/messages`
with `x-api-key` and `anthropic-version: 2023-06-01`. It does not use a
Bearer header, Chat Completions payload, OpenAI SDK, or compatibility shim.
Leading normalized system messages become the native top-level `system`
field. The separate Cloud Temple role alone receives embedding and query
inputs.

The named profiles intentionally omit `INFERENCE_CHAT_TEMPERATURE`; their exact
wire contract therefore emits no temperature. The generic adapter does expose
and forward that optional setting for operator-composed configurations, so it
is not classified as boundary-rejected. Such a configuration is outside the
named reference profile and its certification evidence. OpenAI, Cloud Temple,
and Gemini use one provider credential for both roles. The
Anthropic composite intentionally uses separate role credentials and does not
inherit either one across roles.

## Accepted and rejected parameters

“Rejected” below means Hivemind's normalized boundary does not expose or
forward the field. It does not claim the upstream API lacks that feature.
Requests that need a rejected field require a reviewed boundary extension;
the adapter never silently mutates or invents one.

| Profile role | Sent fields | Boundary-rejected examples |
| --- | --- | --- |
| OpenAI chat | `model`, `messages`, `max_completion_tokens`, optional `reasoning_effort` | `top_p`, `stop`, `seed`, `tools`, `stream`, `n`, penalties |
| Cloud Temple chat | `model`, `messages`, `max_tokens` | `max_completion_tokens`, `reasoning_effort`, `top_p`, `stop`, `seed`, `tools`, `stream`, `n`, penalties |
| Gemini chat | `model`, `messages`, `max_tokens` | `max_completion_tokens`, `reasoning_effort`, `thinking`, `top_k`, `top_p`, `stop`, `seed`, `tools`, `stream`, `n`, penalties |
| Native Anthropic chat | `model`, `messages`, `max_tokens`, conditional top-level `system`, conditional `output_config.format` | `max_completion_tokens`, `reasoning_effort`, `thinking`, `top_k`, `top_p`, tools, streaming, penalties |
| All named embeddings | `model`, `input` | `dimensions`, `encoding_format`, `output_dimension`, `output_dtype`, `user` |

The Gemini embedding profile additionally rejects `task_type`; it does not
invent a native-only task classification on the OpenAI-compatible wire.

`INFERENCE_EMBEDDING_DIMENSIONS` is validation metadata and the Qdrant vector
size. It never creates a wire dimension override. A provider response whose
vector length differs fails as `invalid_response`; Hivemind does not truncate,
pad, or rebuild a collection automatically.

Named profiles freeze the model-list operation independently for each role. An
`available` role uses `GET /models`; a successful list must report whether the
exact configured model is present. An observed 404, 405, or 501 records
`discovery=unsupported` with reachable connectivity. An observed timeout is
always an error and is never dynamically reclassified as unsupported.

For the frozen Cloud Temple reference, `unsupported` is a route-specific
discovery declaration, not a claim that the provider has no model-list endpoint.
Its verification relies on exact provider-reported model identities and embedding
dimensions instead of a successful catalogue listing. This limitation must
remain explicit in any corresponding evidence; it does not establish provider
availability on its own.

Ordinary operator-composed runtime health continues to use the generic adapter
probe. The frozen catalogue constrains reference-profile conformance; it does
not silently override an operator-composed configuration.

For the explicit `gemini` provider only, discovery accepts exactly the bare
configured slug or Google's native resource representation
`models/<configured-slug>`. The dated Google compatibility guide documents
`GET /v1beta/openai/models`, iterating `model.id`, and retrieval by the bare
slug; the native Models API separately documents `models/{model}` resource
names, but the public compatibility guide does not publish a raw list payload.
Accepting those two exact forms removes that response-shape ambiguity without
changing the configured request model. Aliases, suffix matches, other prefixes,
and this normalization for any non-Gemini provider remain forbidden.

The frozen catalogue constrains named-profile construction, deterministic
conformance, and certification manifests. The general environment resolver
does not select a named profile id; an operator-composed configuration remains
governed by the generic adapter contract rather than silently inheriting this
catalogue.

Google REST 429 responses remain fail-safe: only the closed structured reason
`RATE_LIMIT_EXCEEDED` together with a valid `Retry-After` of at most five
seconds can authorize the one bounded retry, and only when the explicit
provider identity is `gemini`. Existing code/type candidates retain their
historical exact, case-sensitive matching for every provider. Exact quota codes
or a typed `google.rpc.QuotaFailure` map to terminal `quota_exhausted` without
reading quota identifiers; ambiguous `RESOURCE_EXHAUSTED` maps to non-retryable
`rate_limited`. Provider messages and quota identifiers never enter logs,
errors, or evidence.

## Capability and evidence states

| State | Meaning |
| --- | --- |
| `compatible` | Complete deterministic adapter/profile and mid/long/Graph checks pass for the source. |
| `live-verified` | `compatible`, plus one real chat and one real embedding request passed with zero retry on the same exact source. |
| `blocked` | A prerequisite or live role failed; deterministic compatibility is unchanged. |

Role-level `discovery=unsupported` is an adapter capability declaration,
distinct from these evidence states. A green chat result cannot hide a failed
embedding result. Evidence for a different source, model or profile is not
automatically valid for your configuration. Neither checking out a release nor
running deterministic tests starts a paid provider operation.

## Readiness without health-side spending

Public `/health` and authenticated `system_health` perform discovery only.
They never send a chat or embedding request. A successful model listing proves
connectivity/discovery, not authentication, quota, or inference readiness.

An operator with `manage` permission may explicitly call the hidden,
zero-argument `inference_self_test` tool. It tests only the process-frozen
configured roles, accepts no provider/model/endpoint/key/prompt input, uses
fixed synthetic content, issues at most one zero-retry request per role, and
caps chat output at 1,024 tokens (or the smaller configured profile ceiling).
Reasoning models may spend that budget before returning visible text. A blank
or truncated chat result remains `not_ready`; only the normalized `stop` finish
counts as complete, so unknown or absent finish reasons also remain `not_ready`.
The check does not retry it.
It returns only normalized role readiness,
safe model/usage metadata, correlation identifiers, and timestamps; completion
text and vectors are discarded.

One operation is single-flight per serving event loop and exact role-profile
fingerprint. Its safe result is cached for five minutes and repeated calls
during that cooldown do not issue another paid request. Authenticated
`system_health` may project a matching fresh result as
`readiness=ready|not_ready` and `evidence=inference` for a configured role; a
non-configured role remains `evidence=none`. It never starts or refreshes the
test. Public health never projects that cache. Missing, expired, or
changed-profile evidence is `readiness=unknown`.

Self-test may spend provider budget. Grant `manage` narrowly and invoke it only
under the operator's provider/cost policy; its bounded shape is not a free-call
or zero-cost claim.

## Gemini embedding responses without indexes

Gemini's OpenAI-compatible endpoint can return a valid singleton embedding
without `data[0].index`. Hivemind accepts that absent key for the explicit
`gemini` profile and for `openai-compatible` only when exactly one input and one
vector are present. A present invalid index still fails. Cardinality,
dimensions, finite numeric components and model-evidence redaction retain their
normal checks.

Use `INFERENCE_EMBEDDING_PROVIDER=gemini` for multi-input Gemini operations.
This explicit profile sends each input as a separate singleton request, in
order, under the original total deadline. A batch of N inputs costs N wire
requests on success without retries, at most 2N with the caller's `bounded`
policy: only a failed singleton may use the existing authorized transient or
pre-send retry. Caller `none` and strict certification still disable retries.
An exhausted failure or cancellation stops later inputs and returns no partial
result; earlier successful inputs and the whole batch are never replayed.
Usage is summed only when every response reports it and the sum remains bounded; provider-reported model evidence requires
confirmation in every response. The full-batch response-size admission bound
still applies. The generic profile continues to require valid indexes for
multi-input wire responses; it never guesses their order or infers Gemini from
a URL/model name.

Changing an existing embedding provider identity can require reindexing even
when the endpoint/model/dimensions are identical; follow the maintenance path
below. This compatibility correction does not certify a profile, prove absence
of upstream input truncation, or qualify a benchmark.

## Embedding identity and bounded reindex

Startup validates and freezes the inference configuration. It does not scan
every lazy per-space Qdrant collection and therefore does not claim global
collection readiness. `long_status`, ingestion, query, backup/restore, and the
explicit maintenance operation enforce the exact per-space embedding identity.

For each existing space after migration:

1. call `long_status(space_id)` and inspect `embedding_collection`;
2. keep writers stopped when the state is `reindex_required`;
3. use one manage-authorized `long_reindex(space_id)` call in an explicit
   maintenance window;
4. require its bounded result to be `status=ok`, `phase=verified`,
   `activated=true`, and `active_state=ready`;
5. call `long_status` again, then perform one non-sensitive ingest/query smoke.

Reindex reads retained Graph/S3 source, builds an attributable shadow, checks
exact document/chunk/vector accounting and identity, and makes one atomic
active-alias switch only after validation. Failure before the switch leaves the
old target active; uncertainty after the switch never attempts rollback. The
previous target and abandoned shadows remain intact. This is a single-process,
maintenance-mode path, not online HA migration, crash resumption, or cleanup.

## Minimal live verification

A release verification record, when available, uses the
`hivemind.provider-live-verification.v1` schema. It describes one chat invocation
and one single-input embedding invocation, both with synthetic data and zero
retry, bound to the exact source and configured models. It records normalized
results, safe usage, dimensions and explicit cost limits, not prompts,
completions, vectors or credentials.

This bounded hosted check is different from the operator
[`inference_self_test`](#readiness-without-health-side-spending) and does not
replace a test of your own deployment. Historical engineering attempts and
internal execution infrastructure are not configuration instructions or
evidence of current service availability.

## Cost and troubleshooting

- Check current provider pricing and account limits before enabling inference.
  The links in [Exact profiles](#exact-profiles) are starting points, not frozen
  billing promises. Configure token budgets suitable for your workload.
- A discovered model is not proof of usable credentials, quota or successful
  inference. Use the explicit bounded self-test, then a non-sensitive end-to-end
  test in a disposable space.
- Consolidation has its own per-batch retry policy. With the default timeout
  and all retries plus a model correction, generation and waits can reach
  **2 h 38 min per batch**, before auxiliary work. Calls may be billed even when
  they time out and return no usage. See the
  [consolidation tool reference](MCP_TOOLS_SPEC.md).
- Keep `LLMAAS_*` and split `INFERENCE_*` families separate; do not solve a
  failed startup by mixing partial configurations.
- On `reindex_required`, keep writers stopped and follow the
  [bounded reindex procedure](#embedding-identity-and-bounded-reindex).
  Do not delete the old collection as a troubleshooting shortcut.
- Report the Hivemind version, adapter/model names, normalized error category,
  relevant non-secret limits and a minimal synthetic reproduction. Do not post
  credentials, private endpoints, source notes or bank contents. See
  [Support](../SUPPORT.md).

## Experimental Mistral profile

`mistral-reference` remains experimental reference tooling. It is not part of
the four-profile compatibility baseline and carries no live-verification or
certification claim here. Its presence does not promise a release date.

| Profile | Chat | Embeddings | Dimensions | Endpoint |
| --- | --- | --- | ---: | --- |
| `mistral-reference` | `mistral-small-2603` | `mistral-embed` | 1024 | `https://api.mistral.ai/v1` |

```dotenv
INFERENCE_CHAT_PROVIDER=mistral
INFERENCE_CHAT_API_URL=https://api.mistral.ai/v1
INFERENCE_CHAT_API_KEY=<secret>
INFERENCE_CHAT_MODEL=mistral-small-2603
INFERENCE_CHAT_CONTEXT_WINDOW=131072
INFERENCE_CHAT_MAX_OUTPUT_TOKENS=16384
INFERENCE_EMBEDDING_PROVIDER=mistral
INFERENCE_EMBEDDING_API_URL=https://api.mistral.ai/v1
INFERENCE_EMBEDDING_API_KEY=<secret>
INFERENCE_EMBEDDING_MODEL=mistral-embed
INFERENCE_EMBEDDING_DIMENSIONS=1024
```

The Mistral chat wire sends `model`, `messages`, and `max_tokens`; embeddings
send only `model` and `input`. Relevant provider references are the
[chat endpoint](https://docs.mistral.ai/api/endpoint/chat),
[embeddings endpoint](https://docs.mistral.ai/api/endpoint/embeddings), and
[models endpoint](https://docs.mistral.ai/api/endpoint/models).


## Embedding input capacity (1.7, #1090)

### 1.7 upgrade and manual qualification

Before upgrading a deployment with a configured embedding profile that has no
built-in ceiling, declare the operator-qualified `INFERENCE_EMBEDDING_MAX_INPUT_BYTES`
(or `LLMAAS_EMBEDDING_MAX_INPUT_BYTES` for the legacy family). Graph Memory
refuses to start without it and names the exact variable in its startup log.

With `docker-compose.yml` alone, Core waits for Graph Memory's `/ready`.
The `docker-compose.local.yml` and `docker-compose.auth17.yml` overlays let Core
start while Graph Memory checks readiness because Graph Memory can depend on Core.
With either overlay, the Portal can remain available while LONG is unavailable.
Use `docker compose logs graph-memory` with the same Compose files used at
startup to see the missing variable.

Both `question_answer` and `memory_query` return `status: error` /
`embedding_request_invalid` for invalid embedding requests. The ceiling is
admission metadata and preserves existing index identity and data.

Both manual provider workflows require `embedding_max_input_bytes`, a positive
bounded integer in UTF-8 bytes, qualified by the operator for the selected
profile. It is carried through the CLI, direct embedding profile and generated
certification stack `.env`. Missing, invalid or insufficient capacity for the
fixed direct inputs is refused before paid work. The certification confirmation
appends `:<embedding_max_input_bytes>`; registered provider authority binds the
new input in the existing authorization/input digest. GitHub dispatch inputs
provide the audit record of the declaration; this is not proof of every possible
provider input. Programmatic live verification passes
`embedding_max_input_bytes=...` too. Supplying it does not authorize dispatch,
payment, promotion, reingestion or a native campaign.


Declare `INFERENCE_EMBEDDING_MAX_INPUT_BYTES` (or
`LLMAAS_EMBEDDING_MAX_INPUT_BYTES` for an entirely legacy configuration) as a
positive integer: a **provider-qualified ceiling on each actual UTF-8 input**,
including any provider-added token overhead. Choose it against the effective
model, tokenizer, endpoint limits and server configuration, with Unicode-heavy
inputs; a model's token count is not a byte count. Do not copy the OpenAI limit
to another provider. This setting is admission metadata, never a wire parameter
or a change to vector dimensions/model/collection identity. Changing it needs a
service restart, and does not reindex existing documents.

For the explicit `openai` profile and exactly `text-embedding-3-large`,
`text-embedding-3-small`, or `text-embedding-ada-002`, the built-in ceiling is
8192 UTF-8 bytes. Their byte-BPE token count cannot exceed that byte count; this
is deliberately conservative, not an exact tokenizer or a new 8192-byte provider
limit. An explicit lower ceiling tightens it; a larger value cannot raise it.
See the [OpenAI embeddings input contract](https://developers.openai.com/api/reference/resources/embeddings/methods/create).
Generic gateways, aliases and other model/provider pairs must declare their own
qualified ceiling. Programmatic named-profile callers pass it through
`resolve(embedding_max_input_bytes=...)` or `resolve_embedding(max_input_bytes=...)`;
the frozen model catalogue does not invent one. Deterministic reference fixtures
use an explicit synthetic cap, which is not provider capacity qualification.
Graph Memory validates this requirement at startup. Direct adapter callers
without a ceiling receive `capacity_unconfigured` before provider egress,
including for search and query inputs. Discovery-only probes do not prove the
provider's input capacity.

Documents whose chunks fit retain their native strings. The chunker subdivides oversized native
chunks from retained source ranges at line/word boundaries, falling back to
Unicode code-point boundaries, preserving source content, order, metadata and
original offsets. It includes generated context and overlap in the final byte
check. Already-covered overlap may be dropped to preserve progression. A prefix
or single character that cannot fit is an explicit error, never truncation.
`CHUNK_SIZE` and `CHUNK_OVERLAP` remain semantic size estimates, not provider
safety limits. Input validation covers the whole embedding batch before any
request, including Gemini singleton fanout; an oversized query is rejected,
never silently split or truncated. No external tokenizer assets are downloaded.

Ingestion and explicit reindex use the same chunker; its configuration signature
includes the byte ceiling. There is no independent chunk-count cache in this
server. Persisted `chunk_count` describes the original generation. If a later
explicit reindex computes another count, the existing accounting guard still
refuses it; this patch does not migrate counts or trigger an implicit rebuild.
Keep existing indexes readable; rebuild only through a separately authorized
operation whose accounting supports the new generation.

Qdrant writes, including ordinary ingestion, import and reindex-shadow writes,
are partitioned by the actual pinned SDK JSON bytes, including vectors,
payloads, commas and envelope, at the bundled server's 32 MiB request ceiling.
The planner validates every point before sending the first batch; an oversized
single point or unserializable later payload fails before any point write.
Every batch requires a completed acknowledgement with `wait=True`. IDs, order
and payloads are preserved; failure stops remaining batches, and completed
batches are never replayed. A customized server with a lower request ceiling
can still refuse a request explicitly; no automatic cap-raising is attempted. A rejected, missing,
partial or ambiguous result returns failure and is never blindly replayed.
Safe diagnostics retain the existing reason (`upsert_failed`, `import_failed`
or `shadow_write_failed`) and add a local correlation ID, closed category
(`http_rejected`, `transport_ambiguous`, `ack_ambiguous`, `request_too_large`,
`invalid_payload`, `unknown`) and a numeric
HTTP status when available. They contain no exception message, response body,
headers, source text or credential. Ambiguous delivery is not proof of collection
corruption or a reason to recreate it. The retained BEAM logs and SHA-verified embedding responses establish a
separate Qdrant capacity violation: ten HTTP 400 writes (one after the earlier
nine-error snapshot) had 42,515,461–59,496,912 serialized vector bytes alone,
above 33,554,432 before payload and envelope. All six HTTP 200 writes remained
below the cap. The original writer sent each document's complete point list in
one request. A local disposable instance of the exact stopped server image,
with network disabled and no corpus/vectors, reproduces that request-size
refusal before body admission. This justifies byte partitioning; it is distinct
from the two OpenAI embedding token-limit errors. The server's
[JSON size admission code](https://github.com/qdrant/qdrant/blob/v1.16.2/src/actix/mod.rs)
rejects oversized JSON as HTTP 400. No cancelled pilot was restarted.

Before a future authorized native campaign, qualify the effective profile and
isolated ingestion/write failures on the exact reviewed build, including the
configured cap and tokenizer. Offline source replay is necessary but does not
prove a live provider, network or Qdrant server's behavior.
