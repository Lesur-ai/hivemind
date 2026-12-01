#!/usr/bin/env bash
# release_smoke.sh — Hivemind release-gate smoke test (operator-run pre-tag).
#
# Operationalizes ADR-0018 §Smoke (executable pre-tag check). Brings up the
# default compose stack (WAF + hivemind + embedded long runtime: graph-memory,
# neo4j, qdrant), polls /health until 200 through the WAF, round-trips one
# short_*, one mid_* and one long_* MCP tool against the live service, restarts
# Core and Graph and reads the SHORT note and MID file back, then tears the
# stack down. Exits non-zero on any failure so the operator can block the tag.
#
# Storage (#823): Hivemind bundles no S3 server. The smoke uses external S3:
#   - With HIVEMIND_TEST_S3_* set (docs/testing/external-s3.md), it refuses an
#     existing .env, creates one disposable bucket, writes a run-owned 0600 .env
#     and removes both at teardown (the bucket only through its receipt). The
#     .env is rendered from HIVEMIND_SMOKE_ENV_TEMPLATE (default .env.example),
#     e.g. your own moved-aside .env carrying the inference configuration that
#     long_push needs; its S3, bootstrap, Neo4j and Mesh values are replaced.
#   - Otherwise it uses the operator's .env, which must name an external
#     S3_ENDPOINT_URL and a bucket dedicated to this smoke instance.
#
# Long-tier behavior follows ADR-0019: the embedded long runtime is a
# MANDATORY product component. A release smoke where the long tier reports
# any disabled/unbound/unreachable state is a FAILURE — there is no
# acceptable "long disabled" release shape. The smoke proves the embedded
# runtime end-to-end: a real long_push binds the space to the embedded
# Graph Memory (internal auto-provision, P7-3) and every ingestion job it
# admits must reach a terminal success, long_status must report connected
# AND reachable, and a long_ingest dry-run must return a non-empty plan. ADR-0010 authority semantics are unchanged: long stays
# derived and non-authoritative; "mandatory" is a product-presence claim,
# not a protocol-authority claim.
#
# Required tooling on the operator host:
#   - docker (with the compose plugin)
#   - curl
#   - jq
#   - uv with the locked environment (runs scripts/external_s3_test_env.py)
#
# This script is operator-run, not CI-run, because it builds and tears down
# real containers and consumes local resources. CI runs the lints and the
# pytest suite; the smoke is a manual pre-tag step documented in
# docs/WORKFLOW_GIT_EPIC.md §"Smoke test (operator-run pre-tag)".

set -euo pipefail

# --- Configuration --------------------------------------------------------
#
# Default entrypoint is the WAF on :8080 (docker-compose.yml — the WAF is the
# only public entry; hivemind itself has no host port). Override the URLs only
# when smoking a remapped stack (e.g. WAF_PORT=9090).

HEALTH_URL="${HIVEMIND_HEALTH_URL:-http://localhost:8080/health}"
API_URL="${HIVEMIND_API_URL:-http://localhost:8080/api/tool}"
HEALTH_TIMEOUT_SECONDS="${HIVEMIND_HEALTH_TIMEOUT_SECONDS:-90}"
# A run-unique space keeps repeated smokes on one operator bucket apart.
SMOKE_SPACE_ID="${HIVEMIND_SMOKE_SPACE_ID:-smoke-$(date -u +%Y%m%d%H%M%S)-$RANDOM}"
# Non-volatile bank filename: long_push skips activeContext.md / progress.md
# (GRAPH_PUSH_VOLATILE_FILES), so the smoke pushes a canonical fact sheet.
SMOKE_BANK_FILE="smoke-canonical.md"
SMOKE_BANK_CONTENT=$'# Release smoke canonical file\n\nStable canonical content used by the release-gate long push.\n'
SMOKE_INGEST_SOURCE_PATH="release-smoke/canonical.md"
# Bound on following the ingestion jobs admitted by long_push. A fresh space
# runs automatic ontology construction (LLM) before document extraction, so
# the budget covers the whole batch, not one file.
LONG_JOB_TIMEOUT_SECONDS="${HIVEMIND_LONG_JOB_TIMEOUT_SECONDS:-900}"
LONG_JOB_POLL_SECONDS="${HIVEMIND_LONG_JOB_POLL_SECONDS:-5}"

# Color-free logging so output is grep-friendly in CI logs.
log() { printf '[release-smoke] %s\n' "$*"; }
fail() { printf '[release-smoke][FAIL] %s\n' "$*" >&2; exit 1; }

