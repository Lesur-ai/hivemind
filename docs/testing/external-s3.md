# External S3 test environment

Hivemind bundles no object-storage server (#823). Unit tests run offline with
fakes and need no S3 credentials. Real storage evidence — the storage
integration test, the release smoke and the provider certification — runs
against an external S3 service that an operator has explicitly authorized for
testing.

## Provider requirements

Product admission is the [storage witness](../S3_DESTINATION_ADMISSION.md#conditional-write-witness):
since #1827 a provider may ignore `If-None-Match`/`If-Match` (with the residual
stated there). The storage integration test below certifies the stricter profile
of a provider that honors them:

- `PUT` with `If-None-Match: *` returns `412` when the key exists;
- `PUT` and `DELETE` with a stale `If-Match` ETag return `412` and leave the
  object unchanged.

That disposable-bucket strict qualification fails on a provider that ignores these headers. On 2026-10-29, a pinned Garage
v2.5.0 accepted all three requests (overwrite, stale overwrite, stale delete); its
paginated LIST check stays relevant on any provider.

## Configuration

| Variable | Meaning |
| --- | --- |
| `HIVEMIND_TEST_S3_ENDPOINT_URL` | HTTPS origin of the test service |
| `HIVEMIND_TEST_S3_REGION` | provider region |
| `HIVEMIND_TEST_S3_SIGNATURE_MODE` | `sigv4` or `dual` (Dell ECS) |
| `HIVEMIND_TEST_S3_BUCKET_PREFIX` | dedicated bucket-name prefix ending in `-`, for example `hm-test-` |
| `HIVEMIND_TEST_S3_CREDENTIALS_FILE` | mode `0600` file with `S3_ACCESS_KEY_ID=` and `S3_SECRET_ACCESS_KEY=` lines |

`HIVEMIND_TEST_S3_BUCKET_PREFIX` selects this disposable-bucket mode. Once it
is set, all five are required and a partial or invalid set is refused. Without
it the mode is NOT RUN, even when the other four are set: they are shared with
the shared-bucket mode (`HIVEMIND_TEST_S3_BUCKET` plus an object
`HIVEMIND_TEST_S3_PREFIX`) of the SQLite parity test and the nightly CI job
described in `ci-s3-artifacts.md`. That mode cannot create buckets, so it does
not serve the storage contract, the release smoke or the provider
certification.
Credentials are read only from the file, never printed, and never written to
receipts or evidence. Give the test credential the least privilege that works:
create, use and delete buckets whose names start with the prefix, nothing else.
Never point it at a production bucket.

Check the configuration:

```bash
uv run python scripts/external_s3_test_env.py check             # exit 3: NOT RUN
uv run python scripts/external_s3_test_env.py check --required  # exit 2 if absent
```

## Isolation and cleanup

One Hivemind instance owns a whole bucket: Core and Graph keep `_system/` and
every space at the bucket root, with no key prefix setting. Each run therefore
gets its own disposable bucket, `<prefix><UTC timestamp>-<12 hex>`:

- `create --receipt FILE` writes a mode-`0600` receipt first, proves the random
  name is absent, then creates the bucket. A crash after creation still leaves a
  receipt naming the bucket.
- `destroy --receipt FILE` deletes every object version and pending upload of
  that bucket, then the bucket, after checking the name still matches the
  prefix and the endpoint matches the receipt. It never lists or touches any
  other bucket and is idempotent once the bucket is gone.
- `render-env --receipt FILE --output .env --admin-key-file FILE` writes a
  mode-`0600` `.env` for that bucket, refusing to overwrite.

A receipt left behind by an interrupted run is the operator's signal to run
`destroy` with it. No cleanup ever purges a shared bucket.

## Runs

- Storage contract: `HIVEMIND_REQUIRE_EXTERNAL_S3=1 uv run pytest tests/test_external_s3_storage_integration.py`.
  It covers create-once (including a concurrent race with exactly one winner),
  stale-ETag update and delete refusal with exact readback, multi-page listing
  and wrong-credential refusal. Without the environment it is reported as
  skipped `NOT RUN`; with `HIVEMIND_REQUIRE_EXTERNAL_S3=1` it fails instead.
- Release smoke: `bash scripts/release_smoke.sh` with the variables exported
  and no `.env` present. It uses a disposable bucket and run-owned `.env`,
  restarts Core and Graph to read data back, and destroys both at teardown.
  `long_push` needs a working inference configuration: move your `.env` aside
  and pass it as `HIVEMIND_SMOKE_ENV_TEMPLATE=.env.local`; its S3, bootstrap,
  Neo4j and Mesh values are replaced for the run, the rest is kept.
- Private qualification workflows read the same variables (the key pair from
  protected secrets) and fail before any paid provider call when they are
  missing.

A required qualification never reports a pass without this storage evidence.


## Nightly shared-bucket parity profiles (#1896)

The separate shared-bucket owner
`tests/test_sqlite_storage_integration.py::test_direct_s3_parity_on_authorized_external_storage`
now defaults to the #1827 **minimum** product contract. It checks exact binary
readback, coherent LIST, replacement bytes and a new ETag, matching DELETE
with absent readback/LIST, plus the existing text/copy/bounded-list behavior.
It sends the conditional headers used by the product, without requiring their
rejection semantics. It never claims a strict qualification from that pass.

Set `HIVEMIND_TEST_S3_PROFILE=strict` when invoking that owner to additionally
require its existing create-collision and stale-delete refusals, each with
unchanged readback. An invalid profile fails. JUnit records the requested
storage profile and either strict `passed` after actual successful execution,
or `NOT RUN (strict profile not requested)` for the minimum profile. Missing or
contradictory profile evidence is rejected by the nightly wrapper.

`python scripts/ci_external_s3_tests.py run` explicitly selects minimum even if
the runner inherits a different test-profile variable. An operator may request
`run --profile strict` on an exactly authorized shared test target. The default
nightly schedule, selected owner, process budget, cleanup and PR CI are unchanged.
The artifact-store cutover still requires its strict conditional-write proof;
the disposable-bucket strict certification above is unchanged. This narrow
nightly correction does not complete #1837's broader provider-profile work.
