"""#1760 store-mode OIDC configuration: TOML loader, secret resolver, startup
validation against the authority store, and sealed provisioning.

Self-contained on purpose: no shared test helper and no module listed for
deletion by #1731.
"""
from dataclasses import asdict, replace
import os
from uuid import UUID

import pytest

from hivemind_authority.fake import FakeAuthority
from hivemind_authority.protocol import AUTHORITY_SCHEMA_VERSION, Audit
from live_mem.core.auth_oidc_secrets import (
    OidcConfigurationRefusal, ResolvedOidcSecrets, StandaloneOidcStore, build_oidc_runtime,
    provision_oidc_connection, resolve_secret_ref, seal_oidc_secret,
)


def uid(n):
    return str(UUID(int=(4 << 76) | (2 << 62) | n))


AT = '2026-11-03T00:00:00.000000Z'
DEPLOYMENT, STORE, DISCOVERY, STATIC = uid(800), uid(801), uid(10), uid(11)
SECRET, VERSION, SYMMETRIC, SYMMETRIC_VERSION = uid(20), uid(21), uid(22), uid(23)
SEALED_REF = f'sealed:{STORE}/{SECRET}/{VERSION}'

DISCOVERY_TOML = f'''
[connections."{DISCOVERY}"]
display_name = "Example IdP"
revision = 3
created_at_utc = "2026-10-01T00:00:00.000000Z"
updated_at_utc = "2026-10-02T00:00:00.000000Z"
issuer = "https://id.example/realm"
configured_token_issuers = [{{ value = "https://id.example/realm", conformance = "discovery_exact" }}]
endpoint_source = {{ kind = "discovery", discovery_url = "https://id.example/realm/.well-known/openid-configuration" }}
network_policy = {{ allowed_origins = ["https://id.example:443"], allowed_private_networks = [], redirect_limit = 0, timeout_seconds = 10, max_response_bytes = 1048576 }}

[connections."{DISCOVERY}".client]
client_id = "hivemind-rp"
redirect_uri = "https://memory.example/auth/oidc/callback"
token_endpoint_auth_method = "client_secret_basic"
scopes = ["openid", "email"]
response_type = "code"
pkce_method = "S256"
id_token_signing_algorithms = ["RS256"]

[connections."{DISCOVERY}".claims]
email = {{ source = "id_token", pointer = "/email" }}
email_attestation = {{ kind = "verified_claim", selector = {{ source = "id_token", pointer = "/email_verified" }}, encoding = "boolean_true" }}
required_claims = [{{ selector = {{ source = "id_token", pointer = "/hd" }}, permitted_values = ["example.org"] }}]
'''

STATIC_TOML = f'''
[connections."{STATIC}"]
display_name = "Static IdP"
revision = 0
created_at_utc = "{AT}"
updated_at_utc = "{AT}"
issuer = "https://static.example"
configured_token_issuers = [
  {{ value = "https://static.example", conformance = "discovery_exact" }},
  {{ value = "static.example", conformance = "documented_provider_variant", evidence = "provider documents a bare host issuer" }},
]
endpoint_source = {{ kind = "static", authorization_endpoint = "https://static.example/authorize", token_endpoint = "https://static.example/token", jwks_uri = "https://static.example/jwks", userinfo_endpoint = "https://static.example/userinfo" }}
network_policy = {{ allowed_origins = ["https://static.example:443"], allowed_private_networks = [], redirect_limit = 1, timeout_seconds = 5, max_response_bytes = 65536 }}

[connections."{STATIC}".client]
client_id = "static-rp"
redirect_uri = "https://memory.example/auth/oidc/static/callback"
token_endpoint_auth_method = "client_secret_post"
scopes = ["openid", "email", "profile"]
response_type = "code"
pkce_method = "S256"
id_token_signing_algorithms = ["HS256", "RS256"]

[connections."{STATIC}".claims]
email = {{ source = "userinfo", pointer = "/email" }}
display_name = {{ source = "userinfo", pointer = "/name" }}
email_attestation = {{ kind = "documented_provider_guarantee", evidence = "provider verifies every address" }}
required_claims = []
'''


def write(tmp_path, *tables, sealed=True, name='oidc-connections.toml'):
    header = 'version = 1\n'
    if sealed:
        header += f'[sealed_store]\ndirectory = "{tmp_path / "sealed"}"\nkey_file = "{tmp_path / "sealed.key"}"\n'
    path = tmp_path / name
    path.write_text(header + ''.join(tables))
    path.chmod(0o600)
    return path


def make_store(backend, tmp_path):
    if backend == 'fake':
        return FakeAuthority(DEPLOYMENT)
    if backend == 'sqlite':
        from hivemind_authority.sqlite import SQLiteAuthority
        return SQLiteAuthority(tmp_path / 'authority.sqlite', DEPLOYMENT)
    if not os.environ.get('AUTHORITY_POSTGRES_DSN'):
        pytest.skip('PostgreSQL16 service proof: set AUTHORITY_POSTGRES_DSN')
    from uuid import uuid4
    from hivemind_authority.postgres import PostgresAuthority
    return PostgresAuthority(os.environ['AUTHORITY_POSTGRES_DSN'], DEPLOYMENT, schema='authority_test_' + uuid4().hex)


def transact(store, command, n):
    from uuid import uuid4
    audit = Audit(str(uuid4()), AT, 'system', uid(1), 'system', uid(1), 'oidc_install', 'deployment', DEPLOYMENT, 'success')
    return store.transact(None, store.store_version, audit, command)


def row(connection_id, issuer, client_id, secret_ref, status='active'):
    return dict(connection_id=connection_id, issuer=issuer, client_id=client_id, secret_ref=secret_ref,
                allowed_email_domains='["example.org"]', status=status)


def seed(store, *rows):
    def put(tx):
        for value in rows:
            tx.put('oidc_connections', value)
    transact(store, put, len(store.read(None, lambda q: q.scan('oidc_connections'))))


def sealed_store(tmp_path, *, create=False):
    return StandaloneOidcStore(tmp_path / 'sealed', tmp_path / 'sealed.key', DEPLOYMENT, STORE, create=create)


@pytest.fixture
def provisioned(tmp_path):
    """Fresh sealed store holding the discovery client's secret."""
    store = sealed_store(tmp_path, create=True)
    try:
        seal_oidc_secret(store, SEALED_REF, 'sealed-client-value', purpose='oidc_client_secret',
                         deployment_id=DEPLOYMENT)
    finally:
        store.close()


REFUSALS = {
    'issuer': (lambda: row(DISCOVERY, 'https://id.example/other', 'hivemind-rp', SEALED_REF), DISCOVERY_TOML, {}, 'oidc_row_mismatch'),
    'client_id': (lambda: row(DISCOVERY, 'https://id.example/realm', 'other-rp', SEALED_REF), DISCOVERY_TOML, {}, 'oidc_row_mismatch'),
    'missing': (None, DISCOVERY_TOML, {}, 'oidc_row_missing'),
    'grammar': (lambda: row(DISCOVERY, 'https://id.example/realm', 'hivemind-rp', 'configured'),
                DISCOVERY_TOML, {}, 'oidc_secret_ref'),
    'env_absent': (lambda: row(STATIC, 'https://static.example', 'static-rp', 'env:STATIC_OIDC_SECRET'),
                   STATIC_TOML, {}, 'oidc_secret_unresolvable'),
    'env_empty': (lambda: row(STATIC, 'https://static.example', 'static-rp', 'env:STATIC_OIDC_SECRET'),
                  STATIC_TOML, {'STATIC_OIDC_SECRET': ''}, 'oidc_secret_unresolvable'),
    'sealed_absent': (lambda: row(DISCOVERY, 'https://id.example/realm', 'hivemind-rp', f'sealed:{STORE}/{SECRET}/{uid(40)}'),
                      DISCOVERY_TOML, {}, 'oidc_secret_unresolvable'),
    'public_client_with_reference': (lambda: row(DISCOVERY, 'https://id.example/realm', 'hivemind-rp', SEALED_REF),
                                     DISCOVERY_TOML.replace('"client_secret_basic"', '"none"'), {}, 'oidc_secret_ref'),
    'confidential_client_without_secret': (lambda: row(DISCOVERY, 'https://id.example/realm', 'hivemind-rp', 'none'),
                                           DISCOVERY_TOML, {}, 'oidc_secret_ref'),
    'unknown_key': (lambda: row(DISCOVERY, 'https://id.example/realm', 'hivemind-rp', SEALED_REF),
                    DISCOVERY_TOML.replace('revision = 3', 'revision = 3\nstatus = "active"'), {}, 'oidc_config_invalid'),
}