# --- Pre-flight ------------------------------------------------------------

for bin in docker curl jq uv; do
  command -v "$bin" >/dev/null 2>&1 || fail "missing required tool: $bin"
done

# Reject a malformed override before building anything: a non-numeric bound
# would otherwise break the deadline arithmetic mid-smoke.
for bound in LONG_JOB_TIMEOUT_SECONDS LONG_JOB_POLL_SECONDS; do
  case "${!bound}" in
    ''|*[!0-9]*|0) fail "$bound must be a positive integer (got '${!bound}')" ;;
  esac
done

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

if [ ! -f "docker-compose.yml" ] && [ ! -f "compose.yml" ]; then
  fail "no docker-compose.yml or compose.yml at repo root ($REPO_ROOT)"
fi

# --- Storage and token -----------------------------------------------------
#
# Fail closed everywhere: a smoke without real external storage evidence, or
# without a manage-capable token, must block the tag rather than pass.

RUN_DIR=""
RECEIPT=""
# Inode of the .env this run created; empty means the run owns no .env.
OWNED_ENV_INODE=""
STACK_STARTED=0

s3_helper() { uv run --no-sync python scripts/external_s3_test_env.py "$@"; }

# BEGIN smoke-cleanup
file_inode() { ls -di "$1" 2>/dev/null | awk '{print $1}'; }

cleanup() {
  rc=$?
  trap - EXIT INT TERM
  stack_absent=1
  if [ "$STACK_STARTED" -eq 1 ]; then
    log "tearing down compose stack"
    stack_absent=0
    # Absence must be proven: a failed down, or a ps that fails or still
    # lists containers, means services may still be using the bucket.
    if docker compose down -v >/dev/null 2>&1; then
      if remaining="$(docker compose ps -a -q 2>/dev/null)" && [ -z "$remaining" ]; then
        stack_absent=1
      fi
    fi
  fi
  if [ "$stack_absent" -ne 1 ]; then
    # Keep every recovery input: the stack may still run on this bucket and
    # its .env is what `docker compose down -v` needs to stop it.
    log "compose stack NOT proven down; disposable bucket, .env and receipt kept"
    if [ -n "$RECEIPT" ]; then
      log "after stopping the stack: uv run python scripts/external_s3_test_env.py destroy --receipt $RECEIPT, then remove .env"
    fi
    [ "$rc" -eq 0 ] && rc=1
    log "smoke failed with exit code $rc"
    exit "$rc"
  fi
  # Remove only the very file this run created, never a .env that replaced it.
  if [ -n "$OWNED_ENV_INODE" ] && [ "$(file_inode .env)" = "$OWNED_ENV_INODE" ]; then
    rm -f .env
  fi
  if [ -n "$RECEIPT" ] && [ -f "$RECEIPT" ]; then
    # Only the bucket recorded at creation; never a listing or another bucket.
    if ! s3_helper destroy --receipt "$RECEIPT"; then
      log "disposable bucket NOT destroyed; receipt kept at $RECEIPT"
      RUN_DIR=""
      [ "$rc" -eq 0 ] && rc=1
    fi
  fi
  if [ -n "$RUN_DIR" ]; then
    rm -rf "$RUN_DIR"
  fi
  if [ "$rc" -ne 0 ]; then
    log "smoke failed with exit code $rc"
  fi
  exit "$rc"
}
# END smoke-cleanup
trap cleanup EXIT INT TERM

