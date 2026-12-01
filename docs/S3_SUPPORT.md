# S3 operator support

Hivemind requires a bucket dedicated to one installation and its authority
store. Its Core and worker may share that store; independent installations
must not share the bucket. Run only one installer against a destination.
Use a production object-storage service for production data. **QNAP Qobjects
is restricted to local use and development; do not use it in production.**

The installer checks an empty current-object inventory and Hivemind's minimum
write contract. It does not inspect bucket region, versioning, lifecycle,
replication or object lock. These are operator configuration checks. In portable
installation, it also refuses an observed incomplete multipart upload; an access
denial (403/`AccessDenied`) or non-implementation (501/`NotImplemented`) does
not prevent installation; other listing errors or malformed responses refuse it. No upload is aborted. Passing the [storage witness](S3_DESTINATION_ADMISSION.md#conditional-write-witness)
does not prove that an external policy or writer cannot later alter data.

## Configure the bucket

| Setting | Operator responsibility |
| --- | --- |
| Ownership and writers | One dedicated bucket per installation. Exclude unrelated applications, manual writers and a second independent Core/store. |
| Endpoint and region | Configure the provider's endpoint, signing region and signature mode. The installer does not discover or compare the region. Cloud Temple uses `S3_REGION_NAME=us-east-1`. Allocation still uses the configured region. |
| Lifecycle | No enabled expiry or storage-class transition on current objects, including audit exports and snapshots. Noncurrent-only rules, expired-delete-marker cleanup and incomplete-upload cleanup are allowed; they are not a backup. |
| Replication | No active replication. It introduces another independently managed copy or destination outside Hivemind's authority. |
| Object lock | No default retention or legal hold that prevents the application's expected updates/deletes. Hivemind does not configure or remove retention. |
| Versioning | Allowed (never enabled, Enabled or Suspended). Historical versions and delete markers may remain in an empty current-object inventory; Hivemind does not erase them. Versioning does not make ignored write conditions effective. |
| Incomplete multipart uploads | Use a destination with none. The portable installer refuses any observed upload; 403/`AccessDenied` or 501/`NotImplemented` is tolerated; other errors refuse installation. An earlier uploader could complete one after the emptiness check. Resolve it with its owner; never abort an unknown upload merely to make installation succeed. |
| Recovery | Keep tested, off-host backups of memory objects and the matching authority/private stores. A derived LONG graph or a local NAS version history is not a complete installation backup. |

## Read-only checks with AWS CLI v2

Use an operator profile or protected environment credentials. Keep keys out of
command arguments and logs. These commands read configuration and inventory;
they do not change a policy, erase an object or abort an upload. Configure a
trusted CA with `AWS_CA_BUNDLE` when the endpoint uses a private CA.

```sh
export AWS_PROFILE=hivemind-operator
export AWS_DEFAULT_REGION=your-provider-signing-region
export S3_ENDPOINT=https://your-s3-endpoint
export S3_BUCKET=your-dedicated-bucket

aws --endpoint-url "$S3_ENDPOINT" s3api get-bucket-location --bucket "$S3_BUCKET"
aws --endpoint-url "$S3_ENDPOINT" s3api get-bucket-versioning --bucket "$S3_BUCKET"
aws --endpoint-url "$S3_ENDPOINT" s3api get-bucket-lifecycle-configuration --bucket "$S3_BUCKET"
aws --endpoint-url "$S3_ENDPOINT" s3api get-bucket-replication --bucket "$S3_BUCKET"
aws --endpoint-url "$S3_ENDPOINT" s3api get-object-lock-configuration --bucket "$S3_BUCKET"
aws --endpoint-url "$S3_ENDPOINT" s3api list-multipart-uploads --bucket "$S3_BUCKET"
aws --endpoint-url "$S3_ENDPOINT" s3api list-objects-v2 --bucket "$S3_BUCKET"
```

Keep automatic pagination enabled for inventories; one page cannot prove an
empty bucket. Inspect lifecycle `Rules` with `Status: Enabled`, particularly
`Expiration` and `Transitions`; replication rules must not be enabled, and
`ObjectLockConfiguration.Rule.DefaultRetention` must be absent. Consult the
provider's operator interface for legal holds or settings its S3 API does not
expose. AWS documents the [lifecycle](https://docs.aws.amazon.com/cli/latest/reference/s3api/get-bucket-lifecycle-configuration.html),
[replication](https://docs.aws.amazon.com/cli/latest/reference/s3api/get-bucket-replication.html)
and [object-lock](https://docs.aws.amazon.com/cli/latest/reference/s3api/get-object-lock-configuration.html)
responses and permissions. These optional reads belong to the operator; the
application principal need not have them.

On AWS, `NoSuchLifecycleConfiguration` means no lifecycle configuration. An
`AccessDenied`, `NotImplemented`, timeout, malformed response or successful
bucket listing returned for a metadata request does **not** establish a safe
configuration. Confirm the setting through the provider or bucket operator.
Region and policy APIs are not installer prerequisites. The optional multipart
observation tolerates only 403/`AccessDenied` and 501/`NotImplemented`; other
listing failures refuse preparation before the claim. If an inventory or the write witness fails,
use the [admission diagnostics](S3_DESTINATION_ADMISSION.md#fixed-diagnostics)
and preserve the failed installation's private intent and destination.

## QNAP Qobjects: local and development only

The QNAP service exercised on 4–5 November 2026 is usable for local/development
work with the following accepted limitations. This is evidence about that
service, not a certification of every QNAP model or firmware.

- It applies stale `If-Match` writes/deletes and duplicate `If-None-Match` writes
  instead of refusing them. A delayed request applied after quarantine and
  operator settlement, or a process resumed after a long suspension, can
  overwrite a newer object. A late personal-space seed can also replace an edit.
  Hivemind's authority store, lease and exact readback reduce this exposure;
  they do not eliminate this residual risk on that service.
- This run used `S3_SIGNATURE_MODE=dual`. Switching this service to `sigv4`
  did not pass the startup create witness; successful HEAD/LIST reads alone
  do not qualify its writes. Revalidate the exact mode on your own service.
- Large HTTP metadata values were rejected with `InvalidURI`, including a
  900-byte test value. An ordinary body and short metadata succeeded. Do not
  interpret that diagnostic as proof that the object key is wrong; verify
  metadata limits as well. This does not qualify a general NAS size ceiling.
- Versioning did not correct ignored write conditions in the recorded tests. It may
  retain history, but it does not prevent a stale write or replace a tested
  backup. Do not keep the only copy of important data on this development NAS.
- The tested endpoint returns a null location and accepted `us-east-1` signing.
  Use `S3_REGION_NAME=us-east-1` for that endpoint. Its metadata subresources may
  return a bucket listing rather than their configuration; use the NAS
  administration interface to check policy settings. Hivemind no longer uses
  region or policy responses for installer admission; the optional multipart
  observation has the narrower behavior described above.
- LIST returned URL-encoded names without the expected encoding declaration,
  and DELETE left zero-byte keys ending in `/`. Hivemind decodes keys exactly
  once and ignores these directory markers, logging `storage_listing
  marker_ignored`. Other unexpected objects and incomplete inventories still
  fail closed; this compensation does not qualify arbitrary listing defects.
- Ordinary multipart uploads passed. Conditional multipart completion returned
  HTTP 503; Hivemind snapshots use ordinary completion, unique keys and SHA-256
  readback, not that provider feature.

The installer's `storage_conditions_honored=false` warning records the ignored
conditions; it is not a production approval. For production, choose a service
that honors write conditions and qualify it with the application credential.
Cloud Temple Object Storage passed the recorded PUT/DELETE-condition and
ordinary-multipart checks; AWS S3 and OVHcloud Object Storage are validated by
the project owner. Each deployment still needs its own endpoint, permissions,
write witness and recovery procedure.