@pytest.mark.parametrize('case', sorted(REFUSALS))
def test_startup_refuses_inconsistent_configuration_without_leaking(tmp_path, provisioned, case):
    value, table, environ, code = REFUSALS[case]
    store = FakeAuthority(DEPLOYMENT)
    if value is not None:
        seed(store, value())
    with pytest.raises(OidcConfigurationRefusal) as refused:
        build_oidc_runtime(store, write(tmp_path, table), environ=environ)
    connection = DISCOVERY if table is not STATIC_TOML else STATIC
    assert refused.value.code == code and str(refused.value) == code + ': ' + connection
    # No chained exception may carry a value, an environment name or a path.
    assert refused.value.__cause__ is None
    assert refused.value.__context__ is None or refused.value.__suppress_context__


def test_disabled_connection_is_omitted_without_resolving_lost_secret(tmp_path, caplog):
    store = FakeAuthority(DEPLOYMENT)
    seed(store, row(DISCOVERY, 'https://id.example/realm', 'hivemind-rp', SEALED_REF, 'disabled'))
    runtime = build_oidc_runtime(store, write(tmp_path, DISCOVERY_TOML, sealed=False))
    assert DISCOVERY not in runtime.connections and DISCOVERY not in runtime.secrets
    assert 'oidc_row_disabled' in caplog.text
    assert SEALED_REF not in caplog.text


def test_ambiguous_sealed_references_refuse_startup(tmp_path, provisioned):
    store = FakeAuthority(DEPLOYMENT)
    seed(store, row(DISCOVERY, 'https://id.example/realm', 'hivemind-rp', SEALED_REF))
    path = write(tmp_path, DISCOVERY_TOML)
    # An unsettled publication of the same version next to the committed one.
    frame = tmp_path / 'sealed' / f'{SECRET}.{VERSION}.sealed'
    os.link(frame, tmp_path / 'sealed' / f'{SECRET}.{VERSION}.pending')
    with pytest.raises(OidcConfigurationRefusal) as refused:
        build_oidc_runtime(store, path)
    assert str(refused.value) == 'oidc_secret_ambiguous: ' + DISCOVERY
    os.unlink(tmp_path / 'sealed' / f'{SECRET}.{VERSION}.pending')
    # Two sealed stores named by one configuration: no store is guessed.
    other = f'sealed:{uid(802)}/{SECRET}/{VERSION}'
    seed(store, row(STATIC, 'https://static.example', 'static-rp', other))
    with pytest.raises(OidcConfigurationRefusal) as refused:
        build_oidc_runtime(store, write(tmp_path, DISCOVERY_TOML, STATIC_TOML))
    assert str(refused.value) == 'oidc_secret_ambiguous'
    # A sealed reference without a configured sealed store.
    with pytest.raises(OidcConfigurationRefusal) as refused:
        build_oidc_runtime(store, write(tmp_path, DISCOVERY_TOML, sealed=False))
    assert str(refused.value) == 'oidc_sealed_store'
    # A public client is declared by the literal row reference 'none'.
    seed(store, row(uid(15), 'https://id.example/realm', 'public-rp', 'none'))
    public = DISCOVERY_TOML.replace(DISCOVERY, uid(15)).replace('"hivemind-rp"', '"public-rp"').replace(
        '"client_secret_basic"', '"none"')
    runtime = build_oidc_runtime(store, write(tmp_path, public, sealed=False))
    assert runtime.secrets[uid(15)] == ResolvedOidcSecrets(None, None)
    assert runtime.connections[uid(15)].client.authentication_secret is None
    # The store is free again after every refusal (lock released), and a
    # caller already holding it passes it in instead of a second open.
    held = sealed_store(tmp_path)
    try:
        runtime = build_oidc_runtime(store, write(tmp_path, DISCOVERY_TOML, sealed=False), sealed_store=held)
    finally:
        held.close()
    assert runtime.secrets[DISCOVERY] == ResolvedOidcSecrets('sealed-client-value', None)
    # A supplied store of another deployment, holding a genuine frame under the
    # same store/secret/version IDs, is never used (round-1 finding 1).
    foreign = StandaloneOidcStore(tmp_path / 'foreign', tmp_path / 'foreign.key', uid(899), STORE, create=True)
    try:
        seal_oidc_secret(foreign, SEALED_REF, 'foreign-value', purpose='oidc_client_secret', deployment_id=uid(899))
        with pytest.raises(OidcConfigurationRefusal) as refused:
            build_oidc_runtime(store, write(tmp_path, DISCOVERY_TOML, sealed=False), sealed_store=foreign)
        assert str(refused.value) == 'oidc_sealed_store: ' + DISCOVERY
        for deployment_id in (DEPLOYMENT, None):
            with pytest.raises(OidcConfigurationRefusal, match='^oidc_sealed_store$'):
                resolve_secret_ref(SEALED_REF, sealed_store=foreign, deployment_id=deployment_id)
        with pytest.raises(OidcConfigurationRefusal, match='^oidc_sealed_store$'):
            seal_oidc_secret(foreign, f'sealed:{STORE}/{uid(43)}/{uid(44)}', 'x', purpose='oidc_client_secret',
                             deployment_id=DEPLOYMENT)
    finally:
        foreign.close()


def test_configuration_file_is_bounded_and_closed(tmp_path):
    store = FakeAuthority(DEPLOYMENT)
    assert build_oidc_runtime(store, None).connections == {}
    assert build_oidc_runtime(store, None).pending_user_connections == {}
    assert build_oidc_runtime(store, None).pending_domain_connections == {}
    runtime = build_oidc_runtime(store, write(tmp_path, sealed=False))
    assert runtime.secrets == {}
    assert runtime.pending_user_connections == {}
    assert runtime.pending_domain_connections == {}
    cases = {'oidc_config_file': ['version = ', 'version = 1\n' + '#' * (1024 * 1024)],
             'oidc_config_invalid': ['version = 2\n', 'version = 1\nextra = 1\n', 'version = 1\n[connections.not-a-uuid]\n',
                                     'version = 1\n[sealed_store]\ndirectory = "/d"\n',
                                     'version = 1\npending_user_connections = []\n',
                                     'version = 1\n[pending_user_connections]\nnot-a-uuid = "none"\n',
                                     f'version = 1\n[pending_user_connections]\n"{uid(40)}" = 42\n',
                                     f'version = 1\n[pending_user_connections]\n"{uid(40)}" = "{STATIC}"\n',
                                     # #3702: a key is an allowed e-mail domain (lowercase A-label), a value a
                                     # connection of this file; one key per domain, so no alias spelling.
                                     'version = 1\npending_domain_connections = []\n',
                                     'version = 1\npending_domain_connections = "example.org"\n',
                                     *(f'version = 1\n[pending_domain_connections]\n"{key}" = "{STATIC}"\n{STATIC_TOML}'
                                       for key in ('', 'Example.org', 'example.org.', 'exämple.org', 'xn--exmple-cua.org.',
                                                   'user@example.org', 'example org', 'a' * 254, '*.example.org',
                                                   'example.org\\u0000')),
                                     f'version = 1\n[pending_domain_connections]\n"example.org" = 42\n',
                                     f'version = 1\n[pending_domain_connections]\n"example.org" = "{STATIC.upper()}"\n{STATIC_TOML}',
                                     f'version = 1\n[pending_domain_connections]\n"example.org" = "{STATIC}"\n',
                                     f'version = 1\n[pending_domain_connections]\n"example.org" = "{DISCOVERY}"\n{STATIC_TOML}',
                                     f'version = 1\n[pending_domain_connections.example]\norg = "{STATIC}"\n{STATIC_TOML}']}
    for code, contents in cases.items():
        for content in contents:
            path = tmp_path / 'case.toml'
            path.write_text(content)
            path.chmod(0o600)
            with pytest.raises(OidcConfigurationRefusal, match=f'^{code}$'):
                build_oidc_runtime(store, path)
    path = write(tmp_path, sealed=False)
    path.chmod(0o666)
    with pytest.raises(OidcConfigurationRefusal, match='^oidc_config_file$'):
        build_oidc_runtime(store, path)
    link = tmp_path / 'link.toml'
    link.symlink_to(write(tmp_path, sealed=False))
    with pytest.raises(OidcConfigurationRefusal, match='^oidc_config_file$'):
        build_oidc_runtime(store, link)


def test_pending_user_connections_are_loaded_immutably(tmp_path):
    store = FakeAuthority(DEPLOYMENT)
    seed(store, row(STATIC, 'https://static.example', 'static-rp', 'env:STATIC_OIDC_SECRET'))
    user_id = uid(40)
    assignment = (f'[pending_user_connections]\n"{user_id}" = "{STATIC}"\n'
                  f'[pending_domain_connections]\n"example.org" = "{STATIC}"\n"xn--exmple-cua.org" = "{STATIC}"\n')
    path = write(tmp_path, assignment, STATIC_TOML, sealed=False)
    runtime = build_oidc_runtime(store, path, environ={'STATIC_OIDC_SECRET': 'fixture'})
    assert runtime.pending_user_connections == {user_id: STATIC}
    assert runtime.pending_domain_connections == {'example.org': STATIC, 'xn--exmple-cua.org': STATIC}
    with pytest.raises(TypeError):
        runtime.pending_user_connections[user_id] = DISCOVERY
    with pytest.raises(TypeError):
        runtime.pending_domain_connections['example.org'] = DISCOVERY