set +e
s3_check_output="$(s3_helper check 2>&1)"
s3_check=$?
set -e
case "$s3_check" in
  0)
    if [ -e .env ] || [ -L .env ]; then
      fail "disposable-bucket mode refuses to replace the existing .env; move it aside first"
    fi
    RUN_DIR="$(mktemp -d)"
    RECEIPT="$RUN_DIR/bucket-receipt.json"
    s3_helper create --receipt "$RECEIPT"
    # render-env creates .env exclusively and removes it itself on failure, so
    # ownership exists only after success, bound to the file it created. A
    # .env another process created in between makes it refuse and stays.
    s3_helper render-env --receipt "$RECEIPT" --output .env --admin-key-file "$RUN_DIR/admin-key" \
      --template "${HIVEMIND_SMOKE_ENV_TEMPLATE:-.env.example}"
    OWNED_ENV_INODE="$(file_inode .env)"
    [ -n "$OWNED_ENV_INODE" ] || fail "render-env reported success but .env is missing"
    TOKEN="$(cat "$RUN_DIR/admin-key")"
    log "storage: disposable external S3 bucket ($(jq -r .bucket "$RECEIPT"))"
    ;;
  3)
    [ -f .env ] || fail "no .env and no HIVEMIND_TEST_S3_* environment; see docs/testing/external-s3.md"
    s3_endpoint="$(sed -n 's/^S3_ENDPOINT_URL=//p' .env | tail -n 1)"
    case "$s3_endpoint" in
      http://*|https://*) ;;
      *) fail ".env must set S3_ENDPOINT_URL to an external S3 service (Hivemind bundles no S3 server)" ;;
    esac
    # The bootstrap token is environment-dependent. The earlier "skip with
    # warning and exit 0" path produced a false-green, so a missing token
    # blocks the release-gate smoke. It must be MANAGE-capable (the bootstrap
    # admin token is): mid_write requires 'manage', and the first long_push
    # auto-provisions the embedded binding (requires 'write').
    if [ -z "${HIVEMIND_BOOTSTRAP_TOKEN:-}" ]; then
      echo "[release-smoke][FAIL] HIVEMIND_BOOTSTRAP_TOKEN is not set." >&2
      echo "[release-smoke][FAIL] Export the admin bootstrap key from your .env (HIVEMIND_BOOTSTRAP_TOKEN=\"\$ADMIN_BOOTSTRAP_KEY\")" >&2
      echo "[release-smoke][FAIL] or a manage-capable token (admin_create_token) and re-run." >&2
      exit 1
    fi
    TOKEN="$HIVEMIND_BOOTSTRAP_TOKEN"
    log "storage: operator .env external S3 endpoint"
    ;;
  *)
    printf '%s\n' "$s3_check_output" >&2
    fail "external S3 test environment is invalid"
    ;;
esac

# --- 1. Bring up the stack -------------------------------------------------
#
# The resolved topology must not contain an object-storage server image: the
# smoke proves the product against external S3, never a packaged one.

if docker compose config --format json \
    | jq -e '[.services[].image // empty
              | select(test("^((docker\\.io/)?(minio/|dxflrs/garage([:@]|$)|chrislusf/seaweedfs([:@]|$)|rustfs/|localstack/)|quay\\.io/minio/)"))]
             | length > 0' >/dev/null; then
  fail "resolved compose topology contains a bundled object-storage server"
fi

log "compose up (build; default stack includes embedded long runtime per ADR-0019)"
STACK_STARTED=1
docker compose build
# Disposable installation only: teardown owns and removes these volumes.
docker compose run --rm --no-deps hivemind-operational-init
docker compose up -d --no-build

# --- 2. Wait for /health 200 -----------------------------------------------

