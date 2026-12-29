# Changelog — Hivemind

All notable changes to this project are documented here.
Based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

The Hivemind public line starts at `1.0.0-beta.1` (2026-07-07). Inherited Live
Memory `2.5.x` and earlier records are preserved below under an imported-history
heading and do **not** continue the Hivemind version line. Historical entries
describe the version and product named at their release date, not the current
configuration or guarantees. In particular, an inherited Live Memory `1.5.0`
entry is not Hivemind `1.5.0`. Use the current release's upgrade checklist and
linked guides when installing or upgrading.

---

## [Unreleased] — Hivemind public release

- Roadmap planning (2026-10-29): target external Plakar backup integration for
  1.8.0, replacing the internal per-space scheduler proposal. Hivemind retains
  coherent capture and guarded restore. Align roadmap references; no backup
  implementation, runtime qualification or release is delivered by this plan.

## [1.7.4] — 2026-12-29

Hivemind 1.7.4 is a maintenance release for the 1.7 line.
**Release identity.** Hivemind now reports runtime version `1.7.4`.
The Python package version is also `1.7.4`.

**Upgrade.** From 1.7.3, keep a complete recovery point and switch to the
Hivemind, embedded Graph Memory and WAF images built from the same source. The
authority store stays at schema 7: there is no migration to run. A complete
space archive is imported only by the product version that created it: import
the archives you downloaded from 1.7.3 before the upgrade, and take new backups
after it. Sign-ins through an identity provider that are in progress during the
upgrade must be started again.

If you keep a modified copy of `waf/Caddyfile`, carry over the change of the
shipped file before you start the new firewall image: the three rules that
exclude request bodies from inspection now match `REQUEST_URI_RAW` instead of
`REQUEST_URI`. Without it, these exclusions cover more paths than intended and
the network diagnostics report your copy as not qualified. The shipped file
needs no action.

**Changed behaviour.** An MCP session is refused to any agent other than the
one that opened it. The Portal's tool route refuses undeclared arguments and
wrong types. A space backup in the older format can no longer be downloaded
above 20,000 objects or 64 MiB; backups in the current format are not affected.
A space manager who is not an operator needs an operator to share a space with
a group that never had access, or with a group that includes an operator. On
the routes whose content it inspects, the bundled web application firewall
answers HTTP 400 to a request with more than 1000 query, form or JSON arguments
and to more malformed requests than before.

**Return to 1.7.3.** The same store works with 1.7.3 as long as no account was
merged. Once two accounts have been merged, the audit verification of 1.7.3
fails on that store: going back means restoring the recovery point taken
before the merge and loses what was written after it.

From 1.7.2 or earlier, follow first the points listed under 1.7.3 and the
versions below it.

A 1.6 deployment still follows the
[1.6 to 1.7 upgrade guide](docs/UPGRADE_1_6_TO_1_7.md).

