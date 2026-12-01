# Portable S3 destination admission

The `strict` profile allocates a new `hivemind-<UUID>` bucket. The `portable`
profile accepts an explicitly supplied empty bucket or allocates one when no
bucket is supplied. Both use Hivemind's minimum write contract and complete
current-object inventories. Neither inspects bucket region or policies.
No bundled object store or provider administration API is involved. Imports
under `live_mem` remain transitional. See [S3 operator support](S3_SUPPORT.md)
for bucket configuration, read-only AWS CLI checks and provider risks.
QNAP Qobjects is for local use and development only, not production.

```sh
python -m live_mem.auth_install_cli --storage-profile portable \
  --destination-bucket your-empty-test-bucket --output-directory /private/new-install
```

Omit `--destination-bucket` to allocate a random `hivemind-<UUID>` bucket.
For a scoped operator/test principal, `--bucket-prefix your-test-prefix-` changes
that portable allocation prefix (3..31 lowercase letters/digits/hyphens, ending
with a hyphen). It cannot be combined with a supplied bucket or the strict profile. The
portable allocator sends exactly one `CreateBucket`, after confirming that its
generated name is absent. It omits `CreateBucketConfiguration` in `us-east-1`,
and supplies `LocationConstraint` elsewhere. It never repeats creation as a
capability check: AWS documents a legacy duplicate-create success in
[us-east-1](https://docs.aws.amazon.com/AmazonS3/latest/API/API_CreateBucket.html).
Neither allocator resets a bucket, changes ACLs, or adopts a populated target.

Use an explicit operator-owned endpoint, `S3_REGION_NAME`, bucket-scoped
`S3_ACCESS_KEY_ID` and `S3_SECRET_ACCESS_KEY`, plus `S3_SIGNATURE_MODE=sigv4` for
AWS. `dual` retains the existing SigV2 data / SigV4 metadata compatibility path;
it must pass the same witnesses and is not an AWS profile. Requests use path
addressing. Configure the regional endpoint; directory/S3 Express buckets are
outside this profile. Endpoint URLs must be HTTP(S) origins without embedded
credentials, path, query or fragment. Use HTTPS and the existing CA trust settings
for remote deployments; HTTP is only suitable for explicitly trusted test/local
networks. Keep credentials in protected operator secret configuration, never in
arguments, manifests, logs or Git. Existing SSE-S3/KMS settings apply to probe and
publication writes; the principal needs the corresponding KMS rights when used.
The installer writes generated identity secrets only to its private local files.
It does not copy S3 credentials into activation files.

## Principle: minimal S3, Hivemind owns data safety

Hivemind uses only the smallest and most widely implemented S3 operations:
full-object `PutObject`, `GetObject`/`HeadObject` with ranges, `DeleteObject`,
`ListObjectsV2` and ordinary multipart upload. Data safety is Hivemind's own
job: the authority store and its lease serialize memory effects, every write is
read back exactly, snapshots use single-use keys verified by SHA-256, and the
inventory is complete. No provider feature (conditional headers, versioning,
lifecycle, object lock, replication) is relied on for correctness; where a
request still carries a condition it is defence in depth that a provider may
honor or ignore. Region, versioning, lifecycle, replication and retention are
operator configuration matters, documented in [S3 support](S3_SUPPORT.md),
not installer admission checks.

## Required API and semantic subset

| API | Required behavior / permission |
| --- | --- |
| `HeadBucket`, `CreateBucket` | Allocation only; known absence (HTTP 404) before a single create, never a duplicate create. Supplied targets need no create permission. |
| `ListObjectsV2` | Complete current-object inventory with continuation tokens, no missing/duplicate/malformed pages. Bounds fail closed, never truncate to success. |
| `GetObject` | Exact bounded bytes and ETag from the same response; strong read-after-write/delete consistency. |
| `PutObject` | Atomic full-object write with exact readback and a new ETag. Requests carry `If-None-Match: *` or `If-Match`; the provider must accept them and may honor or ignore the condition (#1827). |
| `DeleteObject` | Matching `If-Match` accepted, exact read-after-delete; the condition may be honored or ignored. No `VersionId` deletion. |
| `CompleteMultipartUpload` | Ordinary completion, without any condition, for authority snapshots. Hivemind refuses a snapshot key that already exists and verifies each object by full SHA-256 readback before its manifest (#1825). |
| Storage witness (#1723, #1827) | Core runs the [witness below](#conditional-write-witness) against its own bucket with its application credential at every startup, under a fresh UUID namespace. No persistent qualification document or operator command is used. A failed witness leaves Core serving with MID refused. The installer and `import-v2` apply the same contract. |

No IAM enumeration, root credential, provider CLI, local service discovery or
administrator API is needed. AWS requires SigV4 for
[conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html),
which Hivemind still sends. Advertising “S3-compatible” alone is insufficient.
A probe detects missing semantics; it cannot certify all provider concurrency
or exclude unknown external writers. Operators must control all destination
writers and keep its bucket policies stable throughout preparation/publication.
A dedicated bucket belongs to one installation: its Core and worker share one
authority store, which serializes memory effects (#1826). A shared bucket never
coordinates independent stores, and on a provider that ignores conditions the
destination claim below no longer separates two concurrent installers: run one.
Source drainage and exclusion belong to the import/upgrade procedure, not
the destination report.

An empty destination means no **current logical objects** in the entire bucket,
not merely an empty prefix. Historical versions and delete markers can remain.
The installer never rewrites/deletes those versions or changes bucket policies.
The operator must exclude earlier uploaders
and confirm the [bucket settings](S3_SUPPORT.md#configure-the-bucket); Hivemind
never aborts an unknown upload or treats a policy-read response as a safety proof.
Portable preparation refuses observed incomplete uploads. `ListMultipartUploads`
access denial (403/`AccessDenied`) or non-implementation (501/`NotImplemented`)
is tolerated. Other errors or malformed responses refuse before the claim.

## Conditional-write witness

Since #1827 this build requires no conditional refusal from the provider. Hivemind
serializes its own memory effects in the authority store before any S3 mutation
(#1826) and still sends `If-None-Match: *` or `If-Match`; a provider may honor or
ignore them. The witness checks that the provider applies exactly the requests
Hivemind sends: a create reads back its bytes, a complete LIST shows it, a replace
with the current ETag reads back new bytes and a new ETag, a matching DELETE leaves
nothing to read or list. Authority snapshots need only ordinary multipart upload,
without any condition (#1825).

Core runs the witness at every start and logs one line,
`storage_qualification code=<code> step=<step> probe_namespace=<prefix>` (`code=qualified` when every step
passed). `python -m live_mem.core.maintenance_cli status` prints the same result as `storage_qualification`
(`qualified`, also where no S3 witness runs, or the code). A failed witness keeps Core, reads and SHORT
available; MID writes fail with `auth17_commit_unqualified` and the code. Fix the backend and restart Core:
there is no retry or hot reload. The public `/health` is unchanged and does not carry this result:
`native_auth_routes` stays `ready` when the witness fails.

| Code | Feature | What the witness saw (`step`) | Installer code |
| --- | --- | --- | --- |
| `storage_readback_unqualified` | read after write | A read returned other bytes than the create wrote (`create`). | `fresh_install_readback` |
| `storage_list_unqualified` | complete LIST | LIST missed the created key or still showed the deleted one (`list`, `list_after_delete`). | none |
| `storage_replace_unqualified` | replace | A PUT with the current ETag was acknowledged but did not replace the bytes or change the ETag (`replace`). | `fresh_install_replace_conditions` |
| `storage_delete_readback_unqualified` | read after delete | Bytes were still readable after the matching DELETE (`delete`). | `fresh_install_delete_readback` |
| `storage_qualification_pending` | unknown | A request failed or its outcome is unknown, including a refusal of a write whose condition holds. Nothing is retried or cleaned up; `step` says where. | none |
| `storage_qualification_binding` | none | The generated probe namespace was already occupied (`binding`). | none |

Earlier builds also required refusals and reported `storage_create_only_unqualified`,
`storage_stale_replace_unqualified`, `storage_delete_unqualified`, `fresh_install_create_only_conditions`
and `fresh_install_delete_conditions`; this build no longer produces them.

**Accepted residual (owner, 2026-11-04).** On a provider that ignores conditions, a request
the provider applies after the 40-second quarantine and an operator settlement, or sent by a
process frozen beyond it, can overwrite a newer object, where a provider honoring conditions
refuses it. The same holds for a late personal-space seed after the space was activated and
edited. Hourly summaries rely on the single Core lease and may replace an unreadable hour
object. Keep important data on a provider that honors conditions.

Reproduce the witness outside Hivemind with an AWS CLI v2, a scratch bucket and the endpoint, region and
credentials Core uses:

```sh
S3="aws s3api --endpoint-url https://your-s3-endpoint"; B=your-test-bucket; K=witness/probe
# 1. Create, read back and list: each command must succeed and show the key.
$S3 put-object --bucket $B --key $K --body f1 --if-none-match '*'
$S3 get-object --bucket $B --key $K out1 && cmp f1 out1
$S3 list-objects-v2 --bucket $B --prefix witness/ --query 'Contents[].Key'
# 2. Replace with the current ETag: new bytes and a new ETag.
OLD=$($S3 head-object --bucket $B --key $K --query ETag --output text)
$S3 put-object --bucket $B --key $K --body f2 --if-match "$OLD"
$S3 head-object --bucket $B --key $K --query ETag --output text
# 3. Matching DELETE: nothing left to read or list.
NEW=$($S3 head-object --bucket $B --key $K --query ETag --output text)
$S3 delete-object --bucket $B --key $K --if-match "$NEW"
$S3 list-objects-v2 --bucket $B --prefix witness/ --query 'Contents[].Key'
# 4. Ordinary multipart upload (authority snapshots): every command must succeed, without any condition.
UP=$($S3 create-multipart-upload --bucket $B --key $K --query UploadId --output text)
ETAG=$($S3 upload-part --bucket $B --key $K --upload-id $UP --part-number 1 --body f2 --query ETag --output text)
$S3 complete-multipart-upload --bucket $B --key $K --upload-id $UP \
  --multipart-upload "{\"Parts\":[{\"PartNumber\":1,\"ETag\":$ETAG}]}"
```

Provider evidence and the accepted late-write risks are described in
[S3 operator support](S3_SUPPORT.md#qnap-qobjects-local-and-development-only).
Cloud Temple Object Storage passed the recorded PUT/DELETE conditions and ordinary
multipart checks; AWS S3 and OVHcloud Object Storage are validated by the owner.
QNAP Qobjects is restricted to local use and development, with ignored conditions
and compensated LIST quirks; it is not a production target.

## Ownership, publication and interruption

The existing private, fsynced intent and generated secret custody precede every
SDK call. `prepare_destination(storage, operation_id=..., intent=..., region=...,
allocation_id=None, allocation_prefix='hivemind-')` returns the owned probe bytes and report. The caller owns
private intent persistence, transport lifetime and final publication. It returns
`(owned_bytes_by_key, admission_report)`. An allocation ID is only used for the
installer's matching generated UUID bucket. Every SDK mutation has one attempt;
timeout/cancellation never authorizes replay.

After the emptiness check, all preparers compete for the same immutable
`_system/auth-destination-claim.json` with `If-None-Match: *`. Its exact bytes bind
the operation, endpoint, bucket, region, signing and intent digest. A second
inventory permits only that claim. Probes touch only that operation's UUID
namespace. Final inventory and exact readback permit only owned artifacts.
The report has kind `portable-s3-destination-v1` and `producer_exclusion=false`;
it does not certify exclusion of external writers. The fresh installer publishes
the local authority store only after the owned inventory and bytes are verified.

A claim has no automatic expiry, takeover, deletion or reset. An abandoned
claim or staging record makes a destination nonempty even when no store was published.
Keep its private operation directory and bucket; absence of `complete.json`,
time elapsed or a dead process does not prove remote non-effect. There is no
automatic resume. Use another independently verified empty target after resolving
prior effects, or a separately authorized operator recovery; never delete records
just to make the emptiness check pass. Close/drain all submitted SDK calls before
closing transport, including under cancellation.

## Fixed diagnostics

No raw SDK error, policy content or credential crosses the CLI boundary.
`auth_install_cli --output-directory` keeps its generic `refused` and `guidance`
and adds the code below as `diagnostic`; `upgrade_cli import-v2` does the same
for `import_storage_unqualified` with the witness code.

| Code | Action |
| --- | --- |
| `s3_destination_multipart` | A multipart upload was observed or its listing was malformed/truncated. Resolve with its owner or choose another empty bucket; no automatic abort. |
| `s3_destination_not_empty`, `fresh_install_bucket_not_empty`, `fresh_install_foreign_objects` | Preserve content/claims; investigate unexpected writers or choose a verified empty target. |
| `exact_io_condition_failed` | Concurrent ownership/publication conflict; retain intent, do not retry blindly. |
| `fresh_install_replace_conditions`, `fresh_install_readback` | The provider did not apply a replace with the current ETag, or returned other bytes; do not use it or substitute HEAD-then-mutate. See the [witness table](#conditional-write-witness). |
| `fresh_install_delete_readback` | A read after the matching DELETE still returned bytes. Managed memory bank writes cannot be qualified there; Core startup reports `storage_delete_readback_unqualified`. |
| `exact_io_inventory*`, `exact_io_backend` | Incomplete/bounded inventory or uncertain transport; retain intent and investigate. |

## Evidence boundary

Unit tests reuse the existing exact-I/O fake and real storage facade; the native
installer test opens the actual runtime. External tests require explicit test
configuration from #823, unique run/attempt ownership and cleanup restricted to
owned test objects. Bucket-wide mode changes or allocation need dedicated
disposable test buckets, never just a shared prefix. No CI admission expansion
or new service is introduced. Unit witnesses do not qualify a production
migration; follow the [supported upgrade procedure](UPGRADE_1_6_TO_1_7.md).


## Reproduce the focused external witness

The committed `tests/test_s3_destination_external_integration.py` is opt-in and
never starts a server. Set these nonsecret inputs explicitly:

```sh
export HIVEMIND_TEST_S3_DESTINATION=1
export HIVEMIND_TEST_S3_ENDPOINT_URL=https://your-test-service.example
export HIVEMIND_TEST_S3_REGION=us-east-1
export HIVEMIND_TEST_S3_SIGNATURE_MODE=sigv4
export HIVEMIND_TEST_S3_BUCKET_PREFIX=your-test-prefix-
export HIVEMIND_TEST_S3_CREDENTIALS_FILE=/private/path/test-s3.env
export HIVEMIND_TEST_S3_RECEIPT_DIRECTORY=/private/path/test-receipts
uv run pytest -q tests/test_s3_destination_external_integration.py
```

The credential file must be a regular, single-link, owned mode-0600 file containing
`S3_ACCESS_KEY_ID` and `S3_SECRET_ACCESS_KEY`. No symlinks. The existing receipt
parent must be owned mode 0700 and have an absolute path without whitespace,
interpolation or symlinks (the installer uses it). Missing/partial configuration
on explicit opt-in **fails**; a skipped default collection is no qualification.
The service must support the subset above, plus test-only `ListObjectVersions`,
`DeleteObjectVersion` and `DeleteBucket` on newly created disposable buckets.
This opt-in test still includes a strict concurrent-claim refusal witness; it
is not a minimum-contract qualification for providers that ignore conditions.
#1837 owns that test-profile realignment. No lifecycle policy is installed by
this test, and no removed installer policy refusal remains part of its journey.

One UUID run and attempt owns all target receipts, with a private fsynced intent
before each creation/preparation. The journey covers destination preparation,
strict concurrent claim, populated-target refusal and interruption after a real
claim. Successful dedicated targets are removed only after their complete version
inventory matches the run's known keys and operation namespaces. Unknown content
or an uncertain outcome is retained for explicit operator settlement. Preserve
failed targets and private receipts; never install lifecycle expiry as cleanup.