wait_for_health() {
  log "polling $HEALTH_URL (timeout=${HEALTH_TIMEOUT_SECONDS}s)"
  deadline=$(( $(date +%s) + HEALTH_TIMEOUT_SECONDS ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    if curl -fsS -o /dev/null -w '%{http_code}' "$HEALTH_URL" 2>/dev/null | grep -q '^200$'; then
      log "/health returned 200"
      return 0
    fi
    sleep 2
  done
  fail "/health did not return 200 within ${HEALTH_TIMEOUT_SECONDS}s"
}
wait_for_health

mcp_call() {
  # mcp_call <tool_name> <json_args>
  # MCP_CALL_MAX_TIME, when set, caps the whole request in seconds so a caller
  # with its own deadline cannot be held past it by a stalled connection.
  local tool="$1"
  local args="$2"
  curl -fsS ${MCP_CALL_MAX_TIME:+--max-time "$MCP_CALL_MAX_TIME"} \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d "{\"tool\":\"$tool\",\"arguments\":$args}" \
    "$API_URL"
}

# --- Long push verification helpers ----------------------------------------
#
# Kept between the markers below so tests/test_release_smoke_script_lint.py
# can source them with a stubbed mcp_call and exercise every verdict offline.
# BEGIN long-push-verification

# check_long_push_admission <long_push response>
# Validates the long_push result and sets LONG_PUSH_JOB_IDS (space-separated)
# to the ingestion jobs that must be followed. Two shapes are accepted:
#   - "queued": a space created with ontology_setup (#1368) admits an async
#     bank batch; it is only an admission, so it needs zero errors and a
#     non-empty items list whose every entry carries a job_id to follow;
#   - "ok": the synchronous push of a space without ontology_setup, which
#     must report pushed >= 1 and errors == 0 and leaves nothing to follow.
# Any other status fails: a queued response is never success on its own.
check_long_push_admission() {
  local response="$1"
  local push_status
  LONG_PUSH_JOB_IDS=""
  push_status=$(printf '%s' "$response" | jq -r '.status // "missing"' 2>/dev/null) || push_status="invalid-json"
  case "$push_status" in
    queued)
      if ! printf '%s' "$response" | jq -e '(.errors | type == "number") and (.errors == 0)' >/dev/null; then
        fail "long_push admission must report a numeric errors == 0 (response: $response)"
      fi
      # job_id is interpolated into the long_ingest_status JSON arguments, so
      # restrict it to a safe identifier alphabet instead of escaping it.
      if ! printf '%s' "$response" | jq -e '(.items | type == "array") and ((.items | length) >= 1) and all(.items[]; (.job_id | type == "string") and (.job_id | test("^[A-Za-z0-9._:-]+$")))' >/dev/null; then
        fail "long_push admission must list at least one item, each with a job_id (response: $response)"
      fi
      LONG_PUSH_JOB_IDS=$(printf '%s' "$response" | jq -r '[.items[].job_id] | unique | join(" ")')
      ;;
    ok)
      # Type-safe numeric assertions: jq -e exits non-zero unless the
      # predicate is true, and the type check rejects a malformed non-numeric
      # field (a shell `[ ... -lt 1 ]` on a non-numeric value would print an
      # error but NOT fail the script under `set -e` inside an `if`).
      if ! printf '%s' "$response" | jq -e '(.pushed | type == "number") and (.pushed >= 1)' >/dev/null; then
        fail "long_push must report a numeric pushed >= 1 (response: $response)"
      fi
      if ! printf '%s' "$response" | jq -e '(.errors | type == "number") and (.errors == 0)' >/dev/null; then
        fail "long_push must report a numeric errors == 0 (response: $response)"
      fi
      ;;
    *)
      fail "long_push returned status='$push_status' — embedded long runtime must accept a real push (response: $response)"
      ;;
  esac
}

# follow_long_ingest_jobs <space_id> <job ids...>
# Polls long_ingest_status for every job until each is terminal, within
# LONG_JOB_TIMEOUT_SECONDS. Graph Memory advises against automatic polling for
# agents; a release gate must prove completion, hence a bounded follow-up.
# The deadline covers the whole batch: each request is capped by the remaining
# budget, sleeps never overrun it, and a response that arrives after it is
# rejected, so an outcome observed late never counts.
# Only queued/running wait; succeeded passes; skipped/changed_skipped are
# tolerated dedup outcomes. Every other status (failed, cancelled, held, error,
# not_found, unknown) fails, and at least one job must reach succeeded.
follow_long_ingest_jobs() {
  local space="$1"
  shift
  local pending="$*"
  local deadline=$(( $(date +%s) + LONG_JOB_TIMEOUT_SECONDS ))
  local succeeded=0
  local still job job_response job_status remaining
  [ -n "$pending" ] || fail "no ingestion job to follow for space '$space'"
  while [ -n "$pending" ]; do
    still=""
    for job in $pending; do
      remaining=$(( deadline - $(date +%s) ))
      if [ "$remaining" -le 0 ]; then
        fail "ingestion jobs still pending after ${LONG_JOB_TIMEOUT_SECONDS}s: $pending"
      fi
      job_response=$(MCP_CALL_MAX_TIME="$remaining" mcp_call "long_ingest_status" "{\"space_id\":\"$space\",\"job_id\":\"$job\"}" || true)
      if [ "$(date +%s)" -gt "$deadline" ]; then
        fail "ingestion job $job status arrived after the ${LONG_JOB_TIMEOUT_SECONDS}s deadline (response: $job_response)"
      fi
      job_status=$(printf '%s' "$job_response" | jq -r '.status // "missing"' 2>/dev/null) || job_status="invalid-json"
      case "$job_status" in
        succeeded)
          succeeded=$((succeeded + 1))
          log "ingestion job $job succeeded"
          ;;
        skipped|changed_skipped)
          log "ingestion job $job ended '$job_status' (unchanged content)"
          ;;
        queued|running)
          still="$still $job"
          ;;
        *)
          fail "ingestion job $job ended in status='$job_status' — LONG must really ingest (response: $job_response)"
          ;;
      esac
    done
    pending="${still# }"
    if [ -n "$pending" ]; then
      # Never sleep past the deadline (late responses are rejected above, so
      # remaining >= 0); the next poll attempt fails once it is exhausted.
      remaining=$(( deadline - $(date +%s) ))
      sleep "$(( remaining < LONG_JOB_POLL_SECONDS ? remaining : LONG_JOB_POLL_SECONDS ))"
    fi
  done
  if [ "$succeeded" -lt 1 ]; then
    fail "no admitted ingestion job reached succeeded — LONG ingested nothing"
  fi
  log "all ingestion jobs terminal ($succeeded succeeded)"
}