@pytest.mark.parametrize('backend', ['fake', 'sqlite', 'postgres'])
def test_install_provisioning_round_trips_through_the_resolver(tmp_path, backend):
    store = make_store(backend, tmp_path)
    sealed = sealed_store(tmp_path, create=True)
    try:
        written = transact(store, lambda tx: provision_oidc_connection(tx, sealed, connection_id=DISCOVERY,
            issuer='https://id.example/realm', client_id='hivemind-rp', allowed_email_domains=['example.org'],
            secret_ref=SEALED_REF, secret='provisioned-value'), 1)
        assert written == SEALED_REF
        transact(store, lambda tx: provision_oidc_connection(tx, None, connection_id=STATIC,
            issuer='https://static.example', client_id='static-rp', allowed_email_domains=[],
            secret_ref='env:STATIC_OIDC_SECRET'), 2)
        transact(store, lambda tx: provision_oidc_connection(tx, None, connection_id=uid(15),
            issuer='https://id.example/realm', client_id='public-rp', allowed_email_domains=[],
            secret_ref='none'), 21)
        # Exact replay is a no-op; different bytes for the same version refuse.
        transact(store, lambda tx: provision_oidc_connection(tx, sealed, connection_id=DISCOVERY,
            issuer='https://id.example/realm', client_id='hivemind-rp', allowed_email_domains=['example.org'],
            secret_ref=SEALED_REF, secret='provisioned-value'), 3)
        refusals = [
            (dict(secret='different-value'), 'oidc_secret_unresolvable'),
            (dict(secret_ref='env:X', secret='inline-value'), 'oidc_secret_ref'),
            (dict(secret_ref=f'sealed:{STORE}/{SECRET}/{uid(41)}'), 'oidc_secret_unresolvable'),
            (dict(client_id='moved-rp'), 'oidc_row_mismatch'),
            (dict(secret_ref='none', secret='inline-value'), 'oidc_secret_ref'),
        ]
        for n, (change, code) in enumerate(refusals):
            arguments = dict(connection_id=DISCOVERY, issuer='https://id.example/realm', client_id='hivemind-rp',
                             allowed_email_domains=['example.org'], secret_ref=SEALED_REF) | change
            with pytest.raises(OidcConfigurationRefusal) as refused:
                transact(store, lambda tx: provision_oidc_connection(tx, sealed, **arguments), 4 + n)
            assert str(refused.value) == code + ': ' + DISCOVERY
        foreign = StandaloneOidcStore(tmp_path / 'foreign', tmp_path / 'foreign.key', uid(899), STORE, create=True)
        try:
            with pytest.raises(OidcConfigurationRefusal, match='^oidc_sealed_store: '):
                transact(store, lambda tx: provision_oidc_connection(tx, foreign, connection_id=uid(14),
                    issuer='https://x.example', client_id='x', allowed_email_domains=[], secret_ref=SEALED_REF), 9)
        finally:
            foreign.close()
    finally:
        sealed.close()
    rows = {r['connection_id']: dict(r) for r in store.read(None, lambda q: q.scan('oidc_connections'))}
    assert rows == {DISCOVERY: row(DISCOVERY, 'https://id.example/realm', 'hivemind-rp', SEALED_REF),
                    STATIC: dict(row(STATIC, 'https://static.example', 'static-rp', 'env:STATIC_OIDC_SECRET'),
                                 allowed_email_domains='[]'),
                    uid(15): dict(row(uid(15), 'https://id.example/realm', 'public-rp', 'none'), allowed_email_domains='[]')}
    runtime = build_oidc_runtime(store, write(tmp_path, DISCOVERY_TOML, STATIC_TOML),
                                 environ={'STATIC_OIDC_SECRET': 'env-value'})
    assert runtime.secrets == {DISCOVERY: ResolvedOidcSecrets('provisioned-value', None),
                               STATIC: ResolvedOidcSecrets('env-value', 'env-value')}
    # A secret rotation keeps an operator's disabled status.
    seed(store, dict(rows[DISCOVERY], status='disabled'))
    rotated = f'sealed:{STORE}/{SECRET}/{uid(42)}'
    sealed = sealed_store(tmp_path)
    try:
        transact(store, lambda tx: provision_oidc_connection(tx, sealed, connection_id=DISCOVERY,
            issuer='https://id.example/realm', client_id='hivemind-rp', allowed_email_domains=['example.org'],
            secret_ref=rotated, secret='rotated-value'), 10)
        from uuid import uuid4
        audit = Audit(str(uuid4()), AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                      'oidc_provision', 'deployment', DEPLOYMENT, 'success')
        with pytest.raises(OidcConfigurationRefusal, match='^oidc_provision_input: '):
            store.transact(None, store.store_version, audit, lambda tx: provision_oidc_connection(
                tx, sealed, connection_id=DISCOVERY, issuer='https://id.example/realm', client_id='hivemind-rp',
                allowed_email_domains=['example.org'], secret_ref=SEALED_REF, secret='provisioned-value',
                activate_disabled=True))
    finally:
        sealed.close()
    current = store.read(None, lambda q: q.get('oidc_connections', (DISCOVERY,)))
    assert (current['secret_ref'], current['status']) == (rotated, 'disabled')


@pytest.mark.asyncio
@pytest.mark.parametrize('backend', ['fake', 'sqlite'])
@pytest.mark.parametrize('invalid', [False, True, 'off', 'private-missing'])
async def test_real_store_runtime_loads_oidc_file_before_serving(tmp_path, monkeypatch, caplog, invalid, backend):
    """The actual runtime consumes the store-bound provider file or fails closed."""
    from hivemind_authority.install import bootstrap
    from live_mem.config import Settings
    from live_mem.core.auth_runtime import AuthRuntime, make_authority_context
    store = make_store(backend, tmp_path)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=uid(100), user_id=uid(101),
              owner_email='owner@example.org', now=AT, auth_mode='off' if invalid == 'off' else 'on',
              audit=Audit(uid(102), AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                          'install', 'deployment', DEPLOYMENT, 'success'))
    seed(store, row(STATIC, 'https://static.example', 'static-rp', 'env:STATIC_OIDC_SECRET'))
    path = write(tmp_path, STATIC_TOML, sealed=False)
    if invalid is True:
        path.write_text(path.read_text().replace('https://static.example', 'https://wrong.example', 1))
    monkeypatch.setenv('STATIC_OIDC_SECRET', 'synthetic-oidc-secret')
    class Storage:
        async def close_exact_io(self): pass
    class Jobs:
        def start(self): pass
        async def stop(self): pass
        async def close(self): pass
    from live_mem.core.auth_private_stores import create_private_stores, PrivateStoreError
    if invalid != 'private-missing':
        create_private_stores(tmp_path, DEPLOYMENT).close()
    settings = Settings.model_construct(auth_oidc_connections_file=str(path),
        authority_store_path=str(tmp_path / 'authority.sqlite'), hivemind_auth='off' if invalid == 'off' else 'on')
    runtime = AuthRuntime(settings, Storage(), None, lambda: AT, authority=store)
    context = make_authority_context(store, runtime.storage, image_digest='sha256:' + 'a' * 64,
                                     storage_mode='sqlite', jobs_factory=lambda *a, **k: Jobs())
    try:
        if invalid:
            refusal_type = PrivateStoreError if invalid == 'private-missing' else OidcConfigurationRefusal
            with pytest.raises(refusal_type) as refusal:
                await runtime.start(authority_context=context)
            assert runtime.state == 'quarantine' and not runtime.native_route_ready
            code = str(refusal.value) if invalid == 'private-missing' else refusal.value.code
            assert 'OIDC startup refused: ' + code in caplog.text
            assert str(path) not in caplog.text and 'synthetic-oidc-secret' not in caplog.text
            if invalid == 'private-missing':
                assert not (tmp_path / 'oidc').exists() and not (tmp_path / 'local').exists()
        else:
            await runtime.start(authority_context=context)
            assert runtime.state == 'ready' and runtime.native_route_ready
            assert runtime.oidc_connections[STATIC].issuer == 'https://static.example'
            assert runtime.oidc_secrets[STATIC].authentication_secret == 'synthetic-oidc-secret'
            from live_mem.auth.browser import BrowserRouter
            from live_mem.auth.human import HumanRouter
            from live_mem.core import auth_runtime
            import httpx
            monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=BrowserRouter(HumanRouter(None))),
                                         base_url='https://memory.example') as client:
                response = await client.get('/api/auth17/browser/providers')
                assert response.json() == {'providers': [{'connection_id': STATIC, 'issuer': 'https://static.example'}]}
            assert runtime.native.human is not None
    finally:
        if invalid:
            from live_mem.core.auth_policy import RuntimeRefusal
            with pytest.raises(RuntimeRefusal, match='^auth_runtime_state$'):
                await runtime.close()
        else:
            await runtime.close()


