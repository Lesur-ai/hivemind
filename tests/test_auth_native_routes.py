"""Real production HTTP namespace, not private issuer calls masquerading as API."""
from contextlib import asynccontextmanager
import json
import httpx
import pytest
from tests.exact_storage_fixtures import backend  # noqa: F401  fixture dependency
from tests.test_authority_startup import neutral_factory, neutral_conditioned  # noqa: F401  fixture dependency

@pytest.mark.asyncio
@pytest.mark.parametrize('carrier', ['cookie','query'])
async def test_managed_native_mcp_requires_header_without_legacy_fallback(neutral_factory, tmp_path, monkeypatch, carrier):
    from tests.test_authority_startup import run_store_admission as run_store_smoke
    await run_store_smoke(neutral_factory, tmp_path, monkeypatch, 'installer', carrier=carrier)


# Pilot decision 36e3f0a8: the replaced native mint cases map to
# test_auth_store_grants::test_grant_create_is_tenant_scoped_and_authorized_in_transaction
# and the fixed HTTP/MCP bearer/restart witness in test_auth_native_vertical.
# The stale legacy storage-singleton contract has no store equivalent. The five
# malformed carriers mapped to an envelope-preparation case removed with the
# /operations routes (#1731).
