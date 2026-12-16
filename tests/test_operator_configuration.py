"""#1390: effective values, complete classification and inert dotenv drafts.

Existing-equivalent search is recorded in PLAN-1390. These oracles exercise
the new operator projection/export; existing startup/dotenv tests stay intact.
"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hivemind_inference.config import InferenceConfig
from hivemind_inference.operator_config import (
    DraftRefused, field_rows, serialize_changes, validate_settings_changes,
)
from hivemind_inference.profiles import ResolvedChatProfile
from live_mem.config import Settings
from live_mem.core.configuration import CORE_FIELDS, configuration_snapshot


@pytest.fixture
def graph_settings(monkeypatch):
    # Reuse the established vendored-runtime import seam; no real .env or I/O.
    from tests.test_p12_3_gm_proxy_config import _set_gm_env
    _set_gm_env(monkeypatch, None)
    from mcp_memory.config import Settings as GraphSettings
    return GraphSettings(_env_file=None)


def test_long_inventory_and_version_limits_use_own_runtime(graph_settings):
    from mcp_memory.configuration import LONG_FIELDS, snapshot
    assert set(LONG_FIELDS) == set(type(graph_settings).model_fields)
    graph_settings.rag_chunk_limit = 19
    graph_settings.neo4j_password = 'SENTINEL-NEO4J'
    result = snapshot(graph_settings, InferenceConfig(None, None, False))
    rows = {row['key']: row for row in result['entries']}
    assert rows['RAG_CHUNK_LIMIT']['value'] == 19
    assert rows['NEO4J_PASSWORD']['presence'] is True
    assert 'SENTINEL-NEO4J' not in json.dumps(result)
    assert any(row['source'] == 'version_constant' for row in result['entries'])


def test_long_snapshot_and_preview_in_docker_package_layout(tmp_path, monkeypatch):
    import subprocess
    import sys
    from pathlib import Path
    from textwrap import dedent
    from tests.test_p12_3_gm_proxy_config import _set_gm_env

    _set_gm_env(monkeypatch, None)
    root = Path(__file__).resolve().parents[1]
    script = dedent("""
        import importlib.util
        import json
        import sys
        sys.path[:0] = sys.argv[1:]
        # Docker starts src.mcp_memory.server from /app, with the shared
        # inference package alongside src/. Pytest's vendor path is absent.
        assert importlib.util.find_spec('mcp_memory') is None
        from src.mcp_memory.config import Settings
        from src.mcp_memory.configuration import LONG_LIMITS, snapshot
        from src.mcp_memory.core.validators import MAX_INGEST_SIZE_BYTES
        from hivemind_inference.config import InferenceConfig
        settings = Settings(_env_file=None)
        settings.neo4j_password = 'DOCKER-LAYOUT-SECRET'
        inference = InferenceConfig(None, None, False)
        result = snapshot(settings, inference,
            ingress={'server': ('127.0.0.1', 8002), 'debug': False})
        rows = {row['key']: row for row in result['entries']}
        assert result['status'] == 'ok' and result['service'] == 'long'
        assert rows['src.mcp_memory.core.validators.MAX_INGEST_SIZE_BYTES']['value'] == MAX_INGEST_SIZE_BYTES
        assert sum(row['source'] == 'version_constant' for row in rows.values()) == sum(map(len, LONG_LIMITS.values()))
        assert rows['long.http.port']['value'] == 8002
        assert 'DOCKER-LAYOUT-SECRET' not in json.dumps(result)
        original_chunk_limit = settings.rag_chunk_limit
        preview = snapshot(settings, inference, {'RAG_CHUNK_LIMIT': 17})
        assert preview['draft']['assignments'] == {'RAG_CHUNK_LIMIT': 17}
        assert settings.rag_chunk_limit == original_chunk_limit
        assert 'mcp_memory' not in sys.modules
        print('Docker-layout LONG snapshot and inert preview passed')
    """)
    result = subprocess.run(
        [sys.executable, '-I', '-c', script,
         str(root / 'services' / 'graph-memory'), str(root / 'src')],
        cwd=tmp_path, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert 'Docker-layout LONG snapshot and inert preview passed' in result.stdout


def test_long_listener_uses_http_observation_instead_of_shared_env_default(graph_settings):
    from mcp_memory.configuration import snapshot
    graph_settings.mcp_server_port = 9100
    inference = InferenceConfig(None, None, False)
    rows = {row['key']: row for row in snapshot(graph_settings, inference,
        ingress={'server': ('172.18.0.4', 8002), 'debug': True})['entries']}
    assert rows['MCP_SERVER_PORT']['value'] is None
    assert rows['MCP_SERVER_PORT']['editable'] is False
    assert rows['MCP_SERVER_PORT']['state'] == 'not_observed'
    assert rows['long.http.port']['value'] == 8002
    assert rows['long.http.port']['source'] == 'asgi_server'
    assert rows['long.middleware.debug']['value'] is True
    assert all(not rows[key]['editable'] for key in ('NEO4J_URI', 'QDRANT_URL', 'MCP_SERVER_NAME'))
    unknown = {row['key']: row for row in snapshot(graph_settings, inference)['entries']}
    assert unknown['long.http.port']['state'] == 'not_observed'
    assert unknown['long.http.port']['value'] is None


async def test_internal_long_authority_refuses_users_admin_and_revoked_transport(graph_settings):
    from mcp_memory.configuration import internal_authorized
    validator = SimpleNamespace(validate_token=AsyncMock())
    info = SimpleNamespace(client_name='internal-long', permissions=['read', 'write'], memory_ids=[])
    validator.validate_token.return_value = info
    assert await internal_authorized(graph_settings, 'transport', validator=validator)
    for name, permissions, scopes in [('operator', ['admin'], []),
            ('reader', ['read'], []), ('internal-long', ['read','write','admin'], []),
            ('internal-long', ['read','write'], ['space'])]:
        validator.validate_token.return_value = SimpleNamespace(client_name=name,
            permissions=permissions, memory_ids=scopes)
        assert not await internal_authorized(graph_settings, 'user', validator=validator)
    validator.validate_token.return_value = None
    assert not await internal_authorized(graph_settings, 'revoked', validator=validator)


async def test_internal_transport_is_checked_before_lossy_graph_projection():
    from tests.test_p7_4_unified_token import _make_validator, _Reader, _store, _token_entry
    for permissions, scopes, allowed in [(['read','write'], [], True),
            (['read','manage'], [], False), (['read','write'], ['space'], False)]:
        validator = _make_validator(_Reader(_store(_token_entry('raw', permissions=permissions, space_ids=scopes))))
        assert bool(await validator.validate_token('raw', internal_only=True)) is allowed


async def test_native_internal_diagnostic_reuses_transport_rendezvous(graph_settings):
    from mcp_memory.configuration import internal_authorized
    graph_settings.hivemind_auth_core_url = 'https://core.example'
    graph_settings.hivemind_auth_deployment_id = 'deployment'
    graph_settings.hivemind_auth_transport_token = 'configured-transport'
    reader = SimpleNamespace(check=AsyncMock())
    assert await internal_authorized(graph_settings, 'incoming', reader=reader)
    reader.check.assert_awaited_once_with(None, _startup=True, transport='incoming')
    assert not await internal_authorized(graph_settings, 'incoming', reader=None)


async def test_internal_http_boundary_precedes_cookie_bootstrap_and_localhost_bypasses(monkeypatch, graph_settings):
    import httpx2
    from mcp_memory.auth.middleware import AuthMiddleware
    from tests.test_p7_4_unified_token import _make_validator, _Reader, _store, _token_entry
    monkeypatch.setattr('mcp_memory.auth.middleware.get_settings', lambda: graph_settings)
    graph_settings.graph_auth_mode = 'legacy'  # #2776: the 1.6 registry is a declared mode
    monkeypatch.setenv('LOCALHOST_AUTH_BYPASS', 'true')
    monkeypatch.setattr('mcp_memory.auth.native_reader.get_native_reader', lambda: None)
    authority = _Reader(_store(_token_entry('transport'), _token_entry('admin', name='operator', permissions=['admin'])))
    validator = _make_validator(authority)
    monkeypatch.setattr('mcp_memory.auth.s3_token_validator.get_s3_token_validator', lambda: validator)
    monkeypatch.setattr('mcp_memory.core.inference_runtime.get_inference_runtime',
        lambda: SimpleNamespace(config=InferenceConfig(None, None, False)))
    underlying = AsyncMock()
    middleware = AuthMiddleware(underlying)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=middleware), base_url='http://test:12345') as client:
        url = '/internal/operator-configuration'
        for headers in ({}, {'Cookie':'graphmem_auth=transport'}, {'Authorization':'Bearer admin'},
                {'Authorization':'Bearer transport','X-Hivemind-Caller':'untrusted'}):
            # The exact reserved bridge header is exercised separately below.
            if 'X-Hivemind-Caller' in headers:
                from mcp_memory.auth.native_reader import BRIDGE_HEADER
                headers = {'Authorization':'Bearer transport', BRIDGE_HEADER.decode():'untrusted'}
            response = await client.get(url, headers=headers)
            assert response.status_code == 403
        response = await client.get(url, headers={'Authorization':'Bearer transport'})
        assert response.status_code == 200
        assert response.json()['service'] == 'long'
        rows = {row['key']: row for row in response.json()['entries']}
        assert rows['long.http.port']['value'] == 12345  # ASGI connection, not Settings' port.
        assert response.headers['cache-control'] == 'no-store'
        response = await client.post(url, headers={'Authorization':'Bearer transport'},
            json={'NEO4J_PASSWORD':'SENTINEL-POST'})
        assert response.status_code == 400 and 'SENTINEL-POST' not in response.text
        authority.payload = _store(_token_entry('transport', revoked=True))
        assert (await client.get(url, headers={'Authorization':'Bearer transport'})).status_code == 403
    underlying.assert_not_awaited()


async def test_actual_registered_operator_handler_checks_before_and_after_await(monkeypatch, settings):
    from mcp.server.mcpserver import MCPServer
    from live_mem.tools import admin
    from live_mem.core import configuration as module
    import live_mem.auth.context as auth
    monkeypatch.setattr('live_mem.config.get_settings', lambda: settings)
    monkeypatch.setattr('live_mem.core.inference_runtime.get_inference_runtime',
        lambda: SimpleNamespace(config=InferenceConfig(None, None, False)))
    from unittest.mock import Mock
    report = Mock()
    monkeypatch.setattr('live_mem.core.upstream_configuration.read_report', report)
    denied = {'status': 'error', 'reason': 'admin_required'}
    guard = lambda: denied
    monkeypatch.setattr(auth, 'check_admin_permission', lambda: guard())
    remote = AsyncMock(return_value={'status': 'ok', 'service': 'long', 'entries': []})
    monkeypatch.setattr(module, 'read_long', remote)
    mcp = MCPServer('configuration-test')
    admin.register(mcp)
    handler = mcp._tool_manager._tools['admin_configuration'].fn
    assert await handler() == denied
    remote.assert_not_awaited()
    guard = lambda: None
    async def revoke(*args):
        nonlocal guard
        guard = lambda: denied
        return {'status': 'ok', 'service': 'long', 'entries': []}
    remote.side_effect = revoke
    assert await handler() == denied
    remote.assert_awaited_once()
    report.assert_not_called()


async def test_operator_partial_and_global_preview_are_inert(monkeypatch, settings, graph_settings, tmp_path):
    from live_mem.core import configuration as module
    from live_mem.core import upstream_configuration
    malformed = tmp_path / 'upstream.json'
    malformed.write_bytes(b'[' * 60000)
    monkeypatch.setattr(upstream_configuration, 'REPORT_PATH', malformed)
    monkeypatch.setattr('live_mem.auth.context.check_admin_permission', lambda: None)
    monkeypatch.setattr('live_mem.config.get_settings', lambda: settings)
    monkeypatch.setattr('live_mem.core.inference_runtime.get_inference_runtime',
        lambda: SimpleNamespace(config=InferenceConfig(None, None, False)))
    monkeypatch.setattr(module, 'read_long', AsyncMock(side_effect=RuntimeError('SECRET-TRANSPORT')))
    result = await module.operator_configuration()
    assert result['status'] == 'partial'
    assert result['sections'][2]['status'] == 'not_observed'
    assert result['sections'][1] == dict(status='unavailable', service='long', entries=[], reason='long_unavailable')
    assert 'SECRET-TRANSPORT' not in json.dumps(result)
    refused = await module.operator_configuration({'BANK_FILE_MAX_SIZE': 42000})
    assert refused['reason'] == 'long_inventory_required_for_preview'
    monkeypatch.setattr(module, 'read_long', AsyncMock(return_value={'status':'ok', 'service':'long', 'entries':[]}))
    result = await module.operator_configuration({'BANK_FILE_MAX_SIZE': 42000})
    assert result['draft']['env'] == "BANK_FILE_MAX_SIZE='42000'\n"
    assert result['draft']['services'] == ['core']
    assert settings.bank_file_max_size == 35000
    assert all(row['editable'] is False for row in result['sections'][0]['entries']
        if row['source'] in ('version_constant', 'mesh_startup'))
    refused = await module.operator_configuration({'DEFAULT_RULES_FILE': 'path\\model'})
    assert refused['reason'] == 'dotenv_consumer_semantics_unqualified'
    assert 'draft' not in refused and 'path\\model' not in json.dumps(refused)
    from mcp_memory.configuration import snapshot
    remote = snapshot(graph_settings, InferenceConfig(None, None, False), ingress={'server': ('long',8002)})
    monkeypatch.setattr(module, 'read_long', AsyncMock(return_value=remote))
    refused = await module.operator_configuration({'MCP_SERVER_PORT': 9100})
    assert refused['reason'] == 'setting_not_editable'
    current = await module.operator_configuration()
    assert all(not row['editable'] for section in current['sections'] for row in section['entries']
        if row['key'] in ('MCP_SERVER_PORT','MCP_SERVER_NAME'))


@pytest.mark.parametrize("file,connection_status,expected", [
    (None, "active", True), (None, "disabled", False), ("/etc/hivemind/oidc.toml", "active", False),
])
async def test_missing_oidc_file_is_reported_only_for_active_connections(
    monkeypatch, settings, file, connection_status, expected,
):
    from unittest.mock import Mock
    from live_mem.core import configuration as module

    settings.auth_oidc_connections_file = file
    row = {"status": connection_status, "connection_id": "private-identity"}
    store = SimpleNamespace(read=Mock(side_effect=lambda _, read: read(SimpleNamespace(scan=lambda table: (row,)))))
    runtime = SimpleNamespace(state="ready", native=SimpleNamespace(oauth=None), authority=store)
    monkeypatch.setattr("live_mem.core.auth_runtime.get_auth_runtime", lambda: runtime)
    monkeypatch.setattr("live_mem.config.get_settings", lambda: settings)
    monkeypatch.setattr("live_mem.auth.context.check_admin_permission", lambda: None)
    monkeypatch.setattr("live_mem.core.inference_runtime.get_inference_runtime",
        lambda: SimpleNamespace(config=InferenceConfig(None, None, False)))
    monkeypatch.setattr(module, "read_long", AsyncMock(side_effect=RuntimeError("unavailable")))

    response = await module.operator_configuration()
    assert response["status"] == "partial"
    alerts = response.get("missing_settings", [])
    assert [alert["key"] for alert in alerts] == (["AUTH_OIDC_CONNECTIONS_FILE"] if expected else [])
    assert "private-identity" not in json.dumps(response)
    assert store.read.call_count == (0 if file else 1)


def test_profile_preview_uses_frozen_family_and_startup_constraints():
    from hivemind_inference.config import resolve_inference_config
    from hivemind_inference.operator_config import validate_profile_changes
    profile = resolve_inference_config(dict(INFERENCE_CHAT_PROVIDER='openai-compatible',
        INFERENCE_CHAT_API_URL='https://models.example/v1', INFERENCE_CHAT_API_KEY='SENTINEL-KEY',
        INFERENCE_CHAT_MODEL='current', INFERENCE_CHAT_CONTEXT_WINDOW='65536',
        INFERENCE_CHAT_MAX_OUTPUT_TOKENS='4096'))
    values, removals = validate_profile_changes(profile, {'INFERENCE_CHAT_MODEL': 'next'})
    assert values == {'INFERENCE_CHAT_MODEL': 'next'} and removals == []
    assert profile.chat.configured_model == 'current'
    for changes in ({'LLMAAS_MODEL': 'mixed'}, {'INFERENCE_CHAT_MAX_OUTPUT_TOKENS': 65536},
                    {'INFERENCE_CHAT_API_KEY': 'never-export'}, {'INFERENCE_CHAT_API_URL': 'https://u:p@models.example/v1'}):
        with pytest.raises(DraftRefused):
            validate_profile_changes(profile, changes)


@pytest.fixture
def settings():
    # No ambient .env or real credentials: actual Settings validation still
    # runs when preparing the prospective draft.
    return Settings.model_construct()


def test_all_core_settings_are_explicitly_classified(settings):
    assert set(CORE_FIELDS) == set(Settings.model_fields)
    rows = field_rows(settings, CORE_FIELDS, 'core')
    assert {row['key'] for row in rows} == {key.upper() for key in CORE_FIELDS}
    assert all(row['label'] and row['help'] and row['kind'] for row in rows)
    assert not next(row for row in rows if row['key'] == 'LONG_EMBEDDED_TOKEN_FILE')['editable']
    assert not next(row for row in rows if row['key'] == 'AUTHORITY_POSTGRES_DSN_FILE')['editable']
    with pytest.raises(DraftRefused, match='setting_not_editable'):
        validate_settings_changes(settings, CORE_FIELDS,
                                  {'AUTHORITY_POSTGRES_DSN_FILE': '/tmp/alternate-authority-dsn'})
    immutable_storage = {'STORAGE_BACKEND', 'SQLITE_PATH', 'SQLITE_DEPLOYMENT_ID',
                         'SQLITE_CREATE', 'SQLITE_BUSY_TIMEOUT_MS'}
    assert all(not row['editable'] for row in rows if row['key'] in immutable_storage)
    for key in immutable_storage:
        with pytest.raises(DraftRefused, match='setting_not_editable'):
            validate_settings_changes(settings, CORE_FIELDS, {key: 'different'})
    from live_mem.core.configuration import mesh_rows
    from live_mem.core.operating_limits import fixed_rows
    from live_mem.mesh.config import _MESH_ENV_NAMES, MESH_INVITATION_TTL_ENV
    # The retired invitation-lifetime key is read only to be refused or ignored; it is no setting.
    assert {row['key'] for row in mesh_rows()} | {'HIVEMIND_MESH_ENABLED', MESH_INVITATION_TTL_ENV} == set(_MESH_ENV_NAMES)
    limit = next(row for row in fixed_rows('core') if row['key'] == 'live_mem.mesh.config.MESH_INVITATION_TTL_SECONDS')
    assert (limit['value'], limit['unit'], limit['source'], limit['editable']) == (3600, 'seconds', 'version_constant', False)
    note = next(row for row in fixed_rows('core') if row['key'] == 'live_mem.core.short_capacity.MAX_NOTE_BYTES')
    assert (note['value'], note['source'], note['editable']) == (1024**2, 'version_constant', False)  # #3744
    assert not any(row['key'].endswith(('MAX_ACTIVE_OBJECTS', 'MAX_ACTIVE_BYTES')) for row in fixed_rows('core'))


def test_authority_settings_are_read_only_and_hide_dsn_file(settings):
    settings.authority_backend = 'postgres'
    settings.authority_postgres_dsn_file = '/private/SENTINEL-AUTHORITY-DSN'
    settings.authority_store_path = '/private/SENTINEL-AUTHORITY-STORE'
    snapshot = configuration_snapshot(settings, InferenceConfig(None, None, False))
    assert 'SENTINEL-AUTHORITY-DSN' not in json.dumps(snapshot)
    assert 'SENTINEL-AUTHORITY-STORE' not in json.dumps(snapshot)
    rows = {row['key']: row for row in snapshot['entries']}
    keys = {'AUTHORITY_BACKEND', 'AUTHORITY_STORE_PATH', 'AUTHORITY_POSTGRES_DSN_FILE',
            'AUTHORITY_POSTGRES_SCHEMA', 'AUTHORITY_IMAGE_DIGEST', 'AUTHORITY_AUDIT_PREFIX'}
    assert keys <= rows.keys()
    assert rows['AUTHORITY_BACKEND']['value'] == 'postgres'
    assert rows['AUTHORITY_POSTGRES_DSN_FILE']['presence'] is True
    assert rows['AUTHORITY_POSTGRES_DSN_FILE']['value'] is None
    assert rows['AUTHORITY_STORE_PATH']['presence'] is True
    assert rows['AUTHORITY_STORE_PATH']['value'] is None
    for key in keys:
        assert rows[key]['editable'] is False
        with pytest.raises(DraftRefused, match='setting_not_editable'):
            validate_settings_changes(settings, CORE_FIELDS, {key: 'different'})


def test_projection_excludes_secret_values_and_url_credentials(settings):
    settings.admin_bootstrap_key = 'SENTINEL-BOOTSTRAP'
    settings.authority_postgres_dsn_file = 'SENTINEL-AUTHORITY-DSN'
    settings.s3_secret_access_key = 'SENTINEL-S3'
    settings.proxy_url = 'https://user:PASS@proxy.example/PATH-SENTINEL?token=QUERY#FRAGMENT'
    settings.s3_endpoint_url = 'https://S3USER:S3PASS@s3.example/S3PATH?x=S3QUERY'
    snapshot = configuration_snapshot(settings, InferenceConfig(None, None, False))
    wire = json.dumps(snapshot)
    for value in ('SENTINEL-BOOTSTRAP', 'SENTINEL-AUTHORITY-DSN', 'SENTINEL-S3',
                  'PASS', 'PATH-SENTINEL', 'QUERY', 'FRAGMENT', 'S3USER', 'S3PASS', 'S3PATH', 'S3QUERY'):
        assert value not in wire
    fields = {row['key']: row for row in snapshot['entries']}
    assert fields['ADMIN_BOOTSTRAP_KEY']['presence'] is True
    assert fields['ADMIN_BOOTSTRAP_KEY']['editable'] is False
    assert fields['PROXY_URL']['value'] == 'https://proxy.example'


def test_unknown_future_setting_fails_before_any_value_projection(settings):
    class FutureSettings(Settings):
        future_credential: str = 'DO-NOT-DISCLOSE'

    with pytest.raises(DraftRefused, match='unclassified_settings'):
        field_rows(FutureSettings.model_construct(), CORE_FIELDS, 'core')


def test_frozen_profile_is_displayed_instead_of_inactive_legacy_defaults(settings):
    profile = ResolvedChatProfile(
        'openai-compatible', 'openai-compatible', 'https://models.example/v1',
        'SENTINEL-PROFILE-KEY', 'active-model', 65536, 4096, 0.2, 'low',
    )
    settings.llmaas_model = 'inactive-settings-default'
    snapshot = configuration_snapshot(settings, InferenceConfig(profile, None, False))
    fields = {row['key']: row for row in snapshot['entries']}
    assert fields['INFERENCE_CHAT_MODEL']['value'] == 'active-model'
    assert fields['INFERENCE_CHAT_CONTEXT_WINDOW']['value'] == 65536
    assert fields['LLMAAS_MODEL']['state'] == 'inactive'
    assert fields['LLMAAS_MODEL']['editable'] is False
    assert 'SENTINEL-PROFILE-KEY' not in json.dumps(snapshot)
    from hivemind_inference.profiles import ResolvedEmbeddingProfile
    from hivemind_inference.operator_config import profile_rows
    from hivemind_inference.config import CHAT_REQUIRED_VARIABLES, CHAT_OPTIONAL_VARIABLES, EMBEDDING_REQUIRED_VARIABLES
    embedding = ResolvedEmbeddingProfile('openai-compatible', 'openai-compatible',
        'https://models.example/v1', 'SENTINEL-EMBEDDING', 'embedding', 1024)
    classified = {row['key'] for row in profile_rows(InferenceConfig(profile, embedding, False), 'core')}
    assert classified == set(CHAT_REQUIRED_VARIABLES + CHAT_OPTIONAL_VARIABLES + EMBEDDING_REQUIRED_VARIABLES)


async def test_internal_core_client_reuses_url_normalization_and_never_follows_redirects(monkeypatch, settings):
    import httpx2
    from live_mem.core.configuration import read_long
    monkeypatch.setattr('live_mem.config.get_settings', lambda: settings)
    settings.long_embedded_url = 'http://graph-memory:8002/mcp'
    settings.long_embedded_token = 'synthetic-internal'
    seen = []
    def redirect(request):
        seen.append(request)
        return httpx2.Response(302, headers={'Location':'https://untrusted.invalid/'})
    original = httpx2.AsyncClient
    def client(**kwargs):
        assert kwargs['trust_env'] is False and kwargs['follow_redirects'] is False
        return original(**kwargs, transport=httpx2.MockTransport(redirect))
    monkeypatch.setattr(httpx2, 'AsyncClient', client)
    with pytest.raises(DraftRefused, match='long_unavailable'):
        await read_long(settings)
    assert len(seen) == 1
    assert seen[0].url.path == '/internal/operator-configuration'
    assert seen[0].headers['authorization'] == 'Bearer synthetic-internal'


def test_global_draft_uses_startup_validation_and_preserves_active_settings(settings, tmp_path, monkeypatch):
    normalized, removals = validate_settings_changes(settings, CORE_FIELDS,
        {'BANK_FILE_MAX_SIZE': 45000, 'CONSOLIDATION_BATCH_SIZE': 7})
    assert normalized == {'BANK_FILE_MAX_SIZE': 45000, 'CONSOLIDATION_BATCH_SIZE': 7}
    assert removals == []
    assert settings.bank_file_max_size == 35000
    assert settings.consolidation_batch_size == 3
    assert settings.backup_transfer_concurrency == 1
    rows = {row['key']: row for row in configuration_snapshot(settings, InferenceConfig(None, None, False))['entries']}
    row = rows['BACKUP_TRANSFER_CONCURRENCY']
    assert row['value'] == row['default'] == 1 and row['editable']
    assert row['group'] == 'Storage' and row['unit'] == 'transfers/direction/process'
    assert 'independent' in row['help'] and 'restart' in row['help']
    changes = {'BACKUP_TRANSFER_CONCURRENCY': 2}
    normalized, removals = validate_settings_changes(settings, CORE_FIELDS, changes)
    assert normalized == changes and removals == []
    assert serialize_changes(normalized) == "BACKUP_TRANSFER_CONCURRENCY='2'\n"
    assert settings.backup_transfer_concurrency == 1  # Preview never resizes a live pool.
    configured = type(settings).model_validate(dict(settings.model_dump(), backup_transfer_concurrency=2))
    assert configured.backup_transfer_concurrency == 2
    dotenv = tmp_path / 'backup.env'
    monkeypatch.delenv('BACKUP_TRANSFER_CONCURRENCY', raising=False)
    dotenv.write_text(serialize_changes(changes))
    assert Settings(_env_file=dotenv).backup_transfer_concurrency == 2
    monkeypatch.setenv('BACKUP_TRANSFER_CONCURRENCY', '3')
    assert Settings(_env_file=dotenv).backup_transfer_concurrency == 3
    monkeypatch.delenv('BACKUP_TRANSFER_CONCURRENCY')
    from pydantic import ValidationError
    for invalid in ('0', '-1', '1.5', 'two'):
        dotenv.write_text('BACKUP_TRANSFER_CONCURRENCY=' + invalid)
        with pytest.raises(ValidationError):
            Settings(_env_file=dotenv)
    for invalid in (0, -1, 1.5, 'two', True):
        with pytest.raises(DraftRefused):
            validate_settings_changes(settings, CORE_FIELDS, {'BACKUP_TRANSFER_CONCURRENCY': invalid})
    normalized, removals = validate_settings_changes(configured, CORE_FIELDS, {'BACKUP_TRANSFER_CONCURRENCY': None})
    assert normalized == {} and removals == ['BACKUP_TRANSFER_CONCURRENCY']
    assert configured.backup_transfer_concurrency == 2
    with pytest.raises(DraftRefused):
        validate_settings_changes(settings, CORE_FIELDS, {'CONSOLIDATION_BATCH_SIZE': 0})


@pytest.mark.parametrize('changes', [
    {'UNCLASSIFIED_SETTING': 'value'},
    {'S3_SECRET_ACCESS_KEY': 'DO-NOT-EXPORT'},
    {'LLMAAS_MODEL': 'inactive-family'},
    {'LONG_EMBEDDED_TOKEN_FILE': '/data/secrets/other_token'},  # R2-F1 canonical Compose pin.
])
def test_unexportable_keys_are_refused_without_echoing_values(settings, changes):
    with pytest.raises(DraftRefused) as exc:
        validate_settings_changes(settings, CORE_FIELDS, changes)
    assert 'DO-NOT-EXPORT' not in str(exc.value)


def test_reset_is_an_explicit_removal_not_an_empty_string(settings):
    settings.bank_file_max_size = 47000
    normalized, removals = validate_settings_changes(settings, CORE_FIELDS, {'BANK_FILE_MAX_SIZE': None})
    assert normalized == {}
    assert removals == ['BANK_FILE_MAX_SIZE']
    assert settings.bank_file_max_size == 47000


def test_library_dotenv_roundtrip_for_special_characters(tmp_path, monkeypatch):
    from hivemind_inference.config import merged_environment

    value = "Hivemind #équipe 'quoted'\npath\\model\\"
    text = serialize_changes({'MCP_SERVER_NAME': value, 'MID_AUTO_COMPACT': False})
    path = tmp_path / 'preview.env'
    path.write_text(text)
    monkeypatch.delenv('MCP_SERVER_NAME', raising=False)
    monkeypatch.delenv('MID_AUTO_COMPACT', raising=False)
    parsed = merged_environment(str(path))
    assert parsed['MCP_SERVER_NAME'] == value
    assert parsed['MID_AUTO_COMPACT'] == 'false'


def test_complete_configurable_inventory_is_not_reduced_to_convenience_keys(settings):
    # Every supported field is considered in one request; no 8/20-key ceiling
    # or narrowed UI whitelist may silently drop edits.
    rows = field_rows(settings, CORE_FIELDS, 'core')
    values = {row['key']: getattr(settings, row['key'].lower())
              for row in rows if row['editable'] and not row.get('origin_only')}
    normalized, removals = validate_settings_changes(settings, CORE_FIELDS, values)
    assert set(normalized) | set(removals) == set(values)


@pytest.mark.parametrize('hourly, analytics, local, state, reason', [
    (False, True, False, 'off', None),
    (True, True, False, 'running', None),
    (True, False, False, 'blocked', 'analytics disabled'),
    (True, True, True, 'blocked', 'local mode off'),
])
def test_configuration_shows_the_effective_state_of_hourly_summaries(settings, monkeypatch, hourly, analytics, local, state, reason):
    # #3742: computed from the running process, not from the static definition.
    import live_mem.core.local_mode as local_mode
    monkeypatch.setattr(local_mode, 'local_mode_active', lambda: local)
    settings.hourly_summaries_enabled, settings.analytics_enabled = hourly, analytics
    profile = ResolvedChatProfile('openai-compatible', 'openai-compatible', 'https://models.example/v1',
                                  'SENTINEL-PROFILE-KEY', 'm', 65536, 4096, 0.2, 'low')
    rows = {row['key']: row for row in configuration_snapshot(settings, InferenceConfig(profile, None, False))['entries']}
    row = rows['HOURLY_SUMMARIES_ENABLED']
    assert (row['effective_state'], row['effective_reason']) == (state, reason)
    assert row['value'] is hourly and row['state'] == 'active'
    assert ('blocked' in row['help']) is (state == 'blocked')
    assert rows['ANALYTICS_ENABLED']['effective_state'] == ('running' if analytics else 'off')
    assert 'effective_state' not in rows['MCP_SERVER_PORT']


def test_configuration_reports_a_missing_chat_profile_for_hourly_summaries(settings):
    settings.hourly_summaries_enabled, settings.analytics_enabled = True, True
    rows = {row['key']: row for row in configuration_snapshot(settings, InferenceConfig(None, None, False))['entries']}
    assert (rows['HOURLY_SUMMARIES_ENABLED']['effective_state'], rows['HOURLY_SUMMARIES_ENABLED']['effective_reason']) == (
        'blocked', 'no chat profile')