def test_installer_provisions_store_oidc_once_and_refuses_change(tmp_path, capsys, monkeypatch):
    """The operator command creates rows without reading env secrets or rotating them."""
    from live_mem.auth_install_cli import install, main
    from hivemind_authority.schema import open_sqlite
    from hivemind_authority.sqlite import SQLiteAuthority
    path = tmp_path / 'authority.sqlite'
    install(path, 'owner@example.org', SQLiteAuthority, internal_secret='synthetic-internal')
    configuration = write(tmp_path, STATIC_TOML, sealed=False)
    monkeypatch.delenv('STATIC_OIDC_SECRET', raising=False)
    args = ['oidc', 'provision', '--store-path', str(path), '--connections-file', str(configuration),
            '--secret-ref', STATIC + '=env:STATIC_OIDC_SECRET', '--allowed-domain', STATIC + '=example.org']
    assert main(args) == 0
    first = capsys.readouterr().out
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        version = store.store_version
        original = dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,))))
        assert original['issuer'] == 'https://static.example'
        assert original['secret_ref'] == 'env:STATIC_OIDC_SECRET'
    finally:
        store.close()
    assert main(args) == 0
    repeat = capsys.readouterr().out
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        assert store.store_version == version
        assert dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,)))) == original
    finally:
        store.close()
    changed = args.copy()
    changed[changed.index(STATIC + '=env:STATIC_OIDC_SECRET')] = STATIC + '=env:DIFFERENT_OIDC_SECRET'
    assert main(changed) == 1
    refusal = capsys.readouterr().out
    assert 'oidc_connection_exists' in refusal
    assert 'STATIC_OIDC_SECRET' not in first + repeat + refusal
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        assert store.store_version == version
        assert dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,)))) == original
    finally:
        store.close()


def test_runtime_private_stores_are_distinct_durable_and_fail_closed(tmp_path):
    from live_mem.core.auth_private_stores import create_private_stores, open_private_stores, PrivateStoreError
    first = create_private_stores(tmp_path, DEPLOYMENT)
    try:
        oidc_id, local_id = first.oidc.store_id, first.local.store_id
        assert oidc_id != local_id and first.flows.store_id == oidc_id
        assert first.oidc.deployment_id == first.local.deployment_id == DEPLOYMENT
        ref = f'sealed:{oidc_id}/{SECRET}/{VERSION}'
        seal_oidc_secret(first.oidc, ref, 'recovery-oidc-secret', purpose='oidc_client_secret',
                         deployment_id=DEPLOYMENT)
        with pytest.raises(PrivateStoreError, match='^private_store_missing$'):
            open_private_stores(tmp_path, DEPLOYMENT)
    finally:
        first.close()
    second = open_private_stores(tmp_path, DEPLOYMENT)
    try:
        assert (second.oidc.store_id, second.local.store_id) == (oidc_id, local_id)
    finally:
        second.close()
    import shutil
    recovered = tmp_path / 'recovered'
    recovered.mkdir(mode=0o700)
    shutil.copytree(tmp_path / 'oidc', recovered / 'oidc')
    shutil.copytree(tmp_path / 'local', recovered / 'local')
    copy = open_private_stores(recovered, DEPLOYMENT)
    try:
        assert resolve_secret_ref(ref, sealed_store=copy.oidc, deployment_id=DEPLOYMENT) == 'recovery-oidc-secret'
    finally:
        copy.close()
    with pytest.raises(PrivateStoreError, match='^private_store_foreign$'):
        open_private_stores(tmp_path, uid(999))
    flows = tmp_path / 'oidc' / 'frames.flows'
    held = tmp_path / 'oidc' / 'retained-flows'
    flows.rename(held)
    with pytest.raises(PrivateStoreError, match='^private_store_missing$'):
        open_private_stores(tmp_path, DEPLOYMENT)
    assert not flows.exists() and held.is_dir()
    held.rename(flows)
    manifest = tmp_path / 'local' / 'manifest.json'
    original = manifest.read_bytes()
    manifest.write_text('{}')
    with pytest.raises(PrivateStoreError, match='^private_store_foreign$'):
        open_private_stores(tmp_path, DEPLOYMENT)
    assert manifest.read_text() == '{}'
    manifest.write_bytes(original)
    missing = tmp_path / 'missing'
    missing.mkdir()
    with pytest.raises(PrivateStoreError, match='^private_store_missing$'):
        open_private_stores(missing, DEPLOYMENT)
    assert list(missing.iterdir()) == []


@pytest.mark.asyncio
async def test_store_human_adapter_owns_private_work_and_uses_separate_stores(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from live_mem.core.auth_private_stores import create_private_stores, StoreHumanAdmission
    stores = create_private_stores(tmp_path, DEPLOYMENT)
    human = StoreHumanAdmission(SimpleNamespace(), stores, None)
    try:
        assert human.store is stores.local and human.flows is stores.flows
        assert human.store.store_id != human.flows.store_id
        from threading import Event
        gate, release = asyncio.Event(), Event()
        def work():
            loop.call_soon_threadsafe(gate.set)
            if not release.wait(2):
                raise TimeoutError
            return 'finished'
        loop = asyncio.get_running_loop()
        operation = asyncio.create_task(human.private_call(work))
        await asyncio.wait_for(gate.wait(), 2)
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await operation
        assert len(human.tasks) == 1
        release.set()
        await asyncio.gather(*tuple(human.tasks))
    finally:
        human.close()


def test_installer_seals_oidc_secret_once_and_rejects_changed_value(tmp_path, monkeypatch, capsys):
    from live_mem.auth_install_cli import install, main
    from hivemind_authority.schema import open_sqlite
    from hivemind_authority.sqlite import SQLiteAuthority
    path = tmp_path / 'authority.sqlite'
    install(path, 'owner@example.org', SQLiteAuthority, internal_secret='synthetic-internal')
    config = write(tmp_path, STATIC_TOML, DISCOVERY_TOML, sealed=False)
    monkeypatch.setenv('PRIVATE_OIDC_VALUE', 'synthetic-sealed-secret')
    monkeypatch.setenv('OTHER_OIDC_VALUE', 'synthetic-env-secret')
    args = ['oidc', 'provision', '--store-path', str(path), '--connections-file', str(config),
            '--secret-env', STATIC + '=PRIVATE_OIDC_VALUE', '--allowed-domain', STATIC + '=example.org',
            '--secret-ref', DISCOVERY + '=env:OTHER_OIDC_VALUE', '--allowed-domain', DISCOVERY + '=example.org']
    assert main(args) == 0
    first = capsys.readouterr().out
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        version = store.store_version
        row = dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,))))
        assert row['secret_ref'].startswith('sealed:')
    finally:
        store.close()
    assert main(args) == 0
    repeated = capsys.readouterr().out
    monkeypatch.setenv('PRIVATE_OIDC_VALUE', 'another-synthetic-secret')
    assert main(args) == 1
    refused = capsys.readouterr().out
    assert 'oidc_connection_exists' in refused
    assert all(value not in first + repeated + refused for value in
               ('PRIVATE_OIDC_VALUE', 'synthetic-sealed-secret', 'another-synthetic-secret'))
    assert all(b'synthetic-sealed-secret' not in file.read_bytes()
               for file in (tmp_path / 'oidc').rglob('*') if file.is_file())
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        assert store.store_version == version
        assert dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,)))) == row
    finally:
        store.close()
    for kind in ('oidc', 'local'):
        (tmp_path / kind).rename(tmp_path / ('lost-' + kind))
    assert main(['private-stores', 'reinit', '--store-path', str(path), '--acknowledge-loss']) == 0
    capsys.readouterr()
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        disabled = dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,))))
        assert disabled == row | {'status': 'disabled'}
        env_row = store.read(None, lambda q: q.get('oidc_connections', (DISCOVERY,)))
        assert env_row['status'] == 'active' and env_row['secret_ref'] == 'env:OTHER_OIDC_VALUE'
        runtime = build_oidc_runtime(store, config)
        assert STATIC not in runtime.connections and DISCOVERY in runtime.connections
        with store._session() as db:
            audit = db.execute("SELECT action,detail FROM audit_events WHERE action='private_store_reinit' ORDER BY seq DESC LIMIT 1").fetchone()
            completion = db.execute('SELECT action FROM audit_events ORDER BY seq DESC LIMIT 1').fetchone()
        assert audit[0] == 'private_store_reinit' and STATIC in audit[1] and 'secret_lost' in audit[1]
        assert completion[0] == 'private_store_reinit_complete'
    finally:
        store.close()
    mismatched = args.copy()
    mismatched[mismatched.index(STATIC + '=example.org')] = STATIC + '=other.example'
    assert main(mismatched) == 1
    assert 'oidc_connection_exists' in capsys.readouterr().out
    assert main(args) == 0
    capsys.readouterr()
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        recovered = dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,))))
        assert recovered['status'] == 'active' and recovered['secret_ref'] != row['secret_ref']
        from live_mem.core.auth_private_stores import open_private_stores
        private = open_private_stores(tmp_path, store.deployment_id)
        try:
            runtime = build_oidc_runtime(store, config, sealed_store=private.oidc)
            assert runtime.secrets[STATIC].authentication_secret == 'another-synthetic-secret'
        finally:
            private.close()
        assert store.verify_audit()
    finally:
        store.close()