# verify_long_push <space_id> <long_push response>
# Step 5a verdict: an admitted batch only passes once its jobs are followed.
verify_long_push() {
  local space="$1"
  local response="$2"
  check_long_push_admission "$response"
  if [ -n "$LONG_PUSH_JOB_IDS" ]; then
    log "long_push admitted an async bank batch; following jobs (timeout=${LONG_JOB_TIMEOUT_SECONDS}s): $LONG_PUSH_JOB_IDS"
    # Word splitting is intended: job ids are validated to a space-free alphabet.
    # shellcheck disable=SC2086
    follow_long_ingest_jobs "$space" $LONG_PUSH_JOB_IDS
  fi
}

# END long-push-verification

# --- 3. space_create ------------------------------------------------------

log "creating smoke space '$SMOKE_SPACE_ID'"
space_create_response=$(mcp_call "space_create" "{\"space_id\":\"$SMOKE_SPACE_ID\",\"description\":\"Release-gate smoke space (auto-created by release_smoke.sh)\"}" || true)
# Real SpaceService.create() contract (core/space.py): "created" for a new
# space, "already_exists" for reuse — anything else is a failure.
status=$(printf '%s' "$space_create_response" | jq -r '.status // "missing"')
if [ "$status" != "created" ] && [ "$status" != "already_exists" ]; then
  fail "space_create returned unexpected status: $status (response: $space_create_response)"
fi

# --- 4. Round-trip short_* and mid_* ---------------------------------------
#
# Tool surfaces and required arguments are locked by
# tests/fixtures/tool_surface.json and the P6-3 tool-surface lint. The
# arguments below match the live registered signatures:
#   - short_note  (alias of live_note):  space_id, category, content
#   - mid_write   (alias of bank_write): space_id, filename, content (manage)
#   - mid_list    (alias of bank_list):  space_id

log "round-trip short_* (short_note)"
short_response=$(mcp_call "short_note" "{\"space_id\":\"$SMOKE_SPACE_ID\",\"category\":\"observation\",\"content\":\"smoke note\"}")
# Real note-creation contract (core/live.py): a successful short_note/live_note
# returns "created" (never "ok") — anything else is a failure. Same
# contract-exactness rule as the space_create check above.
short_status=$(printf '%s' "$short_response" | jq -r '.status // "missing"')
if [ "$short_status" != "created" ]; then
  fail "short_note returned status='$short_status' (response: $short_response)"
fi

log "round-trip mid_* (mid_write: seed a canonical bank file for the long push)"
mid_write_response=$(mcp_call "mid_write" "{\"space_id\":\"$SMOKE_SPACE_ID\",\"filename\":\"$SMOKE_BANK_FILE\",\"content\":\"# Release smoke canonical file\\n\\nStable canonical content used by the release-gate long push.\\n\"}")
mid_write_status=$(printf '%s' "$mid_write_response" | jq -r '.status // "missing"')
if [ "$mid_write_status" != "ok" ]; then
  fail "mid_write returned status='$mid_write_status' (response: $mid_write_response)"
fi

log "round-trip mid_* (mid_list)"
mid_response=$(mcp_call "mid_list" "{\"space_id\":\"$SMOKE_SPACE_ID\"}")
mid_status=$(printf '%s' "$mid_response" | jq -r '.status // "missing"')
if [ "$mid_status" != "ok" ]; then
  fail "mid_list returned status='$mid_status' (response: $mid_response)"
fi

# --- 4b. Restart with retained data ----------------------------------------
#
# Core and Graph restart against the same external bucket; the SHORT note and
# MID file written above must read back exactly (no hidden local state).

log "restart hivemind + graph-memory, then read SHORT and MID back"
docker compose restart graph-memory hivemind >/dev/null
wait_for_health
short_read_response=$(mcp_call "short_read" "{\"space_id\":\"$SMOKE_SPACE_ID\",\"limit\":10}")
if ! printf '%s' "$short_read_response" | jq -e '.status == "ok" and any(.notes[]; .content == "smoke note")' >/dev/null; then
  fail "short_read after restart lost the smoke note (response: $short_read_response)"
