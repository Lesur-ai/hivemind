# =============================================================================
# Dockerfile — Hivemind MCP Server (multi-stage, rootless)
# =============================================================================
# Public artifact: Hivemind (ADR-0018). Internal Python module path remains
# `live_mem` — see ADR-0018 §"Rebrand the public artifact, freeze the
# internal module tree". CMD below intentionally keeps `python -m live_mem`.
# =============================================================================
# Three-stage build:
#   1. Portal — verifies frozen frontend output (build-time Node only)
#   2. Builder — installs dependencies via uv (frozen lockfile)
#   3. Runtime — copies the venv, source and qualified assets (no build tools)
#
# Usage :
#   docker compose build
#   docker compose up -d
# =============================================================================

# Build-time only. Frozen public consumer sources plus the authorized retained
# compiled DS archive; the drift check must match every qualified output byte.
# Keep these input families in scripts/ci_product_admission.py::scopes so
# Portal-only changes exercise this contract in PR container admission.
# Only static assets leave this stage; native Node avoids cross-build emulation.
FROM --platform=$BUILDPLATFORM node:26.13.1-bookworm-slim@sha256:0042e17d232a87a2cd485be1da7900fca4d10a4ad11b29e9285da1d2e54798c9 AS portal-build
WORKDIR /app
COPY frontend/portal/ frontend/portal/
COPY third_party/hivemind-ui/ third_party/hivemind-ui/
COPY src/live_mem/static/portal/ src/live_mem/static/portal/
RUN cd frontend/portal && npm ci --ignore-scripts --no-audit && npm run check:drift

# PostgreSQL 16 snapshots use pg_dump from the same Debian release as runtime.
FROM postgres:16-trixie@sha256:f9a7b9ebf6f56201f949db745e47bc423c0f0f8294bafe991cc10bf74b029657 AS pgclient

# ─────────────────────────────────────────────────────────────
# Stage 1: Builder — install dependencies via uv
# ─────────────────────────────────────────────────────────────
# Registry indexes verified 2026-07-21. Keep the human-readable tag and the
# multi-architecture digest together; review and build-test every bump.
FROM ghcr.io/astral-sh/uv:0.9.30-python3.14-bookworm-slim@sha256:7cf77f594be8042dab6daa9fe326f90962252268b4f120a7f5dccce4d947e6c1 AS builder

WORKDIR /app

ENV UV_PROJECT_ENVIRONMENT="/opt/venv"

# 1) Install deps only (cached layer — only invalidated when lockfile changes)
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra postgres --no-install-project --no-install-workspace

# 2) Install the project itself
COPY VERSION .
COPY MANIFEST.in .
COPY src/ src/
COPY --from=portal-build /app/src/live_mem/static/portal/ src/live_mem/static/portal/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra postgres

# ─────────────────────────────────────────────────────────────
# Stage 2: Runtime — lean production image
# ─────────────────────────────────────────────────────────────
# Debian trixie links SQLite 3.46.1. bookworm's 3.40.1 reports a valid
# group_members row as a NOT NULL violation in quick_check, so an authority
# store holding one group member no longer opens (#2214). Multi-architecture
# index verified 2026-11-10; the builder stage only assembles wheels and stays
# on its own pinned image.
FROM python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

WORKDIR /app

# Nothing in the product runs Perl: only Debian installation tools do. The
# interpreter is removed, and the build fails if one remains (#4393). dpkg has to
# be forced because Debian marks the package as essential.
RUN apt-get update && apt-get install -y --no-install-recommends libpq5 libzstd1 liblz4-1 \
    && rm -rf /var/lib/apt/lists/* \
    && dpkg --purge --force-remove-essential perl-base \
    && ! command -v perl
COPY --from=pgclient /usr/lib/postgresql/16/bin/pg_dump /usr/local/bin/pg_dump

# Créer l'utilisateur non-root et le mountpoint secret AVANT tout COPY. Le
# mountpoint image couvre les exécutions sans volume ; Compose répare aussi les
# volumes nommés existants avec son init one-shot avant de lancer Hivemind.
RUN useradd -r -u 10001 -s /bin/false mcp \
    && install -d -o mcp -g mcp -m 0700 /data/secrets /data/operational /data/core /data/maintenance

# Copy virtual environment from builder (no pip/setuptools in runtime)
COPY --from=builder --chown=mcp:mcp /opt/venv /opt/venv

# Code source — copié directement avec les bons droits
COPY --chown=mcp:mcp src/ src/
COPY --from=portal-build --chown=mcp:mcp /app/src/live_mem/static/portal/ src/live_mem/static/portal/
# Only the scripts the image itself runs: the secret-volume initializer of the
# Compose `hivemind-secrets-init` service and the Portal delivery check below.
# CI, release, review and test tooling never enters the runtime image (#2740).
COPY --chown=mcp:mcp scripts/init_embedded_secret_volume.py scripts/portal_delivery.py scripts/
COPY --chown=mcp:mcp RULES/ RULES/
COPY --chown=mcp:mcp VERSION .

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Basculer sur l'utilisateur non-root (rootless)
USER mcp

# Check the installed paths with both default-off and explicit probe opt-in.
# This runs on the final runtime image, which contains no Node executable.
RUN python scripts/portal_delivery.py verify \
    && HIVEMIND_PORTAL_PROBE=1 python scripts/portal_delivery.py verify

# Verify the actual linked SQLite runtime; store connections verify journal/sync policy.
# The build fails on a SQLite whose integrity check misreports valid rows (#2214).
RUN python -c "import json; from hivemind_storage.sqlite import runtime_info; print(json.dumps(runtime_info(), sort_keys=True))"
RUN python -c "import psycopg" && pg_dump --version

EXPOSE 8002

# Healthcheck : vérifier que le serveur répond sur /health
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8002/health', timeout=2)" || exit 1

# Point d'entrée : le serveur MCP
CMD ["python", "-m", "live_mem"]