def test_installer_preflights_all_oidc_connections_before_any_row(tmp_path, capsys):
    from live_mem.auth_install_cli import install, main
    from hivemind_authority.schema import open_sqlite
    from hivemind_authority.sqlite import SQLiteAuthority
    path = tmp_path / 'authority.sqlite'
    install(path, 'owner@example.org', SQLiteAuthority, internal_secret='synthetic-internal')
    config = write(tmp_path, STATIC_TOML, DISCOVERY_TOML.replace('revision = 3', 'revision = -1'), sealed=False)
    args = ['oidc', 'provision', '--store-path', str(path), '--connections-file', str(config),
            '--secret-ref', STATIC + '=env:ONE', '--secret-ref', DISCOVERY + '=env:TWO',
            '--allowed-domain', STATIC + '=example.org', '--allowed-domain', DISCOVERY + '=example.org']
    assert main(args) == 1
    assert 'oidc_config_invalid' in capsys.readouterr().out
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        assert store.store_version == 1
        assert store.read(None, lambda q: q.scan('oidc_connections')) == ()
    finally:
        store.close()

@pytest.mark.asyncio
@pytest.mark.parametrize(('initial_state', 'assignment'), [('fresh', 'user'), ('imported', 'user'), ('fresh', 'domain')])
async def test_fresh_install_oidc_first_login_through_real_runtime(tmp_path, monkeypatch, capsys, initial_state, assignment):
    """Install or import, then verify signed OIDC admission through the real runtime."""
    import asyncio
    import json
    from contextlib import asynccontextmanager
    from datetime import datetime, timezone
    from hashlib import sha256
    from types import SimpleNamespace
    from urllib.parse import parse_qs, urlsplit
    import httpx
    from joserfc import jwk, jwt
    from hivemind_authority.schema import open_sqlite
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.auth.browser import BrowserRouter
    from live_mem.auth.human import HumanRouter
    from live_mem.auth_install_cli import install, main
    from live_mem.config import Settings
    from live_mem.core import auth_oidc_flows, auth_runtime, hivemind, locks, reservation_guard
    from live_mem.core.auth_runtime import AuthRuntime, make_authority_context

    path = tmp_path / 'authority.sqlite'
    class Storage:
        def __init__(self): self.objects = {}
        async def list_objects(self, prefix): return [{'Key': key} for key in self.objects if key.startswith(prefix)]
        async def get(self, key): return self.objects.get(key)
        async def get_json(self, key):
            body = self.objects.get(key)
            return None if body is None else json.loads(body)
        async def put_create_once(self, key, content, **kwargs):
            if key in self.objects: return False
            self.objects[key] = content
            return True
        async def exists(self, key): return key in self.objects
        async def close_exact_io(self): pass
        async def close_legacy_io(self): pass
        async def list_exact_objects(self, prefix, *, max_objects):
            return [SimpleNamespace(key=key) for key in sorted(self.objects) if key.startswith(prefix)]
        async def list_exact_page(self, prefix, *, start_after, max_keys):
            rows = [SimpleNamespace(key=k) for k in sorted(self.objects) if k.startswith(prefix) and k > start_after]
            return rows[:max_keys], len(rows) > max_keys
        async def read_exact_bytes(self, key, *, max_bytes): return self.objects.get(key)
        def begin_conditional_put(self, key, content, *, max_bytes, content_type, if_none_match):
            async def wait_local():
                if key in self.objects: raise RuntimeError('exact_io_condition_failed')
                self.objects[key] = content
            return SimpleNamespace(wait_local=wait_local)
    storage = Storage()
    if initial_state == 'fresh':
        installed = install(path, 'owner@example.org', SQLiteAuthority, internal_secret='internal-test')
    else:
        from live_mem.upgrade_cli import import_v2_command
        from live_mem.core import storage as storage_module, embedded_secret
        from live_mem.core.storage_probe import StorageProbe, ProbeResult
        from tests.test_authority_import_v2 import qualified_import_storage, source, token
        secret, bearer = 'internal-test', 'legacy-bearer-for-oidc-test'
        legacy_hash = 'sha256:' + sha256(bearer.encode()).hexdigest()
        storage.objects['_system/tokens.json'] = source([
            token(hash=legacy_hash, email='owner@example.org', space_ids=[]),
            token(hash='sha256:' + sha256(secret.encode()).hexdigest(), email='', name='internal', space_ids=[]),
        ])
        qualified_import_storage(storage)
        async def qualified(self): return ProbeResult(True, None, '_system/storage-probes/test/')
        args = SimpleNamespace(report=str(tmp_path / 'report.json'), store_path=str(path), confirm_stopped=True,
                               resume=False, dry_run=True, instance_id=None)
        with monkeypatch.context() as patch:
            patch.setattr(StorageProbe, 'establish', qualified)
            patch.setattr(storage_module, 'get_storage', lambda: storage)
            patch.setattr(embedded_secret, 'resolve_embedded_token', lambda settings, *, generate: secret)
            patch.setattr('live_mem.config.get_settings', lambda: SimpleNamespace(hivemind_auth='on'))
            assert (await import_v2_command(args))['status'] == 'dry-run'
            args.dry_run = False
            assert (await import_v2_command(args))['status'] == 'imported'
        imported = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
        user = imported.read(None, lambda q: q.scan('users'))[0]
        assert user['email'] == 'owner@example.org' and user['status'] == 'pending'
        installed = dict(owner_id=user['user_id'], tenant_id=imported.read(None, lambda q: q.default_tenant_id))
        imported.close()
    owner_id = installed['owner_id']
    # #3702: the same first link through the runtime, assigned by the rule
    # for the owner's address domain instead of a per-account entry.
    assignment = (f'[pending_user_connections]\n"{owner_id}" = "{DISCOVERY}"\n' if assignment == 'user'
                  else f'[pending_domain_connections]\n"example.org" = "{DISCOVERY}"\n')
    configuration = write(tmp_path, assignment, DISCOVERY_TOML.replace('https://memory.example/auth/oidc/callback',
                                                                       'https://memory.example/callback'), sealed=False)
    assert main(['oidc', 'provision', '--store-path', str(path), '--connections-file', str(configuration),
                 '--secret-ref', DISCOVERY + '=env:TEST_OIDC_SECRET',
                 '--allowed-domain', DISCOVERY + '=example.org']) == 0
    capsys.readouterr()
    monkeypatch.setenv('TEST_OIDC_SECRET', 'test-provider-secret')
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    class Jobs:
        def start(self): pass
        async def stop(self): pass
        async def close(self): pass
    @asynccontextmanager
    async def lifecycle(_): yield
    async def allowed(*args): pass
    async def mesh_status(*args): return 'not_a_space'
    monkeypatch.setattr(locks, 'get_lock_manager', lambda: SimpleNamespace(space_lifecycle=lifecycle))
    monkeypatch.setattr(reservation_guard, 'assert_direct_local_allowed', allowed)
    monkeypatch.setattr(reservation_guard, 'assert_space_not_reserved', allowed)
    monkeypatch.setattr(hivemind, 'hive_status_label', mesh_status)
    key = jwk.RSAKey.generate_key(2048, parameters={'kid': 'key1'})
    class Verifier:
        def __init__(self, connection, *args, **kwargs):
            self.connection = connection
            self.client = self
            if not kwargs.get('discovery_only'):
                assert args[:2] == ('test-provider-secret', None)
        async def endpoints(self):
            return {'authorization_endpoint': 'https://id.example/authorize',
                    'authorization_response_iss_parameter_supported': False}
        def create_authorization_url(self, endpoint, **kwargs):
            return ('https://id.example/authorize?state=' + kwargs['state'], kwargs['state'])
        async def exchange(self, endpoints, code, nonce, verifier, at):
            assert code == 'one-time-code'
            timestamp = at()
            claims = dict(iss=self.connection.issuer, sub='first-owner', aud=self.connection.client.client_id,
                          iat=timestamp, exp=timestamp + 300, auth_time=timestamp, nonce=nonce,
                          email='owner@example.org', email_verified=True, hd='example.org')
            proof = dict(connection_sha256=sha256(encoded(asdict(self.connection))).hexdigest(),
                         id_token=jwt.encode({'alg': 'RS256', 'kid': 'key1'}, claims, key),
                         access_token=None, jwks={'keys': [key.as_dict(private=False)]},
                         userinfo=None, nonce=nonce, at=timestamp)
            return encoded(proof)
        async def close(self): pass
    from live_mem.core.auth_oidc_secrets import encoded
    monkeypatch.setattr(auth_oidc_flows, 'OidcVerifier', Verifier)
    now = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    settings = Settings.model_construct(authority_store_path=str(path), auth_oidc_connections_file=str(configuration))
    runtime = AuthRuntime(settings, storage, None, lambda: now, authority=store)
    context = make_authority_context(store, runtime.storage, image_digest='sha256:' + 'a' * 64,
                                     storage_mode='sqlite', jobs_factory=lambda *a, **kw: Jobs())
    await runtime.start(authority_context=context)
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=BrowserRouter(HumanRouter(None))),
                                     base_url='https://memory.example') as client:
            started = await client.post('/api/auth17/browser/login', json={'connection_id': DISCOVERY},
                                        headers={'origin': 'https://memory.example'})
            assert started.status_code == 200, started.text
            state = parse_qs(urlsplit(started.json()['redirect']).query)['state'][0]
            callback = await client.get('/callback', params={'state': state, 'code': 'one-time-code'})
            assert callback.status_code == 303, callback.text
            assert client.cookies.get('__Host-hivemind_session')
            assert (await client.get('/callback', params={'state': state, 'code': 'one-time-code'})).status_code == 403
        await asyncio.gather(*tuple(runtime.native.human.tasks))
        binding = store.read(None, lambda q: q.get('oidc_bindings', (DISCOVERY, 'first-owner')))
        assert binding['user_id'] == installed['owner_id'] and binding['status'] == 'active'
        assert store.read(None, lambda q: q.get('users', (installed['owner_id'],)))['status'] == 'active'
        if initial_state == 'imported':
            from live_mem.core.auth_policy import store_admit
            assert store.read(None, lambda q: store_admit(q, 'credential', legacy_hash, now)).kind == 'agent'
        personal = next(row for row in store.read(installed['tenant_id'], lambda q: q.scan('spaces'))
                        if row['owner_user_id'] == installed['owner_id'])
        assert personal['status'] == 'active' and personal['space_id'] + '/_meta.json' in runtime.storage.objects
    finally:
        await runtime.close()