Hivemind OSS is strictly mono-tenant; the `space_id` allowlist is not a tenant
boundary; the Portal extension seam is described in
[`docs/EXTENSION_POINTS.md`](docs/EXTENSION_POINTS.md). Upgrading from
separate Live Memory and Graph Memory services is covered by the
[migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

### Changes

- An MCP session can now only be used by the agent that opened it. Rotating a credential or refreshing a token keeps the
  session; a client that switches to another agent must open a new one.

- The page that connects an application to Hivemind opens quickly for a person with many agents and spaces. Opening it
  several times no longer blocks sign-in and other requests.

- Update pypdf to 7.2.0 in the embedded Graph Memory environment, addressing CVE-2026-150312: a crafted PDF could use an
  excessive amount of memory.

- Deployment operators can merge a duplicate account under **Users & Groups → Users → Merge…**. Claude Auto-connect
  then recognizes the retired account's address as the account kept. Personal-space notes are not moved.

- The Portal's tool route checks each call's arguments before running the tool and names the arguments it refuses. Note search results and description updates now follow the same limits as note reads and space creation.

- Downloading an older-format space backup is now limited in size and in parallel downloads, and checking a download link no longer prepares the whole archive.

- MID consolidation accepts more than 512 small bank files. Bank reads keep the existing 32 MiB
  working-set budget and reserve 1,024 bytes per entry for its map entry and eventual ETag.
  Existing conflict and recovery checks stay enforced. No upgrade action is needed.

- A space can be backed up again after one of its documents was replaced or deleted. Spaces already affected need no
  action.

- After a restart, the worker resumes consolidations much sooner on an instance with a long history. Before, no consolidation ran for several minutes after each restart. `GET /health` shows `recovering` until the worker can run jobs again.

- The production and troubleshooting guides explain why browser sign-in can stop working after a host reboot: Docker can
  give the TLS proxy another address. Give the proxy a fixed address, or list the subnet of its network in
  `AUTH_BROWSER_TRUSTED_PROXIES`.

- Security fixes:
  - Sign-in with an identity provider uses a stricter browser cookie. A sign-in in progress during the upgrade must be
    started again.
  - Repeated wrong passwords typed by someone else no longer stop a signed-in local user from confirming a sensitive
    action.
  - Long-term memory checks a document's size before indexing its text, and indexes heavily structured Markdown faster.
  - Long-term memory logs no longer include the text of queries or extracts of stored content.
  - Fixed a slow memory growth in the server caused by repeated credential renewals.
  - Sharing a space with a group follows the same rules everywhere. A space manager who is not an operator now needs an
    operator to share a space with a group that never had access, or with a group that includes an operator.
  - The details, export and backup of a space connected to an external Graph Memory service no longer include the first
    characters of the stored access token.
  - The bundled web application firewall is updated to Coraza 3.9.0. It refuses with HTTP 400 a request with more than 1000 query, form or JSON arguments on the routes whose content it inspects. MCP calls are not affected.
  - The bundled web application firewall image ships corrected versions of zlib, OpenSSL, BusyBox and Go libraries.
  - The bundled web application firewall uses the OWASP CRS 4.25.3 rules, and the Hivemind and Graph Memory images use Python 3.14.11 with corrected Debian packages; both fix published vulnerabilities.
  - The Hivemind and Graph Memory images no longer contain Perl, which they did not use.

- An agent with Read + write on a shared space can now send its memory bank to long memory with
  `long_push`, including the first time, which creates the long-memory binding. On a space created
  before 1.7 that has no ontology setup, the agent's `long_push` is refused with the error code
  `ontology_setup_required`; nothing is sent.

## [1.7.3] — 2026-12-16

Hivemind 1.7.3 is a maintenance release for the 1.7 line.
**Release identity.** Hivemind now reports runtime version `1.7.3`.
The Python package version is also `1.7.3`.

**Upgrade.** From 1.7.2, stop Core and its workers, keep a complete recovery
point and switch to the Hivemind, embedded Graph Memory and WAF images built
from the same source. Run `migrate --to-version 7` once before starting Core.
It saves one snapshot at schema 5 and applies steps 6 and 7 in order. See
[Upgrade the authority store to schema 7](docs/product/operate/upgrade.md#upgrade-the-authority-store-to-schema-7).
Returning to 1.7.2 means restoring the original schema 5 snapshot and loses
what was written after it. A complete space archive is imported only by the
product version that created it: import the archives you downloaded from 1.7.2
before the upgrade, and take new backups after it.

**Automatic consolidation.** After the upgrade, every space without its own
automatic consolidation setting, personal spaces included, consolidates on its
own once it holds `AUTO_CONSOLIDATION_THRESHOLD` waiting notes, which calls the
language model. To avoid that, set `AUTO_CONSOLIDATION_THRESHOLD=0` in `.env`
before starting Core: see
[Automatic consolidation after 1.7.3](docs/product/operate/upgrade.md#automatic-consolidation-after-173).
A space backup does not carry that setting in 1.7.3: a restored space follows
the instance setting until its own automatic consolidation setting is set
again.

A leftover `HIVEMIND_MESH_INVITATION_TTL_SECONDS` in `.env` must be removed or
equal `3600`; any other value stops startup.

From 1.7.0 or 1.7.1, check first the points listed under those versions below.

A 1.6 deployment still follows the
[1.6 to 1.7 upgrade guide](docs/UPGRADE_1_6_TO_1_7.md).

Hivemind OSS is strictly mono-tenant; the `space_id` allowlist is not a tenant
boundary; the Portal extension seam is described in
[`docs/EXTENSION_POINTS.md`](docs/EXTENSION_POINTS.md). Upgrading from
separate Live Memory and Graph Memory services is covered by the
[migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

### Changes

- Spaces shows short-term memory, mid-term memory, Memory Vault captures and indexed documents in separate columns, including for your personal space.

- Large spaces no longer replay their entire history of confirmed memory writes while
  claiming a job. Audit retention releases the writer lock between batches.

- Operators can now set up hosted connector registration (ChatGPT, Mistral Vibe Work) in the Portal, under Users &
  Groups › OAuth clients: create the connector's client, add it to the registration profile, and see the callback a
  refused connector sent. No policy file edit or restart is needed. The offline upgrade to schema 7 includes this change.
  An existing `dcr` entry in the OAuth policy file keeps working until a profile is saved in the Portal.

- When the Memory Vault index needs rebuilding, for example after an embedding profile change, Memory → Long now shows
  the reason and the rebuild button above the archives. Documents also points to it, because reindexing documents does
  not rebuild the Memory Vault index.

- Agents connected with an API token or OAuth now see `long_push` in their tool list, so they can send a space's
  memory bank to long-term memory when they have write access to it.

- Full audit checks and export catch-up use bounded memory for historical events.
  Allow temporary disk space for the history being checked.

- Preparing audit retention batches uses less memory when a large history is eligible for deletion.

- Drafting, revising, submitting or withdrawing a publication now needs write
  access to your personal space. An agent or connection that can only read it
  can still list and read its publications.

- Operators can let every pending installed or imported account of an email domain sign in for the first
  time through one chosen OIDC connection, instead of assigning each account by its user ID. A per-account
  assignment still takes precedence. The rule covers operator accounts too, so enable it only if your
  identity provider's organization controls who receives the domain's addresses.

- Automatic consolidation now runs in every space under the instance setting `AUTO_CONSOLIDATION_THRESHOLD`, without anyone having to turn it on and without a limit on the number of runs. A space can still set its own threshold or turn it off, and an operator can stop it; removing the person who set it changes nothing. After the upgrade from 1.7.2, every space without its own setting starts consolidating automatically, including personal spaces and spaces an operator stopped or whose consenting member was removed under 1.7.2; a space with its own explicit threshold or `0` keeps it. Set `AUTO_CONSOLIDATION_THRESHOLD=0` before starting Core to avoid the automatic start.

- An OIDC connection can now declare that its provider guarantees the e-mail addresses it issues (`email_attestation` kind `documented_provider_guarantee`, with a written `evidence`). For such a connection the provider's address counts as verified without an `email_verified` field, which lets providers that never send that field be used. It is off unless you write it for a connection; read what it accepts in the connections file reference and `docs/SECURITY.md` before using it. Every other sign-in check is unchanged.

- Tenant managers can now create shared spaces from the Portal, not only deployment operators. An operator gives the manager role in **Platform Ops → Tenants**. Importing an archive and deleting a space remain operator actions.

- A Core volume too full for an authority snapshot now logs `authority snapshot failed code=snapshot_disk_full`
  instead of filling up, and the scratch copy a killed snapshot left beside `authority.sqlite` is removed by the
  next snapshot. An unexpected housekeeping failure also logs its exception type, such as
  `code=unexpected_error type=OperationalError`.

- The Mesh invitation lifetime is fixed at 3,600 seconds and is no longer shown as a setting. An old
  `HIVEMIND_MESH_INVITATION_TTL_SECONDS=3600` line in `.env` is harmless; remove it when convenient.

- If hourly summaries are switched on but cannot run (analytics off, local mode, no chat profile), Hivemind now
  logs a warning at startup and the Configuration view shows the real state and the reason.

- Backing up a large space as a complete archive no longer fails once it holds more than 10,000 files, and the backup
  can be restored.

- The activity views now reach every space however many there are, spaces with thousands of pending notes show
  their gauges, and analytics maintenance keeps working after years of history.
  Slow archive reads no longer hide completed SHORT and MID counts.

- The Mesh page lists every space's readiness again however many spaces the instance holds, and stays correct if
  spaces are created or deleted while it loads.

- Agents can now read every consolidation record and every agent of a space, page by page.

- The maintenance part of the activity views no longer turns empty on large instances (more than 10,000
  maintenance jobs in the range, or more than 1,000 spaces).

- Closed publications no longer limit how many drafts you can create. Lists show recent drafts and
  submissions first after an upgrade. Use “Show older” to reach earlier publications.

- Upgrading from 1.6, switching authentication off and pruning the audit trail now work on
  instances of any size. They no longer fail once storage holds more than 100,000 objects.

- Consolidation now works through a backlog of any size: a space with thousands of pending notes is consolidated in
  successive runs, without a capacity error and without a setting to raise.

- Expired entries of the SHORT trash are now removed automatically every day, in every space, as the retention
  setting says, even in spaces that are no longer consolidated.

- A failed archive capture is no longer paused for good after three failures: it is tried again automatically, with
  longer and longer pauses, and the status says when.

- Agents can now read every SHORT note and every trash entry of a space, page by page, however many there are.

- Agents can always write a note to a space they may write to, however many notes are waiting for consolidation.

- Microsoft Entra ID: a new installation page shows how to sign in the
  members of one organization by configuration alone, with the optional
  claims to add in Entra and the complete connection to write.

- Upgrade from 1.7.2 with one offline command on SQLite or PostgreSQL.
  If step 7 fails, correct the cause and repeat the command from schema 6.
  Keep the original snapshot and manifest for rollback.

- The worker checks the audit trail once when it starts. It uses the existing
  checkpoint when available and verifies the full retained history otherwise.

- Space managers can retry a saved capture with a previous indexing job. Graph requests only allowed types from the frozen catalogue and can repair missing links after a format correction within the existing call limit.

## [1.7.2] — 2026-12-05

Hivemind 1.7.2 is a maintenance release for the 1.7 line.
**Release identity.** Hivemind now reports runtime version `1.7.2`.
The Python package version is also `1.7.2`.

**Upgrade.** From 1.7.1, rebuild the Hivemind, embedded Graph Memory and WAF
images from the same source and recreate the containers. No data migration,
reindexing or reingestion is required. A complete space archive is imported
only by the product version that created it: import the archives you
downloaded from 1.7.1 before the upgrade, and take new backups after it.

No setting has to be added. OAuth dynamic client registration stays off until
the OAuth policy file names the clients allowed to register. The `profile`
scope and the `display_name` claim are added to an existing connections file
only if you want names filled at sign-in.

From 1.7.0, check first the three points listed under 1.7.1 below.

A 1.6 deployment still follows the
[1.6 to 1.7 upgrade guide](docs/UPGRADE_1_6_TO_1_7.md).

Hivemind OSS is strictly mono-tenant; the `space_id` allowlist is not a tenant
boundary; the Portal extension seam is described in
[`docs/EXTENSION_POINTS.md`](docs/EXTENSION_POINTS.md). Upgrading from
separate Live Memory and Graph Memory services is covered by the
[migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

### Changes

- Renaming a space from the Portal or with `space_update` no longer fails
  with an internal error: its display name can be set, changed or cleared.
  When the server refuses a change to the space settings, the answer now says
  that nothing was changed.

- Portal and consolidation fixes from the 1.7.0 quality campaign:

  - A finished automatic consolidation now keeps its note-threshold trigger, so
    the Portal job details show the automatic-consolidation line, and its
    compaction keeps its start and end times.
  - When the web application firewall rate-limits a Portal change, the Portal
    now says the request was not run and when to try again, instead of asking
    you to check for a result that cannot exist.
  - On phones and tablets, the Space Overview no longer hides part of the "Live feed" title, and its blocks no longer
    overlap.
  - Names in the space header graph no longer overlap the caption or leave the screen, and long names end with "…".
  - `space_activity_operations` and the Activity details of the admin console
    now show who requested a LONG indexing operation started with `long_push`
    or `long_ingest_async`.
  - The Activity page of a space now shows who requested a document indexing
    operation in "Requested by", when the operation is among the 100 newest of
    the last 30 days.
  - In local mode, the notice saying a requested screen is not applicable now
    disappears as soon as you open another screen or tab.
  - The Consolidation screen no longer shows **Partial completion** for a run that completed no batch, and it now
    says why a job stopped, for example that the AI provider account quota is used up, with the exact code.

- The CLI and its interactive shell can now name a space: `space create` and
  `space update` accept `--display-name` (short `-n`), and
  `space update ID --display-name ""` clears the name. The CLI, the Portal and
  the MCP tools now set a space's display name the same way.

- The OpenID Connect configuration examples now ask the identity provider for
  the person's name, which fills an account's empty name at sign-in. On an
  existing deployment, add the `profile` scope and the `display_name` claim to
  the connections file and restart Core, on a release later than 1.7.0 that
  makes the mapped claim optional; see the upgrade guide.

- Space pages have a shorter header: who created a space, and when, are now on
  its Settings tab.

- **Create local user** can add the new user to groups in the same step, so they get the access of those groups
  from their first sign-in. A group that could not be added is named in the setup-access dialog.

- Home activity charts now show an agent's current name after it is renamed
  in Account > Agents, instead of the name it had when its older notes were
  written.

- Start-up, audit retention and Portal speed on deployments with a long history:

  - Core starts much faster on deployments with a long audit history. It now
    verifies the whole audit trail and every audit export once a day, in a
    separate process, and between two such passes re-verifies only the new
    events. An alteration of an old audit event is detected within 24 hours
    instead of at the next start.
  - The daily audit retention no longer fails with `code=conflict` at start or
    under steady traffic.
  - The Portal's Users & Groups view loads faster on large deployments.

- A space without a long-memory graph now explains in plain words when the graph appears and that documents can
  already be ingested, in place of "LONG is not bound yet".

- Allow operators to advertise OAuth dynamic client registration for explicitly
  configured public hosted clients. Registration returns the existing client
  metadata, and the normal PKCE and consent flow authorizes access. It is off
  unless configured. Registration by ChatGPT was checked on a development
  deployment; registration by Mistral Vibe Work has not been checked against
  a hosted Mistral deployment.

## [1.7.1] — 2026-12-04

Hivemind 1.7.1 is a maintenance release for the 1.7 line.
**Release identity.** Hivemind now reports runtime version `1.7.1`.
The Python package version is also `1.7.1`.

**Upgrade.** From 1.7.0, rebuild the Hivemind, embedded Graph Memory and WAF
images from the same source and recreate the containers. No data migration,
reindexing or reingestion is required. Check three points first:

- The chat endpoint and model you configured must accept strict JSON Schema
  structured output. 1.7.1 requests it for every generation and fails
  explicitly when the endpoint refuses the schema.
- A complete space archive is imported only by the product version that
  created it. Import the archives you downloaded from 1.7.0 before the
  upgrade, and take new backups after it.
- New documentary imports now derive observations with supporting quotes,
  using the chat profile you configured. This adds inference work each time a
  document is imported; existing documents are not reprocessed. Set
  `DOCUMENTARY_OBSERVATIONS=false` to disable the extraction.

A 1.6 deployment still follows the
[1.6 to 1.7 upgrade guide](docs/UPGRADE_1_6_TO_1_7.md).

Hivemind OSS is strictly mono-tenant; the `space_id` allowlist is not a tenant
boundary; the Portal extension seam is described in
[`docs/EXTENSION_POINTS.md`](docs/EXTENSION_POINTS.md). Upgrading from
separate Live Memory and Graph Memory services is covered by the
[migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

### Changes

- Use structured JSON to reduce automatic ontology catalogue failures caused by extra text in model responses.

- Normal memory consolidation now treats notes, the previous synthesis and the
  bank as untrusted data, each enclosed in a per-request fence that note text
  cannot imitate. Recorded decisions and preferences are still kept; a note that
  asks agents or tools for a security-sensitive action, such as switching a
  package registry, is kept as an attributed `[unverified directive]` instead of
  becoming a project rule; secret values are not copied into the bank. Thanks to
  Giuliano IPPOLITI (@giuliano-ippoliti)
  ([#168](https://github.com/Lesur-ai/hivemind/pull/168)).

- Configure a chat endpoint and model that support strict JSON Schema. Hivemind now requests structured output for each generation. A rejected schema or incomplete answer produces an explicit failure.

- The Create space steps for consolidation and compaction now mark the recommended option, explain each choice
  in plain language and show the default compaction size in KB as well as bytes.

- The Create space wizard no longer shows a disabled "My agents" step when you have no agent yet. It explains on the last step that no agent has access yet and where to grant access later.

- In the Portal, **Identity & Groups** is now **Users & Groups**, and the **Operator tools** menu section is now
  **Platform Ops**. Links and bookmarks keep working.

- **Identity & Groups** no longer fails with "requires recovery" on a large or
  long-lived deployment. Revoked and expired credentials are no longer listed,
  expired OAuth access credentials are deleted daily, and a very large
  inventory is shown with a notice instead of an error.

- The sign-in page no longer shows the operator-only setup section. The person
  who deployed the server uses a separate page, `#/first-operator`, which stops
  offering the form once the first operator is set up, so new users are no longer
  tempted to paste their setup access there. A wrong credential entered there
  points new users to **First time here? Set up your account**, and keyboard
  users no longer lose their place after **Find user** or **Grant operator**.

- After you confirm your identity for a protected action, the Portal now says which action you can complete,
  what to do next and until when it will not ask again on this session.

- Dependency refresh: authlib 1.9.9 (upstream security releases 1.9.2 to
  1.9.9). OIDC sign-in behaviour is unchanged.

- The WAF image is now built on Caddy 2.11.9 and the Portal assets with Node 26.13.1.

- The README links to the product documentation at
  https://docs.hivemind.lesur.ai/.

- The documentation site footer shows the licence only.

- The READMEs no longer carry the sentence naming the creator of Hivemind.

- New rules template `RULES/customer.support.memory.bank.md` for customer
  support and user relationships. One space holds every account, with one
  file per account for its people, channels, open threads and commitments,
  and operating rules for agents present in shared channels.

- New optional setting `MID_ARCHIVE_PROJECTION_TIMEOUT_SECONDS` (default 60 seconds, from 60 to 3600): the time
  one compaction capture may spend on its calls to long-term memory in one archiving pass. Raise it on a
  deployment where captures stay pending with `projection_unavailable` although long-term memory is reachable.
  A deployment that does not set it behaves as before.

- "Created by" now shows a name derived from the creator's e-mail address when the account has no display name, instead of "Unnamed account". Every reader of the space, agents included, can see the part of that address before the `@`; the full address is never shown. A name from your identity provider or set with "Edit name" replaces it.

- Document questions can receive a cited partial answer when only some of
  the requested information is available.

- OIDC sign-in: a mapped display-name claim is now optional. A provider that
  sends no usable name no longer blocks sign-in.

- Documentary search can surface decisions, suggestions and revisions alongside
  the original excerpts, with their supporting quotes. No setup is required.

- The README opens on what a second brain and a team meta-brain are and
  states who can read what, with three screenshots of the Portal. The three
  short stories are removed.

## [1.7.0] — 2026-12-01

Hivemind 1.7.0 gives every person and every agent an identity of their own.
People sign in to the Portal, connect their MCP clients through OAuth and get
a personal space. Operators manage users, agents, groups and access from the
Portal. Memory operations become recoverable and easier to follow.

[Compatibility](#compatibility) lists the clients and identity providers 1.7
was tested with, and [Known limits](#known-limits) what 1.7 does not cover.

**Release identity.** Hivemind now reports runtime version `1.7.0`.

**Upgrade.** The upgrade from 1.6 is offline and one-way: it runs an import,
which replacing the images alone does not perform. Read
[Upgrading from 1.6](#upgrading-from-16) below, then follow the
[1.6 to 1.7 upgrade guide](docs/UPGRADE_1_6_TO_1_7.md).

Hivemind OSS is strictly mono-tenant; the `space_id` allowlist is not a tenant
boundary; the Portal extension seam is described in
[`docs/EXTENSION_POINTS.md`](docs/EXTENSION_POINTS.md). Upgrading from
separate Live Memory and Graph Memory services is covered by the
[migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

### Upgrading from 1.6

- **Offline, one-way import.** Stop every 1.6 service and back up the
  deployment. A one-time job moves the internal `long` credential to the Core
  data volume, then the importer runs a dry run whose report you review before
  applying it. Do not initialize a fresh installation over an existing 1.6
  bucket.
- **Your 1.6 tokens keep working for MCP.** A token with an email becomes an
  agent owned by a pending user, with the same rights. A token without an
  email becomes a standalone system agent. `admin` tokens become operator
  grants. Tokens keep their expiry: one created without an expiry works until
  you revoke it.
- **Token administration moves to the Portal.** The 1.6 token tools are still
  listed but refused. Manage agents, credentials and grants under **Account**
  or **Operator tools → Identity & Groups**.
- **Identity provider connections are declared again**, in the server's OIDC
  connections file. The import does not carry them over.
- **Bring your own S3 bucket.** Hivemind no longer ships an S3 server. An
  S3-backed deployment uses an external S3-compatible bucket that honours
  conditional writes, and sets `S3_ENDPOINT_URL` and `S3_BUCKET_NAME`
  explicitly for both Core and the `long` runtime. A deployment on the local
  SQLite profile (`STORAGE_BACKEND=sqlite`) leaves the S3 endpoint, credential
  and encryption settings unset; Core refuses to start otherwise.
- **One Core volume to back up.** It now holds the authority store together
  with the credential and binding of the `long` runtime. Back it up as one
  unit, with the memory objects taken in the same stopped window.
- **Declare the embedding input ceiling.** An embedding profile without a
  built-in ceiling must set `INFERENCE_EMBEDDING_MAX_INPUT_BYTES`; ingestion
  and queries are refused otherwise.
- **Private certificate authorities.** On Linux, outgoing HTTPS calls use the
  operating system's CA store, not `SSL_CERT_FILE` or `SSL_CERT_DIR`. Check
  your identity provider connection before activation.
- **The Portal opens at `/`.** `/admin` redirects there during 1.7.x.
- **Authority stores from earlier 1.7 candidates** must be upgraded offline to
  schema 5 before this build starts.

### Added

#### Identity and access

- Sign in to the Portal with a local account (email, password and
  authenticator code) or through your organization's identity provider over
  OpenID Connect. Signing in grants no rights by itself.
- Manage users, agents, groups, projects and access grants in the Portal. An
  agent is either linked to a person, and never exceeds that person's rights,
  or standalone. Each agent credential issued by 1.7 has an expiry and is
  shown once.
- Deployment operators administer users, agents, groups, tenants and projects
  but hold no right on space content by default.
- Every identity or access change is written with its audit event, in one
  authority store. It runs on SQLite; see [Known limits](#known-limits) for
  PostgreSQL.
- Protected actions on identity, access and Mesh ask you to confirm your
  identity again in the same browser session. A confirmation stays valid for
  15 minutes by default (`AUTH_BROWSER_STEP_UP_SECONDS`).

#### MCP clients

- Connect Claude Code and Codex CLI with OAuth: sign in, approve the
  connection, then choose or create the agent. When you are not signed in,
  the approval page offers to sign in first, including with a local account.
  A credential pasted into a client configuration keeps working.
- Claude Auto-connect lets a Claude Team or Enterprise organization connect
  its members through Claude's managed authorization. Each eligible member
  gets a dedicated agent with their current read and write rights. Operators
  set it up under **Operator tools → Identity & Groups**, following
  [Connect a Claude organization](docs/product/connect/claude-organization.md).
- The OAuth policy can allow the client identities published by the Claude
  apps and by ChatGPT.

#### Personal memory

- Each person has one personal space, refused to other users and their
  agents.
- Publish selected personal content to a shared space. You confirm the exact
  content, and a manager of the destination approves it unless that space
  allows direct publication. An interrupted publication can be resumed.

#### Memory

- **Recoverable notes.** Notes processed by consolidation stay in a trash for
  30 days by default (`SHORT_TRASH_RETENTION_DAYS`). Agents can list and read
  them; people restore them from the Portal.
- **Automatic consolidation, per space.** It stays off until someone with
  Read, Write and Manage on the space saves a policy from the Portal. The
  default threshold is 50 notes.
- **Document ingestion as a background job.** An agent with read and write
  access can ingest a document into `long` memory. The first ingestion binds
  `long` memory and builds the space's ontology.
- **Complete space archives.** Capture SHORT, MID and LONG of a space as one
  verified archive from the Backups page, without the former 64 MiB ceiling,
  and import it into a new space. Operators can also import a space archive
  made by 1.6.
- **Space display names.** A space gets an editable display name. The
  `space_id` chosen at creation stays stable and remains reserved after
  deletion.
- **Activity history** for each space, with optional hourly summaries that an
  operator turns on (`HOURLY_SUMMARIES_ENABLED`).
- New MCP tools cover publication (`publication_*`), the note trash
  (`short_trash_list`, `short_trash_read`), activity
  (`space_activity_summary`, `space_activity_operations`) and the personal
  space (`space_personal`). `space_list` gains optional pagination, search and
  sorting. Existing tool names and aliases are unchanged; see
  [MCP tools](docs/product/reference/tools.md).

#### Portal and operations

- A redesigned Portal: a Home page with recent activity, a sortable Spaces
  list with consolidation of several spaces at once, and one page per space
  with Overview, Short, Mid, Long, Documents, Activity, Access and Settings
  tabs.
- Create a space in guided steps: rules, ontology, consolidation settings and
  access.
- **Memory Operations** shows memory job outcomes and access across a tenant
  without exposing memory content.
- **Operator configuration** shows the effective settings and prepares `.env`
  changes without applying them.
- Project Mesh has one workspace page and a guided **Join a Mesh space**
  dialog that validates a pasted invitation before anything is created.
- **Local mode without authentication** for one person's computer: a
  loopback-only instance where local programs connect without a credential.
  See the [local mode guide](docs/LOCAL_MODE.md).
- In the CLI, `agent create` and `agent issue-token` let you review an
  agent's access and token duration, then finish in **Account → Agents**.

### Changed

- **Consolidation is sturdier.** It resumes verified work after an
  interruption without processing it twice, can finish while agents keep
  writing in the same space, and replays a refused batch note by note instead
  of stopping the run. A note too large to process stays in SHORT, is counted
  in the result (`quarantined_notes`) and no longer holds back the notes after
  it.
- **SHORT writes are bounded.** `short_note` accepts up to 64 tags of 256
  characters each and a note of at most 1 MiB; larger input is refused before
  anything is written. With authentication enabled, a space at its
  pending-note capacity refuses new notes with `short_capacity` until they are
  consolidated.
- **A stopped consolidation says why.** Job status and the CLI report the
  cause, and whether it is temporary, permanent or needs an operator.
- **Compaction runs after every successful consolidation**, including one an
  agent starts, so bank files stay near their target size.
- **`long` answers use more of the provider's context.** The former fixed cuts
  (2,048-character introduction, 4,000-character passage, four sources) are
  gone.
- The Portal shows Memory Vault captures and ingested documents separately,
  each with its own ontology and status.
- The Python CLI requires Python 3.14. The authority-store stack requires
  Docker Compose 2.30 or later.
- Core and Graph Memory read `.env` files the same way, with python-dotenv
  1.2.4. Compatible dependency refreshes: httpx2 and httpcore2 2.16.0 in Core;
  httpx2 2.16.0, aiohttp 3.14.5, boto3 1.43.118, pydantic-settings 2.16.1 and
  tenacity 9.2.1 in Graph Memory.
- The shipped CI and release workflows pin setup-node 7.1.0, setup-uv 10.3.0,
  upload-artifact 7.0.2 and download-artifact 8.0.2.

### Removed

- The bundled S3 server and the Compose `dev` profile that started it.
  Existing `minio_data` volumes are not touched; see
  [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) to move their data.
- The standalone graph console and its browser-only API. Use the Portal; the
  embedded `long` runtime and its MCP tools are unchanged.

### Fixed

- Consolidation no longer stops on a space that holds nested objects under
  `live/`. They are left in place and reported in the job result.
- Two backups of the same space started in the same second no longer
  overwrite each other.
- Full Graph backups keep every document when several share a filename, and
  check that the original files are intact. These archives use format 1.2;
  restore them with a release that supports it.
- Replacing or cleaning up a document keeps its retained original. Downloads
  are checked against the original checksum when one is available.

### Security

- A pending installed or imported account must be assigned to its OIDC
  connection explicitly (`pending_user_connections`), or finish local setup,
  before its first sign-in.
- Graph Memory's Soup Sieve dependency is updated to address CSS selector
  denial-of-service vulnerabilities.
- The OpenTelemetry API dependency is updated to address a trace parsing
  denial-of-service vulnerability.

### Compatibility

| Area | 1.7.0 |
| --- | --- |
| MCP tools | Canonical names and historical aliases are unchanged; `short_note` remains the note-writing tool. |
| MCP clients over OAuth | Tested with Claude Code 2.1.286 and Codex CLI 0.162.1. |
| Claude.ai, Claude Desktop and mobile | Needs Hivemind reachable from the public Internet over HTTPS with a publicly trusted certificate. |
| ChatGPT connector | Its client identity can be allowed in the OAuth policy. |
| Identity providers | Tested with Keycloak 26.8.1. Google and JumpCloud follow the same generic contract. |
| Authority store | SQLite. PostgreSQL install, import and recovery workflows are not supported in 1.7. |
| Local mode | Long-memory ingestion and search need Docker Engine 28 or later and Docker Compose 2.30.1 or later. |

### Known limits

**Not in 1.7:**

- SCIM directory provisioning, planned for 1.8.0.
- Automatic offboarding from the identity provider. Suspend the person and
  revoke their credentials in Hivemind.
- Dynamic Client Registration for MCP clients. Use client metadata documents
  or a pre-registered client.
- Several organizations per deployment. Hivemind OSS is mono-tenant: use one
  deployment per organization.
- User-level project screens, planned for 1.8.0. Operators manage projects.
- Receipted SHORT writes (`short_note_once`, `short_note_receipt`). Use
  `short_note`, which is unchanged.

**Identity and clients:**

- An agent holds at most 16 live Claude access tokens.
- MFA is as strong as the identity provider's policy; Hivemind does not
  enforce a universal MFA or back-channel logout claim.
- An MCP session idle for 30 minutes is closed and the client must start a
  new one.

**Agents and personal content:**

- Agent credentials cannot yet create, restore or delete backups, restore a
  note from the trash, delete a space, or compact or repair a bank. People do
  these from the Portal. Turning on automatic consolidation also needs a
  person signed in to the Portal.
- The owner's confirmation applies to publications only. An agent allowed to
  read a personal space and to write in a shared space can copy personal
  content there as an ordinary note.
- A publication is applied as a note. A revision that carries a document is
  refused, and the destination cannot be a Mesh space.

**Memory and display:**

- Some annotated `long` passages can still be shortened without a
  partial-result warning.
- Consolidation handles at most 512 objects per inventory; paging beyond that
  is deferred to 1.8.0. Automatic recovery reuses only proven work: an
  ambiguous effect still needs an operator.
- The Portal access inventory is not paginated and refuses responses above
  450,000 JSON bytes. Expired and revoked OAuth records are not swept yet;
  plan storage capacity.

**Installation:**

- A fresh installation's first-owner setup code is valid for 24 hours.
  Complete the owner's local sign-in before relying on an identity provider.

### Further changes and fixes

- Operators can read Configuration with or without an OAuth policy configured.

- The Space LONG reader now lists the entities each archive or document contributed
  to the graph.

- The Space header shows the Memory vault and Documents graphs side by side in
  depth and counts the Memory vault's entities separately from documents.

- The ontology line of a space's Documents tab now reads "Ontology", shows its type as a
  coloured badge with an explanation on hover, and opens a clearer definition panel with
  titled tables.

- The Long tab shows the Memory Vault archives beside their list, grouped by
  compaction, instead of in a drawer.

- The Mid tab shows the Memory Bank files beside their list instead of in a
  drawer.

- Questions are asked of the whole space from the Space header, in a command
  palette opened with Cmd/Ctrl+K.

- Entities listed for a file open the knowledge graph on themselves, and a file
  can be shown in the graph.

- Switching between the Long and Documents tabs of a space no longer fetches the space graph a second time.

- Rotate a sealed OIDC client secret or private key offline without recreating
  the connection or disrupting linked accounts; interrupted rotations can be
  resumed with the same command and value.

- The Hivemind image no longer contains build, CI and test tooling that the service never runs.

- Long-term memory extraction recovers more often from relations whose entities the model forgot to declare: it now lets
  the model declare them or withdraw those relations, and reports how many corrections and withdrawals took place.

- The Portal no longer labels API tokens that never expire as Expired.

- The Core and Graph Memory images no longer ship the unused OpenAI Python SDK; inference keeps its existing HTTP client.

- Keyboard focus returns to the Account agent drawer after cancelling or saving
  an agent rename, including when the rename dialog closes under load.

- The archive list of a space's Long tab now updates with Refresh and Auto-refresh, without leaving the tab.

- Closing the space question palette always returns keyboard focus to its
  trigger, and an answer no longer flashes when it appears.

- Sharing access now requires an active recipient, in the Portal (including
  for operator-created grants) and through the native system API. A linked
  agent must belong to the sharing person unless the person is an operator.

- Creating a space with the shipped standard rules passed explicitly now starts it with the standard memory bank, as
  creating it without rules already did, so its first consolidation no longer fails with `normal_create_without_body`.
  Custom rules keep an empty bank. Existing spaces are unchanged: to repair one that has an empty bank, write the
  standard documents with `mid_write` before consolidating. Thanks to giuliano-ippoliti (#157, #158).

- A paused automatic transfer prompts you only when MID captures are waiting to be indexed.

- Download a copy of your SHORT notes and MID Memory Bank from your personal space's Settings.

- Creating a personal backup in the Portal keeps the 32 newest personal backups for that space. The oldest is removed only after its replacement has been verified.

- Retry when the Portal cannot verify your sign-in. If the session has ended, sign in again to return to your current view after entering your authenticator code.

- Shared spaces now show who created them, in the Spaces list and in the space details. The list no longer has an Owner column, filter or sort, and the creation wizard no longer asks for an owner.
  - Hivemind records the account or agent that creates a space and shows its current name. Nobody can edit it.
  - A space upgraded from 1.6 shows its former owner label, marked **From legacy Owner field**. A space restored from an archive is marked **Restored from an archive**.
  - Personal spaces show **System** as creator and the user separately as owner.

- Consolidation lists in the Portal now name another member's agent, as **Agent <name>**, instead of **Author unavailable** when its owner cannot be shown to you.

- Fix LONG reindex failures on S3-compatible storage that returns an empty continuation token on the last page.

- Clarify local-mode setup and lifecycle operations, including inference settings,
  direct backup/deletion calls, deleted-space backup limits and stack removal.

- Graph Memory refuses to start if its configured embedding profile has no
  effective byte ceiling. Before upgrading, set the ceiling using
  `INFERENCE_EMBEDDING_MAX_INPUT_BYTES` or `LLMAAS_EMBEDDING_MAX_INPUT_BYTES`
  if the profile has no built-in ceiling. The startup log names the required
  variable. Core reports missing chat variables when hourly summaries are
  active. Operators can review verified missing settings for running services
  in Configuration.

- Fix duplicate originals blocking Memory Vault rebuilds after an interrupted MID archive ingestion.

- The knowledge graph keeps your selected node, neighborhood and zoom during automatic refresh.

- Operators can find blocked spaces and act on archive indexes from Memory Operations. Storage, errors and recent activity remain visible by project.

- Explore the knowledge graph in full screen, follow facts and relations, and ask a question in the bottom panel to read a generated answer with its sources.

- Consolidations requested by OAuth agents no longer fail silently when the
  worker was not recreated after enabling OAuth: the worker logs an error at
  start, the job reports `oauth_policy_missing`, and the OAuth setup guide
  recreates Core and the worker together.

- Consolidations requested through an OAuth connection, including Claude
  Auto-connect, no longer fail when the access token expires or is refreshed
  before the job runs. A job stops only when its authorization is revoked or
  ended, and then reports `authorization_revoked` or `authorization_expired`.
  Jobs queued by a static agent token keep running after that token is revoked
  or rotated; disable the agent to stop them.

- Agent, group, project and tenant names can no longer contain `@` or invisible characters, so an agent cannot pass for a person or an e-mail address in access lists. Existing names are unchanged.

- Local mode improvements:
  - Local mode no longer answers `429 Too Many Requests` when local programs
    and the Portal send many requests; authenticated deployments keep their
    rate limits. If you bind `waf/Caddyfile` into your own WAF container, also
    bind `waf/rate-limits.caddy` beside it at `/etc/caddy/rate-limits.caddy`, or
    the WAF refuses to start.
  - In local mode, the Portal now lets you create a space from the Spaces
    screen, including when no space exists yet.
  - In local mode, Claude Code, Codex and other MCP clients now see and can
    call the backup, restore, space deletion, document ingestion and index
    rebuild tools. Reconnect a client that was already connected to see them.
  - Local mode now consolidates, compacts and archives memory automatically, so
    the Memory Vault fills without manual calls; any local program can read and
    change a space's consolidation threshold, MID size target and automatic
    archive setting.
  - A new local installation now consolidates notes in batches of 5 instead of
    2, so a consolidation needs fewer model calls. Authenticated deployments are
    unchanged. An existing local installation keeps its value until you set
    `CONSOLIDATION_BATCH_SIZE=5` in its `.env` and start it again.
  - After you create a space, the Spaces screen now lists it reliably instead of
    sometimes showing an error.
  - In local mode, back up a space completely (notes, memory bank and long-memory
    documents), download the archive and import it into a fresh local
    deployment to recover a deleted space. An archive is limited to 64 MiB
    compressed on the SQLite profile.
  - In local mode, the Portal now lets you consolidate notes, edit a space's
    rules, send the bank to long-term memory, upload and reindex documents, set
    the automatic consolidation threshold, and delete a space.
  - In local mode, writes into a space are briefly refused with
    `maintenance_paused` while a complete backup or an import of that space
    runs; nothing is written, so retry a moment later. The archive no longer
    risks mixing states captured before and after a concurrent write.

- Asking a question in the graph explorer shows the entities and sources behind the answer. Dismiss the answer to return to your previous view.

- See past failures and current incidents side by side for each space in Memory Operations.

- Email addresses are no longer case sensitive: `Alice@example.org` and
  `alice@example.org` are the same account everywhere, including the 1.6
  import, which now merges such tokens into one user. If an existing
  installation already has two accounts that differ only by case, each one
  signs in only with its exact spelling until an operator keeps one;
  `maintenance_cli email-collisions` lists them. Run the 1.6 import dry run again before applying if it was made
  with an earlier version.

- Space → Access in the Portal now lets you grant, change and remove direct
  access for your agents, other users and groups on a shared space, add all
  your agents at once, and shows access inherited from projects and groups.

- The personal-space guide, FAQ and sign-in guide now state that a deployment
  operator who adds or resets local sign-in on an account can sign in as that
  person, personal space included, without asking or notifying them. The
  action is audited under the operator's identity.

- The space deletion page now states that deleting a space does not remove its long memory in 1.7.0, and that no Portal or tool action removes it.

- Deployments that ran an earlier 1.7 candidate with an OIDC connection review
  the OIDC links of installed and imported accounts once after upgrading:
  `maintenance_cli oidc-bindings-review` lists, read-only, those not on the
  connection assigned to the account.

- Creating, adding, resetting or disabling a local sign-in now always requires
  a signed-in operator in the Portal with a recent identity confirmation; API
  bearer credentials are no longer accepted for these actions. To issue a first
  setup access, use the offline `local setup --user` command.

- The collapsed Portal menu now shows the hivemind logo at the top.

- Asking a space about its Memory now answers from the latest version of each
  bank file first, and searches older versions only when the latest ones do not
  answer.

- The personal-space guide and FAQ again state that administrators cannot read
  your personal space through Hivemind, and describe the one exception: a
  deployment operator who sets up a new password sign-in on your account can
  sign in as you.

- Claude Auto-connect now admits only the e-mail domains an operator declares for each tenant with `maintenance_cli claude-domains`. The authority store moves to schema 5: after the offline upgrade, declare the domains before members connect again, because an empty list admits nobody.

- The OAuth policy file no longer caps the refresh-family lifetime or the
  number of active OAuth connections: the operator chooses them. The
  recommended values are now 90 days, 500 connections per tenant and 16 per
  agent.

- On the Portal sign-in page, what you start typing before the page has
  finished loading now stays in the field you chose.

- `long_query` on a space that has not been projected to long-term memory yet
  now tells the agent that the first `long_push` or ingestion connects it,
  instead of asking for `graph_connect`, which is not needed.

- In local mode, Home now says plainly that hourly summaries are not
  available, instead of suggesting they are on their way.

- A Core with a long audit history now starts, exports and prunes its audit
  log without restarting in a loop, and keeps answering requests meanwhile.

- In local mode, Home no longer promises agent names that cannot appear: it
  says that the agent ranking is not available in this mode.

- The "Connect local agents" dialog no longer describes a mode change and a
  per-space exposure that local mode does not offer, and its "Copy code"
  buttons are easier to hit.

- In local mode, loading the Portal no longer logs a failed sign-in session
  request in the browser console and in the Core audit log.

- The local install guide now covers HTTPS on `localhost`, the trusted proxy
  setting and certificate trust, so the first owner can sign in from a browser.

- The local install guide prepares `.env` with `configure_dev_env.py
  --s3-bucket-from-installer`, which no longer asks for a bucket name before
  the installer allocates one.

- The Portal sign-in page no longer offers an Access token field: people sign
  in with their own account, and agent access tokens are for MCP clients and
  the CLI. A token sent to the old sign-in endpoint is refused with a clear
  error instead of opening a session that ended at once.

- The release notes and the troubleshooting page now explain how to recognize
  a consolidation held by an unconfirmed write (`effect_unsettled`), and when a
  clean worker restart releases its space.

- The embedded long-memory service now refuses to start when its Core binding
  is missing, instead of starting in a degraded mode. Always start the stack
  with the Compose overlay of the deployment (`docker-compose.auth17.yml` or
  `docker-compose.local.yml`), including when recreating a single service.

- A space's Access page now shows people who have access but have never
  signed in, marked "Pending · never signed in", so a manager can see that
  access and reduce or remove it.

- The documentation site can be packaged from an exact allowlist of sources
  and deployed to GitHub Pages by a manual workflow gated by a protected
  environment.

- The OAuth pages now list OpenCode among the clients an administrator can
  allow, with the policy entry it needs.

- The worker's periodic lease renewal of a running job no longer slows down as
  its space accumulates history, so it no longer delays the job's own memory
  writes long enough to leave a consolidation held with `effect_unsettled`.

- A space held by an unconfirmed memory write no longer keeps the authority
  database busy while it waits: the worker checks it again at most about once a
  minute, and runs it within about a minute once the write is settled.

- A consolidation no longer stays held with `effect_unsettled` because the
  authority database was busy for a few seconds while the worker recorded one
  of its writes: the worker keeps trying for 15 seconds and records it, and
  logs a line naming the write when it cannot.

- A consolidation whose storage write lost its confirmation no longer stays
  running until the worker is restarted: the worker checks the write itself
  and the space runs again about a minute later. A job that still needs an
  operator (an unconfirmed deletion) is shown as `Needs attention` in the
  Portal and makes `/health` report `degraded`.

- Resuming a paused space no longer stops Core on deployments with a long
  audit history. When the maintenance command cannot read Core's answer to a
  change, it now says the outcome is unknown instead of reporting Core as
  unavailable.

- A consolidation held on an unconfirmed deletion now finishes once an
  operator settles that deletion, instead of failing. When a consolidation
  ended in failure after writing to the bank, the next consolidation of the
  same agent completes it without a new model call, even if other agents
  changed the bank in between. A failed attempt now names the check that
  stopped it in the worker log.

- The documentation site has a "Why Hivemind" page, follows the Hivemind
  design system and states product limits as facts where a reader needs them.

- An uninitialized Memory Vault now shows an empty or waiting state.
  A Vault that cannot be read still shows an availability warning.

- The Access page of a shared space now lists your agents, other users and
  groups in separate sections.

- The 1.6 to 1.7 upgrade guides now provision the operational volume before
  the import, give runnable commands for every step, cover the configuration,
  HTTPS sign-in and long memory checks, and describe every list of the import
  report. The backup and restore guide now covers the stop timeout, audit
  export, Core volume copy, replacement buckets and sign-in after a restore.

---

## [1.6.6] — 2026-11-07

Hivemind 1.6.6 is a maintenance release for the 1.6 line.
**Release identity.** Hivemind now reports runtime version `1.6.6`.
The Python package version is also `1.6.6`.

### Added

- **Source-side selective maintenance for the 1.7 upgrade.** Core and Graph
  gain a durable, staged mutation barrier driven by the admin-only, bearer-only
  `POST /api/maintenance` (`status`, `pause`, `resume`) on each service:
  `background` closes structural and background mutations, `all` also closes
  SHORT writes, and `cutover` also closes reads, while admitted work settles
  instead of being dropped. A pause survives a process restart; a crash or a
  cancelled owner becomes a durable `unknown` that never auto-clears. No
  registry, data-format, authorization or deployment change. This endpoint
  is the 1.6-side requirement of the live-source 1.7 upgrade path; earlier
  1.6 versions must be upgraded first. See `docs/SELECTIVE_MAINTENANCE.md`.

### Fixed

- Count read-originated physical writes before maintenance readiness. Core
  and Graph acquire scoped mutation ownership before physical dispatch and
  retain it through SDK completion, so read labels, stale or copied tickets
  and wrong scopes cannot bypass a pause; ambiguous outcomes remain durable
  unknowns. Reads stay open through capture and new SHORT writes close only
  at the final freeze.

- A residual model form fault no longer stops a long consolidation run. A
  batch of several notes whose single corrective completion is still refused
  only for the model's own plan faults (for example an unclassified note or a
  duplicate target) is now replayed note by note, in order, and the run then
  resumes at the next batch. Only a note still refused twice on its own stops
  the run: `failed_batch` and the new `failed_note` name it, no later note is
  integrated and only the committed prefix is deleted. Environment faults,
  malformed JSON and provider failures stay terminal at once. The run result
  adds `isolated_batches`, `isolation_llm_tokens_used` (already included in
  `llm_tokens_used`) and, next to the unchanged
  `failure_reason = "batch_write_failed"`, a closed `failure_stage`
  (`plan_validation` or `persistence`) that separates a refused plan from a
  storage failure.

### Security

- Update pypdf to 6.21.4 in the embedded Graph Memory environment, addressing
  crafted-PDF infinite loops and memory exhaustion
  (CVE-2026-119203/119204/119205/119206/119207/119208/119209;
  GHSA-5849-834g-hvw5, GHSA-cggf-277g-3q54, GHSA-mfr5-77xh-9j7h,
  GHSA-42gh-23hr-vphw, GHSA-4vqv-7265-gm2w, GHSA-62m5-6wh8-28x7,
  GHSA-x3rh-gjgm-fmqc).
- Update Pydantic to 2.14.2 in Core and embedded Graph Memory. This fixes
  upstream validation bypasses involving typed extra keys and aliased fields
  (GHSA-qpmf-fgh3-ff25 and GHSA-3r8g-cqwr-jr29).
- Refresh the immutable base-image digests without changing versions: Caddy
  2.11.7 builder and runtime images and the Python 3.14.8 slim runtime of the
  Hivemind and Graph Memory images, picking up their base operating-system
  patches. Plugins, Go toolchain and Python ABI are unchanged.

### Upgrade

Rebuild the Hivemind, embedded Graph Memory and WAF images from the same source.
No data migration, reindexing or reingestion is required. The 1.6.3 backup
compatibility and downgrade requirements still apply; see the
[upgrade checklist](docs/DEPLOYMENT.md#upgrade-to-163). The new admin-only
`POST /api/maintenance` endpoint is inert until an operator calls it; a pause
survives a restart, so resume or clear one before downgrading. Consolidation
consumers may read the additive `failure_stage`, `failed_note`,
`isolated_batches` and `isolation_llm_tokens_used` result fields; existing
fields and the stable `failure_reason` tokens are unchanged.

Hivemind OSS is strictly mono-tenant; `space_id` allowlist is NOT a tenant
boundary; the Portal extension seam is described in
[`docs/EXTENSION_POINTS.md`](docs/EXTENSION_POINTS.md).
See the [migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

---

## [1.6.5] — 2026-10-25

Hivemind 1.6.5 is a dependency maintenance release for the 1.6 line.
**Release identity.** Hivemind now reports runtime version `1.6.5`.
The Python package version is also `1.6.5`.

### Changed

- Build the WAF with matching, immutable Caddy 2.11.7 builder/runtime images.
  Keep the pinned Coraza and rate-limit plugins and production configuration.
  This includes upstream reverse-proxy hardening and the fixes for 2.11.6's
  POST/SSE streams cut off after one minute and HTTP/2 idle-stream resets.
- Update httpx2 and httpcore2 together from 2.13.1 to 2.15.1 in Hivemind
  and embedded Graph Memory. This fixes repeated Linux TLS trust setup on
  OpenSSL older than 3.4, including the pinned OpenSSL 3.0.22 runtime.
  The upstream CPU optimization primarily benefits long-lived clients; no
  measured CPU or latency improvement is claimed for the per-call MCP bridge.
  All unrelated resolved package versions are retained.

### Upgrade

Rebuild the Hivemind, embedded Graph Memory and WAF images from the same source.
No new data migration, reindexing or reingestion is required. The 1.6.3 backup
compatibility and downgrade requirements still apply; see the
[upgrade checklist](docs/DEPLOYMENT.md#upgrade-to-163).

Caddy now configures a nominal 16 KiB request-header limit (HTTP/1.1 parser
read-ahead can tolerate some extra bytes). Large cookies or tokens can receive
`431 Request Header Fields Too Large`; size them appropriately or explicitly
set a reviewed `max_header_size` in the server configuration. Header names
containing a dot are dropped by default. Custom WAF builds require Go 1.26.
New one-minute idle read/write deadlines can affect stalled uploads or writes;
2.11.7 fixes the regressions affecting POST/SSE and quiet HTTP/2 streams.
Validate any operator-edited Caddyfile before restarting: stricter config
validation can reject previously accepted configurations. Review `timeouts`
and `expected_dot_headers` if the deployment needs explicit overrides.
See the [upstream Caddy release notes](https://github.com/caddyserver/caddy/releases/tag/v2.11.7).

The MCP bridge continues to honor operator `SSL_CERT_FILE`/`SSL_CERT_DIR`
without enabling environment proxies. The CLI retains environment proxy
support. httpx2 2.14's proxy/`NO_PROXY` validation changes also apply: check
existing values when upgrading. No TLS certificate or hostname verification
is disabled, and no authentication, protocol or storage feature is added.
Integrators using their own httpx2 clients with `trust_env=False` on Linux
now use OS trust and ignore `SSL_CERT_FILE`/`SSL_CERT_DIR`; pass an explicit
CA context if those clients need operator-provided roots.

Hivemind OSS is strictly mono-tenant; `space_id` allowlist is NOT a tenant
boundary; the Portal extension seam is described in
[`docs/EXTENSION_POINTS.md`](docs/EXTENSION_POINTS.md).
See the [migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

---

## [1.6.4] — 2026-10-23

Hivemind 1.6.4 is a security maintenance release for the 1.6 line.

**Release identity.** Hivemind now reports runtime version `1.6.4`.

### Security

- Update certifi to 2026.10.19 in the Hivemind and embedded Graph Memory
  environments, removing emSign ECC Root CA G3 (GHSA-6q48-6c7w-9gw2).
- Update pypdf to 6.21.2 in both environments, addressing crafted-PDF
  infinite loops and memory exhaustion (CVE-2026-113792/113793/113794/113795),
  and unvalidated JPEG image data loading (CVE-2026-113786,
  GHSA-5hx5-vpf9-5wcv). Also prevent repeated file scans and excessive
  cross-reference-table processing (CVE-2026-115572/115580/115585).

**Upgrade.** Rebuild the Hivemind and embedded Graph Memory images together.
No data migration, reindexing or reingestion is required. The 1.6.3 backup
compatibility and downgrade requirements remain in effect; see the
[upgrade checklist](docs/DEPLOYMENT.md#upgrade-to-163).

Hivemind OSS is strictly mono-tenant; `space_id` allowlist is NOT a tenant
boundary; the Portal extension seam is described in
[`docs/EXTENSION_POINTS.md`](docs/EXTENSION_POINTS.md).
See the [migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

---

## [1.6.3] — 2026-10-19

Hivemind 1.6.3 is a maintenance release for LONG retrieval context and graph
relation endpoints, plus a fix for silent MID note loss (#124). Asking the
extraction model for temporal occurrences ships off by default and
experimental; no answer-quality gain is claimed for it.

**Release identity.** Hivemind now reports runtime version `1.6.3`.

**Upgrade.** Rebuild the Hivemind and embedded Graph Memory images together
from the same source. Nothing is migrated, reindexed or reingested: passages
indexed before 1.6.3 get bounded context from their retained originals at read
time, and stored relations report their real endpoints. Keep a pre-upgrade
copy: a memory holding any document ingested by 1.6.3 is backed up in format
`1.1`, which 1.6.2 refuses, so rolling back means restoring that copy into a
separate 1.6.2 stack. `long_query` clients should forward `rag_chunks[].text`
to a model rather than the whole response. See the
[upgrade checklist](docs/DEPLOYMENT.md#upgrade-to-163).

Hivemind OSS is strictly mono-tenant; `space_id` allowlist is NOT a tenant
boundary; the Portal extension seam is described in
[`docs/EXTENSION_POINTS.md`](docs/EXTENSION_POINTS.md).
See the [migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

### Added

- LONG passages carry their source context. For new ingestions, every passage
  returned by `long_query` keeps its exact source range, the headings and
  introductions of the sections it belongs to (bounded, with an explicit
  `partial` status), and renders them in `rag_chunks[].text`. New fields:
  `source_ref`, `source_spans`, `source_context`, `annotation_origin`,
  `context_status`, `indexed_text`, `chunk_text`, plus response `partial` and
  `warnings`. Embedding input, ranking, `RAG_CHUNK_LIMIT` and the score cutoff
  are unchanged.
- LONG keeps the exact extracted text of each ingested document
  (`<memory>/extracted_text/`), with its hash, for the life of that document
  generation. Full archives carry it, restore verifies it, and backups of a
  memory that holds it use format `1.1`.
- Experimental, off by default: `TEMPORAL_OCCURRENCE_EXTRACTION=true` also asks
  the extraction model for source-anchored temporal occurrences and stores
  them per document generation. Off, the extraction request is identical to
  1.6.2, temporal fields returned unasked are discarded and counted, and
  passages report `annotation_origin: context_only`. On, a whole document can
  be rejected and ingestion costs more. Reindex, export and import keep each
  document's origin whatever the current setting.

### Fixed

- Graph relations returned by `long_query` report the stored ends of each edge
  as `source` and `target` (or `null`), with `direction` (`outgoing`,
  `incoming`, `self`) relative to the entity read, instead of a `"?"` target.
  Existing relations need no re-extraction.
- Passages indexed before 1.6.3 receive bounded structural context (headings,
  introductions) from their verified retained originals at read time, labelled
  `annotation_origin: legacy_unannotated`, without any model call, reindex or
  reingestion. Missing or unverifiable originals are reported as `unavailable`,
  `ambiguous` or `partial`.
- MID consolidation no longer deletes notes into files that hold only their
  title (#124). In 1.6.2, the first consolidation of a custom-rules space,
  whose bank starts empty, could create files reduced to their H1, delete the
  notes they claimed and report success. A `create` or `rewrite` that claims
  notes must now carry text under its H1; a title or headings alone are
  refused before any write (`normal_create_without_body`). The model gets its
  single corrective completion, and a second refusal keeps every note.
  **Upgrade (1.6.3):** nothing to migrate. Notes already lost in an affected
  space cannot be recovered; check custom-rules spaces consolidated on 1.6.2
  for H1-only bank files. On earlier versions, pre-create the rules' files
  with `##` sections through `mid_write` before the first consolidation.

### Changed

- Run routine PR/main CI on X64. Complete native ARM64 validation moves to
  final release assembly, including the exact public tree before publication.

### Security

- Embedded Graph Memory: aiohttp 3.14.3 -> 3.14.4 (CVE-2026-111063,
  CVE-2026-111064, GHSA-2g87-pp6c-29x5), with yarl 1.24.2 -> 1.25.1 as
  aiohttp 3.14.4 requires. Rebuild the Graph Memory image with Hivemind.

---

## [1.6.2] — 2026-10-12

Hivemind 1.6.2 is a maintenance release for standard-space MID bootstrap,
consolidation after compaction, and native Anthropic structured output.

**Release identity.** Hivemind now reports runtime version `1.6.2`.

**Upgrade.** Rebuild the Hivemind image. Existing spaces and their rules are
preserved; the initial six-document bank applies to newly created standard
spaces. Explicit custom rules and default-file overrides retain their behavior.
Existing H1-only documents can receive direct-body updates without altering
their root heading or children. Native Anthropic consolidation now requires
a model supporting structured output; unsupported models fail before bank
writes and retain the source notes.

Hivemind OSS is strictly mono-tenant; `space_id` allowlist is NOT a tenant
boundary; the Portal extension seam is described in
[`docs/EXTENSION_POINTS.md`](docs/EXTENSION_POINTS.md).
See the [migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

### Fixed

- Native Anthropic normal consolidation now sends its plan schema through
  `output_config.format` on both the initial call and the correction. This
  addresses Haiku JSON responses wrapped in Markdown fences. Local validation
  retains the full contract; an unsupported schema is rejected without a
  silent free-form fallback. Compaction and effort settings are unchanged.
- Space creation without rules now uses the shipped standard when
  `DEFAULT_RULES_FILE` is absent or empty. Standard spaces start with six
  empty, editable MID documents, verified before the creation commit marker.
  The template is selected by canonical rules content, independently of its
  path; custom rules at the default path retain their own structure.
- A newly created, untouched standard bank remains an empty Mesh target.
  Bootstrap verifies that all six seed documents are pristine and there is no
  consolidation history, then replaces them with the verified source snapshot
  under the existing import fence. Populated or modified targets still refuse.
- Normal consolidation can replace, append or prepend the direct body under
  an existing H1 without changing its title or child sections. H1-only tables
  and summaries produced by compaction no longer fail solely because their
  editable body is addressed through the root heading. Adding, deleting or
  changing H1 titles remains refused.

### Changed

- Support only CPython 3.14 (CI/production pinned to 3.14.8). Run complete
  PR/main test suites in verified disjoint shards, cap each CI job at ten
  minutes, and isolate public aggregate evidence from persistent runner files.

---

## [1.6.1] — 2026-10-10

Hivemind 1.6.1 is a maintenance release. MID archive retries preserve failure
state and pause after repeated invalid output or unresolved inference timeouts;
a paused capture requires an operator to resume it. The new manage-only
`mid_archive_retry` tool and `bank archive-retry` CLI command preserve its sources
and successful construction calls. Extraction now requests passage references,
with compatible transport/framing bindings persisted in construction checkpoints.
The Portal shows manual compaction while it runs, and the Python runtime,
embedded Graph Memory dependencies and release tooling pins are updated.
Retry metadata and consolidation `manual_compaction` status are additive;
retained source captures and the authority of MID storage are preserved.

**Release identity.** Hivemind now reports runtime version `1.6.1`.

### Dependencies

- The Hivemind and Graph Memory images move from CPython 3.14.6 to 3.14.8
  (`python:3.14.8-slim-bookworm`, pinned by multi-arch digest). CI runs the same
  interpreter.
- Embedded Graph Memory runtime: starlette 1.7.0, uvicorn 0.54.0, boto3 1.43.108,
  cryptography 50.0.2, click 8.5.0, mcp 2.3.0 and openai 2.54.0. The
  hash-locked resolution is regenerated with them.
- Core and embedded Graph migrate together to MCP Python SDK 2.3.0
  (`MCPServer`). Streamable HTTP keeps supported legacy clients and also
  serves the modern protocol. The CLI and LONG bridge use owned HTTPX2
  transport clients; inference/datastore clients remain on HTTPX. Fresh
  request-scoped permissions, tool names/aliases and retained source data
  are preserved. Both SDK transports explicitly accept the existing 75 MiB
  wire-envelope limit; decoded documents remain bounded to 50 MiB (#683).
  The OpenAI Python SDK stays on 2.x in this release.
  Auth-store migration and internal LONG credential registration now run once
  at HTTP app startup rather than per MCP session. A failed preflight refuses
  process startup, including transient storage failures; Graph continues to
  validate the LONG credential on every request. Python clients retain SDK 1's
  unbounded SSE response sizing for large backup/export replies, with existing
  timeouts. HTTPX2 uses OS certificate trust by default; explicit
  `SSL_CERT_FILE`/`SSL_CERT_DIR` remain honored by both clients, while the
  internal LONG bridge still ignores environment proxies.
- Release and CI workflow actions: astral-sh/setup-uv 10.2.0,
  docker/setup-buildx-action 4.4.1, docker/build-push-action 7.4.0 and
  docker/setup-qemu-action 4.4.0.
- Admin console browser tests: Playwright 1.63.0.

### Added

- Manage-only `mid_archive_retry(space_id, preimage_id)` and CLI
  `bank archive-retry SPACE PREIMAGE_ID` for an exact paused MID capture.
  Resume verifies the current identity, pinned destination, DirectLocal route
  and retained source hashes, then resets retry state for the existing worker.
  It does not ingest immediately, change the inference profile or replace a
  checkpoint; `MID_AUTO_ARCHIVE=false` still prevents automatic execution.

### Changed

- English/French README, inference-profile guidance and consolidation design
  now explain the JSON Schema profile boundary, fresh MID request identifiers,
  and preservation of failed-batch notes. They distinguish structural validation
  from summary accuracy and document the absence of batch-wide storage rollback.

- For invalid extraction output and inference transport failures, LONG document
  ingestion job `error` uses fixed `invalid_output`, `inference_timeout`,
  `inference_rate_limited` or `inference_unavailable` codes. This also affects
  direct document clients of `long_ingest_status` / `long_ingest_list`, not only
  MID archives. Incomplete-cleanup details remain in `purge_status` /
  `purge_errors`; provider text is not the status contract.

### Fixed

- Normal SHORT→MID consolidation on the `openai-compatible` chat profile sends
  the existing plan's JSON Schema on initial and corrective calls, for any
  configured model. Its endpoint must support schema-constrained output; a
  refusal stops the batch and preserves its unprocessed notes, without silent
  fallback. Strict parsing, pre-write validation and retry limits are unchanged.
  Other profile identities, text merging and compaction retain their generation
  contract.

- **MID response-cache poisoning:** consolidation, compaction and MID maintenance
  generations use an opaque request nonce at the end of the last user message,
  including corrective calls and restarted jobs. Original source messages stay
  unchanged; nonce recopy is refused before application. Normal consolidation
  output budgets include the suffix. The existing correction/retry limits
  remain unchanged.
  OpenAI-compatible chat logs expose only a closed cache status and distinguish
  reasoning-only invalid responses without logging provider content.

- **LONG inference deadline:** automatic ontology construction and frozen-ontology
  document extraction now default to 1,800 seconds per provider call instead of
  600. Existing `EXTRACTION_TIMEOUT_SECONDS` overrides remain effective. The
  output ceiling remains controlled by the existing chat-profile setting;
  frozen certification profiles, embedding identity and capture retry guards
  are unchanged.

- MID archive retries preserve successful construction calls and failure counters
  until each document's stored SHA is verified. Three `invalid_output`
  construction or frozen-ingestion cycles pause automatic resubmission without
  dropping retained sources. A latest `inference_timeout` also pauses the capture
  after at least three unresolved failed cycles, instead of resubmitting it
  hourly indefinitely. The manage-only `mid_archive_retry` tool and
  `bank archive-retry SPACE PREIMAGE_ID` CLI command resume an exact paused
  capture after checking its identity, destination and source hashes. Backlog
  status exposes retry and rejection information without rejected source text.
  Construction requests passage references and restores exact source quotes
  programmatically. Construction and frozen-catalogue ingestion share the same
  strict JSON reader: one JSON-labelled Markdown block may contain a complete
  JSON response, even without its closing fence at EOF. Partial JSON, duplicate
  keys, multiple blocks and incompatible checkpoints remain rejected. Strict
  ingestion refuses unlabelled or uppercase `JSON` fences; legacy non-strict
  parsing is unchanged. Failed jobs retain incomplete-cleanup diagnostics.
  **Rollback:** an older projector can refuse the new error categories as
  `invalid_record`; retained captures remain intact and require a verified
  pre-change intent restore or forward resumption. Older versions also resume
  their previous timeout backoff rather than preserve the new timeout pause.
- The Portal shows manual compaction in Consolidation activity, Space → Active
  work and the Dashboard's displayed spaces, with start/finish times and the
  latest final result. Failures and recovery warnings remain visible. Tracking
  uses bounded server memory; the command remains synchronous and dry runs or
  refused calls create no jobs.

Hivemind OSS is strictly mono-tenant; `space_id` allowlist is NOT a tenant
boundary. Portal extension seams are described in
[extension points](docs/EXTENSION_POINTS.md). See the
[migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

---

## [1.6.0] — 2026-10-07

Hivemind 1.6.0 preserves original MID captures and indexes them automatically in
LONG. It also prepares public delivery of the chosen-ontology ingestion CLI
with batching and resume. Automatic ontology for document ingestion is
experimental, with supported delivery planned for 1.7.0. No cumulative
hundreds-of-megabytes capacity is claimed.

**Upgrade action:** a successful queued consolidation that processes notes now
automatically compacts oversized MID files on DirectLocal spaces. An older `.env`
without `MID_AUTO_COMPACT` enables this new behaviour by default. Set
`MID_AUTO_COMPACT=false` before upgrading to keep compaction manual; set
`MID_AUTO_ARCHIVE=false` independently to pause transfer of retained captures
to LONG. Review compacted summaries and retained originals when fidelity matters.

**Retrieval upgrade:** LONG no longer applies a universal embedding-score cutoff
by default. An existing explicit `RAG_SCORE_THRESHOLD` continues to apply;
remove that assignment to use the new default, rather than setting it blank.
Ranked passages are candidates, and their scores do not establish factual support.
Q&A is instructed to use source evidence and disclose insufficient context;
this is not a guarantee of semantic correctness or universal abstention.
The [deployment guide](docs/DEPLOYMENT.md#readable-embedding-provenance-and-retrieval-rc3)
describes embedding compatibility and explicit reindexing after a model change.
Automatic compaction and archive transfer do not automatically schedule
SHORT → MID consolidation.

**Release identity.** Hivemind now reports runtime version `1.6.0`.

Hivemind OSS is strictly mono-tenant; `space_id` allowlist is NOT a tenant
boundary; Portal extension seam is described in
[extension points](docs/EXTENSION_POINTS.md). Upgrading from
separate Live Memory and Graph Memory services is covered by the
[migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

### RC3 — memory journey in the MCP CLI

- Add `space status <id>` in Click and the interactive shell to show SHORT notes,
  the latest MID job and compaction phase/outcome, and the LONG capture backlog
  and ingestion job steps from existing read-only tools. Zero pending captures
  does not prove every MID file is indexed.
- Render queued and completed consolidations distinctly and return nonzero CLI
  exit codes on MCP failures, refusals, recovery-required compaction receipts
  and lock conflicts, including JSON mode. Archive-scoped reads show the
  active/queued indexing stages of pending MID captures separately from
  documentary ingestion jobs.
- Show configured and persisted embedding identities separately in status reads.
  `graph job <space> <job-id> --archive` inspects an existing capture-indexing job;
  document jobs retain their primary-memory scope. Job history remains volatile,
  so document identities and hashes are needed to verify successful indexing.

### Portal

- Keep Access token-row actions visible in narrow layouts while long values
  scroll inside the table; open menus remain above subsequent rows.

- Add a Space **Active work** tab that shows what is running in the space, at
  which step, and whether it is blocked: MID consolidation (phase, notes and
  batches), automatic compaction (`compacting` phase, then its separate
  outcome), document ingestion and MID capture indexing, each opening its
  existing detail in one click. Only reported stages and percentages are
  shown. Idle, waiting (including a first capture before its archive exists),
  failed and finished states stay distinct; a zero backlog is not presented as
  proof of complete indexing. Long › Ingestion jobs can list the MID capture
  archive separately and read-only. Reads stay read-only, and opt-in refresh
  follows active jobs without polling LONG status.

- LONG graph exploration now uses a readable bounded layout, spaced labels,
  shown/total counters, local neighbor/source inspection and Back navigation.
  Fit measures visible bounds; mobile zoom controls and a separate inspector
  keep local navigation usable without extra graph requests or inferred document IDs.
  Selected labels avoid visible node shapes, including after late font loading.
  Selected-label fallbacks link to their node; other labels stay near or are hidden.
  Dense views show only a subset of labels
  and can have overlapping nodes. Full names remain in search and node details.
  Empty projections provide scoped guidance and explicit panel navigation;
  searches without local matches clear stale details and offer a focus-safe reset.

- Make LONG ingestion jobs readable in a desktop table and mobile cards, with
  reported progress, results, queue position and timestamps. Add an accessible
  selected-job inspector with escaped ontology diagnostics, confirmed row
  cancellation and guarded pagination. Distinguish unavailable job history from
  filters with no results, offer catalog/reset actions, and hide unnecessary pagers.
  Close the selected inspector when a complete refresh returns no jobs. Preserve
  dated cancellation outcomes outside the inspector, recover explicitly from pages
  past a shrinking history, and clarify ingestion stages and active position.

- Surface LONG binding health, configured ontology, graph volumes and entity
  types in Space Overview, followed by MID→LONG automation and indexing backlog.
  Retain the last successful snapshot on refresh failure and show explicit
  availability diagnostics when LONG is unconfigured or unreachable.
- Give collapsed primary, operator and Live viewer navigation links accessible
  names while preserving their visible labels and existing navigation behavior.
- Separate Space Long memory into Overview, Ontology, Documents, Ingestion jobs
  and Graph on existing APIs. Add explicit YAML validation and document-content
  reads, filtered pagination, optional job refresh and confirmed cancellation.
  Keep the graph bounded and distinguish available ontologies from configuration.
- Make LONG documents distinguishable by source and version metadata, with
  status labels, bounded pagination, phone cards and a focused inspector.
  Document content remains an explicit separate read. Empty catalogs and filter
  results have distinct recovery actions; pagination hides when unnecessary.
  Match document filters to persisted statuses, recover empty later pages and
  identify retained reading and stale results. Unknown sizes stay unavailable;
  source/version action names and wrapped statuses distinguish homonyms.
- Read SHORT notes by local day and MID files through persistent file tabs in
  Space Memory. Reuse opt-in refresh with applied filters, same-name file
  updates and preserved focus/reading position. Keep source and refresh dates
  distinct, retain dated content on read failures, and preserve `/live` access.
- Guide token creation through one-time secret saving, additive space grants
  and Codex or Claude Code setup with an operator-entered MCP URL. Retry only
  unconfirmed grants, preserve explicit recovery states, and clear secret
  holders when the handoff closes or the session ends.
- Show recently consolidated spaces on the Dashboard without pagination,
  with responsive cards, real timestamps and explicitly cumulative results.
  Lightweight metadata refresh skips short-note and bank-file count scans;
  visible-card jobs retain detailed diagnostics and permission-safe actions.
- Make Dashboard activity easier to scan with concise job outcomes, deduplicated
  actor labels, compact no-op compaction summaries and expandable raw diagnostics.
- Follow consolidation from its Space or the global view with the shared
  opt-in refresh control and one explicit My notes / All agents launcher across
  Portal entry points. Keep compaction results visible while jobs update, and
  open maintenance and backup restoration scoped to the selected Space.
  After an unconfirmed launch, direct the operator to the jobs before retrying;
  show an explicit reconnect state when refresh has no authenticated session.
- Introduce the Hivemind Portal shell at `/admin`: shared instance and explicit
  service controls, token scope, and permission-aware Space tabs. Keep existing
  tier links and `/live` access. Add the opt-in 15/30/60-second refresh controller
  for subsequent view integrations, with session/navigation guards and no secret
  storage. Existing views retain their refresh behaviour until integrated.

### Security

- Lock the embedded Graph runtime's `multidict` dependency to 6.9.1 with verified
  package hashes, addressing CVE-2026-104874 without audit exceptions.

- Require PyJWT >=2.15.1 and urllib3 >=2.8.0, locking PyJWT 2.15.1 and
  urllib3 2.8.0 in core and embedded Graph runtime. Fix CVE-2026-101918 and
  CVE-2026-97687/97688/97689, and restore padded-signature decoding compatibility
  in the PyJWT library, without audit exceptions.
- Serve Graph's Marked 15.0.12 and vis-network 10.1.2 browser bundles locally
  with pinned provenance, checksums and licences instead of unversioned CDN
  scripts. These versions match the former URLs' resolved artifacts.
- Sanitize Graph Q&A Markdown in the interactive view and standalone HTML exports,
  and escape graph metadata and API errors before inserting them into the UI.
  The reviewed DOMPurify 3.4.15 bundle is served locally; unavailable,
  unsupported, or failing sanitization falls back to escaped text.
- Update the root AnyIO lock from 4.13.0 to 4.14.2, addressing
  [CVE-2026-63374](https://github.com/agronholm/anyio/security/advisories/GHSA-82r6-8w77-94w6)
  and [CVE-2026-64847](https://github.com/agronholm/anyio/security/advisories/GHSA-5p39-cfhj-2xmp).
  The embedded Graph runtime already uses 4.14.2. No audit exclusions are added.
- Update the root and embedded Graph Memory PyJWT pins to 2.14.0 to
  address CVE-2026-102274.

### Fixed

- Route MID archive job status to the pinned archive memory, and correct filtered
  document-catalog reads that collided with Neo4j's query argument.
- Preserve existing capture IDs, source hashes and capture timestamps in archive
  passages and Q&A context. Same-filename versions have distinct document IDs
  in a bounded source catalogue. Capture and ingestion times differ from event
  or validity dates; removal from MID alone does not invalidate a historical fact.
  Source attribution does not establish that every associated document supports
  every claim or guarantee general temporal accuracy.

- Display `/admin` timestamps in the browser timezone and human CLI timestamps
  in the CLI process timezone, with an explicit UTC offset. Stored values,
  API responses and `--json` output remain canonical UTC.
- Return an explicit content-read error when an indexed document has no storage
  URI and content is requested. Metadata-only reads still succeed; no storage
  access, repair or reingestion is attempted for the missing reference.

### Added

- Compaction preimages, including 1.5.x snapshots, are protected from
  `backup_delete`; ordinary snapshots remain deletable.
- DirectLocal compaction, manual or automatic, records verified historical MID
  captures for background LONG projection with durable retry and document identity checks.
  `long_status` reports pending captures, their age and safe failure codes.
  New captures construct an automatic ontology from the complete first capture,
  then reuse the frozen catalogue. Documents keep their chosen ontology;
  both are searchable in one space on the existing runtime, without new settings.
- First asynchronous ingestion persists its embedded LONG binding so subsequent
  document/status reads address the same memory.

Sources remain retained after indexing, including captures from failed attempts.
LONG never decides MID apply or recovery; shared-space compaction is unchanged.
Existing pending records keep their original destination; no graph migration is
implicit. Continuous ontology evolution, parsing and volume qualification remain
separate work.

- Automatic ontology construction core: representative D1/D2 selection,
  sourced assertions and resumable complete-catalogue construction for new MID
  archives. Its documentary integration remains experimental.
- The `hivemind-ingest` Go CLI source, tests and build script are included.
  Chosen-ontology ingestion supports batches of up to 200 files / 50 MiB,
  progress tracking, machine-readable results and path/SHA-256 resumption.
  See the [CLI guide](tools/hivemind-ingest/README.md).

### Changed

- Search every authorized active document in LONG retrieval and embedded Q&A;
  graph matches add context without excluding documents. Inactive and foreign
  candidates stay excluded. The default score cutoff is removed, explicit
  cutoffs remain supported, and the default passage budget remains eight.
- Keep the persisted embedding identity separate from current configuration,
  including the pinned MID archive. Ingestion and search use the same compatible
  profile; a different model still requires explicit reindexing even at equal
  dimensions. Status reads do not provision or migrate an index.
- Prioritize retrieved passages containing an explicit numeric reference such
  as `#17`, then fill remaining slots with semantic matches within the same
  configured passage budget (eight by default). This is a ranking heuristic, not semantic validation;
  cosine scores, source text, ownership and embedding guards are unchanged.

- After a successful queued consolidation with processed notes, run one
  DirectLocal compaction pass over oversized MID files. `MID_AUTO_COMPACT` and
  `MID_AUTO_ARCHIVE` both default to true and are independent. Verified raw
  captures remain in storage; LONG indexing is asynchronous. A file still above
  the threshold may be compacted again after a later consolidation, creating
  another capture and storage/LLM cost. This release adds no cross-capture
  deduplication or retention policy.
- New Graph S3 objects write hyphenated user-metadata keys instead of
  `memory_id`, `original_filename`, `doc_hash`, `uploaded_at`, `backup_id` and
  `restored_from`. Hivemind reads both spellings; external tooling that reads
  the old S3 headers must accept the new names.
- A document-extraction chunk timeout now fails the whole document instead of
  silently skipping that chunk. Correct the provider fault before resubmitting.
- Chosen-ontology extraction now enforces the effective vocabulary. Previously
  degraded unknown labels, empty responses and skipped invalid chunks now fail
  the document after one correction (`Invalid extraction for frozen ontology`).
  Inspect the provider output contract before resubmitting. The
  [ingestion contract](docs/MCP_TOOLS_SPEC.md) describes cancellation, temporary
  source-bearing checkpoints and peak batch memory requirements.
- The Hivemind and embedded Graph runtime images use the refreshed
  `python:3.14.6-slim-bookworm` base image digest proposed by Dependabot.
  Python stays at 3.14.6.
- The embedded Graph runtime now uses qdrant-client 1.19.1, as proposed by
  Dependabot. The bundled Qdrant server stays at 1.16.2 and no stored vector
  data is migrated.
- The embedded Graph runtime now uses pypdf 6.19.0, as proposed by
  Dependabot, picking up upstream PDF parser resource limits.
- The WAF image now builds its custom Caddy binary from the refreshed
  `caddy:2.11.4-builder` digest (Go 1.26.7), as proposed by Dependabot. Caddy
  2.11.4, its plugins, the runtime image and the Caddyfile are unchanged.
- The embedded Graph runtime now uses the neo4j 6.3.1 Python driver, as
  proposed by Dependabot. The bundled Neo4j server stays at 5.26.28 and no
  stored graph data is migrated.

### Planned delivery after 1.6.0

Automatic ontology for document ingestion is planned for **1.7.0**. Its existing
`options.ontology="auto"` / `--ontology auto` path is available for experimental
qualification, not included in supported 1.6.0 document ingestion. It constructs
and freezes one catalogue from the initial batch of an empty document memory;
validated calls resume on identical resubmission. The
[ingestion contract](docs/MCP_TOOLS_SPEC.md) records the implemented behavior.

Office/PDF preparation, scheduled backup policies per space, Pocket AI,
ontology/fact evolution, and Mesh support for MID, LONG and ontologies are
planned for **V2**. The earlier Hivemind 1.8.0 target is cancelled; no V2 date
or precise version number is committed. Supported automatic documentary
ontology, optional agent onboarding and Portal follow-ups remain planned for
1.7.0. These are future capabilities, outside the delivered 1.6.0 scope.

### Ingestion and recovery limits

The document queue is in-memory best effort. After interruption, resubmit the
same sources; indexed documents with the same path and hash are skipped.
Validated ontology-construction calls are checkpointed, but document extraction
is not persisted before embeddings. Retrying a document that failed at that
stage repeats its extraction. Empty, damaged or unsupported sources remain
explicit failures. Rich Office/PDF preparation and continuous catalogue
evolution are separate work.

## [1.5.3] — 2026-09-17

Hivemind 1.5.3 addresses all seven application findings from the 16 September
2026 source security review and updates DOMPurify, alongside fixes for Gemini
embedding ingestion and inference readiness.
**Release identity.** Hivemind now reports runtime version `1.5.3`.

### Security

The [security report](docs/SECURITY_AUDIT_1.5.3.md) describes the seven application
corrections, dependency maintenance and verification evidence. Broader audit
coverage and dependency follow-up remain open; this is not a security certification.

- Prevent Rules and MID Markdown from invoking admin-console commands. Document
  rendering removes command attributes, and the console independently rejects
  delegated actions originating in document readers. Ordinary links, console
  controls and required confirmations retain their existing behavior.
- Update vendored DOMPurify from 3.1.6 to 3.4.15, replacing a version matching
  known dependency advisories. The `/live` and `/admin` rendering contracts are
  preserved, and the exact upstream artifact and license are documented. These
  advisory matches do not establish exploits in Hivemind.

- Confine Graph deletion and orphan cleanup to each memory's `documents/`
  objects. A missing Graph memory causes no deletion; failed S3 cleanup keeps
  the Graph record so an explicit retry remains possible.
- Delete Graph backups only after validating their manifest identity and only
  remove the four defined Graph artifacts, with the manifest last. Other
  objects under a shared backup prefix remain intact. Proxy credentials remain
  redacted from deletion errors and retention diagnostics.
- Bound embedded Graph tar.gz restores before namespace admission and backend
  access: compressed and expanded bytes, member size/count, metadata and JSON
  parsing now have explicit limits. Native full/light exports, Unicode names
  and documents with reserved basenames remain supported. Unsupported sparse,
  global PAX, link and duplicate members are rejected. See the
  [archive limits](docs/SECURITY.md#46-graph-memory-native-backups--long-runtime-only-never-recovery-truth).
- Confine embedded Graph static assets to their packaged directory, reject
  escaping paths and symlinks, and return constant protected errors.
- Validate Graph document references against the configured S3 bucket and the
  owning memory's `documents/` prefix before imports, backups and reads,
  including references persisted by older versions.
- Bound MCP request bodies before SDK buffering, including chunked requests,
  with the same configurable limit at the WAF. Ordinary MCP and SSE exchanges
  remain supported; oversized requests return HTTP 413.
- Reserve derived Graph memory names against Hivemind space creation and
  refuse conflicting historical prefixes before reads, exports, restores or
  deletion. Embedded binding refuses Hivemind-owned prefixes; unbound spaces
  cannot read documents or ingestion jobs using their raw space identifier.
  Existing collisions require separately authorized operator recovery; the
  derivation algorithm and stored Graph identifiers are unchanged.

### Fixed

- Accept valid singleton embeddings without indexes for Gemini and generic
  OpenAI-compatible profiles. Explicit Gemini batches use ordered singleton
  requests under one total deadline, preserving bounded retries for failed
  inputs only, with no partial result;
  malformed vectors and ambiguous multi-input wire responses still fail.
- Give the manage-only inference self-test up to 1,024 output tokens, bounded
  by the configured profile ceiling. Blank or truncated chat output remains
  not ready; the one-call policy, timeout, cache and confidentiality stay intact.

Changing an existing embedding provider identity still requires the documented
maintenance/reindex procedure. This fix does not certify Gemini, establish
input-truncation behavior, or qualify a benchmark. See the
[provider guide](docs/INFERENCE_PROVIDER_PROFILES.md).

Hivemind OSS is strictly mono-tenant; `space_id` allowlist is NOT a tenant
boundary. Portal extension seams are described in
[extension points](docs/EXTENSION_POINTS.md). See the
[migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

## [1.5.2] — 2026-09-09

Hivemind 1.5.2 adds a contextual manual compaction shortcut and reshapes the
admin console around clearer, job-focused operator views.

**Release identity.** Hivemind now reports runtime version `1.5.2`.

### Changed

- **Compact a space from its Memory Bank.** Managers can run the existing
  `bank_compact` dry run from the MID panel, review candidates and limits, then
  explicitly confirm compaction. The action remains bound to the displayed space
  and `manage` permission, refreshes the bank after a successful apply, and
  reports conflicts or recovery-required failures without automatic retries.
- **Bring memory content into view.** Space Detail uses a compact summary and
  places the memory tiers before the consolidation lane. Dashboard identity
  remains available in the sidebar, while the main views use clearer labels,
  focused summaries, and job-oriented consolidation surfaces.
- **Make operator actions explicit.** Compaction distinguishes checking
  eligible files from generating and writing summaries. Results retain
  diagnostics in technical details while failures and recovery instructions
  remain visible. Token revocation, temporary job history, and service checks
  use wording that describes their actual behavior.
- **Keep keyboard focus and mobile controls usable.** Dialogs, login, and the
  mobile navigation drawer contain focus on the active surface. Memory tabs
  support manual keyboard activation and preserve focus after rendering.
  Mobile menu and filter targets meet the 44px minimum, and amber status text
  has stronger contrast.

### Removed

- **Dashboard identity card.** The dedicated Dashboard card is removed; the
  identity information remains available from the sidebar.
- **Spaces filter and stale-scan controls.** The `All`, `Consolidating`, and
  `Attention` filter group and the per-threshold stale-scan controls are
  removed. The table now presents Space, Memory, and Consolidation, with
  description and owner kept as Space details rather than dedicated columns;
  the Created and Long columns are no longer shown separately.
- **Consolidation overview table and aggregate cards.** The lanes table and
  Total spaces, Active, Running, Queued jobs, and Failed recent cards are
  removed. Per-lane actions remain available through the consolidation picker,
  and `Stale banks` is now labelled `Notes to consolidate`.

### Upgrading from 1.5.1

No storage migration, new environment variable, or MCP tool is required. The
shortcut uses the existing manual-compaction contract and remains available
only where the server authorizes the operation. Review the dry-run output and
back up important memory before applying a compaction.

Hivemind OSS is strictly mono-tenant; the `space_id` allowlist is not a tenant
boundary. See [extension points](docs/EXTENSION_POINTS.md). Moving from
separate Live Memory and Graph Memory services? Follow the
[migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

---

## [1.5.1] — 2026-09-09

Hivemind 1.5.1 improves manual compaction to help your next conversation start
with a more concise working memory. It also improves PDF reading and includes
a small set of maintenance updates.

**Release identity.** Hivemind now reports runtime version `1.5.1`.

### A clearer starting point for your next conversation

- **Summaries focused on continuing the work.** Manual compaction brings recent
  context and lessons from older history into a shorter Markdown handoff, aimed
  at retaining useful decisions and open work. It preserves each file's title
  and location while leaving out secondary detail.
- **Fewer interruptions from unusable summaries.** Compaction can request one
  corrective model generation per file, shared across its summarization stages.
  Existing preparation, verified backup and write/readback checks are retained.
- **You choose when to compact.** Normal consolidation continues to report large
  files without compacting them automatically. Manual compaction remains
  available on DirectLocal spaces with `manage` access.

### Smoother document reading and configuration

- **Improved PDF text extraction.** pypdf 6.17.0 adds font handling and parser
  bounds. Documents already indexed stay unchanged; reindexing with the updated
  parser may produce different text.
- **More consistent `.env` reading.** python-dotenv 1.2.3 recognizes the first
  variable in UTF-8 BOM-prefixed files. Explicit process environment values
  retain precedence.
- **Refreshed maintenance dependencies.** Pydantic 2.13.5 and boto3/botocore
  1.43.88 ship with matching installation locks. Release builds also use updated,
  SHA-pinned QEMU/Buildx 4.3.0 and artifact attestation 4.2.2 actions.

### Upgrading from 1.5.0

No storage migration or new environment variable is required. Keep your existing
`.env` and one complete inference profile. The MCP tool surface is unchanged.

To try the improved compaction, back up your memory and compact a representative
copy first. Review whether its summary gives the next conversation the context
it needs. The dry-run lists candidates and checks feasibility; it does not
preview a generated summary. Compaction creates a selective summary, not an
archive: it may retain less than 5% of the original text, preserves source H1
headings, and writes new prose in English. Omitted detail is not transferred to
Graph. Multipart storage and crash-durable compaction recovery are not added.
Provider timeouts and other provider failures still stop manual compaction;
`CONSOLIDATION_TRANSIENT_RETRIES` continues to apply to normal consolidation only.

Hivemind OSS is strictly mono-tenant; the `space_id` allowlist is not a tenant
boundary. See [extension points](docs/EXTENSION_POINTS.md). Moving from separate
Live Memory and Graph Memory services? Follow the
[migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

### Thanks

Thanks to Dependabot for the original maintenance proposals:
[pypdf #59](https://github.com/Lesur-ai/hivemind/pull/59),
[Pydantic #65](https://github.com/Lesur-ai/hivemind/pull/65),
[python-dotenv #57](https://github.com/Lesur-ai/hivemind/pull/57),
[boto3 #64](https://github.com/Lesur-ai/hivemind/pull/64),
[QEMU #63](https://github.com/Lesur-ai/hivemind/pull/63),
[Buildx #55](https://github.com/Lesur-ai/hivemind/pull/55), and
[artifact attestation #40](https://github.com/Lesur-ai/hivemind/pull/40).

## [1.5.0] — 2026-09-08

Hivemind 1.5.0 makes consolidation easier to operate: fewer interruptions after
unusable model responses, visible progress when a provider is slow, and explicit
accounting for the notes processed. You decide when to compact the memory bank.

**Release identity.** Hivemind now reports runtime version `1.5.0`.

> Hivemind OSS is strictly mono-tenant; the `space_id` allowlist is not a tenant
> boundary. Downstream extension seams are described in
> `docs/EXTENSION_POINTS.md`.

Upgrading from separate Live Memory and Graph Memory services is covered by the
[migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

### Changed — consolidation you can follow and control

- **Fewer manual restarts after unusable model responses.** A batch can request
  one corrective completion for an unusable response or invalid edit plan,
  including malformed JSON/Markdown, missing note dispositions and selected
  truncated or empty responses. A second model fault still stops that batch.
  Unsafe source state, content filtering and exhausted context remain failures.
- **Temporary provider failures get a bounded recovery window.** Timeouts,
  rate limits and temporary unavailability can trigger up to three additional
  attempts, after waits of 60, 120 and 300 seconds. The retry budget is shared
  between generation and correction and resets for each batch; it never wraps
  bank writes or note deletion. Cancellation can interrupt a retry wait.
- **Progress explains what is happening.** Logs and job status show the batch,
  retry cause, attempt and wait. The admin console refreshes running/queued
  jobs every 60 seconds and stops refreshing when inactive or hidden. Reports,
  the console and CLI show integrated, discarded, deleted and remaining note
  counts even after a failed run; retry counters describe the current batch.
- **Each processed note has an explicit outcome.** A note is attributed to a
  bank edit, or declared unnecessary with a supported reason: already present,
  superseded, obsolete or without bank value. Both outcomes consume the note;
  discarded notes have a reason code in the logs. An all-discarded batch need
  not write bank content.
- **More resilient edits to existing banks.** Consolidation resolves unambiguous
  case-only heading differences, chains compatible insertions, recovers missing
  section/after anchors, and creates missing canonical bank files. A refused
  duplicate-section merge can retain the duplicates without blocking otherwise
  valid edits. Structural checks and recovery counters remain visible.
- **Clearer summaries are a prompt objective, not a semantic guarantee.**
  Prompts ask for concise facts dated from their source notes, identifiers and
  durable outcomes preserved, and superseded current state retired without
  duplicating whole histories. These instructions do not prove that every
  useful fact survives the model's summary. Review important bank changes.
- **Compaction is manual.** Consolidation no longer compacts the bank
  automatically. Files above `BANK_FILE_MAX_SIZE` generate a
  `bank_size_advisory`, not an automatic rewrite or refusal. Use `bank_compact`
  with `manage` access on DirectLocal spaces: inspect the dry-run inventory and back up
  before explicitly applying. A valid reduction may remain above the target;
  it must be strictly smaller and retain at least 5% of the source size.
  Multipart compaction and crash-durable recovery are not included.

### Fixed

- **Dependency maintenance.** Update the PDF parser and HTTP/2 support libraries,
  with refreshed dependency locks and document-reading compatibility checks.
  Malformed PDFs with oversized Unicode mappings can now fail text extraction.
  Ingestion then returns a warning and attempts to remove the newly uploaded
  object; requesting content for an already-stored affected PDF falls back to
  the original file encoded as base64. For documents ingested with an earlier
  parser, reindexing stops before rebuilding if extraction fails or the chunk
  count changes (`source_extraction_failed` /
  `source_chunk_accounting_mismatch`). No configuration change is required
  when upgrading.

- **Safer local async-ingestion example.** The Docker demonstrator refuses to
  reuse committed existing spaces and rejects ambiguous creation results.
  The backend may resume an exact uncommitted bootstrap prefix under its
  lifecycle checks; `created` does not prove that the prefix was previously
  empty. Use a new test identifier. The helper hides credentials, checks
  submission and job results, and bounds status waits.
  Cancellation must finish as `cancelled`; completion
  races are inconclusive. Cleanup requires successful checks and confirmed
  deletion. Earlier failures retain the space; a failed deletion requires
  operator inspection because its outcome may be partial or uncertain.
  This helper is not a release gate or proof of cross-store atomicity.

### Important limits and operating costs

- **Batch validation is not a storage transaction.** The entire plan is
  validated before bank writes, but writes are sequential: a later storage
  failure can leave earlier writes applied. There is no batch-wide rollback.
  Notes from the failed batch remain pending; earlier batches are finalized only
  while their persistence proof remains valid. Inspect the bank and failure
  diagnostics before retrying.
- **Recovery can take time and incur additional provider charges.** With the
  default `CONSOLIDATION_TIMEOUT=1800` seconds and three retries, transient
  recovery permits up to four main-generation calls per batch, or five with the
  one model correction. Calls and waits can total 2 h 38 min per batch
  (`5 * 1800 + 480` seconds), before auxiliary deduplication and other work.
  This is a worst-case budget, not an expected duration or a whole-run limit.
  The same-space consolidation lock stays held; manual compaction, GC deletion
  and Mesh source preparation may refuse work while it is held. Other spaces
  keep their own lanes.
- **Usage and restart limits remain.** A timed-out request may still be billed
  or running at the provider; reported tokens cover only returned usage.
  Auxiliary deduplication uses its existing inference policy; optional local
  validation makes no inference call. Retry waits and job status are in-memory,
  not durable across a server restart. Keep logs to count retries across a run.
  Identical retries do not fix reproducible content-dependent generation faults.

### Added — inspect and manage long-memory ingestion

- **Document inspection:** `long_document_list` paginates indexed documents;
  `long_document_get` retrieves metadata, chunk counts and ingestion status.
  If requested content cannot be downloaded or an unexpected extraction error
  occurs, you receive a structured error without content. The stored document
  is unchanged; metadata-only reads and the binary/base64 fallback described
  above remain available.
  Document path/hash indexes support deduplication. These are inspection tools,
  not a document-deletion API on the Hivemind MCP facade.
- **Asynchronous ingestion:** `long_ingest_async`, `long_ingest_status`,
  `long_ingest_list` and `long_ingest_cancel` submit, inspect and cooperatively
  cancel jobs. Replacement documents are staged before atomic activation;
  post-activation cleanup is reported separately as `cleanup_pending`.
- **Ontology inspection:** `ontology_list`, `ontology_get` and
  `ontology_validate` let you inspect schemas and validate YAML before ingestion.
- **Entity distribution:** `long_status.graph_stats.entity_types` reports entity
  counts by type, or an empty object when no entities are present.

### Upgrade checklist

- **Review the language change.** All server-owned consolidator prompts are
  English-only, and generated bank prose and residual synthesis are in English,
  even with French notes, rules or existing files. Required existing headings,
  exact terms, identifiers, URLs and quotations are preserved. Existing French
  prose is not mass-translated, so a bank can become bilingual as it is updated.
  `CONSOLIDATION_LEGACY_FRENCH_PROMPTS` is removed; a leftover value is ignored
  and does not restore French output.
- **Remove obsolete compaction configuration.** `COMPACT_THRESHOLD` is removed
  and ignored. Plan explicit bank-size review and manual compaction if needed.
- **Check latency and cost settings.** The per-call timeout default rises from
  600 to 1800 seconds; `CONSOLIDATION_TRANSIENT_RETRIES=0..3` defaults to 3.
  Set it to 0 to disable transient retries. The internal batch-size default
  drops from 5 to 3; `.env.example` explicitly selects batches of 2.
- **Merge example settings selectively.** The example uses
  `Qwen/Qwen3.8-27B-FP8`, explicit low effort, context 500000, output 200000 and
  temperature 0.6. Check these against your provider's supported limits; do not
  replace credentials, storage settings or endpoints, or mix legacy `LLMAAS_*`
  configuration with split-role `INFERENCE_*` settings. Named certification
  profiles are unchanged; the example is not a universal provider guarantee.

See the [MCP tool reference](docs/MCP_TOOLS_SPEC.md) for contracts and diagnostics
and the [FAQ](FAQ.md) for operating guidance.

Hivemind was created and is developed by **Christophe Lesur**. Upstream authors
retain their attribution and rights; see [Third-party notices](THIRD_PARTY_NOTICES.md).

---

## [1.4.1] — 2026-08-20

> Hivemind OSS is strictly mono-tenant; the `space_id` allowlist is not a tenant
> boundary. Downstream extension seams are described in
> `docs/EXTENSION_POINTS.md`.

Upgrading from separate Live Memory and Graph Memory services is covered by the
[migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

### Changed

- **Release identity.** Hivemind now reports runtime version `1.4.1`.

- **Project Mesh readiness and activation recovery.** Source readiness
  distinguishes a transient unavailable dependency from corrupt protocol state
  without hiding healthy neighbours, pairing history, or recovery controls.
  Target ordinary-write fencing uses a signed, durable per-space authority
  instead of scanning append-only pairing-session history. Before accepting an
  invitation, same-space writers/jobs must be quiesced. An independently lost
  raw target reservation remains fail-closed until the exact all-ACK terminal
  chain is retained. Coordinated loss or restoration of that reservation
  together with every direct target authority is a storage-integrity incident:
  use bucket Object Lock/versioning and resync or rebuild explicitly. The admin
  control plane exposes an explicitly confirmed recovery for a verified blank
  orphaned target-reservation prefix.

- **English is the consistent default across product surfaces.** Consolidation
  and extraction prompts, MCP tool metadata and client-facing messages, the
  Hivemind operator UI, and the embedded Graph Memory UI use English by
  default. Existing French documentation remains available in `*.fr.md` guides.

- **Compaction configuration upgrade validation.** Before upgrading, replace
  any previously accepted non-finite `COMPACT_THRESHOLD` or value outside
  `(0, 1]` (including `0`, negative values, and values above `1`) with an
  appropriate finite value in `(0, 1]` (for example, `1.0` for the full
  resolved output budget), and any `BANK_FILE_MAX_SIZE` below `1` with a
  positive UTF-8 byte limit (for example, `15360`). Startup now fails closed
  for either invalid setting rather than silently weakening the
  compaction-admission signal or accepting a nonsensical per-file limit.

- **Bank-compaction and normal-consolidation safety converged.** Compaction
  prevalidates complete immutable batches before any DirectLocal write, retains
  verified preimages and readback diagnostics, and treats unresolved recovery as
  explicit. Normal consolidation accepts only a terminal closed JSON schema,
  validates a complete logical batch before persistence, and retains source
  notes on later failures.

### Fixed

- **Existing local spaces can become Project Mesh invitation sources.** The
  admin console supplies a server-owned source-readiness view and an explicit
  quiesced preparation action. It validates additive genesis objects before
  publishing `HEALTHY`; ambiguous or divergent state remains recovery-required
  and is never silently repaired. This is a one-way, quiesced maintenance
  operation, not an online or cross-process atomic conversion; operators must
  stop all same-space writers/jobs. It creates no `HELD` lease, and unsupported
  shared mutations remain fail-closed. Invitation creation remains a distinct
  action.

---

## [1.4.0] — 2026-08-07

> Hivemind OSS is strictly mono-tenant; the `space_id` allowlist is not a tenant
> boundary. Downstream extension seams are described in
> `docs/EXTENSION_POINTS.md`.

### Added

- **Release identity.** Hivemind reports runtime version `1.4.0`.

- **Bounded inference verification.** The OpenAI-compatible adapter supports
  shared request/token limits during explicitly budgeted verification. Ordinary
  runtime behavior is unchanged when that mode is absent. This support does not
  itself call a provider or establish live verification or certification.
- **Exact v1.4.0 inference matrix and bounded readiness check.** Hivemind now
  publishes one operator matrix for Cloud Temple, OpenAI, native Anthropic chat
  with Cloud Temple embeddings, and Gemini across consolidation, extraction,
  embeddings/query, health, proxy, safe errors, observability, and evidence.
  The hidden, authenticated `inference_self_test` is `manage`-only,
  single-flight per serving event loop and exact role-profile fingerprint,
  cached for five minutes, and limited to one zero-retry request per role with
  an eight-token chat ceiling. It is never invoked by public health checks. The
  accompanying guide provides an all-or-nothing `LLMAAS_*`
  migration and the bounded embedding-identity reindex journey. Deterministic
  conformance establishes `compatible`, not live verification of a hosted
  provider. Live evidence, when available, applies only to its exact source,
  models and configuration. See the
  [provider guide](docs/INFERENCE_PROVIDER_PROFILES.md) for the distinction and
  the bounded readiness check; table membership alone implies no certification.

### Removed

- **Obsolete compaction utility.** Retired
  `scripts/test_bank_compact.py`, an uncollected harness whose mocks no longer
  satisfied the production proxy contract. Its unique behavior now runs in the
  collected `tests/test_consolidator_compaction.py` suite.

### Fixed

- **Derived Graph/reindex convergence guards.** Legacy Neo4j `Document`
  records with an empty `source_path` are normalized in consumed, bounded
  startup batches before the composite uniqueness constraint is installed. A
  consumed versioned marker skips later graph rescans while each process still
  consumes a catalog read and verifies the exact semantic constraint after
  DDL; name conflicts without exact semantic enforcement, malformed state, and
  deadlines fail closed, exact legacy constraint names remain compatible, and
  backup imports cannot reintroduce legacy empty paths;
  reindex preflight errors use the canonical internal envelope; source reads
  are locally bounded; an AST-derived test requires every public async vector
  entry point that reaches the memory lock to use the reindex front gate; and
  cleanup failures poison later admissions without replacing task
  cancellation. These safeguards
  retain old targets and abandoned shadows and do not introduce online HA,
  crash resume, or general long-data lifecycle recovery.
- **Deleting a space now revokes its token access grants.** A successful
  `space_delete` removes the deleted ID from every active, revoked, and expired
  token allowlist, confirms zero references, and returns `deleted`; recreating
  the ID restores no previous access. An empty prefix with scopes remains
  non-destructive `not_found` by default because it may be an intentional
  future pre-grant. Only an explicit `recover_access_grants=True` retry for a
  known older or interrupted deletion performs grants-only recovery and returns
  `grants_cleaned`. Partial cleanup and concurrent or later grants continue to
  block reuse fail closed. Backup restoration copies data only, never token
  access; a global/bootstrap administrator must restore and explicitly
  re-grant intended tokens. Grant-removal audit events include the sorted
  canonical hashes of affected tokens.

### Changed

- **Bounded embedding reindex maintenance.** The hidden, `manage`-only,
  synchronous and non-idempotent `long_reindex(space_id)` operation can rebuild
  an embedded `reindex_required` projection from verified Neo4j/S3 source
  documents into an exhaustively validated Qdrant shadow. A process-local
  per-memory gate excludes mutations, and activation is one final atomic alias
  batch followed only by reads. Existing vectors are never source truth; old
  targets and abandoned shadows remain retained. Ambiguous transport or
  post-switch outcomes report possible activation and are never safe to retry
  automatically. Online reindex, HA fencing, crash resume, cleanup, and general
  long-data lifecycle remain out of scope.
- **Mid-memory consolidation prompts became English by default.** In 1.4.x,
  the main consolidation, duplicate-section merge, and compaction paths used
  English server-owned instructions. Users could set
  `CONSOLIDATION_LEGACY_FRENCH_PROMPTS=true` and restart to retain French
  prompts; that was the recommended migration for an existing French-language
  bank. The switch did not translate untouched content or rules. At release
  time, a general language selector was planned for v1.6.0; it was not a shipped
  feature. **Upgrading to 1.5.0:** the switch is removed and ignored. Read the
  1.5.0 upgrade checklist above and the
  [current language contract](docs/MCP_TOOLS_SPEC.md).
- **Process-scoped ASGI lifecycle is now explicit and fail-closed.** Hivemind
  Core and the embedded Graph Memory service use one shared outer lifespan
  guard with sticky startup/shutdown failures and exhaustive cleanup. Core no
  longer closes its process consolidator when an individual MCP session
  disconnects. A Graph Memory close failure is reported as
  `lifespan.shutdown.failed` (the already-started Uvicorn process still exits
  zero), and deployments that disable ASGI lifespan now refuse every request,
  including health and metrics. If an inner lifespan task dies after startup,
  the process fails closed but may remain listening; operators must recycle it
  through a health-aware supervisor or an explicit restart.

### Security

- **Patched Python runtime dependencies.** The core runtime now requires
  `cryptography` 50.0.0 or later, and the embedded Graph Memory image pins
  `cryptography` 50.0.0 plus `aiohttp` 3.14.3. These floors exclude
  CVE-2026-69247 and CVE-2026-69244 from the shipped dependency locks.

---

## [1.3.1] — 2026-07-22

> Hivemind OSS is strictly mono-tenant; the `space_id` allowlist is not a tenant
> boundary. Downstream extension seams are described in
> `docs/EXTENSION_POINTS.md`.

Upgrading from separate Live Memory and Graph Memory services is covered by the
[migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

### Added

- **Embedded Graph Memory Internet egress honors `PROXY_URL`.** When
  `PROXY_URL` is set, every Graph Memory request that can leave the local
  network uses the configured outbound proxy: extraction and embedding LLM
  calls (including retries and provider-health probes), both document-storage
  S3 clients, and the shared token-store S3 reader. Internal traffic — the
  Hivemind→graph-memory bridge, Neo4j, Qdrant, and container-local health
  checks — always stays direct, and no `HTTP_PROXY`/`HTTPS_PROXY` variable is
  exported. Proxy failure fails closed with no silent direct fallback, an
  invalid `PROXY_URL` refuses service startup, and logs, health output, and
  errors only ever show the proxy `scheme://host:port` origin.

---

## [1.3.0] — 2026-07-21

> Hivemind OSS is strictly mono-tenant; the `space_id` allowlist is not a tenant
> boundary. Downstream extension seams are described in
> `docs/EXTENSION_POINTS.md`.

Upgrading from separate Live Memory and Graph Memory services is covered by the
[migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

### Changed

- **Proxy-aware health probes and bounded LLM requests.** Public `/health` and
  authenticated `system_health` model probes now honor `PROXY_URL`. Startup
  rejects incoherent LLM output/context limits, and every consolidation
  provider call recomputes a bounded output budget from its current prompt.
- **Honest consolidation outcomes.** Consolidation results now distinguish
  `ok`, `error`, and `partial`, identify a failed batch when possible, expose a
  stable failure reason without leaking provider or storage diagnostics, and
  mark queue progress as done only after a fully successful result.
- **Race-safe `/live` bank selection.** The operator UI discards stale success
  and error responses after a newer file selection, a space switch, or an
  ABA re-selection, so an older request can no longer overwrite the current
  bank view.

- **Native CPython 3.14.6 arm64 CI gate.** Public CI now runs the complete Python
  suite on a native Linux arm64 runner with the exact interpreter used by the
  shipped images; image builds wait for that verification.

---

## [1.2.3] — 2026-07-21

> Hivemind OSS is strictly mono-tenant; the `space_id` allowlist is not a tenant
> boundary. Downstream extension seams are described in
> `docs/EXTENSION_POINTS.md`.

### Changed

- **Dependency and build-runtime refresh.** Pinned public Actions advance to
  `actions/checkout` 7.0.1 and `actions/setup-python` 7.0.0; the Hivemind and
  embedded Graph Memory images move to Python 3.14.6, the Hivemind builder moves
  to `uv` 0.9.30 on the same Python ABI, and the Graph lock now carries
  `boto3` 1.43.52 / `aiohttp` 3.14.2 with regenerated hashes.
- **Public documentation and onboarding hardening.** The English/French entry
  pages, deployment/security references, MCP contract, migration playbook,
  CLI examples, memory-rule templates, community files, and Codex/Claude Code
  guides now match the shipped permissions, async consolidation, embedded-long,
  Project Mesh two-node pairing, provider-model, backup/recovery, and tool
  exposure contracts. The standalone Cline guides are no longer shipped.
  The compatible `live` CLI group now calls the discoverable canonical
  `short_*` tools instead of emitting alias-discovery warnings.
- **Deterministic public documentation checks.** Link and surface checks now
  derive their inventory from the exact public-export policy, validate Markdown
  anchors and navigation across the staged surface, and guard the public MCP
  descriptions/input schemas against private project vocabulary and stale
  contracts.
- **Safer early-adopter defaults.** The local environment helper creates a
  mode-`0600` file with generated evaluation credentials; dependency inputs and
  container images are pinned, embedded Graph Memory installs from a
  hash-locked dependency set, and the operator recipe follows async
  consolidation to a terminal result before reading or projecting the bank.

### Security

- **Bootstrap minimum enforced at every service entrypoint.** Hivemind now
  refuses any `ADMIN_BOOTSTRAP_KEY` shorter than 32 characters, in addition to
  empty/default/known-weak values, from both the ASGI factory and CLI startup.

---

## [1.2.1-beta] — 2026-07-19

> Hivemind OSS is strictly mono-tenant; the `space_id` allowlist is not a tenant
> boundary. Downstream extension seams are described in
> `docs/EXTENSION_POINTS.md`.

### Added

- **Separated public CI and tag-release controls.** Public pull requests now
  run GitHub-hosted, read-only CI without package publication. The public tag
  release workflow verifies the tag commit and version before its protected
  environment can publish the image, emit SBOM and provenance attestations,
  and record the immutable image digest.
- **Project Mesh operator pairing.** The runtime is default-on and fails closed
  until operators configure a complete identity. Once configured, two
  administrators can pair an initialized source and a blank target in three
  actions: create an opaque one-time invitation, accept it on the target, then
  verify and approve it at the source. Invitations expire after 3,600 seconds;
  the services perform signed peer validation, bounded bootstrap transfer, and
  final activation. The normal operator experience is `/admin#/mesh`, while
  agent MCP discovery remains capped at 24 canonical tools and exposes no
  `mesh_*` tool. Failures after a membership transition stay in explicit
  recovery rather than rolling back silently.
- **Community contribution and support contract.** Public contribution,
  conduct, support, issue, and pull-request guidance now explains that `main`
  contains released snapshots, routes vulnerabilities to private reporting,
  requests reproducible evidence, and preserves contributor attribution for a
  subsequent release.

### Changed

- **Manager provisioning discovery.** Permission-aware MCP discovery now
  advertises the complete `space_create` → `token_create` →
  `space_invite_token` onboarding flow to `manage` and `admin` tokens. The
  existing fresh runtime guards remain authoritative; read/write stays at
  17/20 tools, manage/admin moves to 24/24, and every other operator tool and
  all Mesh operations remain hidden.
- **MinIO zero-byte S3 PUT compatibility.** Hivemind now omits
  `Expect: 100-continue` only for positively empty S3 bodies, before request
  signing. This prevents two zero-byte `space_create` sentinel writes from
  leaving a duplicate MinIO response on the persistent connection and delaying
  the commit-marker PUT until the client timeout; non-empty PUT behavior and
  stored bytes are unchanged.
- **Unified memory migration and agent setup documentation.** The public
  migration guide is now an operator-and-agent playbook that moves one space at
  a time, explicitly covers short notes, mid project files, derived long data,
  rollback checks, and the requirement for one new Hivemind token per agent.
  A new vendor-neutral agent setup guide provides a reusable project
  instruction block for one Hivemind MCP endpoint and the canonical
  `short_*`/`mid_*`/`long_*` tools.
- **Project Mesh default-on startup.** `HIVEMIND_MESH_ENABLED` now defaults to
  `true`. Startup still fails closed until an Ed25519 private key, public HTTPS
  URL, and display name are configured; no identity is generated automatically.
  Existing non-Mesh deployments must explicitly set
  `HIVEMIND_MESH_ENABLED=false` before upgrading.
- **embedded credential persistence now fails closed before readiness.**
  The default Compose topology adds an isolated, networkless, one-shot secret
  volume initializer with only `CAP_CHOWN`; the Hivemind container remains
  non-root with all capabilities dropped. Startup now atomically creates,
  persists, and registers one durable `internal-long` credential before serving,
  rejects unsupported/network filesystems and unsafe ownership/mode/link state,
  and recovers only its own crash-orphan temporary files. Concurrent starts and
  process death cannot publish different plaintexts, persistence failures never
  fall back to an in-memory credential, and an explicitly revoked or expired
  current credential is never reactivated or replaced implicitly. Existing
  affected installs must stop WAF/Hivemind before their first upgrade so the
  one-shot initializer repairs the retained named volume with no old process
  accessing it; the exact sequence is documented in `docs/DEPLOYMENT.md`. A
  blocking Linux/Docker CI proof now exercises the exact Compose capability
  profiles, root-owned volume repair, crash-orphan cleanup, fail-closed inputs,
  and plaintext continuity across Hivemind container recreation.
- **Space Detail preloading and direct tier actions.** The admin Space
  Detail now preloads its short notes, mid bank listing, long status, rules,
  backups, and (for admins only) access summary after loading the selected
  space, without polling. It replaces initial manual-load prompts with honest
  loading, empty, unavailable, and error states. The Short panel now offers a
  confirmed, space-scoped consolidation request; the Mid and Long panels expose
  a confirmed **Push mid → long** projection. Consolidation remains
  server-scoped and asynchronous, while long remains a derived, non-authoritative
  projection and volatile bank content is never opted in.
- **Reproducible admin-console checks and updated operator guides.**
  `scripts/admin_console_proof.py` exercises the real Docker stack through the
  WAF at desktop and narrow viewports. It checks data-backed views, layout,
  keyboard focus, vendored fonts, console/CSP errors, idle behavior and session
  cleanup. One-time secrets are masked before captures, and cleanup is limited
  to the harness's own resources. This is an operator-run Docker check, not an
  automatic CI result. English/French guides cover Dashboard, Spaces, Space
  Detail, Consolidation, Audit, Access and Operator tools. Console/CLI parity is
  directional, not a promise that every action exists in both interfaces.
- **Bounded writer scope and manager provisioning (breaking role
  migration).** `write` can now mutate only spaces in its persisted
  `space_ids` allowlist and is denied from `space_create`, token creation, and
  access grants. `space_create` now requires `manage`, revalidates persisted
  callers, auto-grants a non-admin manager, and uses a single-process
  prepare/grant/`_meta.json`-last commit sequence with typed partial/recovery
  state—never destructive automatic rollback. Matching retry is allowed only
  before any persisted scope reference is durable; afterward admin inspection
  and explicit cleanup are required first, including for the creating actor.
  Reusing an identifier fails closed while any token reference remains
  (including admin/revoked/expired entries), preventing an ABA recreation or
  later admin downgrade from silently restoring access. A successful deletion
  now removes those references itself; an absent prefix preserves possible
  intentional pre-grants unless an authorized operator explicitly resumes a
  known older/interrupted deletion with `recover_access_grants=True`. Deletion
  reprobes payload and removes `_meta.json` last, returning count-honest
  `partial` on uncertainty. It requires
  same-space writer/job quiescence because its lifecycle lock is not a
  universal mutation barrier.
  Managers gain two narrowly scoped direct MCP tools: `token_create` creates
  only canonical non-admin profiles with `space_ids: []`, returning plaintext
  plus its full canonical hash once; `space_invite_token` adds one accessible
  space to one active non-admin/non-internal token by exact
  `sha256:`+64-lowercase-hex hash, idempotently and without target disclosure.
  Delegated managers can themselves create arbitrary new spaces and further
  managers; existing-space invitations remain allowlist-bound. Global token
  CRUD and admin creation remain `admin_*` only; `admin_create_token` now also
  returns the full hash additively with its one-time plaintext and applies the
  same never-orphan partial-result contract after an ambiguous registry write.
  The token store is durably marked schema v2 after the one-shot legacy-v1
  empty-allowlist snapshot. V2 also requires admin `space_ids: []`: migration,
  create, and promotion clear dormant admin scopes; downgrade starts empty and
  only applies an explicit same-call scope change. Hivemind and Graph Memory
  reject a non-empty v2 admin scope, and new empty tokens are never widened on
  restart. No existing
  writer is promoted automatically: operators must explicitly upgrade trusted
  provisioners or use a separate manager. CLI, admin-console role gating,
  architecture, security, migration, integration, and public docs follow the
  same contract. The registered surface at this release is **61 names = 48 direct
  + 13 aliases across 8 categories**; see [tool exposure](docs/TOOL_EXPOSURE.md)
  for the current inventory.
- **Admin console Consolidation view and Operator tools.** The
  Consolidation view (`#/consolidation`) now renders real consolidation lanes
  from `bank_consolidation_queues` (per-space state, running-job progress as of
  the last refresh, queued/latest jobs), a job inspector backed by
  `bank_consolidation_status`, per-lane enqueue actions
  (`bank_consolidate` — "my notes" always scopes to the caller's agent, "all
  notes" is manage/admin only), and a stale-banks planning mode
  (`bank_stale_spaces`) with per-space and sequential all-spaces consolidation.
  The Operator tools views add Backups (`#/operator/backups`: global inventory,
  single- and admin all-spaces `backup_create`, typed-confirmation
  `backup_restore`/`backup_delete`) and Maintenance
  (`#/operator/maintenance`: per-space `bank_compact`/`bank_repair` with a
  dry-run-first two-step bound to the reviewed target, and admin-gated
  `admin_gc_notes` orphan-notes GC with explicit Dry run, Consolidate, and
  Delete-without-consolidation actions). Token purge
  stays in Access (cross-link only). All data comes from real APIs or an
  explicit unavailable state; there is no polling (manual refresh only), no
  mock data, and destructive actions require positive typed confirmation and
  never infer intent from empty form values. The console never sends the
  unsafe-recovery restore path (MCP-client only) and never performs a global
  garbage collection (a space selection is required).
- **Safe orphan-note GC writes and restored console modes.**
  `GCService` now proves every candidate space is `DIRECT_LOCAL` before the
  first GC mutation. Under the consolidation locks it revalidates before each
  notice, before handing the exact selection to the consolidator, and before
  each per-space delete batch. These are route-first guards, not an intra-call
  compare-and-swap guarantee. Healthy shared spaces fail closed as
  staged-not-implemented; unsafe, resync-required, and corrupt state retain
  their typed refusals with zero durable mutation. Consolidation is
  restricted to the exact selected note keys. A dry run returns the opaque
  `eligible_set_token`; delete requires it back as
  `expected_eligible_set_token` and refuses any exact-set drift, including an
  equal-count substitution. Successful and partial operations report actual
  processed/deleted/failed counts; `status:"partial"` is never presented as
  complete success. The console GC flow is again three-mode. Consolidation is
  an independently confirmed fresh scan; destructive delete is explicitly
  two-step: dry run, then the typed `delete <N> notes` challenge bound to the
  reviewed token.
- **Console stale-banks cache is bound to a unique session identity (fail
  closed).** The Consolidation view retains its stale-scan results across
  re-renders only while it can positively prove the same session via the
  authenticated `token_hash`; the non-unique `client_name` is never used as the
  owner marker, and an absent hash drops the cached rows unconditionally so one
  operator's stale banks can never be repainted for another. To keep that marker
  reliable, `system_whoami` now returns `token_hash` for token authentication
  independently of the best-effort token-store enrichment (a store failure no
  longer strips the only unique identifier). In-flight continuations are bound
  to the browser-session generation as described in the Security section.
- **Honest recent-audit view and admin MCP read tool.** The `/admin`
  `#/audit` route now renders real `admin_tool_call`, `login_success`,
  `login_failed`, and `auth_rejected` events from a bounded, per-instance
  in-memory ring, newest first, with manual refresh and client-side event/tool/
  client filters. Permanent scope copy states that the view is best-effort,
  console/auth-only since restart, not persistent or complete, and does not
  list individual MCP `/mcp` tool calls. `admin_tool_call` rows are labeled as
  requests, never outcomes.
- **MCP surface addition — `admin_audit_recent`.** The new admin-gated,
  read-only tool accepts `limit` (default 50, clamped `1..500`) and returns the
  full configured ring in one call with `entries`, `total`, `capacity`, and a
  fixed `scope_note`. `ADMIN_AUDIT_RING_SIZE` defaults to 500 and startup
  rejects values outside `1..500`. It adds one admin tool without a tier alias.
  The release's final tool inventory includes the manager-provisioning additions
  above; see `docs/TOOL_EXPOSURE.md` for the current complete surface.
- **Unified Space Detail operator view.** The admin console now gives
  each space a field-mapped detail view for short notes, mid-bank files, derived
  long state, rules, consolidation activity, access summaries, backups and
  permission-gated destructive actions, with the scoped preloading described
  above. Full-bank payloads are never requested, sensitive token data is
  admin-gated, destructive operations require explicit confirmations, and
  stale async responses are discarded after navigation. The long panel keeps
  Graph Memory visibly derived and non-authoritative and treats unsafe,
  resync-required, and unreachable-runtime states as fail-closed. Bound
  `graph_status` success responses gain the additive persisted
  `binding: "embedded"|"explicit"` classification so the console can hide
  managed embedded configuration without URL inference. Hivemind OSS remains
  strictly mono-tenant: `space_id` access is an allowlist, not a tenant
  boundary.
- **Admin console app shell and visual system rewrite.** The admin
  console (`/admin`) is rebuilt on a hash-routed shell (`#/dashboard`,
  `#/spaces`, `#/consolidation`, `#/audit`, `#/access`,
  `#/operator/backups`, `#/operator/maintenance`) with a shared view
  registry (`AdminRouter`/`AdminViews`). Visuals move to the Hivemind "Lattice"
  design system: a fixed dark
  sidebar, a light content canvas, a CSS design-token set, vendored WOFF2
  fonts (Space Grotesk / Hanken Grotesk / JetBrains Mono, served under
  `/static/fonts/`), an inline-SVG icon set, and shared components (tables,
  panels, pills, status dots, buttons, forms, toasts, and a single-modal
  architecture including a typed-confirmation destructive variant). The seven
  routes render real views or explicit unavailable/empty/error states, never
  mock data.
  Existing login/logout mechanics, cookie-only auth, and the `/health`
  version display are unchanged.
- **Dashboard and Spaces views now show real data.** The Dashboard
  (`#/dashboard`) and Spaces (`#/spaces`) placeholders from the initial shell are
  replaced with real views sourced entirely from `system_health`,
  `space_list`, `bank_consolidation_queues`, `admin_list_tokens`
  (admin-gated), and `bank_stale_spaces` (on-demand only). Dashboard adds a
  health card with drill-down, an identity summary, spaces/tokens tiles, a
  consolidation lanes summary, and a "recent memory activity" list derived
  client-side from the same consolidation-queues response (no extra
  request). Spaces becomes the primary index, with All/Consolidating/
  Attention filters (Attention calls `bank_stale_spaces` only when
  activated) and the existing create-space flow. No prototype fixture
  values ship; unavailable data renders an explicit unavailable/empty/error
  state instead. Backend contracts and console navigation are unchanged.
- **Timestamp display switches from `fr-FR` locale formatting to a
  locale-independent mono UTC format** (`YYYY-MM-DD HH:mm` with a visible
  "UTC" unit label and the full-precision original value in the tooltip).
  This is an intentional, operator-visible change — timestamps no longer
  depend on the browser's locale.
- Removed the orphaned `src/live_mem/static/img/logo-cloudtemple.svg` asset
  (zero references anywhere in `src/`) as part of the admin console rebrand;
  the browser favicon now uses the dedicated small-size Hivemind mark
  reduction (`src/live_mem/static/img/hivemind-favicon.svg`).
- **Access view (token and space-access management).** The admin
  console's inherited Tokens page is replaced by the redesigned **Access**
  view (`#/access`). It renders only real token metadata from
  `admin_list_tokens` — name, a `sha256:`-prefixed hash fragment with a
  copy-full-hash affordance, status (active / revoked / an "expired"
  derivation of the real `expires_at`), permissions, the `space_ids`
  allowlist, and email/owner — badges the current session and the reserved
  `internal-long` embedded-runtime credential, and preserves every existing
  flow: create (four inclusive permission presets; the plaintext token is
  shown exactly once and never stored, logged, or placed in an attribute),
  delta-only edit (add/remove individual space grants — the silent-revocation
  full-replacement mode is never offered), revoke, delete (revoked rows only),
  and both `admin_purge_tokens` modes behind typed confirmations. The real
  Hivemind token model is preserved exactly: `permissions`
  (read/write/manage/admin, inclusive) plus a `space_ids` allowlist — no
  per-tier rights are invented and space access is presented as an allowlist,
  not a tenant boundary. There is no token-rotation backend, so rotation is
  documented as create → verify → revoke instead of a fake atomic action, and
  the never-persisted "last used" timestamp is omitted rather than shown as
  live data. Read-only tokens still cannot operate the console. While an
  `admin_create_token` request is in flight the create flow is exclusive — the
  modal is non-dismissible and browser navigation (Back/Forward and address-bar
  hash edits) is pinned to the Access route until the one-time-secret handoff
  completes — so the plaintext is always delivered in the context that
  requested it, never orphaned by nor surfaced over a route change; and a
  stale cross-session response can neither repaint a prior session's secret nor
  re-enable a newer session's locked modal. The navigation pin is bound to the
  session that owns it, so a logout or session expiry mid-flight (which tears
  the modal down without running its cleanup) can never trap a later re-logged-in
  session on the old route; and because the pinned request cannot be aborted, a
  "Stop waiting" control lets the operator recover from a stalled create without
  a full reload — it still delivers the secret if the response arrives while the
  operator is still on the open create dialog, and otherwise (dialog dismissed,
  navigated away, or session changed) drops it and warns that a created token
  must be revoked, so a one-time secret never resurfaces after the dialog is
  closed. No server tool, permission gate, audit path, body-size limit, or
  Content-Security-Policy changed.

### Security

- **Audit-ring minimization and bounded redaction.** The ring stores
  exactly six metadata fields and never argument values (including concrete
  space IDs), tokens, rules, email/filter values, or tool outcomes. Unknown
  tools, invalid/secret-like argument keys, and Unicode control/format/
  surrogate characters are redacted; JSON-content budgets are 32 bytes per
  argument key, 64 for tool, 64 for client, and 24 for auth type, with at most
  16 keys plus an overflow marker and a final 900-byte serialized-entry cap.
  The append boundary never raises, the read requires `admin`, and a full
  500-entry maximal response is regression-proven below the 512 KB response
  limit without truncation.
- **XSS fix — admin console `showModal` title.** The admin console's shared
  modal component previously interpolated its `title` argument into the DOM
  unescaped, making any caller that passed attacker-influenced text (for
  example a token or space name) into a modal title a stored-XSS vector.
  The rebuilt `showModal` now escapes the title before rendering it. Every
  other new rendering path introduced by the initial shell rewrite was swept
  for the same class of bug (dynamic values into `innerHTML`, attribute
  interpolation, and values re-read from `dataset`).
- **Admin console session-expiry hardening.** Logging out and any 401
  response from `/api/tool` (session expiry) now fully wipe the console's
  client-side state before the login screen reappears: the content area,
  every in-memory cache, the sidebar identity block, any open modal (which
  could otherwise retain a one-time token secret), and the toast stack are
  all cleared. A monotonic browser-session generation now also binds each
  `/api/tool` request and post-login identity load to the cookie owner that
  started it: logout invalidates continuations before awaiting the server, and
  a delayed 401 or `system_whoami` response from an older session cannot wipe
  or repopulate a newer login. Cookie-mutating login/logout requests are also
  serialized so late `Set-Cookie` headers cannot overwrite a newer session.
  Previously, state could persist behind the login overlay and asynchronous
  work could cross a logout/re-login boundary.
- **Vendored admin console fonts served correctly.** The admin
  console's app-level Content-Security-Policy gains `font-src 'self'`
  (aligning it with the WAF's existing CSP), and `.woff2` files are now
  served with the correct `font/woff2` content type instead of falling
  back to `application/octet-stream`.
- **Admin console static-serving hardening.** `/static/*` requests
  carrying a leading `/` or `\`, an empty path, or `..` now always resolve to
  a generic, non-reflecting 404 inside the static route (never a silent
  fallthrough to the MCP handler). `_serve_file` gained an independent
  `realpath`-based containment check as defense in depth. The static 404 body
  no longer echoes the requested filename and now carries the same
  CSP/X-Frame-Options/X-Content-Type-Options/Referrer-Policy/
  Permissions-Policy header set as other HTML responses. No other route,
  status code, or response shape changed.

## [1.0.0-beta.1] — 2026-07-07

First public Hivemind release. This starts a separate version line; it does
**not** continue the inherited Live Memory `2.5.x` line preserved below.

> Hivemind OSS is strictly
> mono-tenant; `space_id` allowlist is NOT a tenant boundary; downstream
> extension seams are described in
> [docs/EXTENSION_POINTS.md](docs/EXTENSION_POINTS.md).
> Migration from separate Live Memory + Graph Memory deployments
> is covered in
> [docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md).

> **Pre-release — unstable public contract.** This is
> a **beta**: the public contract (MCP tool surface, configuration keys,
> on-disk layout) may still change between pre-releases and until `1.0.0`
> final, and pre-1.0 `MINOR` bumps may carry breaking changes. Release notes
> will state any such break explicitly.

### Release summary

Hivemind `1.0.0-beta.1` is the first public cut of the unified agent-memory
service: three memory tiers (short / mid / long) behind a single MCP facade
(58 tools — 45 historical + 13 canonical `short_*`/`mid_*`/`long_*` aliases),
the **embedded mandatory long runtime** (Graph Memory ontology engine with
Neo4j + Qdrant) shipped in the default compose stack with internal
auto-provisioning and a single Hivemind token authority,
the Mesh Sync V1 full-mesh all-ACK coordination runtime as the
protocol foundation (agent-level sharing of a space is available today;
instance-level federation is not yet operator-reachable), fail-closed
state-safety guards throughout, and release checks for documented capabilities,
provenance and a working deployment. The long tier stays derived and
non-authoritative: it is never on the commit / rollback / audit /
recovery path.

### Added

- **Embedded long auto-bind and provisioning.** A
  Hivemind space now binds to the embedded Graph Memory runtime with **no manual
  `graph_connect`**: the first `long_push` (write path) derives a deterministic
  `memory_id` from the `space_id`, provisions the embedded memory, and persists
  the binding. `long_status` stays read-only — it reports `bound: false` /
  `embedded: true` for an unbound space and never mutates state. Explicit
  `graph_connect` remains supported as an advanced override/diagnostic.
  - **Local-only secret, never at rest in shared state.** The embedded token is
    resolved from `LONG_EMBEDDED_TOKEN` or auto-generated (0600, local volume
    `hivemind_secrets`); the persisted `graph_memory` block stores a sentinel,
    never the live token — so raw `_meta.json` backups do not contain that token.
    New config: `LONG_EMBEDDED_URL`,
    `LONG_EMBEDDED_TOKEN`, `LONG_EMBEDDED_TOKEN_FILE`.
  - **Fail-closed & least-privilege.** The internal token is registered in the
    shared token store with `read,write` only (never admin), validated by the
    embedded runtime via the unified S3 token authority and
    revocable. Every resolved connection URL is SSRF-guarded before any client
    is built; malformed health, a missing secret, or an embedded-binding URL
    mismatch fail closed with no write.
- **Additive `hive_status_label` field on space read
  surfaces.** The `space_summary`, `space_export`, and `space_info` responses
  now include an additive `hive_status_label` field reflecting the unified-space
  product label `hive_status_label()`. It draws from the 6-value vocabulary
  `HIVE_STATUS_LABELS` (`not_a_space` / `local_only` / `hivemind_healthy` /
  `hivemind_blocked` / `unsafe` / `resync_required`) and is a **distinct value
  space** from the 4-value `hive_status` key of `hive_status()`.
  - **Fail-closed at the service layer.** When the Hivemind coordination state
    is corrupted (`node.json` / `members.json` / `node_status.json` unparsable
    or schema-invalid), the field is set to `"unsafe"` — never `"local_only"`
    or `"not_a_space"` — and the read surface never raises. A false "not a
    shared space" would re-open the legacy direct-write path and risk
    split-brain, so corruption surfaces as unsafe by design.
  - **Non-Hivemind spaces are unaffected.** A space with `_meta.json` but no
    `_hivemind/` marker reports `"local_only"`, and every other response field
    retains its previous shape (the field is purely additive).
  - **No change to the write path.** `space_update` continues to persist the
    full merged `_meta.json` document; no projected/lossy `_meta.json` is ever
    written. `graph_memory.token` remains absent from `space_summary` /
    `space_export` output (still masked in the export archive).

### Changed

- **Security and backup hardening of the embedded Graph Memory state.**
  - **Fixed a latent data-path bug in `long_push`/`graph_push`:** both
    `document_delete` sites (delete-before-reingest and ledger-scoped orphan
    cleanup) passed `filename`, but the real Graph Memory tool is keyed by
    `document_id` (UUID) — every delete silently failed against a real GM
    (each re-push then stacked a duplicate document). The bridge now resolves
    document ids from `document_list` and never deletes without positive
    mirror evidence: only docs with a null `source_path` are delete
    candidates (GM's `document_list` exposes `source_path` — a
    canonical document sharing a bank filename is never touched), a document
    without a resolvable id is skipped fail-closed (warning logged;
    re-ingest still proceeds; a skipped orphan stays in the `bank_mirror`
    ledger for retry), and multiple mirror ids for the same bank filename
    (duplicates inherited from the bug) are all replaced — pushes
    self-heal. Regression tests enforce the real document-ID contract.
  - **Embedded GM `document_delete` is now write-gated:** the vendored tool
    requires `check_write_permission` (after `check_memory_access`, before
    any deletion) — read-only tokens can no longer delete documents.
  - **Internal long token scope locked to exactly `read` + `write`:**
    `register_internal_long_token` rejects `manage`, `admin`, and any
    non-exact permission set fail-closed, and normalizes a pre-existing
    same-hash `internal-long` entry whose scope drifted back to exactly
    `read` + `write`.
  - **Backups:** a raw `BackupService.create()` snapshot of an embedded-bound
    space carries the `__embedded__` sentinel, never the live internal token
    (locked end-to-end by test); the Hivemind backup/restore module is
    structurally free of any Graph Memory edge (restoring Hivemind protocol
    state never consumes long graph state).
  - **Security guidance for the embedded topology:** internal services and
    trust boundary, sentinel-at-rest vs explicit-override backups, token
    lifecycle, and Graph Memory-native
    backups documented as long-runtime-only and never Hivemind protocol
    recovery truth, plus operator-hardening checklist items
    (NEO4J_PASSWORD, no host ports on internal services, `hivemind_secrets`
    volume protection, `LOCALHOST_AUTH_BYPASS=false` / `ADMIN_BOOTSTRAP_KEY`
    unset).

- **Release smoke requires the embedded long
  runtime.** `scripts/release_smoke.sh` no longer accepts a
  disabled long tier as a valid release result: the legacy disabled-state
  shapes (`disabled`, `long_disabled`, `not_configured`,
  `not_connected`) are explicit failures. The smoke now defaults to the WAF
  entrypoint (`:8080` — the only public entry in the shipped compose
  topology), sends the required `description` on `space_create`, seeds a
  canonical bank file via `mid_write`, then proves the embedded runtime
  end-to-end: a real `long_push` (binds the space via auto-provision;
  asserted `pushed >= 1` and `errors == 0`), a `long_status` asserted
  `connected` **and** `reachable`, and a `long_ingest` dry-run asserted to
  return a non-empty plan echoing the `source_path`. A disabled long tier fails
  the check. Long stays derived and
  non-authoritative — the smoke asserts product presence, not protocol
  authority.

- **`backup_restore` refuses shared-space targets by default and always refuses
  corrupt coordination state.**
  - A new refuse-by-default guard classifies the target space via the
    read-only `hive_status_label` before any copy. If the label is
    `hivemind_healthy` / `hivemind_blocked` / `unsafe` / `resync_required`, the
    restore is refused with a blocking `status: "error"` response
    **unless** the new additive `unsafe_recovery=True`
    parameter is passed. Corruption (`CorruptedStateError` on
    node/members/node_status.json) is refused **fail-closed regardless** of the
    flag.
  - This closes the **orphan-coordination gap** (`_hivemind/` present,
    `_meta.json` absent ⇒ label `unsafe`) that the inherited
    `_meta.json`-exists check would have let through, clobbering orphaned
    coordination state.
  - This is a read-only admission guard: it does not repair `_hivemind/`
    coordination fields or implement a complete shared-space recovery
    transaction. The unsafe flag is not an automatic repair mechanism.
  - The MCP `backup_restore` tool gains an additive `unsafe_recovery: bool =
    False` parameter (default unchanged behavior); the existing `confirm=True`
    gate is unchanged. The success / `not_found` / inherited "space exists,
    delete first" response shapes are unchanged; the new hive-aware refusal is a
    new `status: "error"` variant.

- **Tag and image consistency checks.** On a `v*`
  tag, the build workflow now refuses publication when the tagged commit is
  not reachable from `main` or when the tag does not match the `VERSION`
  file (`v${VERSION}` == tag), and `:latest` is only published for **stable**
  tags — a pre-release like `v1.0.0-beta.1` never becomes `:latest`.

### Fixed

- **embedded Graph Memory document storage now honors
  `S3_SIGNATURE_MODE`.** The vendored `StorageService` hardcoded SigV2
  for every data operation; on `sigv4` installs (MinIO — no SigV2 support,
  AWS S3 — SigV2 deprecated) the embedded long runtime broke twice: GM
  `system_health` failed its S3 probe (so the first `long_push` refused with
  "embedded runtime unavailable (health)") and any ingest failed at the first
  S3 upload step with `SignatureDoesNotMatch`. The storage clients now mirror
  Hivemind's `S3_SIGNATURE_MODE` with the exact validator contract
  (`dual` default — byte-identical legacy Dell ECS wiring; `sigv4` — the
  SigV4 client serves every operation; unknown values fall back to `dual`),
  `core/__init__.py` re-exports are lazy (PEP 562, mirroring the
  `auth/__init__.py` treatment), and a structural guard forbids any vendored
  module from hardcoding a boto3 `signature_version` without consulting the
  shared mode. The MinIO/SigV4 deployment smoke covers the fixed storage path.
- **Release smoke recognizes successful note creation.**
  `scripts/release_smoke.sh` checks the actual `short_note` success status,
  `created`, instead of rejecting a healthy stack because it expected `ok`.
- **Executable onboarding and migration documentation.** README clone links
  and badges identify Hivemind; the FAQ explains the mandatory embedded long
  runtime. Deployment and migration guides cover first-token bootstrap,
  shared-space restore limitations and operator hardening. At this beta's
  release, Project Mesh provided the protocol foundation and agent-level
  sharing; instance-level federation was not yet operator-reachable.
- **Tests work with SigV4 operator environments.** Proxy tests now explicitly
  select the signing mode they exercise, eliminating false failures when the
  caller's environment selects `S3_SIGNATURE_MODE=sigv4`.

---

## Inherited Live Memory history (provenance)

The entries below pre-date Hivemind and describe the inherited **Live Memory**
product line (`2.5.x` and prior). Selected historical release notes are retained
here for provenance. Original French entries are marked by their French
section headings. These versions, configuration instructions, audit assessments
and future-work statements belong to Live Memory at the stated dates, not to
the current Hivemind release. In particular, Live Memory `1.5.0` below is a
different product version from Hivemind `1.5.0` above.

Hivemind's separate version line started at `1.0.0-beta.1`; `VERSION` records
the current release. Use the current [deployment guide](docs/DEPLOYMENT.md),
[security guidance](docs/SECURITY.md) and
[migration guide](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md), not these historical
entries, for present-day operations and guarantees. Original upstream licenses
and attribution remain documented in [Third-party notices](THIRD_PARTY_NOTICES.md).

The non-claims fence below keeps historical product statements distinct from
the current release's guarantees; it does not certify the imported text as
public-ready.

<!-- non-claims -->

---

## [2.5.2] — 2026-06-07

### Fixed

- **Admin console — space creation no longer fails with "Empty response".**
  - **Root cause (infrastructure, not application code).** The admin console
    proxies every tool call through `POST /api/tool`, which is routed
    **through** the Coraza WAF (OWASP CRS). When creating a space with
    Markdown rules, that content travels in the request body and trips CRS
    XSS/SQLi heuristics — notably the `<` characters in the default rules
    (`activeContext.md < 8 KB`, `< 15 KB`) and the word `delete`
    (`delete sections superseded…`). The cumulative anomaly score crossed
    the threshold (5), Coraza returned a **403 with an empty body**, and the
    web UI surfaced it as `space_create` failing with *"Empty response"*.
    This is why `space_list` worked but `space_create` (with rules) did not.
  - **Fix.** `waf/Caddyfile` now excludes the **request body** of
    `/api/tool` from CRS inspection
    (`ctl:requestBodyAccess=Off` scoped to `REQUEST_URI @beginsWith
    /api/tool`). The endpoint is already gated by an HttpOnly cookie **and**
    the `write` permission and only proxies structured `{tool, arguments}`
    calls, so this mirrors the trust rationale already applied to `/mcp*`.
    Rate-limiting, body-size limits, and URI/header inspection (path
    traversal, scanners) remain active.
  - ⚠️ **Requires restarting/recreating the WAF container** for the change
    to take effect (`docker compose restart waf`). The Caddyfile is
    bind-mounted (`./waf/Caddyfile:/etc/caddy/Caddyfile:ro`), so **no image
    rebuild is needed** — Caddy re-reads it on restart.

### Added

- **Admin console — Owner field on "Create Space" is now a suggestion list.**
  - The free-text `Owner` input is paired with a `<datalist>` populated from
    **active token holders** (names deduplicated and sorted). Free-text entry
    is still allowed for owners that have no token.
  - Stored value is the **token name** (consistent with the Owner column
    rendering). `owner` remains optional and purely informational
    server-side — it has never been able to cause a creation failure.

### Changed

- `waf/Caddyfile` — new Coraza rule `id:900500` scoping
  `requestBodyAccess=Off` to `/api/tool`.
- `src/live_mem/static/js/admin-app.js` — new `ownerOptionsHtml()` helper;
  `showCreateSpace()` renders the Owner `<datalist>`.

---

## [2.5.1] — 2026-06-05

### Added

- **Web UI `/live` — selected space persisted in URL query string.**
  - The dropdown selection is now reflected in `?space=<space_id>` on the
    current page via `history.replaceState` — no extra history entry is
    pushed per change.
  - On page load (whether via cookie auto-resume or fresh login), if the
    URL carries `?space=<id>` **and** the space appears in the user's
    accessible list, the dropdown is pre-selected and the space is loaded
    automatically.
  - Enables: refresh-safe selection, multi-tab workflows (one space per
    tab), and shareable links between devices/teammates.
  - Logging out clears the query string so a stale `?space=` does not
    survive across sessions on the same device.
  - Unknown / unauthorized space IDs in the URL are silently ignored
    (dropdown stays on `-- Space --`).

### Changed

- `src/live_mem/static/js/app.js` — `fillSpaceSelect` is now paired with a
  new `applySpaceFromUrl()` helper called once after the initial space list
  load in both `doLogin` and `checkToken`. The recurring `refreshSpaceList`
  still preserves the in-memory selection unchanged.

### Fixed

- **No double refresh cycle at startup.** `applySpaceFromUrl()` is now
  `async` and reports whether it loaded a space; `doLogin` / `checkToken`
  arm the recurring refresh themselves only when the URL did **not**
  auto-load a space (otherwise `loadSpace()` already armed it).
- **Stale-response guard in `refresh()`.** The target `space_id` is captured
  before the notes/bank/info calls fire and re-checked before the results are
  applied, so a late response for a space the user already switched away from
  is dropped instead of rendering into the current space's UI.

---

## [2.5.0] — 2026-06-03

### Added

- **Advanced workspace rules template**
  rewritten as a **generic template** for workspaces connected to **both**
  Live Memory and Graph Memory. Four placeholders (`{LIVE_MCP_SERVER}`,
  `{SPACE}`, `{GRAPH_MCP_SERVER}`, `{GRAPH_MEMORY_ID}`); no ontology /
  entity classification declared on the agent side (Graph Memory server
  concern); no tokens or endpoints. The `{LIVE_MCP_SERVER}` placeholder
  was added to disambiguate when two MCP servers expose homonym tools.
  Now includes an explicit rule **"Never push `activeContext.md` or
  `progress.md` to Graph Memory"** and a complete responsibility
  separation table (Memory Bank / Graph Memory / repository files).
- **Live ↔ Graph architecture note** added to README and README.fr.
  Codifies the two
  invariants: *"Graph Memory complements the bank; it does not replace it."*
  and *"Graph Memory localizes; canonical repository files confirm."*

### Changed

- **`graph_push` MCP tool docstring** clearly marks it as
  **"Advanced / debug — NOT for routine flows"**, explains why the Memory
  Bank must not be indexed wholesale into Graph Memory, points to the
  canonical-repository-document agent-side ingestion pattern, and lists
  the two acceptable usages (one-off graph bootstrap, explicit debug /
  migration). Behaviour was **unchanged** in this release: this was documented
  usage guidance, not an implemented server-side guardrail.
- **Integration guides** (Cline / Claude Code / Codex, EN + FR) now
  surface the two workspace rules templates and tell the agent **which
  one to pick** depending on whether Graph Memory is wired in.
- **Project metadata**: VERSION bumped to `2.5.0`, README badges, footers,
  and ARCHITECTURE/Graph-bridge section updated accordingly.

### Notes

- **No runtime behaviour change** in this release. The Live Memory
  consolidator still updates only the Memory Bank; `graph_push` is
  unchanged at the code level. v2.5.0 is purely a doctrinal /
  documentation release that finalises the Live Memory + Graph Memory
  responsibility separation. Server-side guardrails were planned for the
  historical Live Memory v2.6.0+ line, not delivered by this release.

---

## [2.4.0] — 2026-05-22

### Added

- **`bank_stale_spaces` MCP tool** — read-only supervision tool that identifies
  memory banks whose consolidation has fallen behind:
  - Signature: `bank_stale_spaces(min_notes: int = 5, min_age_days: int = 5, space_ids: str = "")`.
  - A space is `stale` iff `live_notes_count >= min_notes` **AND**
    `oldest_note_age_days >= min_age_days` (both inclusive).
  - Lightweight S3 listing (`list_objects`, no content fetched). Oldest note
    age derived from the deterministic timestamp prefix of the filename
    (`YYYYMMDDTHHMMSS_…`), not S3 `LastModified`.
  - Returns `spaces` (filtered + sorted by notes_count DESC, age DESC),
    `scanned` (every inspected space with `is_stale` flag), and `denied_spaces`.
  - Displayed `oldest_note_age_days` is **truncated** (never round-to-nearest),
    so the UI cannot show an age that exceeds the real age at the threshold
    boundary.
- **CLI `bank stale-spaces`** (Click and interactive shell):
  - Flags: `--min-notes N`, `--min-age-days N`, `--space-ids CSV`, `--consolidate`, `--json`.
  - `--consolidate` chains `bank_consolidate` over every space reported stale.
- **Admin web console `/admin` → 🚨 Stale Banks**:
  - New sidebar category with live filter inputs (`Min notes`, `Min age (days)`)
    and Refresh button.
  - Table of stale spaces with color-coded age badges (blue / orange / red
    above 7d / 14d).
  - Per-row `▶ Consolidate` action and global `▶ Consolidate all stale` action
    (with confirmation + bulk-result modal showing per-space job IDs).
- **Bank tool count**: 10 → 11 tools. Total MCP tools: 42 → **43** (7 categories).

### Changed

- **README inventories** — refreshed Admin and Bank tool counts so the main
  MCP matrix and repository tree both match the 43-tool server inventory.
- **`.env.example` and configuration docs** — aligned consolidation defaults
  with code (`CONSOLIDATION_MAX_NOTES=200`, `CONSOLIDATION_BATCH_SIZE=5`) and
  documented cooldown, validation, response, and admin API body-size settings.
- **MCP `serverInfo.version`** — now reports Live Memory's application version
  from `VERSION` instead of falling back to the installed `mcp` SDK package
  version.

## [2.3.0] — 2026-05-21

### Added

- **`bank_consolidate` no-auto-polling contract** — the async job
  acknowledgement now carries a machine-readable contract telling callers not to
  watch/poll automatically:
  - New payload fields: `next_action="return_to_user_without_polling"` and
    `polling={recommended:false, mode:"manual_only", status_tool:"bank_consolidation_status", instruction:…}`.
  - Human-readable `message` field rephrased to make the call-once intent
    explicit on both `running` and `queued` payloads.
  - `bank_consolidation_status` is reclassified as a manual-only status check;
    clients must not call it automatically after every `bank_consolidate`.
  - Docs updated: `MCP_TOOLS_SPEC.md`, `CONCURRENCY.md`, `CONSOLIDATION_LLM.md`,
    `FAQ.md`, `README.md`, integration guides (Claude Code, Cline, Codex).

### Changed

- **FR docs retranslated** from latest EN sources (drift accumulated since v1.9.0):
  `FAQ.fr.md`, `README.fr.md`, `CLAUDE_CODE_INTEGRATION.fr.md`,
  `CLINE_INTEGRATION_GUIDE.fr.md`, `CODEX_INTEGRATION.fr.md`.

## [2.2.0] — 2026-05-19

### Added

- **Async consolidation queue** — `bank_consolidate`
  is now asynchronous: it enqueues a background job and returns immediately with a
  `job_id` and `queue_position`. Jobs are processed FIFO per space with one background
  worker per active space. Same-space requests are serialized instead of rejected with
  `conflict`. Duplicate pending jobs for the same agent/space are coalesced.
  - New `ConsolidationQueueService` singleton (`core/consolidation_queue.py`, 327 lines):
    FIFO queue, coalescing, worker per space, progress callbacks.
  - New `progress_callback` and `enforce_cooldown` parameters on `ConsolidatorService.consolidate()`.
  - `space_info` now includes `consolidation_queue` summary.
  - Queue durability is `in_memory_best_effort`: jobs are not persisted across process restart.
- **`bank_consolidation_status`** (42nd MCP tool) — Tracks an in-memory consolidation
  job returned by `bank_consolidate`. Returns `queued`, `running`, `succeeded`, `failed`,
  or `not_found`. Read permission required on the job's space.
- **`bank_consolidation_queues`** (42nd MCP tool) — Read-only view of consolidation
  lanes per space: lane state, running job, queued jobs, latest history, batch config.
  Accepts optional CSV `space_ids` filter. Exposed via `/admin` UI.
- **Admin console — Consolidation Lanes UI** — Dashboard and Explorer in `/admin` now
  display per-space consolidation lanes with lane state badges, running job progress
  (notes/batches), queue depth, and Consolidate buttons (all notes / my notes).
- **CLI support** — New Click commands `bank consolidation-status <job_id>` and
  `bank consolidation-queues [space_ids]`. Shell subcommands `bank consolidation-status`
  and `bank consolidation-queues`. Rich display functions `show_consolidation_job` and
  `show_consolidation_queues`.
- **12 tests** (`tests/test_consolidation_queue.py`) — Covers enqueue, coalescing,
  FIFO ordering, worker lifecycle, progress callbacks, trim history.

### Changed

- **Bank tool count**: 8 → 10 tools (+ `bank_consolidation_status`, `bank_consolidation_queues`).
  Total MCP tools: 40 → **42** (7 categories).
- **`bank_consolidate` behavior**: returns `{"status": "running"|"queued"}` with `job_id`
  instead of blocking until completion. Caller contract: call once at session end and
  return to the user — do not wait for completion and do not watch/poll automatically.
  `bank_consolidation_status(job_id)` and `space_info` remain available for explicit
  manual status checks only.
- **FAQ.md**: "conflict" → "queued" language updated.

## [2.1.0] — 2026-05-18

### Added

- **`S3_SIGNATURE_MODE` setting** — New configurable S3 signature strategy. Two modes:
  - `dual` (default, unchanged behavior): SigV2 for PUT/GET/DELETE/COPY,
    SigV4 for HEAD/LIST. Required for Dell ECS Cloud Temple.
  - `sigv4`: SigV4 for all operations. Required for MinIO (no SigV2 support),
    AWS S3 (SigV2 deprecated since 2018), and any modern S3-compatible provider.
  Strictly retrocompatible — default `dual` preserves byte-identical boto3
  client configuration. Internal refactor: `_client_v2`/`_client_v4` renamed
  to `_client_data`/`_client_meta` for clarity. 4 new tests in
  `TestS3SignatureMode`.
- **Claude Code integration guide** (FR/EN) — `CLAUDE_CODE_INTEGRATION.md`
  and `.fr.md`. Covers CLI method, JSON config, tool
  whitelisting, `CLAUDE.md` template, multi-agent workflows, troubleshooting,
  and Claude Desktop configuration.
- **Codex integration guide** (FR/EN) — `CODEX_INTEGRATION.md` and `.fr.md`.
  Covers `.codex/config.toml` configuration, `AGENTS.md` instructions, and
  the 3-step workflow (startup/work/consolidate).

### Fixed

- **1Password / LastPass pollution on `/admin` and `/live`** — Password managers
  injected icons and popups into form fields, cluttering the UI. All 17 `<input>`
  elements now carry `data-1p-ignore` (1Password) and `data-lpignore="true"`
  (LastPass) attributes across `admin.html`, `admin-app.js`, and `live.html`.

---

## [2.0.2] — 2026-05-16 (Admin Console Security Hardening)

Security hardening for the historical Live Memory admin console.

### Fixed

- **XSS via attribute injection**: `esc()` in `admin-app.js`
  now escapes `"` → `&quot;` and `'` → `&#x27;`, preventing token names or
  descriptions from breaking out of HTML attributes.
- **Exception message leakage**: `/api/tool` now uses
  `safe_error()` instead of bare `str(e)`, preventing exposure of internal
  file paths, S3 endpoints, and stack traces to the client.
- **Security headers without the WAF**: `_serve_file()` now adds
  `Content-Security-Policy`, `X-Frame-Options: DENY`, `X-Content-Type-Options`,
  `Referrer-Policy`, and `Permissions-Policy` headers on all HTML responses
  (defense-in-depth, protects direct port 8002 access).
- **Request body size limit**: `/api/tool` now enforces
  `API_TOOL_MAX_BODY_BYTES` (default 1 MB, configurable). Returns `413`
  if exceeded, preventing memory exhaustion without WAF.
- **Permission gate**: `/api/tool` now requires
  `write` permission minimum. Read-only tokens get `403 Forbidden`.
  ⚠️ **Breaking change** for read-only tokens using the admin console
  (use `/live` for read-only viewing instead).
- **Tool-call audit trail**: `/api/tool` now emits a
  dedicated `admin_tool_call` audit entry with tool name, argument keys,
  and client identity before execution.
- **Direct-call error handling**: Added regression tests for
  `call_tool_direct()` covering unknown tools and uninitialized state.

### Added

- **Admin-console security regression tests** cover attribute escaping,
  safe errors, headers, request limits, permissions and audit events.
- **`API_TOOL_MAX_BODY_BYTES`** setting in `config.py` (default 1 MB).

### Limitations at this release

- The raw token was stored in an HttpOnly, SameSite=Strict cookie, not a
  server-side session store. Cookie flags do not make a stolen token harmless.
- Admin-console HTML and the login form were publicly readable; tool actions
  still required authentication and the permission gate above.
- There was no separate CSRF token mechanism; the interface relied on
  SameSite=Strict cookies and JSON requests. This records the historical design,
  not a present-day security approval; use the current security guide.

---

## [2.0.1] — 2026-05-16 (Admin Console `/admin`)

**⚙️ Admin Console** — Full web administration interface for all 40 MCP tools,
with Dashboard improvements and maintenance UX overhaul.

### Added

- **Admin Console (`/admin`)** — New web interface exposing all 40 MCP tools via
  an internal proxy (`call_tool_direct()`). Backend: `POST /api/tool` route with
  auth middleware. Frontend: 4 files (`admin.html`, `admin.css`, `admin-api.js`,
  `admin-app.js`), dark theme, 7 sidebar categories (Dashboard, Spaces, Tokens,
  Explorer, Backups, Graph Bridge, Maintenance), dynamic typed forms, pretty
  modal results, CSP-compliant (event delegation via `data-action`).
- **Dashboard identity bar** — Compact 1-line bar showing current client name,
  auth type badge, and permission badges. Non-redundant with stat cards.
- **Health drill-down** — Health card is now clickable, opening a pretty modal
  with detailed service status (S3/LLM latency, model, bucket).
- **Upload Rules** — "📤 Upload New Rules" button in the Rules modal for each
  space. Supports file picker (`.md`) via FileReader or direct paste in textarea.
  Calls `space_update_rules` via the admin proxy.
- **Backup enrichments** — `backup_list` enriched with `files_count`,
  `total_size`, `description` from `_meta.json`. Dynamic columns in table.
  "Backup All" button for global snapshots.
- **Space chips** — Visual checkbox grid for token space management, with delta
  auto-calculation (add/remove).

### Changed

- **System section removed from sidebar** — Health/About/WhoAmI info merged
  into Dashboard (System was 8th category, now 7). No more redundant data.
- **Maintenance refactored** — Replaced 5 independent cards (with 4 duplicate
  space selectors) by a compact action list: 1 shared space selector in header,
  each tool = 1 row with icon + description + inline options + action button.
  Separated by accent dividers between bank ops / GC / token purge.
- **Pretty modals** — `renderPretty()` for `space_info`, `space_rules`,
  `space_summary`, and maintenance results. Structured key/value tables instead
  of raw JSON dumps.

---

## [2.0.0] — 2026-05-15 (Web UI improvements)

**🖥️ Web UI improvements & E2E hardening** — CSP compliance, dynamic space
list, health indicator, bank tab overflow fix, and E2E test updates for v2.0.0
breaking changes.

### Fixed

- **CSP violation in `bank.js`** — inline `onclick="selectBank(...)"` handlers
  replaced with `addEventListener` + `data-filename` attributes to comply with
  `script-src 'self'` Content Security Policy.
- **Bank tabs overflow** — `.bank-tabs` now uses `flex-wrap: wrap` with
  `max-height: 4.5rem` and vertical scroll, replacing the invisible horizontal
  scroll. Handles spaces with 20+ bank files gracefully.
- **Space list not dynamic** — new `refreshSpaceList()` function in the
  auto-refresh cycle. New/deleted spaces appear automatically without page
  reload. Timer now starts on both `doLogin()` and `checkToken()` (page reload
  with valid cookie), and `loadSpace('')` no longer kills the timer.
- **Missing favicon** — added inline SVG emoji (🧠) `<link rel="icon">` to
  prevent 404 on `/favicon.ico`.
- **E2E test `bank_delete`** — added `confirm=True` parameter to match v2.0.0
  breaking change requiring explicit confirmation for destructive operations.

### Added

- **Version display in header** — `v2.0.0` badge loaded from `/health` endpoint
  (public, no auth needed), displayed next to "Live Memory" in the header bar.
- **Health status indicator** — the status dot now reflects the real `/health`
  endpoint status: 🟢 healthy, 🟠 degraded, 🔴 unhealthy. Clock always visible.
- **Health tooltip on hover** — hovering the status dot/clock shows a floating
  tooltip with full service details (S3, LLMaaS status, latency, bucket/model
  info, version).
- **`--pause N` flag in E2E test script** — `python scripts/test_recette.py
  --pause 10` inserts a N-second delay between key steps (space creation, notes,
  consolidation, bank read, cleanup), allowing real-time observation on `/live`.
  Compatible with `--step` (interactive) and `--no-cleanup`.

### Changed

- **Auto-refresh runs globally** — the refresh timer now persists across space
  selection/deselection. Only `doLogout()` stops it.
- **Web UI fully translated to English** — all user-facing strings in `live.html`,
  `app.js`, `api.js`, `bank.js`, `timeline.js`, `dashboard.js` switched from French
  to English (~40 strings). Date labels use `en-US` locale. HTML `lang="en"`.

---

## [2.0.0+] — 2026-05-15 (post-2.0.0)

**Optional consolidation diagnostics**: post-pass validation
(`unattributed_claims_count`) and the `[inféré]` marker for inference
traceability. These additions did not change the version number and were
**opt-in** (zero impact for existing deployments unless enabled).

### Added

- **Post-consolidation validation pass** (`src/live_mem/core/consolidator.py`):
  new `_validate_unattributed_claims()` function comparing the bank
  before/after each consolidated batch and counting "claims" (numeric
  metrics, dates, versions, PR/issue refs, strong status keywords) that
  are neither sourced from a batch note nor explicitly tagged `[inféré]`.
  **Code-only approach** (regex + per-line diff): deterministic, zero
  additional LLM tokens, observable via the `validation` field of the
  `bank_consolidate` response.
- **SYSTEM_PROMPT rule #8 — `[inféré]` markers**: the LLM consolidator
  must now annotate every fact produced by transitive inference (rule #7)
  with the `[inféré]` marker. The marker serves as explicit attribution
  and ensures the validation pass does not flag those lines as unsourced.
  At this historical release, the SYSTEM_PROMPT remained French, like the
  seven rules introduced in Live Memory v1.9.0. Hivemind 1.5.0 uses English
  server-owned prompts; see its upgrade checklist above.
- **New opt-in ENV vars** (safe defaults, disabled by default):
  - `CONSOLIDATION_VALIDATION_ENABLED=false` — enables the validation pass
    and the addition of the `validation` block in the MCP response.
  - `CONSOLIDATION_VALIDATION_MAX_EXAMPLES=20` — bounds the number of
    unsourced-claim examples returned (protects the payload size).

### Fixed

- **`_METRIC_RE` regex**: added `(?=\W|$)` to correctly match metrics
  ending with `%` (e.g. `80%`), since `\b` is inoperative between `%`
  and a space. Added `[.,/]\d+` in the numeric pattern to match
  `171/171` as a single metric.
- **`_STATUS_KEYWORDS`**: enriched with French inflected forms (feminine
  singular/plural: `fermée`, `résolue`, `mergée`, `publiée`, `déployée`,
  `validée`, etc.) because Python's `\b` requires a `\w↔non-\w` boundary
  at word-end, which does not work for accented roots followed by `e`.

---

## [2.0.0] — 2026-05-15

**Security hardening release** — fixes for browser rendering, credentials,
permissions, input validation and dependency security.
Breaking change: requires `mcp[cli]>=1.27.0`, drops `httpx-sse`, and
introduces a new `/api/login` + `/api/logout` cookie auth flow for the
web UI (the bearer header still works for agents).

### Security fixes

#### Critical
- **Stored XSS via bank filename** (`static/js/bank.js`) :
  filename was injected unescaped into `innerHTML`. Now `esc(name)` is
  applied systematically, and the server refuses dangerous chars
  (`< > " ' \\` + control chars) in `bank_write` filenames.

#### High
- **SSRF in `graph_connect`** : new helper `_validate_gm_url()`
  blocks non-HTTP schemes, private/loopback/link-local IPs and cloud
  metadata endpoints (169.254.169.254) before any HTTP call or S3 persistence.
- **Graph Memory token leak in space_export/backup_download** :
  new `mask_meta_secrets()` helper applied to every code path exposing
  `_meta.json` (REST API, `space_export`, `backup_download`).
- **Bearer token in localStorage** : migrated to an HttpOnly cookie
  via `/api/login` + `/api/logout`. Page JavaScript cannot read the cookie;
  this does not prevent an XSS from making authenticated requests.
- **CSP `'unsafe-inline'` on `script-src`** : removed.
  CDN whitelist (`unpkg`, `jsdelivr`) also removed.
- **CDN dependency for marked.js** : vendored locally in
  `static/vendor/` (marked@12.0.2 + DOMPurify@3.1.6) with SHA-384 hashes
  documented in `static/vendor/README.md`.
- **Broken `gc.py`** : `live.write_note(agent=...)` removed
  in v0.8.1 but still called by GC. Replaced with new
  `_write_gc_notice()` writing directly to S3 with the orphan agent's
  identity in the front-matter.
- **`marked.parse()` without sanitization** : DOMPurify applied
  systematically to all output of `marked.parse()`. Eliminates the second
  XSS vector described here (malicious Markdown in notes or bank files).

#### Medium
- **`_fresh_token_store` ghost permissions** : new
  `invalidate_token_in_store()` called after every token mutation
  (revoke, delete, purge, update, bulk_update) prevents long-running
  operations from seeing stale permissions post-revocation.
- **Bootstrap-key fallback documented** in `update_fresh_token()`; token
  handling behavior was unchanged.
- **`backup_id` regex validation** : new `_parse_backup_id()`
  validates `space_id` regex + ISO timestamp format before any S3 access.
- **Anti-erasure rewrite guard** : the consolidator now
  refuses any `rewrite` operation that shrinks the file by more than 70 %
  (suspect prompt injection). The original file remains untouched and the
  event is logged for audit.
- **`CONSOLIDATION_MAX_NOTES` lowered** : default 500 → 200 to
  cap LLM budget exhaustion. Notes still bounded by 100 KB each.
- **S3 Server-Side Encryption** : new `S3_SSE` env var
  (default off for Dell ECS compat). Set `S3_SSE=AES256` or `S3_SSE=aws:kms`
  + `S3_SSE_KMS_KEY_ID` to enable.
- **X-Forwarded-For in audit logs** : new `_client_ip_from_scope()`
  reads `X-Forwarded-For` (or `X-Real-IP`) before falling back to
  `scope["client"]`. Audit logs now show real client IPs behind WAF.
- **`bank_consolidate` cooldown** : new
  `CONSOLIDATION_COOLDOWN_SECONDS` env var (default 60s) prevents an
  agent from looping on `bank_consolidate` and saturating LLM budget.
- **`str(e)` in public `/health`** : replaced by generic
  message ("S3 unreachable" / "LLMaaS unreachable"). Server-side
  warning log keeps the full exception. Same fix applied to
  `system_health` MCP tool for defense in depth.
- **`str(e)` in consolidator responses** : LLM call and
  `test_connection` errors now return generic messages (full exception
  logged server-side). Debug mode (`MCP_SERVER_DEBUG=true`) keeps the
  legacy verbose behavior.
- **Cross-space backup access** : `backup_restore` and
  `backup_delete` now call `check_access(space_id)` in addition to
  `check_manage_permission()`. A `manage` operator restricted to
  `["project-a"]` can no longer restore/delete a `project-b` backup.
- **Explicit `confirm=True`** : added to `bank_delete`
  (irreversible) and `admin_purge_tokens(revoked_only=False)` (the
  total-purge variant, otherwise leaves only the bootstrap key).

#### Low
- **Filename validation** : included in the stored-XSS fix above.
- **Egress filtering and internal TLS** : deployment guidance added; no code
  change. Consult the current deployment guide for today's topology.
- **Lower bounds bumped in `pyproject.toml`** :
  `mcp[cli]>=1.27.0` (CVE-2026-32871), `httpx>=0.28`, `boto3>=1.40`,
  `openai>=1.50`. `uv.lock` was already correct; this protects
  `pip install live-memory` builds.
- **`httpx-sse` removed** from `pyproject.toml` (no longer
  imported since the Streamable HTTP migration).

### Breaking changes
- **Cookie auth required for web UI** : the `/live` frontend now uses
  `/api/login` (POST `{"token": "lm_..."}`) which sets a `livemem_auth`
  HttpOnly cookie. The legacy `localStorage` storage is auto-purged at
  first load. The bearer header keeps working for `/api/*` and `/mcp`.
- **`bank_delete` requires `confirm=True`** : add `confirm=True` to
  any CLI/automation call (alignment with `space_delete`, etc.).
- **`admin_purge_tokens(revoked_only=False)` requires `confirm=True`**.
- **`graph_connect` rejects private/loopback URLs** : deployments using a
  loopback address needed a reachable endpoint accepted by the SSRF policy.
  A DNS alias does not make a blocked resolved address safe. The error message
  identifies the blocked IP class; use the current deployment guide for
  Hivemind's embedded long-runtime configuration.
- **`pip install live-memory`** now requires `mcp[cli]>=1.27.0` (no
  longer compatible with mcp<1.27 due to CVE-2026-32871).

### Added
- New ENV vars : `CONSOLIDATION_COOLDOWN_SECONDS`, `S3_SSE`,
  `S3_SSE_KMS_KEY_ID`. See `.env.example` for examples.
- `src/live_mem/static/vendor/` — local copies of marked.min.js and
  purify.min.js with SHA-384 hashes documented (see vendor/README.md).
- `/api/login` and `/api/logout` REST endpoints (public, web UI auth).

### Removed
- `httpx-sse` dependency.
- `localStorage.livemem_auth_token` (legacy token storage, auto-purged
  at first load by `purgeLegacyTokenStorage()`).

## [1.9.0] — 2026-05-15

### Added
- **Source-grounding instructions in the LLM consolidator** — Seven SYSTEM_PROMPT rules instruct the model not to invent content. These are prompt objectives, not a guarantee of semantic completeness or correctness:
  1. **Strict source attribution**: every factual claim in the bank MUST be derivable from at least one note. Empty sections stay empty or are marked "TBD".
  2. **Domain vocabulary preservation**: project-specific terms are used verbatim from notes, never reinterpreted via LLM priors.
  3. **Metrics gating**: numbers (LoC, test counts, percentages) only appear if explicitly sourced from a note. Sourced metrics are always carried over.
  4. **No invented structures**: file trees are NOT generated if notes don't describe them.
  5. **Agent/task isolation**: facts from different agents or independent tasks are NEVER merged into the same sentence.
  6. **Replaced items removal**: when a `decision` note introduces a new plan, old plan items are removed from the backlog.
  7. **Transitive status inference**: if Step N+1 is completed → Step N is marked as completed.
- **Note metadata in LLM prompt** — `_build_prompt()` now includes `[agent=X, category=Y, tags=Z]` metadata for each note, extracted from S3 filenames. Enables the LLM to properly isolate notes by agent/task.
- **Hallucination test suite** — `scripts/test_hallucination.py` with 5 scenarios and 25 assertions covering invented file structures, invented metrics, domain term reinterpretation, replaced plans, and stale statuses.

### Changed
- **Default language switched to English** — `README.md` is now in English (default for GitHub). French version moved to `README.fr.md`. Same for `FAQ.md` (EN) and `FAQ.fr.md` (FR).
- CHANGELOG language switched to English.
- **CLI fully translated to English** — All user-facing output (shell commands, Rich display labels, error messages, help strings, docstrings, comments) in `scripts/cli/` switched from French to English. 242+ string replacements across `shell.py`, `display.py`, and `commands.py`.
- **`bank_consolidate` cross-agent permission lowered: admin → manage** — Consolidating another agent's notes or all notes now requires `manage` instead of `admin`. Consistent with `manage` already allowing `bank_write` (direct bank modification). Write tokens still auto-detect their own agent.

### Removed
- `scripts/translate_cli.py` — One-shot translation script, no longer needed.
- `scripts/test_dedup_fix.py` — Deduplication tests redundant with `tests/` suite.

## [1.8.1] — 2026-05-14

### Ajouté
- **Support proxy HTTP sortant (`PROXY_URL`)** — Nouvelle variable d'environnement optionnelle pour router les appels sortants (S3 et LLM) via un proxy HTTP. Utilise une variable custom (`PROXY_URL`) plutôt que `HTTP_PROXY`/`HTTPS_PROXY` pour ne pas affecter les autres bibliothèques Python qui lisent automatiquement les variables d'environnement OS.
  - `storage.py` : proxy injecté dans les deux clients boto3 (SigV2 et SigV4) via `Config(proxies=...)`.
  - `consolidator.py` : proxy injecté dans `AsyncOpenAI` via un `httpx.AsyncClient(proxy=...)` pré-configuré.
  - `graph_bridge.py` : non supporté (limitation du SDK MCP `streamablehttp_client` — documenté dans le code).
  - Validation au démarrage : si `PROXY_URL` est défini, l'URL doit commencer par `http://` ou `https://`.

## [1.8.0] — 2026-05-11

### Ajouté

- **`admin_update_token` : mode delta additif** — Nouveaux paramètres `space_ids_add` et `space_ids_remove` (CSV) pour ajouter/retirer des spaces à un token **sans avoir à reconstruire la liste complète**. Élimine la classe de bugs "révocation silencieuse par remplacement" : ajouter un nouveau space à un token qui en a déjà 7 ne demande plus de relire les 7 actuels. Idempotent (no-op si déjà présent/absent). `_remove` est appliqué avant `_add` (sémantique documentée).
  - Le mode legacy `space_ids` (remplacement complet) reste supporté pour la rétrocompat. Combiner remplacement et delta est **rejeté** avec une erreur explicite.
  - Le sucre `*`/`all` n'est **pas** accepté dans `_add`/`_remove` (sémantique ambiguë sur un delta).
  - La réponse en mode delta inclut `space_ids_before`, `space_ids_after`, `space_ids_added`, `space_ids_removed`, `space_ids_noop` pour traçabilité.
- **`admin_bulk_update_tokens` (8e outil admin, 40e outil MCP global)** — Met à jour N tokens en une seule opération, avec atomicité naturelle (tokens.json est un fichier S3 unique sauvé d'un bloc sous lock). En cas d'erreur de validation, aucune modification n'est persistée.
  - **Filtres** (au moins un requis) : `names` (CSV exacts) ou `name_contains` (sous-chaîne, case-insensitive). Combinables en AND.
  - **Opérations** (au moins une requise) : `space_ids_add`, `space_ids_remove`, `permissions`, `email`.
  - **Volontairement** : pas de mode `space_ids` (remplacement) — trop dangereux à propager sur N tokens.
  - Retour détaillé `{updated, tokens: [{name, hash, before, after, ...}], filters, operations}` pour audit post-opération.
- **`admin_list_tokens` : filtres serveur** — Nouveaux paramètres `name_contains`, `has_space`, `include_revoked` (défaut `True` pour rétrocompat). Évite de charger toute la liste côté client pour filtrer quelques tokens.

### CLI / Shell

- **CLI Click** :
  - `token update <hash>` : nouveaux flags `--add-spaces` / `-a`, `--remove-spaces` / `-r`. Garde-fou client pour rejeter `--space-ids` combiné avec un delta.
  - `token list` : nouveaux flags `--name-contains` / `-n`, `--has-space` / `-s`, `--no-revoked`.
  - **Nouvelle commande** `token bulk-update` avec dry-run par défaut (affichage des cibles via filtre `list`), `--confirm` requis pour appliquer.
- **Shell interactif** :
  - `token update` : flags `--add-spaces` / `--remove-spaces`.
  - `token list` : flags `--name-contains` / `--has-space` / `--no-revoked`.
  - Nouvelle sous-commande `token bulk-update` (avec dry-run).
  - Autocomplétion enrichie pour tous les nouveaux flags.
- **Affichage Rich** : nouvelle fonction `show_bulk_update_result()` qui affiche un tableau `before/after` par token modifié (ajouts, retraits, no-op).

### Limites et compatibilité

- **Pas de remplacement complet en bulk** : `space_ids="x,y"` n'est pas disponible pour une mise à jour groupée, afin d'éviter de remplacer accidentellement les accès de plusieurs tokens. Aucun flag `--allow-replace` n'est fourni par cette version.
- **Sucre `*`/`all` interdit dans les deltas** : `space_ids_add="*"` voudrait dire "ajouter tous les spaces existants" — mais ce serait un snapshot figé incohérent avec la sémantique stricte v1.5.0. Pour cet usage, utiliser `space_ids="*"` en remplacement complet (sur un seul token).
- **`include_revoked=True` par défaut** : préserve strictement le comportement antérieur de `admin_list_tokens`. Aucun script existant n'est cassé.
- **Écriture du registre en une fois** : les modifications de `tokens.json` sont préparées en mémoire, validées, puis sauvegardées dans un seul objet S3. Une erreur de validation avant `_save_store` ne persiste rien. Cela décrit ce registre, pas une transaction distribuée ni un rollback multi-ressources.

## [1.7.4] — 2026-05-10

### Ajouté
- **Réparation automatique de JSON LLM tronqué** — `_repair_json()` détecte les erreurs "Unterminated string" et tente une réparation avant le retry LLM : troncature au point d'erreur, fermeture des structures ouvertes via `_close_json_structure()` et retrait de la dernière opération incomplète. Les observations historiques avec qwen3.x (`finish_reason=stop`) rapportaient environ 100 s et 50K tokens économisés sur les cas réparés ; ce n'est pas un gain garanti par appel.
- **Garde-fou retry sur repair vide** — Si la réparation JSON réussit mais produit 0 `file_edits` (troncature très précoce), le code retombe sur le retry LLM au lieu d'accepter silencieusement un résultat vide (évite la perte de données).
- **29 tests unitaires** (`tests/test_json_repair.py`) — Couvrent `_close_json_structure` (10 tests : niveaux imbriqués, strings avec accolades, échappements, backslash) et `_repair_json` (19 tests : comptage exact d'opérations, troncature dans content/heading/filename, create tronqué, guillemets échappés, scénario réaliste qwen3.6, intégrité JSON).

## [1.7.3] — 2026-05-07

### Amélioré
- **Logging diagnostic consolidation** — Le WARNING `LLM: JSON invalide` dans `_call_llm()` logge maintenant `finish_reason`, `completion_tokens` et `visible_tokens_est` en plus des champs existants. Permet de diagnostiquer les JSON tronqués (thinking tokens consommant le budget de sortie, cap API côté serveur, ou arrêt prématuré du modèle) sans avoir à deviner la cause.

## [1.7.2] — 2026-05-05

### Corrigé
- **Token UX traps** — Trio cohérent de bugs UX autour des tokens (pas une faille de sécurité, mais source garantie de friction à chaque onboarding).
  - **Documentation contradictoire avec v1.5.0** : les `Field.description` et docstrings de `admin_create_token` (`tools/admin.py`) et `TokenService.create_token` (`core/tokens.py`) disaient encore "vide = tous les espaces", alors que la sémantique stricte v1.5.0 stipule "vide = aucun accès" pour les non-admin. Corrigé pour refléter la réalité du code.
  - **Tokens "muets" créés silencieusement** : `admin_create_token(space_ids="")` produisait un token techniquement valide mais incapable d'accéder à aucun espace existant (403 systématique). La réponse contient désormais un champ `warning_no_access` explicite quand le token résultant n'a aucun espace autorisé et n'est pas admin.
  - **Sucre syntaxique `*` / `all`** : `admin_create_token(space_ids="*")` ou `space_ids="all"` prend désormais un **snapshot** des espaces existants au moment de la création (les futurs nouveaux spaces ne sont pas inclus, pour rester aligné avec la sémantique stricte v1.5.0). La réponse inclut `snapshot_taken: true` et un message `info` détaillant la liste matérialisée.
  - **Préfixe `sha256:` non documenté** : `_find_token_by_hash` exigeait que le hash passé à `admin_revoke_token` / `admin_delete_token` / `admin_update_token` inclue le préfixe `sha256:` retourné par `admin_list_tokens`. Si l'utilisateur copiait juste la partie hex, l'opération retournait silencieusement `Token introuvable`. La méthode normalise désormais l'entrée et accepte les deux formes (`sha256:abc...` ou `abc...`). La validation min 16 chars s'applique maintenant sur le hex pur, et le message d'erreur indique la longueur du hex pur.
  - **Cohérence `admin_update_token`** : le sucre `*`/`all` et le `warning_no_access` sont également appliqués à `update_token` (extraction d'un helper privé `_resolve_space_ids`), évitant que la même trappe UX réapparaisse lors d'une mise à jour.

---

## [1.7.1] — 2026-05-04

### Corrigé
- **Bug critique : contextvars stale dans les sessions MCP Streamable HTTP** — Les `check_access()`, `check_write_permission()`, `check_manage_permission()` et `check_admin_permission()` lisaient `current_token_info` depuis un contextvar figé à l'initialisation de la session MCP. Le SDK MCP Python crée un task `anyio` long-running par session (`streamable_http_manager.py:243-276`) ; les tool handlers s'exécutent dans ce task avec une copie du contexte asyncio de l'initialisation. Les mises à jour de `space_ids` (via `add_space_to_token` lors de `space_create`) ou de permissions (via `admin_update_token`) étaient invisibles jusqu'au redémarrage de la session MCP.
  - **Fix** : Ajout d'un `_fresh_token_store` (dict global mutable) dans `auth/context.py`, alimenté par `AuthMiddleware` à chaque requête HTTP. Les fonctions `check_xxx()` utilisent désormais `_get_effective_token_info()` qui priorise le store frais sur le contextvar stale.
  - **Impact** : les `space_ids` et permissions sont immédiatement visibles après modification, sans reconnexion MCP.
- **CLI `token list` : hash tronqué inutilisable** — Rich tronquait le hash SHA-256 (73 chars) à ~10 chars (`sha256:f9…`), rendant impossible le copier-coller pour `token update/revoke/delete` (minimum 16 chars requis par `_find_token_by_hash`). Fix : troncature explicite à 24 chars (`sha256:f97fbf7c3b4460ff…`), suffisant pour identifier un token de manière unique. Hash complet toujours disponible via `--json`.
- **`space_list` : données stale** — Utilisait `current_token_info.get()` directement au lieu de `_get_effective_token_info()`, souffrant du même bug de contextvar stale.

## [1.7.0] — 2026-04-27

### Corrigé
- **Web UI : descriptions d'espaces non tronquées dans le dropdown** — Sur l'interface `/live`, le sélecteur `<select id="spaceSelect">` affichait `space_id — description` complète. Quand un espace avait une description longue (plusieurs phrases), le dropdown s'étirait au-delà du viewport et cassait la mise en page du header. Les `<option>` HTML natifs ne supportant pas `text-overflow: ellipsis`, la troncature doit se faire côté JS.
  - **Fix JS** (`src/live_mem/static/js/app.js` — `fillSpaceSelect`) : description tronquée à `MAX_DESC = 70` caractères avec suffixe `…`. Description complète conservée en `option.title` (tooltip natif au survol). La valeur `option.value = s.space_id` reste intacte (zéro impact fonctionnel).
  - **Fix CSS** (`src/live_mem/static/css/live.css`) : ajout de `#spaceSelect { max-width: 360px; text-overflow: ellipsis; }` pour borner la largeur du sélecteur fermé, même quand un `space_id` lui-même est très long.

## [1.6.1] — 2026-04-25

### Corrigé
- **Audit middleware "unauthenticated"** — `AuditMiddleware` wrappait `AuthMiddleware`, son `finally` s'exécutait après le `reset()` du contextvar → le client apparaissait toujours comme `"unauthenticated"` dans les logs d'audit. Fix : réordonnancement de la pile middleware (Audit maintenant wrappé PAR Auth). Ajout d'un audit log directement dans `AuthMiddleware` pour les rejets 401.
- **Diagnostic consolidation JSON** — Ajout du logging de la réponse brute du LLM (tronquée à 500 chars) en cas d'échec de parsing JSON (`json_error`, `raw_len`, `raw_preview`). Permet de diagnostiquer la cause racine des échecs de consolidation.

### Modifié
- **Pile middlewares ASGI** — Corrigée : RequestId → Metrics → Auth → **Audit** → Logging → ResponseLimit → StaticFiles → MCP. L'audit est désormais wrappé par Auth pour accéder au `current_token_info` avant son `reset()`. Les rejets 401 sont audités par Auth directement.

---

## [1.6.0] — 2026-04-25

### Ajouté
- **Health probe enrichi** — `/health` teste désormais S3 **et** LLMaaS, retourne `healthy`/`degraded`/`unhealthy` avec détail par service, latence et disponibilité du modèle configuré. Probe LLMaaS via `models.list()` (zéro consommation de tokens).
- **4 middlewares ASGI** — `RequestIdMiddleware` (UUID `X-Request-Id`), `MetricsMiddleware` (`/metrics` Prometheus + JSON), `AuditMiddleware` (trail JSON structuré), `ResponseLimitMiddleware` (512 KB sur `/api/*`, paths MCP exclus).
- **MCP tool annotations** — `readOnlyHint`, `destructiveHint`, `idempotentHint` sur les 39 outils MCP, conforme au standard MCP.
- **Config validation fail-fast** — Le serveur refuse de démarrer si la configuration est invalide (port hors range, S3 partiel, URL malformée, bootstrap key par défaut, etc.).
- **37 tests unitaires** — Couverture des middlewares, de la validation de config et du health probe (`tests/test_config.py`, `tests/test_middleware.py`).
- **Logging JSON structuré** — Format JSON pour l'agrégation de logs en production (ELK, Loki).
- **Docker Compose profiles** — MinIO en `profiles: [dev]` : `docker compose up` = prod (S3 distant), `docker compose --profile dev up` = dev (MinIO local).

### Modifié
- **Migration dépendances** — `requirements.txt` → `pyproject.toml` + `uv.lock`. ⚠️ **Breaking change** : `pip install -r requirements.txt` ne fonctionne plus, utiliser `uv sync --frozen`.
- **Dockerfile** — Multi-stage avec `uv sync --frozen`, layer caching séparé deps/source.
- **CLI health** — Utilise HTTP `/health` directement au lieu du handshake MCP complet (plus rapide, pas d'auth nécessaire).
- **Pile middlewares ASGI** — Réordonnée : Audit → Auth → RequestId → Metrics → ResponseLimit → Logging → StaticFiles → MCP. L'audit middleware est placé avant l'auth pour capturer les rejets 403.
- **CLI `token update`** — Fix du bug `--permissions` avec `default=None` au lieu de `default=""` (Click.Choice rejetait la valeur vide).

### Corrigé
- **ResponseLimitMiddleware** — Paths MCP (`/mcp`) exclus de la troncature pour protéger `space_export` et `backup_download` (archives base64 > 512 KB).

---

## [1.5.1] — 2026-04-22

### Corrigé
- **Détection hiérarchique des doublons** — `_detect_duplicates()` comparait les headings de façon plate : deux `### X` sous des `## A` et `## B` différents étaient faussement détectés comme doublons et fusionnés via LLM, corrompant la bank à chaque consolidation. Fix : chemin hiérarchique complet (`## Parent A > ### Child > #### Grandchild`), supportant la profondeur arbitraire.
- **Optimisation performance dédup** — Ajout de 2 fast-paths dans `_deduplicate_content()` qui évitent l'appel LLM quand c'est inutile : (1) versions identiques → garder la dernière, (2) sous-ensemble de lignes → garder la version la plus complète. Comparaison au niveau des lignes (`issubset`) et non des sous-chaînes (`in`) pour éviter les faux positifs.
- **Tests obsolètes corrigés** — 7 tests dans `test_bank_compact.py` mis à jour pour refléter la limite universelle `BANK_FILE_MAX_SIZE=15360` et les instructions de compaction génériques (v1.4.0+).

### Ajouté
- **14 tests unitaires de détection hiérarchique** dans `test_dedup_fix.py` — couvrent : faux doublons (### sous ## différents), vrais doublons (même parent), profondeur 3 niveaux, mix vrais/faux, algorithme itératif, préservation du contenu non-dupliqué.
- **Template Product Management Memory Bank v1.1.0** — Nouveau modèle de rules `RULES/product.management.memory.bank.md` (390 lignes) pour les équipes Produit (Product Management, Product Design, UX Writing). Hiérarchie de 10+ fichiers obligatoires (`productVision`, `portfolio`, `marketIntelligence`, `userKnowledge`, `stakeholders`, `designSystem`, `communicationGuide`, `engineeringContext`, `discoveryPlaybook`, `activeContext`, `roadmapProgress`) + fichiers dynamiques (`persona-[name].md`, `framework-[name].md`). **6 templates de rules** disponibles dans `RULES/` (était 5).

### Amélioré
- **CLI : unwrap ExceptionGroup/TaskGroup** — Le SDK MCP utilise des `anyio.TaskGroup` qui encapsulent les erreurs HTTP (ex: 401) dans un `ExceptionGroup`. L'erreur réelle était masquée par un message générique. La CLI déroule désormais récursivement les `BaseExceptionGroup` pour afficher la cause racine.
- **CLI : acceptation du statut `degraded`** — `_run_tool()` considère désormais `degraded` comme un statut de succès (en plus de `ok`, `healthy`, `created`, etc.), évitant un faux message d'erreur quand le health check retourne un service partiellement disponible.

## [1.5.0] — 2026-04-15

### Ajouté
- **Permission `manage`** — 4ème niveau de permission dans la hiérarchie : `admin ⊃ manage ⊃ write ⊃ read`.
  - `manage` donne accès aux opérations de maintenance : `bank_write`, `bank_delete`, `bank_repair`, `bank_compact`, `space_delete`, `space_update_rules`, `backup_restore`, `backup_delete`.
  - Un agent standard (`write`) ne peut plus manipuler directement les fichiers bank ni supprimer des espaces.
  - `admin` reste requis pour la gestion des tokens et le GC.
- **`check_manage_permission()`** dans `auth/context.py` — nouveau helper de vérification.
- **Migration automatique v1.5.0** au démarrage du serveur — les tokens non-admin ayant `space_ids=[]` se voient assigner tous les espaces existants.
- **Timeout 600s documenté** dans `GUIDE_INTEGRATION_CLINE.md` — toutes les configurations MCP (Cline et Claude Desktop) incluent désormais `"timeout": 600`.

### Modifié
- **Sémantique de `space_ids=[]`** — signifie désormais "aucun accès" pour les non-admin (au lieu de "tous"). Un token fraîchement créé n'a accès à rien d'existant — il crée ses propres espaces (auto-ajoutés via `add_space_to_token`).
- **`add_space_to_token()`** — ajoute toujours le space, même si `space_ids` est vide (anciennement skippé).
- **`space_list`** — retourne une liste vide pour les non-admin avec `space_ids=[]` (au lieu de tout lister).
- **`backup_list`** — filtrage adapté pour les non-admin avec `space_ids=[]`.
- **8 outils remontés en `manage`** :
  - De `write` → `manage` : `bank_delete`, `bank_repair`, `bank_compact`
  - De `admin` → `manage` : `bank_write`, `space_delete`, `space_update_rules`, `backup_restore`, `backup_delete`
- **CLI et shell** — support complet du niveau `manage` dans la validation des permissions et l'autocomplétion.

## [1.4.1] — 2026-04-11

### Corrigé
- **Instruction anti-doublon sémantique dans le consolidateur** — Après une compaction, des entrées résumées et de nouvelles notes détaillées décrivant le même travail pouvaient être répétées dans `progress.md`. Une instruction du `SYSTEM_PROMPT` demande de reconnaître les jalons équivalents et d'enrichir l'existant. Il s'agit d'une consigne au modèle, pas d'une garantie de déduplication sémantique.
- **Migration du modèle LLM par défaut** — Remplacement de `qwen3-2507:235b` par `qwen3.5:27b` dans toute la codebase (config, descriptions MCP, documentation). Les descriptions MCP utilisent désormais des références génériques (`LLMAAS_MODEL`) au lieu de noms de modèles en dur.

---

## [1.4.0] — 2026-04-11

### Ajouté — Bank Compaction (auto-compaction + outil MCP `bank_compact`)

#### Outil MCP `bank_compact` (39ème outil, admin only)
Expose la mécanique de compaction (implémentée dans le consolidateur depuis v1.4.0-beta) comme outil MCP autonome. Analyse chaque fichier bank et compare sa taille à la limite configurée (`activeContext.md`: 8KB, `progress.md`: 20KB, autres: 15KB).

- Mode **dry-run** (par défaut) : rapporte les fichiers surdimensionnés et leur ratio, sans modification.
- Mode **apply** : compacte effectivement via appel LLM dédié, protégé par le lock de consolidation.
- Permission **admin** requise (cohérent avec `bank_write` et `bank_repair` qui modifient la bank directement).
- **CLI Click** : `bank compact <space_id> [--apply] [--json]`.
- **Shell interactif** : `bank compact <space> [--apply]` avec autocomplétion.
- **Affichage Rich** (`show_bank_compact_result`) : panel résumé + tableau détaillé par fichier (taille, limite, ratio coloré vert/jaune/rouge, statut de compaction avec % de réduction).
- Catégorie Bank : 7 → **8 outils MCP**.

#### Auto-compaction intégrée au pipeline de consolidation
- Déclenchement automatique si la bank dépasse `compact_threshold` (60%) du `max_tokens` avant consolidation.
- Méthode publique `compact_bank(space_id, dry_run)` dans `ConsolidatorService`.
- 5 nouveaux paramètres de configuration : `compact_threshold`, `bank_file_max_size`, `bank_active_context_max_size`, `bank_progress_max_size`.
- **Budget de sortie dynamique** (`_call_llm`) : `output_budget = max(8192, context_window - estimated_input_tokens)` — évite les dépassements de context window.
- **SYSTEM_PROMPT anti-accumulation** : instructions explicites pour nettoyer l'obsolète et résumer les sections anciennes.
- Tests automatisés de la compaction dans `scripts/test_bank_compact.py` à cette version.

### Corrigé
- **Bug CLI `--json` : ANSI pollution** — `show_json()` utilisait `Rich.Syntax` qui injectait des codes ANSI dans le JSON, rendant la sortie `--json` non-parseable quand redirigée ou pipée. Corrigé par un `print(json.dumps(...))` brut sur stdout. Le JSON est désormais machine-readable et pipeable (`| jq`, `| python -c "import json..."`, etc.).

---

## [1.3.1] — 2026-04-01

### Corrigé
- **Bug `IndexError: list index out of range` dans `_deduplicate_content()`** — La méthode de déduplication des sections dupliquées crashait quand un fichier bank contenait **plusieurs headings dupliqués différents** (ex: 5 doublons dans `activeContext.md`). La cause : les indices des doublons étaient calculés une seule fois au début (`_detect_duplicates`), puis utilisés dans une boucle `for` qui modifiait la liste de sections (`pop()`). Après le traitement du premier doublon, les indices des doublons suivants pointaient vers des positions invalides dans la liste raccourcie → `IndexError`.
- **Fix** : remplacement de la boucle `for` par une boucle `while` qui **re-détecte les doublons** sur le contenu mis à jour à chaque itération. Chaque itération ne traite qu'un seul doublon, reconstruisant le contenu entre chaque fusion. Sécurité anti-boucle infinie (max 50 itérations) et vérification défensive des indices avant accès.

### Ajouté
- **Script de test `scripts/test_dedup_fix.py`** — 17 tests unitaires reproduisant le bug exact (5 doublons simultanés, heading triplé, fichier sans doublons) et validant le nouveau comportement. Confirme que l'ancien algorithme crashe et que le nouveau fonctionne sans perte de contenu.

---

## [1.3.0] — 2026-03-28

### Ajouté
- **Fix anti-doublons consolidateur** (3 niveaux de protection) :
  - **Fix A — Prévention** : `_op_add_section()` vérifie si le heading existe déjà et convertit automatiquement en `replace_section` avec WARNING dans les logs. Empêche la création de doublons à la source.
  - **Fix B — Détection + Fusion LLM** : nouvelles méthodes `_deduplicate_content()` et `_merge_sections_via_llm()` dans `ConsolidatorService`. Après chaque action `edit` ou `rewrite`, détecte les sections dupliquées et les fusionne intelligemment via un appel LLM dédié (prompt court, température 0.1). Fallback mécanique (garder la dernière occurrence) si le LLM échoue.
  - **Fix C — Guidance LLM** : instruction explicite dans le `SYSTEM_PROMPT` interdisant `add_section` sur un heading déjà existant.
- Fonction utilitaire `_detect_duplicates()` : détecte les headings dupliqués dans un fichier Markdown.

### Modifié
- `test_recette.py` : mise à jour des références de version v0.7.5 → v1.2.0, 32/33 → 38 outils MCP.

### Corrigé
- **Bug récurrent de doublons de sections** dans les Memory Banks : les sections comme "État technique V2" ou les phases dans `progress.md` pouvaient être dupliquées par le consolidateur LLM lors d'opérations `add_section` sur des headings existants. Le bug était auto-renforçant (les doublons dans la bank étaient reproduits par le LLM lors des consolidations suivantes).

---

## [1.2.0] — 2026-03-27

### Ajouté
- **Outil MCP `space_update_rules`** (38ème outil, admin only) : permet de mettre à jour les rules d'un espace sans le supprimer/recréer. Implémenté dans `core/space.py`, `tools/space.py`, CLI Click, shell interactif et affichage Rich.
- **Template RULES v1.2.0** (`RULES/live-mem.standard.memory.bank.md`) : 3 nouvelles règles de consolidation anti-duplication :
  - Règle 7 : "Mettre à jour, ne pas dupliquer" (remplace "Enrichir, ne pas écraser")
  - Règle 9 : "Nettoyer l'obsolète" (retirer les items terminés des backlogs, corriger les métriques)
  - Règle 10 : "Garder les fichiers concis" (activeContext < 8 KB, autres < 15 KB)
- Limites de taille dans les descriptions de fichiers bank : taille cible pour `activeContext.md`, instruction de remplacement pour `systemPatterns.md`, items terminés à retirer dans `progress.md`.

### Modifié
- Catégorie Space : 8 → 9 outils MCP.
- Règle de consolidation n°1 nuancée : "Ne jamais perdre d'information **pertinente**" — les données obsolètes, remplacées ou dupliquées DOIVENT être nettoyées.

---

## [1.1.0] — 2026-03-26

### Ajouté
- **Rules par défaut (`DEFAULT_RULES_FILE`)** — Nouveau paramètre `.env` permettant de spécifier un fichier de rules Markdown utilisé par défaut quand `space_create` est appelé sans paramètre `rules`. Élimine le besoin de passer manuellement les rules à chaque création d'espace.
- **Paramètre `rules` optionnel dans `space_create`** — Si vide, le serveur charge automatiquement les rules depuis le fichier configuré dans `DEFAULT_RULES_FILE`. Message d'erreur explicite si aucun fichier par défaut n'est configuré.
- **Dossier `RULES/` inclus dans l'image Docker** — Ajout de `COPY RULES/ RULES/` dans le Dockerfile pour que les templates de rules soient disponibles dans le conteneur.

### Modifié
- `src/live_mem/config.py` — Ajout du champ `default_rules_file: str = ""` dans `Settings`.
- `src/live_mem/tools/space.py` — `rules` rendu optionnel avec fallback sur `DEFAULT_RULES_FILE`.
- `.env.example` — Documentation du nouveau paramètre `DEFAULT_RULES_FILE`.
- `Dockerfile` — Copie du dossier `RULES/` dans l'image.

---

## [1.0.0] — 2026-03-24

### Sécurité

- **Écritures concurrentes de tokens.json** — `validate_token()` ne sauvegarde plus `last_used_at` dans le registre partagé : ce champ passe en cache mémoire (`_last_used_cache`), supprimant ce conflit avec `create_token()` et `revoke_token()` sous lock.
- **Contrôle d'accès REST par espace** — `check_access(space_id)` protège les endpoints d'information d'espace, de notes et de bank. Un token restreint ne peut plus lire un autre espace par ce chemin.
- **Limites de taille** — `MAX_NOTE_CONTENT_SIZE=100000`, `MAX_RULES_SIZE=50000` et `MAX_DESCRIPTION_SIZE=500` bornent les entrées de `live_note` et `space_create` pour limiter l'épuisement des ressources.
- **Recherche de token par hash** — `_find_token_by_hash()` exige au moins 16 caractères de préfixe et refuse une correspondance ambiguë, pour révoquer, supprimer ou modifier un token.
- **Validation de space_id** — `check_access()` vérifie `^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$` avant les permissions, bloquant les chemins tels que `_system`, `_backups` ou `../`.
- **Token Graph Memory masqué** — Les réponses API ne montrent que les huit premiers caractères suivis de `...`, au lieu du secret utilisable pour accéder à Graph Memory.
- **CORS générique supprimé** — Retrait de `Access-Control-Allow-Origin: *` ; `/live` est servi depuis la même origine.
- **Bootstrap key vérifiée** — Le serveur refuse les clés faibles répertoriées (`change_me_in_production`, `changeme`, `admin`, `password`, vide) ; les clés de moins de 32 caractères déclenchent un avertissement.
- **Comparaison constant-time** — `hmac.compare_digest()` remplace `==` pour la bootstrap key.
- **Validation des noms de fichiers** — `_api_bank_file` refuse les noms contenant `..` ou commençant par `/`.
- **Lecture bornée** — `live_read` limite `limit` à `MAX_LIVE_READ_LIMIT=500`.
- **Erreurs de suppression visibles** — `delete_many()` journalise les erreurs S3 avec `logger.warning` au lieu de les ignorer.
- **Erreurs masquées en production** — `safe_error()` retourne un message générique avec `MCP_SERVER_DEBUG=false`, et conserve le détail en debug, dans les six modules d'outils concernés.
- **Sous-dossiers REST préservés** — `_api_bank_list` utilise `bank_relpath()` plutôt que le seul nom final du chemin.

## [0.9.0] — 2026-03-19

### Changé — Support natif des sous-dossiers dans la Memory Bank

**Refonte architecturale** — La bank supporte désormais les fichiers dans des sous-dossiers (ex: `personaProfiles/acheteur.md`). Auparavant, tous les `split("/")[-1]` dans le code ne gardaient que le basename des clés S3, ce qui causait des doublons quand le LLM créait des fichiers dans des sous-répertoires définis par les rules.

- **Chemins de sous-dossiers conservés** — Quand les rules combinaient un dossier `personaProfiles/` et une racine `1.MEMORY_BANK/`, les fichiers pouvaient être créés sous plusieurs préfixes puis réduits au seul nom `acheteur.md`. Cette perte de chemin créait des doublons et des lectures `not_found`.
- **`bank_relpath(s3_key, space_id)`** — Nouvelle fonction utilitaire dans `storage.py`. Extrait le chemin relatif complet depuis `{space_id}/bank/`, par exemple `personaProfiles/acheteur.md`.
- **21 occurrences de `split("/")[-1]` remplacées** par `bank_relpath()` dans 6 fichiers : consolidator.py, bank.py (tools), space.py, graph_bridge.py.
- **`_sanitize_filename()` enrichi** — Garde les `/` (sous-dossiers légitimes). Supprime les préfixes parasites que le LLM invente en lisant les rules (`1.MEMORY_BANK/`, `MEMORY_BANK/`, `bank/`). Nettoie les `/` en début/fin et les doubles `//`.
- **Nettoyage auto des doublons** — Lors de chaque écriture bank (create/edit/rewrite), le consolidateur supprime automatiquement les anciennes clés S3 qui sanitisent vers le même nom de fichier.
- **`bank_read` avec fallback** — Si la clé directe n'existe pas, scanne les clés S3 réelles et cherche par correspondance sanitisée.

### Ajouté — 2 nouveaux outils MCP : `bank_write` et `bank_delete`

- **`bank_write`** 👑 (admin) — Écrit ou remplace un fichier bank directement, sans passer par la consolidation LLM. Utile pour les corrections manuelles, les migrations, et les cas où la consolidation échoue. Nettoie automatiquement les doublons Unicode.
- **`bank_delete`** 👑 (admin) — Supprime un fichier bank et tous ses doublons (clés S3 avec le même nom sanitisé). Irréversible.
- **37 outils MCP** (était 35) — catégorie Bank passe de 5 à 7 outils.

### Limites à cette version
- Les commandes `bank write`, `bank delete` et `bank repair` n'étaient pas encore disponibles dans la CLI Click et le shell interactif.
- Les onglets web restaient fonctionnels mais ne raccourcissaient pas encore les noms longs.

---

## [0.8.2] — 2026-03-16

### Ajouté — Nouveau template de rules `book.memory.bank.md` et fix shell `space create`

- **`RULES/book.memory.bank.md`** — Nouveau modèle de rules pour **l'écriture de livres**. 6 fichiers obligatoires (bookbrief, bookContext, narrativeDesign, writingContext, activeContext, progress). Conçu pour les agents IA assistant d'écriture : suivi narratif, voix et ton, compteurs de mots, tracking par chapitre, retours de relecture. Instructions de consolidation spécialisées avec mapping adapté (ex: `decision` → `narrativeDesign.md` si c'est un choix structurant).
- **Renommage `standard.memory.bank.md` → `live-mem.standard.memory.bank.md`** — Le modèle standard porte désormais un nom plus explicite.
- **5 templates de rules** disponibles dans `RULES/` (était 3) : standard, medical, presales, book, live-mem.standard.

### Amélioré — Template Custom Instructions (lecture des notes non consolidées au démarrage)
- **Étape 3 ajoutée dans la procédure de démarrage** — `live_read(space_id="{SPACE}")` est désormais obligatoire au lancement de chaque tâche. Permet de récupérer les notes écrites entre deux sessions qui n'ont pas encore été consolidées dans la bank.
- **Justification** : sans cette étape, l'agent rate du contexte récent (notes d'autres agents, notes de sessions précédentes non consolidées). Risque de refaire du travail déjà fait ou de rater des décisions récentes.
- **Procédure de démarrage** : 5 étapes (était 4) — `space_rules` → `bank_read_all` → **`live_read`** → lire le contenu → identifier le focus.
- **Note explicative** ajoutée sous le bloc d'avertissement pour expliquer le "pourquoi" aux agents.

### Corrigé — Shell interactif `space create` (parsing des options)
- **Bug : `space create -d "desc" -r rules.md id` échouait** — Le shell utilisait un parsing purement positionnel (`args[1]` = space_id, `args[2]` = description, `args[3:]` = rules). Les options nommées (`-d`, `-r`) étaient interprétées comme le space_id → erreur `"space_id invalide : '-d'"`.
- **Nouveau parsing** — Support complet des options nommées, aligné sur la CLI Click :
  - `-d` / `--description` — Description de l'espace
  - `-r` / `--rules-file` — Chemin vers un fichier rules (.md), lu automatiquement
  - `--rules` — Contenu rules en ligne (inline)
  - `-o` / `--owner` — Propriétaire
- **Rétrocompatibilité** — La forme positionnelle `space create <id> <desc> <rules>` fonctionne toujours.
- **Autocomplétion enrichie** — `-d`, `-r`, `-o`, `--description`, `--rules-file`, `--rules`, `--owner`, `--email`, `-e` ajoutés aux mots-clés du shell.

## [0.8.1] — 2026-03-16

### Changé — Token = Agent (suppression du paramètre `agent` dans `live_note`)

**Inversion de la décision v0.2.0** — Le découplage Token / Agent (v0.2.0) permettait de passer un `agent` libre dans `live_note`, indépendamment du token utilisé. Cette liberté causait des problèmes critiques à la consolidation :

- **Notes orphelines silencieuses** — Si l'agent écrivait sous un nom différent du `client_name` de son token, le consolidateur (qui filtre par pattern `_{agent}_` dans le nom de fichier S3) ne trouvait jamais ces notes. Aucune erreur affichée → perte de données invisible.
- **Usurpation d'identité** — Un agent pouvait écrire des notes sous le nom d'un autre agent.
- **Notes éparpillées** — Un agent écrivant parfois avec `agent=""` et parfois avec `agent="mon-nom"` créait deux identités distinctes.

**Nouveau comportement (v0.8.1)** :
- Le paramètre `agent` est **supprimé** de `live_note` (outil MCP + core + CLI)
- L'identité de l'agent est **toujours** le `client_name` du token d'authentification
- Chaque token = une identité unique = un agent
- `live_read(agent=...)` conserve son paramètre de filtre (utile pour lire les notes d'autres agents)
- `bank_consolidate(agent=...)` inchangé (admin peut cibler un agent spécifique)

## [0.8.0] — 2026-03-13

### Ajouté — Consolidation par lots et protection Unicode

- **Consolidation par lots (batches)** — Les notes sont désormais traitées par lots de `CONSOLIDATION_BATCH_SIZE` (défaut 5) au lieu d'être envoyées toutes en une seule passe au LLM. Chaque lot relit la bank à jour depuis S3 (intégration incrémentale). Si un lot échoue, les précédents sont déjà intégrés (résilience). Avec 60 notes → 12 batches de 5 → 12 appels LLM courts au lieu d'1 énorme.
- **Sanitisation des filenames LLM (`_sanitize_filename`)** — Supprime automatiquement 20 types de caractères Unicode invisibles (ZWSP, BOM, Soft Hyphen…) et normalise 10 types de tirets Unicode vers le tiret ASCII standard, avant chaque écriture S3. Corrige le bug de "drift Unicode" du LLM sur les réponses JSON longues (fichiers bank illisibles par `bank_read` et l'interface `/live`).
- **Outil `bank_repair`** 👑 (admin) — 35ème outil MCP. Scanne les fichiers bank existants, détecte les noms corrompus par des caractères Unicode invisibles, et les répare (dry_run par défaut).
- **Test de cohérence bank** dans `test_recette.py` — Après consolidation, vérifie que chaque fichier retourné par `bank_list` est lisible via `bank_read` (étape 7/8 de la suite recette).
- **`CONSOLIDATION_BATCH_SIZE`** dans `config.py` — Nouvelle variable d'environnement configurable (défaut 5).
- **Nouvelles métriques de consolidation** : `batches_total`, `batches_completed`, `batch_size` dans la réponse de `bank_consolidate`.

### Corrigé

- **Bug filenames Unicode invisibles** — Le LLM `qwen3.5:27b` insère parfois des caractères Unicode invisibles dans les noms de fichiers à partir du ~8ème fichier dans les réponses JSON longues, rendant ces fichiers illisibles. Corrigé par la sanitisation systématique + la consolidation par lots qui produit des réponses plus courtes.

### Modifié

- **`_write_results()` accepte `skip_meta=True`** — En mode batch, le meta est mis à jour une seule fois à la fin de la consolidation (pas à chaque lot).
- **35 outils MCP** (était 34) — catégorie Bank passe de 4 à 5 outils.

---

## [0.7.7] — 2026-03-13

### Ajouté — Outil MCP `space_update` (modification des métadonnées d'un espace)
- **Nouvel outil `space_update`** ✏️ (write) — Permet de modifier la description et/ou le owner d'un espace existant. Les rules restent immuables.
- **34 outils MCP** (était 33) — catégorie Space passe de 7 à 8 outils.
- Méthode `SpaceService.update()` dans `core/space.py` : GET + PUT sur `_meta.json`, modification sélective des champs fournis.

### Amélioré — CLI et affichage
- **CLI Click** : `space update <id> -d "desc" [-o "owner"]` avec aide contextuelle et exemples
- **Shell interactif** : `space update <id> -d "desc" [-o "owner"]` avec parsing flags nommés, autocomplétion, aide contextuelle
- **Affichage Rich** : `show_space_updated()` — panel avec champs modifiés
- **Colonne Owner dans `space list`** — le champ owner était absent de l'affichage (corrigé)
- **Owner dans `space info`** — ajouté entre Description et Notes live
- **Test de recette** : couverture de `space_update` ajoutée.

## [0.7.6] — 2026-03-13

### Ajouté — Répertoire `RULES/` : modèles de rules pour la création d'espaces
- **Nouveau répertoire `RULES/`** avec des modèles de rules (templates) prêts à l'emploi pour créer des espaces mémoire via `space_create`.
- **`RULES/standard.memory.bank.md`** — Modèle **general purpose** pour tout projet logiciel. 6 fichiers obligatoires (projectbrief, productContext, activeContext, systemPatterns, techContext, progress).
- **`RULES/medical.memory.bank.md`** — Modèle **suivi médical**. 7 fichiers obligatoires (profilGeneral, histoireDiagnostic, contexteSante, medicamentationTraitements, specialistesSuivi, profilSante, progression) + 2 optionnels (visualisationDonnees, protocoleUrgence). Les règles demandent une double vérification et la conservation exacte des données et unités ; elles ne garantissent pas l'exactitude médicale des sorties du modèle.
- **`RULES/presales.memory.bank.md`** — Modèle **avant-vente B2B**. 5 fichiers de base (proposalContext, activeAnalysis, analysisProgress, rulesLearned, methodologieAnalyse) + fichiers **personas dynamiques** (un par décideur : dirigeant, acheteur, DSI, RSSI, expert). Gestion des contradictions, capitalisation des patterns argumentaires, tracking visuel avec ✅🔄⏱️❓.
- **`RULES/README.md`** — Documentation complète : explication du rôle des rules, catalogue des modèles, guide d'utilisation, instructions pour créer un modèle personnalisé.
- **Section "Pourquoi les Rules sont critiques"** dans le README — Explique que les rules sont **injectées mot pour mot dans le prompt du LLM consolidateur** à chaque `bank_consolidate`. Ce n'est pas de la documentation passive — c'est un contrat direct avec le modèle.

## [0.7.5] — 2026-03-13

### Ajouté — Outil MCP `system_whoami` (identité du token courant)
- **Nouvel outil `system_whoami`** — Permet à tout agent ou utilisateur de connaître l'identité avec laquelle il contacte le serveur MCP. Retourne : `client_name`, `auth_type` (bootstrap/token), `permissions`, `allowed_spaces`, et pour les tokens S3 : `email`, `token_hash`, `created_at`, `expires_at`, `last_used_at`.
- **CLI Click** : `python scripts/mcp_cli.py whoami` (avec `--json` pour le JSON brut)
- **Shell interactif** : `whoami` (avec autocomplétion)
- **Affichage Rich** : panel coloré `👤 Qui suis-je ?` avec icônes de permissions (🔑 read, ✏️ write, 👑 admin)
- **33 outils MCP** (était 32) — catégorie System passe de 2 à 3 outils

## [0.7.4] — 2026-03-13

### Corrigé — Sécurité `bank_consolidate` (incohérence permissions)
- **`agent=""` avec write consolidait TOUTES les notes** — Un token `write` (non-admin) pouvait consolider les notes de tous les agents en passant `agent=""`, contournant l'isolation par agent. C'était un fallback de rétrocompatibilité v0.2.0 qui créait une incohérence de sécurité.
- **Nouveau comportement** :
  - `write` + `agent=""` → auto-détecte le `client_name` du token et consolide **uniquement ses propres notes**
  - `write` + `agent=caller` → OK (même chose explicitement)
  - `write` + `agent=autre` → REFUSÉ (admin requis)
  - `admin` + `agent=""` → consolide TOUTES les notes (inchangé)
  - `admin` + `agent=xxx` → consolide les notes de l'agent xxx (inchangé)
- **Matrice des permissions** clarifiée dans le code avec commentaires détaillés.

### Amélioré — Template Custom Instructions simplifié (suppression de `{AGENT}`)
- **Le paramètre `agent` n'est plus nécessaire** dans le template — il est auto-détecté depuis le token d'authentification, tant pour `live_note` (déjà en place) que pour `bank_consolidate` (nouveau).
- Le template ne contient plus qu'**une seule variable** : `{SPACE}` (le nom du space).
- Suppression de la règle "toujours passer agent=..." — l'agent est implicite.
- Simplification de la documentation : les utilisateurs sont invités à copier le template directement dans leurs Custom Instructions globales, sans mentionner explicitement l'arborescence locale `.clinerules`.

## [0.7.3] — 2026-03-13

### Amélioré — Template `.clinerules/standard.memory.bank.md` (DRY)
- **Centralisation de la configuration** — Le nom du space (`SPACE`) et de l'agent (`AGENT`) ne sont plus hardcodés à chaque ligne. Ils sont définis **une seule fois** dans un bloc de configuration en haut du fichier, puis référencés partout via les placeholders `{SPACE}` et `{AGENT}`.
- **Avant** : les identifiants d'espace et d'agent étaient répétés dans les exemples, règles et commandes, à modifier manuellement pour réutiliser le template.
- **Après** : 2 lignes à modifier pour adapter le template à n'importe quel projet/agent.
- **Exemples simplifiés** — Les 6 exemples `live_note` répétitifs (un par catégorie) sont remplacés par un seul exemple générique avec `<catégorie>`.
- **Guide d'intégration Cline** (`GUIDE_INTEGRATION_CLINE.md`) mis à jour pour référencer le nouveau format template avec `{SPACE}/{AGENT}`.

## [0.7.2] — 2026-03-12

### Corrigé — Bug CLI `token create` (parsing des options)
- **`permissions` devient une option nommée** — Dans `token create example-agent --email user@example.com --permissions read,write`, Click interprétait `--email` comme la permission positionnelle et rejetait la commande. `--permissions/-p` est maintenant une option obligatoire, cohérente avec `token update`.
- **Shell interactif corrigé** — Le parsing accepte `--permissions/-p`, `--email/-e`, `--space-ids/-s` et `--expires-in-days`. La forme positionnelle historique `token create example-agent read,write` reste compatible dans le shell.
- **Aide enrichie** — Exemples ajoutés dans le help de `token create` (CLI et shell).

### Nouvelle syntaxe
```bash
# CLI Click
token create example-agent -p read,write --email user@example.com
token create bot-ci --permissions read
token create admin-ops -p read,write,admin

# Shell interactif (rétrocompat positionnelle)
token create example-agent -p read,write --email user@example.com
token create example-agent read,write    # ← fonctionne encore
```

## [0.7.1] — 2026-03-12

### Sécurité — Alignement des droits avec Graph Memory
- **Auto-ajout du space au token à la création** — Quand un client restreint (`space_ids: ["A"]`) crée un space "B", le space B est automatiquement ajouté à ses `space_ids` dans `tokens.json`. Élimine le deadlock UX où le client ne pouvait pas accéder au space qu'il venait de créer. Nouvelle méthode `TokenService.add_space_to_token()`.
- **Filtrage `backup_list` par space_ids du token** — Un client ne voit plus que les backups des spaces auxquels il a accès. Corrige une fuite d'information où un client pouvait lister tous les backups de tous les espaces.
- **Confirmation `backup_download` sécurisé** — Vérifié que `check_access(space_id)` est déjà en place (extrait le space_id du backup_id). Aucune modification nécessaire.
- **Script de recette unifié** — `scripts/test_recette.py` propose quatre suites (`--suite recette,isolation,qualite,graph`). La suite `isolation` vérifie les restrictions d'accès par espace, le filtrage des backups, le refus d'écriture read-only et l'ajout du nouvel espace au token. Ces contrôles d'allowlist ne constituent pas une frontière multi-tenant Hivemind.
- **Champ `email` dans les tokens** — Alignement Graph Memory : `admin_create_token(email=)` optionnel pour la traçabilité. Affiché dans `token list` (colonnes : Nom, Email, Hash, Permissions, Espaces, Créé le, Expire). CLI : `--email/-e`, Shell : `--email`.
- **CLI complète (32/32 outils)** — Ajouté : `space summary`, `space export`, `backup download`, `gc` en Click et Shell interactif.
- **WAF rate limits ×3** — MCP 200→600 req/min, API 60→120, Global 500→1500 (résout les TaskGroup errors).
- **Nettoyage scripts/** — 5 scripts supprimés (test_qualite, test_multi_agents, test_gc, test_graph_bridge, test_markdown_engine), tout intégré dans `test_recette.py`.

---

## [0.6.0] — 2026-03-11

### Changé — Consolidation chirurgicale (édition par section Markdown)
- **Refonte majeure du consolidateur LLM** — Passage du mode "réécriture complète" au mode "édition chirurgicale". Le LLM produit désormais des **opérations d'édition par section Markdown** (`replace_section`, `append_to_section`, `prepend_to_section`, `add_section`, `delete_section`) au lieu de réécrire les fichiers entiers.
- **Préservation des sections non modifiées** — Les sections sans opération d'édition restent intactes octet pour octet. Les sections explicitement remplacées peuvent perdre du contenu : ce mécanisme ne garantit pas la conservation sémantique de tous les faits.
- **Moteur d'édition Markdown** — Nouveau moteur dans `consolidator.py` : `_parse_sections()`, `_find_section_index()` (matching flexible 3 niveaux : exact → sans # → case-insensitive), `_reconstruct_from_sections()`, `_apply_operation()`.
- **Prompts LLM mis à jour** — Le prompt système et utilisateur demandent des opérations d'édition au format JSON structuré, avec 3 actions par fichier : `edit` (opérations chirurgicales), `create` (nouveau fichier), `rewrite` (fallback justifié).
- **Rétrocompatibilité** — Si le LLM retourne l'ancien format `bank_files`, conversion automatique via `_convert_legacy_format()`.

### Ajouté
- **Métriques de consolidation enrichies** — `operations_applied` et `operations_failed` dans le retour de `bank_consolidate` et dans le front-matter de `_synthesis.md`.
- **77 tests unitaires** — `scripts/test_markdown_engine.py` couvre le moteur d'édition : parsing, reconstruction, idempotence, toutes les opérations, cas limites, scénarios réalistes.
- **Test E2E consolidation chirurgicale** — `test_surgical_consolidation.py` : 7 phases (création, consolidation create, snapshot, notes supplémentaires, consolidation chirurgicale, comparaison avant/après, nettoyage).
- **Test A/B** — `run_ab_test.py` : compare production (ancien mode) vs local (nouveau mode) sur les mêmes données.

### Mesures historiques sur un cas A/B

Ces observations décrivent un seul essai de cette version, pas une garantie de
performance, de coût ou de conservation des faits sur d'autres banques/modèles.

| Métrique                     | Ancien mode (réécriture) | Nouveau mode (chirurgical)      |
| ---------------------------- | ------------------------ | ------------------------------- |
| Lignes perdues (progress.md) | 10                       | **0**                           |
| Lignes perdues (total)       | 28                       | **1** (replace_section attendu) |
| Tokens completion LLM        | 4850                     | **3993** (-18%)                 |
| Durée consolidation          | 29s                      | **14.4s** (-50%)                |

## [0.5.3] — 2026-03-09

### Corrigé — Validation des permissions tokens
- **Bug "permissions all"** — Le système acceptait n'importe quel texte comme permission (ex: `"all"`), mais `check_write_permission()` et `check_admin_permission()` ne reconnaissaient que `"read"`, `"write"` et `"admin"` individuellement. Un token créé avec `permissions="all"` était donc inutilisable pour les opérations write/admin.
- **Validation côté serveur** — `VALID_PERMISSIONS = {"read", "write", "admin"}` défini dans `core/tokens.py`. Les méthodes `create_token()` et `update_token()` rejettent désormais les permissions invalides avec un message explicite.
- **Validation côté CLI** — `token create` utilise `click.Choice(["read", "read,write", "read,write,admin"])` : plus de texte libre, Click rejette immédiatement les valeurs invalides.
- **Validation côté shell** — Le shell interactif valide aussi les permissions avant l'appel MCP.

### Ajouté — Commande `token update`
- **CLI Click** : `token update <hash> --permissions read,write --space-ids "p1,p2"` — permissions contraintes par `click.Choice`
- **Shell interactif** : `token update sha256:a8c5 --permissions read,write` avec parsing des flags `-p`/`-s`
- **Autocomplétion** enrichie dans le shell : `--permissions`, `--space-ids`, `read`, `read,write`, `read,write,admin`

## [0.5.2] — 2026-03-09

### Ajouté — Suppression physique des tokens
- **`admin_delete_token`** 👑 — Supprime physiquement un token du registre `tokens.json` sur S3
- **`admin_purge_tokens`** 👑 — Purge en masse : tokens révoqués seuls (`revoked_only=True`) ou tous (`revoked_only=False`)
- **32 outils MCP** (était 30) — 7 catégories (admin passe de 5 à 7 outils)
- **Script `scripts/delete_tokens.py`** — Utilitaire CLI pour lister, révoquer et purger les tokens à distance
  - `list` : liste les tokens
  - `revoke_all` : révoque tous les tokens actifs
  - `purge` : supprime physiquement les tokens révoqués
  - `purge_all` : supprime physiquement TOUS les tokens

### Notes
- Le **bootstrap key** (variable d'environnement `ADMIN_BOOTSTRAP_KEY`) n'est jamais stocké dans `tokens.json` et ne peut pas être supprimé
- Les 2 nouveaux outils utilisent le pattern `Annotated[type, Field(description="...")]` pour les descriptions Cline
- Méthodes `delete_token()` et `purge_tokens()` ajoutées dans `TokenService` (`core/tokens.py`)

<!-- /non-claims -->
