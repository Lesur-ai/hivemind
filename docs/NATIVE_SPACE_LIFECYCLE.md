# Spaces from a signed-in Portal

The Portal's existing **Create space** and **Space → Settings → Delete space**
actions use the same native browser session as the rest of the Portal. Google
and local login consume that session contract; this capability introduces no
credential, agent, token handoff or second login.

Creation requires the session's current deployment-operator authority, or,
since 1.7.3, an active account with an unrevoked `manager` membership of the
session's tenant (#3814). Each of the two transactions (preparation, activation)
reads that authority again. A manager starts an empty space only and activates
only a creation they started: starting from an archive or a backup and deleting
a space stay operator actions. It
reserves a new common-space ID on the existing native B1 journal, prepares the
space through `SpaceService.create`, then commits an explicit user grant for
read/write/manage and adds that resource to the creating session's ceiling.
The creator can immediately list and open the result. The optional **Owner
label** remains informational; the signed-in creator receives the grant.
Operator status alone provides no access to unrelated space data.

**Create space** is one dialog from every launcher. It asks for the Space ID
and description first; owner, rules and ontology are disclosed on demand. A
partial result keeps the server's recovery contract in that same dialog: the
values sent stay visible, retry is offered only when `recovery.retry_safe` is
true and repeats the identical request, and the console never deletes,
recreates, rolls back or sends grant recovery.

Deletion requires both current deployment-operator authority and current
manage access within the session's space ceiling. The typed-ID confirmation is
unchanged, and `space_delete` still requires `confirm=True`. Native personal
spaces, shared/unsafe Project Mesh spaces, reserved prefixes and busy commit
tickets are protected. `unsafe_recovery` does not override these protections
in this Portal journey; operator recovery remains a separate procedure.

The native journal records `pending → active → deleting → deleted` in
`common_spaces`. Only `active` permits data access. Before any deletion,
the native owner checks that no ticket is pending on the space, advances its
epoch, and records `deleting`. Existing deletion code removes payload first
and its metadata marker last, with readback confirmation. Final B1 publication
removes resource grants, project bindings and legacy allowlist references.
Historical credential/session ceilings remain retained but cannot authorize a
deleted space. Deleted identifiers stay reserved; choose a new ID for a new
space to avoid reviving historical access.

## Partial results and recovery

An interrupted preparation retains its named reservation. Retry with the same
creator and exactly the same inputs. Conflicting or foreign prefix data is
preserved, never adopted or automatically erased. `created` means physical
preparation, explicit access grant and the current session ceiling are committed.

An interrupted deletion returns the existing `partial/recovery_required`
contract. The space remains `deleting`, inaccessible to data readers and new
writers. A currently authorized operator with manage access can repeat
`space_delete(confirm=True)` on that same ID. A retained deletion resumes
finalization without consuming another authority epoch. If all prefix objects
are already absent, the retained deleting binding proves a known deletion and its final
native grant cleanup can complete; intentional pre-grants to unregistered IDs
are never erased. A disconnected HTTP waiter does not cancel the owned lifecycle work.
An uncertain registry commit retains the existing runtime quarantine: restore
the native runtime to ready through its supported recovery procedure before
retrying. Never manually remove registry bindings or prefix residue.

The still-open Portal deletion dialog can retry a partial result. After reload
or navigation, the inaccessible `deleting` space is absent from the list and
Settings; the Portal currently has no recovery entry point for it. An authorized
operator must use the existing native API retry above. Surfacing retained
operations in the Portal remains a separate product decision.

Lifecycle completion capacity is reserved while a binding is pending/deleting,
using the existing control, receipt, counter and storage budgets.

Mesh/provenance/reservation checks run before the initial reservation or deletion
transition. A deterministic refusal affects only that space. Physical preparation
and payload deletion hold the space lifecycle lock, while each registry transition
uses a separate B1 item. Only the physical metadata marker's write/removal briefly
enters B1, preventing an unrelated journal capture from straddling its change.
Payload size therefore does not monopolize the identity lane. Every effect checks
current authority; revocation prevents subsequent effects. Expiry after a marker
effect leaves a recoverable pending/deleting binding, without quarantining
unrelated identity work. Uncertain journal writes still quarantine as before.

Retained deleted IDs still incur physical-observation work at future native
commits, within existing budgets. Pending reservations have no cancellation API;
resumption requires their creating user to retain operator authority. Losing that
authority can leave the ID pending until the original authority is restored. For a
manager's creation (#3814), resumption requires that the creator still holds the
`manager` role. Since 1.7.3 the scheduled recovery of interrupted creations
(startup and daily housekeeping) applies this rule too: it finishes a creation
only while its creator is still a current operator, or still a manager of the
tenant for a creation a manager started. Before 1.7.3 it finished one whose
creator was an active account still holding the creation right.

## Reusable empty target

`runtime.native.spaces.register_empty(info, space_id=..., description=...,
rules='', owner='', ontology='auto', ontology_yaml=None)` is the server-owned
empty-space registration contract for archive import #1532. `info` is the
already-admitted native Portal identity; it is revalidated against the current
Root. A `created` result guarantees the explicit creator grant and session
ceiling. The returned space contains the normal empty MID seed when standard
rules apply. This method accepts no archive, data merge or restored authority.
Archive import must preserve that target's native lifecycle identity.

For a qualified server-owned producer that must write its own marker last,
`reserve_empty(info, space_id=..., request_sha256=...)` returns `reserved` plus
`binding_id`, without writing any prefix object. Before effects, the producer
calls `check_empty_reservation` with the same space, binding and request hash.
After verifying its physical result it writes `_meta.json` last with that local
`common_binding_id`, releases its lifecycle lock, then calls `activate_empty`
with the same identifiers. The native owner reacquires lifecycle then B1,
verifies physical commitment and the local binding, and commits the explicit
creator grant/ceiling. No archive-supplied grants or binding IDs are trusted.
These are internal owner APIs, not general browser payload/note-writing routes.
Both archive validation and the physical worker remain the producer's duty.
Only unregistered, physically empty destinations may be reserved. A previously
declared space whose data vanished still requires operator recovery; this API
does not turn data loss into an empty new target or reuse a deleted binding.

## Compatibility and rollback

Roots predating `common_spaces` remain readable. Compact history audits accept
that exact historical Root fieldset as well as the current one, preserving
original source bytes and fact hashes. This compatibility does not admit unknown
fields, missing mandatory collections or invalid references, and adds no
audit format or history rewrite. Empty common-space collections
are omitted from native effect serialization to preserve historical replay.
The first reservation adds retained lifecycle records and new closed native
actions. Older binaries cannot interpret those records and must not run on this
state. A binary rollback requires the coordinated restoration of a pre-change
backup of both registry and affected space data; deleting rows is not a rollback.
Existing personal-space behavior and the legacy credential journey are preserved.

Focused evidence and the pre-implementation review are in
`DESIGN/hivemind/plans/PLAN-1614-native-spaces.md`. No live deployment or live
provider qualification is implied by local Browser/Playwright evidence.