@pytest.fixture
def rotation_install(tmp_path, monkeypatch, capsys, caplog):
    """Reuse the install/provision harness for the missing rotation lifecycle."""
    import json
    from live_mem.auth_install_cli import install, main
    from hivemind_authority.schema import open_sqlite
    from hivemind_authority.sqlite import SQLiteAuthority
    path = tmp_path / 'authority.sqlite'
    installed = install(path, 'owner@example.org', SQLiteAuthority, internal_secret='synthetic-internal')
    config = write(tmp_path, STATIC_TOML, sealed=False)
    monkeypatch.setenv('PRIVATE_OIDC_VALUE', 'synthetic-original')
    assert main(['oidc', 'provision', '--store-path', str(path), '--connections-file', str(config),
                 '--secret-env', STATIC + '=PRIVATE_OIDC_VALUE', '--allowed-domain', STATIC + '=example.org']) == 0
    capsys.readouterr()
    def open_store():
        return open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    def invoke(value='synthetic-replacement', connection=STATIC, extra=()):
        monkeypatch.setenv('PRIVATE_OIDC_VALUE', value)
        status = main(['oidc', 'rotate-secret', '--store-path', str(path),
                       '--secret-env', connection + '=PRIVATE_OIDC_VALUE', *extra])
        output = capsys.readouterr()
        assert 'PRIVATE_OIDC_VALUE' not in output.out + output.err
        assert value not in output.out + output.err if value else True
        assert 'PRIVATE_OIDC_VALUE' not in caplog.text
        assert value not in caplog.text if value else True
        return status, json.loads(output.out)
    return path, config, installed, open_store, invoke


@pytest.mark.parametrize('status,purpose', [('active', 'oidc_client_secret'),
    ('disabled', 'oidc_client_secret'), ('active', 'oidc_client_private_key')])
def test_installer_rotates_sealed_client_without_changing_identity(rotation_install, tmp_path, status, purpose):
    import json
    from live_mem.core.auth_private_stores import open_private_stores
    from live_mem.core.auth_oidc_secrets import parse_secret_ref
    path, config, installed, opening, invoke = rotation_install
    store = opening()
    private = open_private_stores(tmp_path, store.deployment_id)
    try:
        old = dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,))))
        old_ref = parse_secret_ref(old['secret_ref'], purpose)
        if purpose == 'oidc_client_private_key':
            # Private-key clients use the same sealed version mechanics. Keep
            # this test about opaque key custody, not key parsing/verification.
            original = parse_secret_ref(old['secret_ref'], 'oidc_client_secret')
            private.oidc.retire(original, original.secret_version_id)
            seal_oidc_secret(private.oidc, old['secret_ref'], 'synthetic-original', purpose=purpose,
                             deployment_id=store.deployment_id, operation_id=uid(950))
        def bind(tx):
            tx.put('oidc_connections', old | {'status': status})
            user = tx.get('users', (installed['owner_id'],))
            tx.put('users', dict(user) | {'status': 'active'})
            tx.put('oidc_bindings', dict(connection_id=STATIC, subject='existing-subject',
                user_id=installed['owner_id'], status='active', linked_at=AT))
        transact(store, bind, 90)
        old['status'] = status
        before_binding = dict(store.read(None, lambda q: q.get('oidc_bindings', (STATIC, 'existing-subject'))))
        version = store.store_version
        local_before = store.read(None, lambda q: tuple(dict(r) for r in q.scan('local_challenges')))
    finally:
        private.close()
        store.close()
    assert invoke() == (0, {'status': 'ok', 'rotated': 1})
    assert invoke() == (0, {'status': 'ok', 'rotated': 0})
    store = opening()
    private = open_private_stores(tmp_path, store.deployment_id)
    try:
        current = dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,))))
        assert current['secret_ref'] != old['secret_ref']
        assert current | {'secret_ref': old['secret_ref']} == old
        assert parse_secret_ref(current['secret_ref'], purpose).secret_id == old_ref.secret_id
        assert resolve_secret_ref(current['secret_ref'], purpose=purpose, sealed_store=private.oidc,
                                  deployment_id=store.deployment_id) == 'synthetic-replacement'
        with pytest.raises(OidcConfigurationRefusal, match='^oidc_secret_unresolvable$'):
            resolve_secret_ref(old['secret_ref'], purpose=purpose, sealed_store=private.oidc, deployment_id=store.deployment_id)
        assert not private.oidc.exists(old_ref)
        assert store.store_version == version + 1
        assert dict(store.read(None, lambda q: q.get('oidc_bindings', (STATIC, 'existing-subject')))) == before_binding
        assert store.read(None, lambda q: tuple(dict(r) for r in q.scan('local_challenges'))) == local_before
        with store._session() as db:
            events = db.execute("SELECT * FROM audit_events WHERE action='oidc_secret_rotate'").fetchall()
        assert len(events) == 1
        detail = json.loads(events[0]['detail'])
        assert events[0]['target_id'] == STATIC
        assert detail == dict(from_version=old['secret_ref'], to_version=current['secret_ref'], reason=purpose)
        assert 'synthetic-' not in str(dict(events[0])) and 'PRIVATE_OIDC_VALUE' not in str(dict(events[0]))
        assert not list((tmp_path / 'oidc').glob('rotation-*.json'))
        if purpose == 'oidc_client_secret':
            runtime = build_oidc_runtime(store, config, sealed_store=private.oidc)
            assert (STATIC in runtime.connections) == (status == 'active')
            if status == 'active':
                assert runtime.secrets[STATIC].authentication_secret == 'synthetic-replacement'
        assert store.verify_audit()
        if status == 'active' and purpose == 'oidc_client_secret':
            from datetime import datetime, timedelta, timezone
            from hashlib import sha256
            from live_mem.core.auth_oidc_flows import store_begin_oidc_challenge, store_oidc_bound_signin
            now = datetime.now(timezone.utc)
            instant = now.isoformat(timespec='microseconds').replace('+00:00', 'Z')
            expiry = (now + timedelta(minutes=5)).isoformat(timespec='microseconds').replace('+00:00', 'Z')
            document = dict(state='state', browser='browser', nonce='nonce', verifier='verifier',
                login_context=dict(version=4, profile='standard', session_seconds=3600,
                                   absolute_seconds=7200, confirmation_parent=None),
                connection=dict(issuer=old['issuer'], oidc_connection_id=STATIC,
                    client=dict(client_id=old['client_id'], redirect_uri='https://memory.example/callback')))
            content = json.dumps(document).encode()
            store_begin_oidc_challenge(store, instant, uid(930), uid(931), STATIC, 'state', 'browser', 'nonce',
                'verifier', 'secret-ref', sha256(content).hexdigest(), old['issuer'],
                'https://memory.example/callback', expiry, sealed_content=content)
            claims = dict(issuer=old['issuer'], subject='existing-subject', email='owner@example.org',
                          email_verified=True, confirmed_at=int(now.timestamp()))
            signed_in = store_oidc_bound_signin(store, instant, uid(932), 'state', 'browser', 'nonce', 'verifier',
                'https://memory.example/callback', claims, 3600, absolute_seconds=7200,
                sealed_content=content, configured_profile='standard', clock=lambda: instant)
            assert signed_in['user_id'] == installed['owner_id']
            assert store.verify_audit()
    finally:
        private.close()
        store.close()
    # A later, different value is a second rotation, not a permanent replay key.
    assert invoke('synthetic-third') == (0, {'status': 'ok', 'rotated': 1})


