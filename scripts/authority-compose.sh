#!/bin/sh
# Start the production authority stack using one locally inspected immutable image.
set -eu

: "${HIVEMIND_IMAGE:?Set HIVEMIND_IMAGE to the previously pulled Core image}"
refs=$(docker image inspect "$HIVEMIND_IMAGE" --format '{{range .RepoDigests}}{{println .}}{{end}}')
if [ "$(printf '%s\n' "$refs" | wc -l | tr -d ' ')" != 1 ] ||
   ! printf '%s\n' "$refs" | grep -Eq '^[^[:space:]@]+@sha256:[0-9a-f]{64}$'; then
    echo 'Core image must have exactly one immutable RepoDigest' >&2
    exit 1
fi
HIVEMIND_IMAGE=$refs
HIVEMIND_IMAGE_DIGEST=${refs##*@}
HIVEMIND_PULL_POLICY=never
export HIVEMIND_IMAGE HIVEMIND_IMAGE_DIGEST HIVEMIND_PULL_POLICY
exec docker compose -f docker-compose.yml -f docker-compose.auth17.yml up -d --no-build --pull never
