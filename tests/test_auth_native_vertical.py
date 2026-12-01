"""Prepared runtime: real issuance, HTTP bearer and owned SHORT/restart."""
import asyncio
from dataclasses import replace
import hashlib
import json
import os
import pytest
from live_mem.auth import middleware  # Bind the real getter before temporary config patches.
from tests.exact_storage_fixtures import backend  # noqa: F401  fixture dependency
from tests.test_authority_startup import neutral_factory, neutral_conditioned  # noqa: F401  fixture dependency


def uid(n):
    return f"00000000-0000-4000-8000-{n:012x}"


def response_message(response):
    if response.headers['content-type'].startswith('text/event-stream'):
        return next(json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: '))
    return response.json()


async def mint(runtime, f):
    from live_mem.core.auth_native import AgentCreate, NativeGrant
    from hivemind_identity.authority_values import ResourceCeilingValue
    scope = (ResourceCeilingValue('space', 'ordinary', ('read', 'write')),)
    action = AgentCreate(f.agent_id, 'native vertical', 'none', None, uid(11012),
                         (NativeGrant(uid(11013), scope[0]),))
    await runtime.native.create_agent(uid(11014), f.bootstrap, action)
    return await runtime.native.issue_credential(uid(11015), f.bootstrap, f.credential_id,
                                                f.agent_id, scope, (), None)


@pytest.mark.asyncio
@pytest.mark.parametrize('settlement_order', ['ordinary'])
async def test_real_bearer_http_mcp_short_live_put_and_restart(request, tmp_path, monkeypatch, settlement_order):
    from tests.test_authority_startup import run_store_admission
    assert settlement_order == 'ordinary'
    await run_store_admission(request.getfixturevalue('neutral_factory'), tmp_path, monkeypatch, 'installer')


@pytest.mark.asyncio
@pytest.mark.skipif(os.environ.get('HM_MEMORY_SERVICE_PROOF') != '1', reason='isolated memory service profile only')
async def test_automatic_memory_lifecycle_services(tmp_path):
    # Existing equivalents/remaining boundary: PLAN-1913 scenario-to-owner map.
    # This service-only case must execute in nightly/manual qualification; its
    # ordinary-coverage skip is never counted as lifecycle evidence.
    from tests.memory_lifecycle_fixture import automatic_service_journey
    async with asyncio.timeout(480):
        proof = await automatic_service_journey(tmp_path)
    assert proof['status'] == 'passed'