@pytest.mark.parametrize('point', ['before_seal', 'pending_frame', 'published_pending',
                                 'before_commit', 'during_commit', 'after_commit', 'after_retire'])
def test_installer_rotation_replays_interrupted_transition(rotation_install, tmp_path, monkeypatch, point):
    from live_mem.core.auth_private_stores import open_private_stores
    from live_mem.core.auth_oidc_secrets import PrivateOidcStore
    from hivemind_authority.sqlite import SQLiteAuthority
    path, config, installed, opening, invoke = rotation_install
    original_transact = SQLiteAuthority.transact
    original_publish, original_retire = PrivateOidcStore.publish, PrivateOidcStore.retire
    def crash():
        raise OSError('synthetic-interruption')
    with monkeypatch.context() as patch:
        if point in ('before_commit', 'during_commit', 'after_commit'):
            def interrupt(self, scope, version, audit, command):
                if audit.action != 'oidc_secret_rotate':
                    return original_transact(self, scope, version, audit, command)
                if point == 'before_commit':
                    crash()
                if point == 'during_commit':
                    def rollback(tx):
                        command(tx)
                        crash()
                    return original_transact(self, scope, version, audit, rollback)
                original_transact(self, scope, version, audit, command)
                crash()
            patch.setattr(SQLiteAuthority, 'transact', interrupt)
        elif point == 'before_seal':
            patch.setattr(PrivateOidcStore, 'publish', lambda *args: crash())
        elif point == 'after_retire':
            def retire(*args):
                original_retire(*args)
                crash()
            patch.setattr(PrivateOidcStore, 'retire', retire)
        elif point == 'published_pending':
            original_unlink = os.unlink
            def unlink(name, *args, **kwargs):
                if str(name).endswith('.pending'):
                    crash()
                return original_unlink(name, *args, **kwargs)
            patch.setattr(os, 'unlink', unlink)
        else:
            original_link = os.link
            def link(src, dst, *args, **kwargs):
                if str(dst).endswith('.sealed'):
                    crash()
                return original_link(src, dst, *args, **kwargs)
            patch.setattr(os, 'link', link)
        assert invoke()[0] == 1
    store = opening()
    private = open_private_stores(tmp_path, store.deployment_id)
    try:
        runtime = build_oidc_runtime(store, config, sealed_store=private.oidc)
        assert runtime.secrets[STATIC].authentication_secret == (
            'synthetic-replacement' if point in ('after_commit', 'after_retire') else 'synthetic-original')
        assert store.verify_audit()
    finally:
        private.close()
        store.close()
    assert invoke()[0] == 0
    assert invoke() == (0, {'status': 'ok', 'rotated': 0})
    store = opening()
    private = open_private_stores(tmp_path, store.deployment_id)
    try:
        assert build_oidc_runtime(store, config, sealed_store=private.oidc).secrets[STATIC].authentication_secret == 'synthetic-replacement'
        with store._session() as db:
            assert db.execute("SELECT count(*) FROM audit_events WHERE action='oidc_secret_rotate'").fetchone()[0] == 1
        assert len(list(private.oidc.directory.glob('*.sealed'))) == 1
        assert not list(private.oidc.directory.glob('*.pending'))
        assert not list((tmp_path / 'oidc').glob('rotation-*.json'))
        assert store.verify_audit()
    finally:
        private.close()
        store.close()


@pytest.mark.parametrize('case,code', [
    ('unknown', 'oidc_rotation_unknown_connection'), ('env', 'oidc_rotation_not_sealed'),
    ('none', 'oidc_rotation_not_sealed'), ('foreign_ref', 'oidc_rotation_foreign_store'),
    ('foreign_deployment', 'oidc_rotation_foreign_store'), ('empty', 'oidc_rotation_value'),
    ('oversized', 'oidc_rotation_value'), ('locked', 'oidc_rotation_private_store'),
    ('argv', 'oidc_rotation_input'), ('corrupt_intent', 'oidc_rotation_conflict'),
    ('shared', 'oidc_rotation_shared_secret'),
])
def test_installer_rotation_refusals_are_fixed_and_redacted(rotation_install, tmp_path, case, code):
    import json
    from live_mem.core.auth_private_stores import open_private_stores
    path, config, installed, opening, invoke = rotation_install
    store = opening()
    held = None
    try:
        if case in ('env', 'none', 'foreign_ref'):
            before = dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,))))
            text = 'env:PRIVATE_OIDC_VALUE' if case == 'env' else 'none' if case == 'none' else f'sealed:{uid(999)}/{SECRET}/{VERSION}'
            transact(store, lambda tx: tx.put('oidc_connections', before | {'secret_ref': text}), 91)
        elif case == 'foreign_deployment':
            manifest = tmp_path / 'oidc' / 'manifest.json'
            value = json.loads(manifest.read_bytes()) | {'deployment_id': uid(999)}
            manifest.write_text(json.dumps(value))
        elif case == 'locked':
            held = open_private_stores(tmp_path, store.deployment_id)
        elif case == 'corrupt_intent':
            intent = tmp_path / 'oidc' / ('rotation-' + STATIC + '.json')
            intent.write_text('{}')
            intent.chmod(0o600)
        elif case == 'shared':
            before = dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,))))
            transact(store, lambda tx: tx.put('oidc_connections', before | {
                'connection_id': DISCOVERY, 'client_id': 'another-client'}), 92)
        version = store.store_version
        before = dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,))))
        frames = {p.name: p.read_bytes() for p in (tmp_path / 'oidc' / 'frames').iterdir()}
        value = '' if case == 'empty' else 'x' * (1024 * 1024 + 1) if case == 'oversized' else 'synthetic-replacement'
        assert invoke(value, uid(999) if case == 'unknown' else STATIC,
                      ['--PRIVATE_OIDC_VALUE=synthetic-replacement'] if case == 'argv' else []) == (1, {'refused': code})
        assert store.store_version == version
        assert dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,)))) == before
        assert {p.name: p.read_bytes() for p in (tmp_path / 'oidc' / 'frames').iterdir()} == frames
        assert store.verify_audit()
    finally:
        if held is not None:
            held.close()
        store.close()


