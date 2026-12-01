# Project Mesh

> **Scope:** public positioning, protocol docs, release docs, landing-page copy.
> **Related:** [`POSITIONING.md`](POSITIONING.md).

## Delivery scope

The [consolidation journal](CONSOLIDATION_JOURNAL.md) is local evidence, never
Mesh protocol truth or a replicated global history. Its readers report partial
historical coverage. The current shared-space consolidation refusal remains.

The current two-instance pairing flow remains available. The planned extension
to MID, LONG and ontology support targets **V2**, with no committed delivery
date. The re-established 1.8.0 roadmap (SCIM, standalone upgrades and external
Plakar backup integration) does not include this Mesh extension or change the
existing full-mesh all-ACK contract or enable compaction of shared spaces.
The 1.7 Portal enrollment guidance is a separate operator improvement.

## Definition

**Project Mesh** is Hivemind's project-level synchronization feature.

It lets several teams, contributors, and agent fleets connect around one
logical project memory space. The feature exists so software teams can
accelerate development cycles: multiple contributors can work in parallel with
their own agents without losing context, overwriting each other's memory, or
turning the project owner into the manual handoff layer. The current V1
operator pairing flow federates exactly two sovereign Hivemind instances; it
does not provision a third node.

## Operator quickstart

Project Mesh is enabled by default. Configure each instance with its own
Ed25519 identity, public HTTPS URL, and display name; the exact deployment
variables and key handling are in
[`DEPLOYMENT.md`](DEPLOYMENT.md#project-mesh-deployment).
An intentionally non-Mesh deployment must set `HIVEMIND_MESH_ENABLED=false`.

The normal operator journey deliberately has three actions and no protocol
wizard:

If the intended source is an existing committed space whose Mesh status is
**Local only**, first choose **Prepare for Project Mesh**. This is a separate,
one-way prerequisite, not a fourth pairing action and not an implicit part of
Create. Stop every same-space agent, writer, consolidation, repair, restore,
GC, and other maintenance job before confirming the writers/jobs-quiesced
attestation. The service records a durable intent, marks the source `UNSAFE`
before adding its single-member genesis, validates every persisted object, and
writes `HEALTHY` last. Existing rules, SHORT, MID, metadata, and long binding
are not rewritten.

If preparation is interrupted at an exact expected prefix, the console offers
**Resume preparation**. Corrupt, unexpected, gapped, identity-mismatched, or
otherwise divergent state remains fail-closed as recovery-required; it is not
overwritten or downgraded to local-only. This maintenance boundary is not an
online atomic-conversion claim. After preparation, shared writes still need a
real locally HELD lease and the normal Mesh commit path; unsupported mutation
paths may continue to fail closed. Preparation never manufactures a lease just
to make the source appear writable.

1. An administrator on the initialized source creates one invitation. It is
   opaque, one-time, and expires after exactly **3,600 seconds**.
2. An administrator on a verifiably blank target stops every same-space agent,
   direct writer, consolidation, repair, restore, GC, and maintenance job;
   confirms that quiescence; then pastes and accepts the code. The target
   validates the signed source and reserves the space before its claim; the
   confirmation is an operational precondition, not a cross-process write
   transaction. It does not ask for a key, endpoint, epoch, manifest, snapshot,
   or per-peer ACK.
3. The source administrator verifies the derived target identity and approves.
   The services complete the full-mesh membership ACK, signed bounded bootstrap,
   final ACK, and activation in the background.

A newly created standard space is blank for pairing while all six initial
documents are unchanged, its rules are the shipped standard and it has no
consolidation history, notes, synthesis or Mesh state. Bootstrap replaces those
empty templates with the verified source snapshot; a changed, missing or extra
document refuses pairing. Existing populated spaces are never merged.

This V1 workflow requires the source space to have exactly one active member
and provisions a two-node mesh. It fails closed when the source already has
more than one active member. Adding a third node, or otherwise enrolling into
an existing two-node mesh, is not supported by this workflow in V1.

The target's durable reservation is backed by signed, direct per-space fence
records, so an independent missing or corrupt reservation/fence record cannot
silently reopen ordinary writes. Those records are not a substitute for storage
rollback protection: deletion or loss of the raw reservation together with every
direct target record (admission anchor, floor, current tail, and fence), or
restoring that complete historical set of target-local S3 objects, is
indistinguishable to the ordinary-write fence, which deliberately performs no
session scan, from a never-paired or genuine historical state. Treat such an
incident as a storage-integrity recovery, use the bucket versioning and
Object Lock controls described in [the security model](SECURITY.md), and resync
or rebuild the node explicitly rather than attempting a local pairing repair.

If Accept crashes before it has stored its first local pairing artifact/session,
the target reservation is intentionally retained. An administrator may use the
explicit **Recover orphaned target reservation** action only for that exact
pair/space after the service has re-proved that the target is blank and that no
outbound claim/session makes the reservation ambiguous. A retained signed join
claim is ambiguous even if the local target session is missing: the session may
have been lost after that claim reached the source. The action is audited; it
never cancels a post-membership/import tail and never merges populated data.
Any other incomplete pairing remains fenced and follows its reported resume,
resync, or eviction recovery path.

Use `/#/mesh` and `/#/mesh/<space-id>` for this workflow. Project
Mesh is not an MCP tool family: regular agent discovery remains capped at 24
canonical tools and exposes no `mesh_*` name. If a post-mutation step fails,
the session reports `blocked_recovery`; use its explicit resume, resync, or
eviction guidance rather than attempting a rollback.

The console enables **Create invitation** only for a freshly inspected `ready`
source. Create never initializes or repairs the source; preparation and
invitation issuance remain distinct confirmed admin operations.

## Product Vocabulary

Use this hierarchy consistently:

| Name | Meaning |
| --- | --- |
| **Hivemind** | The open memory layer for collective agent awareness: one MCP service, `short` / `mid` / `long` memory, workspace-owned context. |
| **Project Mesh** | The Hivemind project-level synchronization feature. Its V1 pairing workflow provisions exactly two sovereign instances around one project memory space. |
| **Mesh Sync** | The technical synchronization protocol/action behind Project Mesh. Mesh Sync V1 is full-mesh all-ACK. |

Do not use "Hivemind" alone as a public synonym for the full-mesh protocol.
Hivemind is the product. Project Mesh is the feature.

## Core Use Cases

### Multi-team software development

Several teams can work on the same project with their own agent fleets. They
can share one Hivemind deployment, or use the V1 two-instance pairing workflow.
Each deployment keeps local operational autonomy while shared project memory
is synchronized through Project Mesh.

### Open-source agent contribution

External contributors can bring their own agents and tooling into a project via
scoped credentials. Project Mesh provides shared memory, provenance, membership,
and synchronization boundaries without requiring every contributor to use the
same model vendor or agent runtime.

### Faster development cycles

Agent fleets can split work across issues, reviews, docs, tests, and recovery
without stepping on one another. Shared mutations are serialized through the
implemented Project Mesh path: durable queue, token lease, term, fencing,
staging, manifest, `BANK_COMMIT`, and ACKs.

## V1 Claims Contract

Project Mesh V1 is conservative by design:

- **Mesh Sync V1 is full-mesh all-ACK, not quorum.**
- No hub topology.
- No permanent master after bootstrap.
- No offline-first CRDT behavior.
- No merge of two already-populated spaces.
- The V1 pairing workflow provisions a two-node mesh from a single-active-member
  source; it does not enroll a third node into an existing mesh.
- No parallel collective consolidation.
- No public multi-tenant behavior in the open-source edition.
- `long` memory is never the source of commit validity, rollback, audit,
  tombstones, watermarks, or recovery.

## Copy Rules

Prefer:

- "Project Mesh synchronizes multiple teams and agent fleets around one project
  memory space."
- "Mesh Sync V1 is full-mesh all-ACK."
- "Two sovereign instances, shared project memory in the V1 pairing flow."
- "Open-source contributors can bring their own agents without giving up
  provenance or ownership."
- "Accelerate software development cycles without context collisions."

Avoid:

- "Hivemind is quorum."
- "Project Mesh is multi-tenant."
- "Offline merge" / "CRDT" / "hub" / "leader" / "permanent master".
- "Unlimited parallel agents."
- "Long memory decides commit validity."
