#!/usr/bin/env bash
# Disposable qualification only: no publication, production service or volume.
set -euo pipefail
task_root=$(cd "$(dirname "$0")/.." && pwd)
proof_id="hm-portal-${GITHUB_RUN_ID:-local}-$$"
app_image="${proof_id}-app"
waf_image="${proof_id}-waf"
browser_image="mcr.microsoft.com/playwright:v1.65.1-noble@sha256:1507cbfc550a63a6b7396791ca4f00df17beb56342d2447b3f106c306f525579"
evidence="${PORTAL_PROBE_EVIDENCE:-$task_root/.artifacts/portal-browser}"
mkdir -p "$evidence"
cleanup() {
  docker rm -f "${proof_id}-browser" "${proof_id}-waf" "${proof_id}-app" >/dev/null 2>&1 || true
  docker network rm "$proof_id" >/dev/null 2>&1 || true
  docker image rm "$app_image" "$waf_image" >/dev/null 2>&1 || true
}
trap cleanup EXIT
docker build -t "$app_image" "$task_root"
docker build -f "$task_root/waf/Dockerfile" -t "$waf_image" "$task_root/waf"
docker run --rm "$app_image" sh -c '! command -v node && python scripts/portal_delivery.py verify'
docker run --rm -e HIVEMIND_PORTAL_SHELL=legacy "$app_image" python scripts/portal_delivery.py verify
docker network create "$proof_id" >/dev/null
docker run -d --no-healthcheck --name "${proof_id}-app" --network "$proof_id" --network-alias hivemind \
  -e HIVEMIND_PORTAL_PROBE=1 "$app_image" \
  python scripts/portal_delivery.py serve --host 0.0.0.0 --port 8002 >/dev/null
docker run -d --name "${proof_id}-waf" --network "$proof_id" --network-alias waf \
  -e SITE_ADDRESS=:8080 "$waf_image" >/dev/null
docker create --name "${proof_id}-browser" --network "$proof_id" --ipc=host --init \
  -e PW_NO_SANDBOX=1 -e PORTAL_PROBE_DIRECT_URL=http://hivemind:8002 \
  -e PORTAL_PROBE_WAF_URL=http://waf:8080 -e PORTAL_PROBE_EVIDENCE=/proof \
  "$browser_image" sh -c 'cd /frontend/portal && npm ci --ignore-scripts --no-audit && node verify-browser.mjs --shell' >/dev/null
docker cp "$task_root/frontend" "${proof_id}-browser:/frontend"
docker cp "$task_root/third_party" "${proof_id}-browser:/"
# Wait only for this disposable service. No browser/test replay on failure.
for attempt in $(seq 1 30); do
  if docker exec "${proof_id}-app" python -c \
    "import urllib.request; urllib.request.urlopen('http://waf:8080/admin/portal-probe', timeout=2)" >/dev/null 2>&1; then
    break
  fi
  if [ "$attempt" = 30 ]; then
    docker logs "${proof_id}-waf"
    exit 1
  fi
  sleep 1
done
status=0
docker start -a "${proof_id}-browser" || status=$?
docker cp "${proof_id}-browser:/proof/." "$evidence" || status=1
docker logs "${proof_id}-app" > "$evidence/app.log" 2>&1
docker logs "${proof_id}-waf" > "$evidence/waf.log" 2>&1
[ "$status" -eq 0 ] || exit "$status"

# Recreate only our disposable app with the probe disabled and the retired
# shell flag set. Use raw HTTP request targets through app AND WAF to prove
# root serving, compatibility redirects, and the unchanged probe/static gates.
docker rm -f "${proof_id}-app" >/dev/null
docker run -d --no-healthcheck --name "${proof_id}-app" --network "$proof_id" --network-alias hivemind \
  -e HIVEMIND_PORTAL_PROBE=0 -e HIVEMIND_PORTAL_SHELL=legacy "$app_image" \
  python scripts/portal_delivery.py serve --host 0.0.0.0 --port 8002 >/dev/null
docker restart "${proof_id}-waf" >/dev/null
for attempt in $(seq 1 30); do
  if docker exec "${proof_id}-app" python -c \
    "import urllib.request; urllib.request.urlopen('http://waf:8080/static/img/hivemind-favicon.svg', timeout=2)" >/dev/null 2>&1; then
    break
  fi
  [ "$attempt" != 30 ] || exit 1
  sleep 1
done
docker exec -i "${proof_id}-app" python - > "$evidence/default-off.json" <<'PY_GATE'
import http.client
import json
import sys

results = []
for mode, host, port in (("direct", "127.0.0.1", 8002), ("waf", "waf", 8080)):
    for path in (
        "/", "/admin", "/admin/",
        "/admin/portal-probe", "/static/portal/probe.html",
        "/static/portal/shell.js", "/static/portal/shell.css", "/static/admin-react.html",
        "/static/./portal/probe.html", "/static/%2e/portal/portal.js",
        "/static/.%2Fportal/manifest.json", "/static/.//portal/portal.js",
        "/static/portal//portal.js", "/static/Portal/probe.html",
    ):
        connection = http.client.HTTPConnection(host, port, timeout=5)
        connection.request("GET", path)
        response = connection.getresponse()
        response.read()
        results.append({"mode": mode, "path": path, "status": response.status})
        headers = {key.lower(): value for key, value in response.getheaders()}
        if path == "/":
            assert response.status == 200 and "script-src 'self'" in headers.get("content-security-policy", "")
            assert "form-action 'self'" in headers["content-security-policy"]
            assert "set-cookie" not in headers
        elif path in {"/admin", "/admin/"}:
            assert response.status == 301 and headers.get("location") == "/"
            assert "script-src 'self'" in headers.get("content-security-policy", "")
            assert "form-action 'self'" in headers["content-security-policy"]
            assert "set-cookie" not in headers
        connection.close()
print(json.dumps(results, indent=2))
assert all(row["status"] in ({200} if row["path"] == "/" else {301} if row["path"] in {"/admin", "/admin/"}
                              else {200} if row["path"] in {"/static/portal/shell.js", "/static/portal/shell.css", "/static/admin-react.html"}
                              else {404} if row["mode"] == "direct" else {403, 404}) for row in results), "Root/redirect or disabled-probe response mismatch"

# Keep the isolated Caddy API rate-limit active while exercising the new root.
# Earlier direct/WAF checks are far below the global limit; this burst targets
# only the existing 120-request API zone.
statuses = []
for _ in range(121):
    connection = http.client.HTTPConnection("waf", 8080, timeout=5)
    connection.request("GET", "/api/portal-root-rate-limit-proof")
    response = connection.getresponse()
    response.read()
    statuses.append(response.status)
    connection.close()
assert statuses[:120] and all(status != 429 for status in statuses[:120]), statuses
assert statuses[-1] == 429, statuses
print(json.dumps({"mode": "waf", "path": "/api/portal-root-rate-limit-proof", "requests": len(statuses),
                  "first_statuses": statuses[:3], "last_status": statuses[-1]}), file=sys.stderr)
PY_GATE
cat "$evidence/default-off.json"
docker logs "${proof_id}-app" > "$evidence/app-default-off.log" 2>&1
docker logs "${proof_id}-waf" > "$evidence/waf.log" 2>&1