fi
mid_read_response=$(mcp_call "mid_read" "{\"space_id\":\"$SMOKE_SPACE_ID\",\"filename\":\"$SMOKE_BANK_FILE\"}")
if ! printf '%s' "$mid_read_response" | jq -e --arg c "$SMOKE_BANK_CONTENT" '.status == "ok" and .content == $c' >/dev/null; then
  fail "mid_read after restart did not return the exact bank file (response: $mid_read_response)"
fi

# --- 5. Long tier: REQUIRED embedded runtime (ADR-0019) --------------------
#
# The long tier is a mandatory product component. Every check below fails
# closed: any disabled/unbound/unreachable long state blocks the release.

# 5a. Real long_push — binds the space to the embedded runtime (P7-3
# auto-provision triggers ONLY from a real push) and proves end-to-end
# ingestion (Graph Memory + datastores + LLM extraction). A space with
# ontology_setup only admits jobs here; ingestion is proven by following
# each admitted job to a terminal success.
log "long_push (binds embedded runtime; real ingestion — may take ~10-30s/file)"
long_push_response=$(mcp_call "long_push" "{\"space_id\":\"$SMOKE_SPACE_ID\"}" || true)
verify_long_push "$SMOKE_SPACE_ID" "$long_push_response"

# 5b. long_status — the embedded runtime must be bound AND reachable.
# Disabled-state shapes are explicit FAILURES (ADR-0019 — no release ships
# with long disabled). The case below enumerates the legacy disabled-state
# tokens first so a regression to P6-5 semantics fails loudly, then accepts
# ONLY status=ok.
log "long_status (must report connected + reachable; disabled-state = release failure)"
long_response=$(mcp_call "long_status" "{\"space_id\":\"$SMOKE_SPACE_ID\"}" || true)
long_status=$(printf '%s' "$long_response" | jq -r '.status // "missing"')
case "$long_status" in
  disabled|long_disabled|not_configured|not_connected)
    fail "long_status returned disabled-state status='$long_status' — a disabled long tier blocks the release (ADR-0019) (response: $long_response)"
    ;;
  ok)
    ;;
  *)
    fail "long_status returned unexpected status='$long_status' (response: $long_response)"
    ;;
esac
long_connected=$(printf '%s' "$long_response" | jq -r '.connected // false')
long_reachable=$(printf '%s' "$long_response" | jq -r '.reachable // false')
if [ "$long_connected" != "true" ]; then
  fail "long_status reports connected=$long_connected; the embedded long runtime must be bound (response: $long_response)"
fi
if [ "$long_reachable" != "true" ]; then
  fail "long_status reports reachable=$long_reachable; the embedded long runtime must be reachable (response: $long_response)"
fi

# 5c. long_ingest dry-run — canonical-ingestion planning must return a
# non-empty plan for a non-empty document set (shape check, zero transport).
log "long_ingest dry-run (canonical plan shape check)"
long_ingest_response=$(mcp_call "long_ingest" "{\"space_id\":\"$SMOKE_SPACE_ID\",\"mode\":\"dry-run\",\"documents\":[{\"source_path\":\"$SMOKE_INGEST_SOURCE_PATH\",\"content\":\"Release smoke canonical document.\"}]}" || true)
long_ingest_status=$(printf '%s' "$long_ingest_response" | jq -r '.status // "missing"')
if [ "$long_ingest_status" != "ok" ]; then
  fail "long_ingest dry-run returned status='$long_ingest_status' (response: $long_ingest_response)"
fi
if ! printf '%s' "$long_ingest_response" | jq -e '(.planned | type == "array") and ((.planned | length) >= 1)' >/dev/null; then
  fail "long_ingest dry-run must return a non-empty planned array (response: $long_ingest_response)"
fi
planned_source_path=$(printf '%s' "$long_ingest_response" | jq -r '.planned[0].source_path // "missing"')
if [ "$planned_source_path" != "$SMOKE_INGEST_SOURCE_PATH" ]; then
  fail "long_ingest dry-run planned source_path='$planned_source_path'; expected '$SMOKE_INGEST_SOURCE_PATH' (response: $long_ingest_response)"
fi

log "release smoke OK (short + mid + REQUIRED embedded long all green)"
# Cleanup trap will tear down the stack.