@pytest.mark.parametrize('tamper', ['no_audit', 'wrong_audit', 'other_row', 'candidate_referenced', 'audit_present'])
def test_rotation_recovery_requires_exact_committed_evidence(rotation_install, tmp_path, monkeypatch, tamper):
    import json
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.core.auth_oidc_secrets import parse_secret_ref
    from live_mem.core.auth_private_stores import open_private_stores
    path, config, installed, opening, invoke = rotation_install
    original = SQLiteAuthority.transact
    with monkeypatch.context() as patch:
        def interrupt(self, scope, version, audit, command):
            if audit.action == 'oidc_secret_rotate':
                raise OSError('before-commit')
            return original(self, scope, version, audit, command)
        patch.setattr(SQLiteAuthority, 'transact', interrupt)
        assert invoke()[0] == 1
    intent_path = tmp_path / 'oidc' / ('rotation-' + STATIC + '.json')
    intent = json.loads(intent_path.read_bytes())
    store = opening()
    try:
        old = dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,))))
        new = parse_secret_ref(intent['new'], intent['purpose'])
        def change(tx):
            if tamper not in ('candidate_referenced', 'audit_present'):
                tx.put('oidc_connections', old | {'secret_ref': intent['new']})
            if tamper == 'other_row':
                tx.put('oidc_connections', old | {'connection_id': DISCOVERY, 'client_id': 'other'})
            elif tamper == 'candidate_referenced':
                tx.put('oidc_connections', old | {'connection_id': DISCOVERY, 'client_id': 'other',
                                                'secret_ref': intent['new']})
        audit = Audit(uid(940) if tamper in ('no_audit', 'candidate_referenced') else new.secret_version_id, AT,
                      'system', store.deployment_id, 'system', store.deployment_id,
                      'oidc_secret_rotate' if tamper == 'other_row' else 'seed',
                      'oidc_connection', STATIC, 'success',
                      json.dumps(dict(from_version=intent['old'], to_version=intent['new'], reason=intent['purpose']),
                                 sort_keys=True, separators=(',', ':')))
        store.transact(None, store.store_version, audit, change)
        version = store.store_version
    finally:
        store.close()
    assert invoke('synthetic-different' if tamper in ('candidate_referenced', 'audit_present') else 'synthetic-replacement')[0] == 1
    assert intent_path.exists()
    store = opening()
    private = open_private_stores(tmp_path, store.deployment_id)
    try:
        assert resolve_secret_ref(intent['old'], sealed_store=private.oidc, deployment_id=store.deployment_id) == 'synthetic-original'
        assert resolve_secret_ref(intent['new'], sealed_store=private.oidc, deployment_id=store.deployment_id) == 'synthetic-replacement'
        assert store.store_version == version
        assert store.verify_audit()
    finally:
        private.close()
        store.close()


@pytest.mark.parametrize('status', ['active', 'disabled'])
def test_provision_recognizes_rotated_versions_without_enabling_disabled(rotation_install, tmp_path, monkeypatch, capsys, status):
    from live_mem.auth_install_cli import main
    path, config, installed, opening, invoke = rotation_install
    if status == 'disabled':
        store = opening()
        try:
            existing = dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,))))
            transact(store, lambda tx: tx.put('oidc_connections', existing | {'status': 'disabled'}), 96)
        finally:
            store.close()
    assert invoke()[0] == 0
    store = opening()
    try:
        before = dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,))))
        version = store.store_version
    finally:
        store.close()
    args = ['oidc', 'provision', '--store-path', str(path), '--connections-file', str(config),
            '--secret-env', STATIC + '=PRIVATE_OIDC_VALUE', '--allowed-domain', STATIC + '=example.org']
    assert main(args) == (0 if status == 'active' else 1)
    output = capsys.readouterr().out
    assert ('"created": 0' in output) if status == 'active' else ('oidc_connection_exists' in output)
    if status == 'active':
        config = write(tmp_path, STATIC_TOML, DISCOVERY_TOML, sealed=False)
        monkeypatch.setenv('SECOND_OIDC_VALUE', 'synthetic-second')
        assert main(args + ['--secret-env', DISCOVERY + '=SECOND_OIDC_VALUE',
                            '--allowed-domain', DISCOVERY + '=example.org']) == 0
        assert '"created": 1' in capsys.readouterr().out
    store = opening()
    try:
        assert dict(store.read(None, lambda q: q.get('oidc_connections', (STATIC,)))) == before
        assert store.store_version == version + (1 if status == 'active' else 0)
        assert len(list((tmp_path / 'oidc' / 'frames').glob('*.sealed'))) == (2 if status == 'active' else 1)
        assert store.verify_audit()
    finally:
        store.close()


@pytest.mark.parametrize('point', ['none', 'pending_candidate', 'after_discard_retire', 'after_discard_unlink'])
def test_rotation_can_replace_lost_uncommitted_candidate(rotation_install, tmp_path, monkeypatch, point):
    import json
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.core.auth_oidc_secrets import PrivateOidcStore
    from live_mem.core.auth_private_stores import open_private_stores
    path, config, installed, opening, invoke = rotation_install
    original = SQLiteAuthority.transact
    with monkeypatch.context() as patch:
        def interrupt(self, scope, version, audit, command):
            if audit.action == 'oidc_secret_rotate':
                raise OSError('before-commit')
            return original(self, scope, version, audit, command)
        if point == 'pending_candidate':
            original_link = os.link
            def link(src, dst, *args, **kwargs):
                if str(dst).endswith('.sealed'):
                    raise OSError('before-sealed-link')
                return original_link(src, dst, *args, **kwargs)
            patch.setattr(os, 'link', link)
        else:
            patch.setattr(SQLiteAuthority, 'transact', interrupt)
        assert invoke()[0] == 1
    intent_path = tmp_path / 'oidc' / ('rotation-' + STATIC + '.json')
    abandoned = json.loads(intent_path.read_bytes())
    with monkeypatch.context() as patch:
        if point == 'after_discard_retire':
            original_retire = PrivateOidcStore.retire_exact
            def retire(*args):
                original_retire(*args)
                raise OSError('after-discard-retire')
            patch.setattr(PrivateOidcStore, 'retire_exact', retire)
        elif point == 'after_discard_unlink':
            original_unlink = os.unlink
            def unlink(name, *args, **kwargs):
                result = original_unlink(name, *args, **kwargs)
                if name == intent_path.name:
                    raise OSError('after-discard-unlink')
                return result
            patch.setattr(os, 'unlink', unlink)
        result = invoke('synthetic-recovered')
        if point in ('none', 'pending_candidate'):
            assert result == (0, {'status': 'ok', 'rotated': 1})
        else:
            assert result[0] == 1
    if point in ('after_discard_retire', 'after_discard_unlink'):
        store = opening()
        private = open_private_stores(tmp_path, store.deployment_id)
        try:
            assert build_oidc_runtime(store, config, sealed_store=private.oidc).secrets[STATIC].authentication_secret == 'synthetic-original'
            assert store.verify_audit()
        finally:
            private.close()
            store.close()
    assert invoke('synthetic-recovered')[0] == 0
    store = opening()
    private = open_private_stores(tmp_path, store.deployment_id)
    try:
        assert build_oidc_runtime(store, config, sealed_store=private.oidc).secrets[STATIC].authentication_secret == 'synthetic-recovered'
        with pytest.raises(OidcConfigurationRefusal, match='^oidc_secret_unresolvable$'):
            resolve_secret_ref(abandoned['new'], sealed_store=private.oidc, deployment_id=store.deployment_id)
        assert len(list(private.oidc.directory.glob('*.sealed'))) == 1
        assert not intent_path.exists()
        with store._session() as db:
            assert db.execute("SELECT count(*) FROM audit_events WHERE action='oidc_secret_rotate'").fetchone()[0] == 1
        assert store.verify_audit()
    finally:
        private.close()
        store.close()


def test_entra_guide_connection_is_the_one_the_parser_accepts():
    """The Microsoft Entra ID guide's own example goes through the configuration parser: it reads the
    address proof from `xms_edov`, admits one tenant only and requests no directory permission."""
    import re
    import tomllib
    from pathlib import Path
    from hivemind_identity.directory_values import ClaimSelector, DiscoveryEndpoints, VerifiedEmailAttestation
    from live_mem.core.auth_oidc_secrets import _configured
    page = (Path(__file__).resolve().parents[1] / 'docs/product/install/entra.md').read_text(encoding='utf-8')
    examples = re.findall(r'```toml\n(.*?)```', page, re.S)
    assert len(examples) == 1
    tenant, connection_id = str(UUID(int=(4 << 76) | (2 << 62) | 70)), str(UUID(int=(4 << 76) | (2 << 62) | 71))
    text = examples[0]
    for placeholder, value in (('<tenant-id>', tenant), ('<client-id>', 'entra-client'), ('<connection-id>', connection_id)):
        assert placeholder in text
        text = text.replace(placeholder, value)
    assert '<' not in text
    document = tomllib.loads(text)
    assert set(document) == {'version', 'connections'} and document['version'] == 1
    issuer = f'https://login.microsoftonline.com/{tenant}/v2.0'
    row = dict(status='active', secret_ref='env:ENTRA_OIDC_SECRET', issuer=issuer, client_id='entra-client')
    connection, _, symmetric = _configured(connection_id, document['connections'][connection_id], row)
    assert symmetric is None
    assert connection.endpoint_source == DiscoveryEndpoints('discovery', issuer + '/.well-known/openid-configuration')
    assert connection.client.scopes == ('openid', 'email', 'profile')
    assert connection.claims.email == ClaimSelector('id_token', '/email')
    assert connection.claims.email_attestation == VerifiedEmailAttestation(
        'verified_claim', ClaimSelector('id_token', '/xms_edov'), 'boolean_true')
    assert [(r.selector, r.permitted_values) for r in connection.claims.required_claims] == [
        (ClaimSelector('id_token', '/tid'), (tenant,))]
    assert connection.network_policy.allowed_origins == (
        'https://login.microsoftonline.com:443', 'https://graph.microsoft.com:443')
    assert connection.network_policy.redirect_limit == 0
