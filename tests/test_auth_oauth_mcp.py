"""AUTH-5a OAuth policy and client-document values (#1263, #1264).

The store OAuth flows are covered by test_auth_store_policy (#1731 removed the ledger cases).
"""

import json

import pytest


ISSUER = 'https://core.test'
CLAUDE_CODE = 'https://claude.ai/oauth/claude-code-client-metadata'
CLAUDE_CODE_DOCUMENT = json.dumps(dict(client_id=CLAUDE_CODE, client_name='Claude Code', client_uri='https://claude.ai',
    redirect_uris=['http://localhost/callback', 'http://127.0.0.1/callback'],
    grant_types=['authorization_code', 'refresh_token'], response_types=['code'],
    token_endpoint_auth_method='none'), separators=(',', ':')).encode()

CODEX = 'https://chatgpt.com/oauth/codex/client.json'
CODEX_DOCUMENT = json.dumps(dict(client_id=CODEX, client_uri='https://chatgpt.com/codex', application_type='native',
    redirect_uris=['http://127.0.0.1/callback', 'http://localhost/callback'], token_endpoint_auth_method='none',
    token_endpoint_auth_methods_supported=['none'], grant_types=['authorization_code', 'refresh_token'],
    response_types=['code'], client_name='Codex', logo_uri='https://persistent.oaistatic.com/sonic/misc/openai-logo.png'),
    separators=(',', ':')).encode()

# #2295: the hosted Claude apps' document (claude.ai, Desktop, mobile), copied on 2026-11-10.
# It declares the RFC 7523 jwt-bearer grant, which Hivemind does not issue.
CLAUDE_CONNECTOR = 'https://claude.ai/oauth/mcp-oauth-client-metadata'
CLAUDE_CONNECTOR_REDIRECT = 'https://claude.ai/api/mcp/auth_callback'
JWT_BEARER = 'urn:ietf:params:oauth:grant-type:jwt-bearer'
CLAUDE_CONNECTOR_DOCUMENT = json.dumps(dict(client_id=CLAUDE_CONNECTOR, client_name='Claude', client_uri='https://claude.ai',
    redirect_uris=[CLAUDE_CONNECTOR_REDIRECT], grant_types=['authorization_code', 'refresh_token', JWT_BEARER],
    response_types=['code'], token_endpoint_auth_method='none')).encode()

# #2299: ChatGPT's public document, fetched 2026-11-11 (Europe/Paris). The singular method
# is a legacy preference; the plural capabilities also support public PKCE with none.
CHATGPT = 'https://chatgpt.com/oauth/client.json'
CHATGPT_REDIRECT = 'https://chatgpt.com/connector_platform_oauth_redirect'
CHATGPT_DOCUMENT = json.dumps(dict(client_id=CHATGPT, client_uri='https://chatgpt.com/',
    redirect_uris=[CHATGPT_REDIRECT], token_endpoint_auth_method='private_key_jwt',
    token_endpoint_auth_methods_supported=['none', 'private_key_jwt'],
    grant_types=['authorization_code', 'refresh_token', JWT_BEARER], response_types=['code'],
    client_name='ChatGPT', logo_uri='https://persistent.oaistatic.com/sonic/misc/openai-logo.png',
    token_endpoint_auth_signing_alg='RS256', jwks_uri='https://chatgpt.com/oauth/jwks.json')).encode()


def policy(**changes):
    value = dict(version=1, issuer=ISSUER, code_lifetime_seconds=60, access_lifetime_seconds=3600,
                 family_lifetime_seconds=86400, max_active_families=8, max_active_families_per_agent=4,
                 static_clients=True, cimd_documents=[dict(client_id=CLAUDE_CODE, client_kind='native_public')])
    value.update(changes)
    return value


def test_dcr_request_preserves_only_registration_metadata():
    from live_mem.core.auth_oauth_values import dcr_registration_metadata

    base = {'redirect_uris': [CHATGPT_REDIRECT]}
    minimal = dcr_registration_metadata(json.dumps(base).encode())
    assert minimal.redirect_uris == (CHATGPT_REDIRECT,)
    assert minimal.grant_types == ('authorization_code',)
    assert minimal.response_types == ('code',)
    assert minimal.token_endpoint_auth_method is None
    assert minimal.scope is None

    extended = base | {'client_name': 'Hosted test client', 'logo_uri': 'https://client.test/logo', 'future': {'item': 2}}
    assert dcr_registration_metadata(json.dumps(extended).encode()) == minimal
    for method in ('none', 'client_secret_post'):
        request = base | {'token_endpoint_auth_method': method, 'grant_types': ['authorization_code', 'refresh_token'],
                          'scope': 'hivemind:read'}
        result = dcr_registration_metadata(json.dumps(request).encode())
        assert result.token_endpoint_auth_method == method
        assert result.grant_types == ('authorization_code', 'refresh_token')
        assert result.scope == 'hivemind:read'



def test_refused_registration_record_is_bounded_and_keeps_no_other_field():
    # #2655: what a connector sent to a refused hosted registration, for the operator. Unauthenticated input, so the
    # record merges repeats, evicts the least recently seen past 16 entries and keeps printable ASCII only.
    from live_mem.core.auth_oauth import RefusedRegistrations

    record = RefusedRegistrations()
    body = lambda **value: json.dumps(value).encode()
    record.record('invalid_redirect_uri', body(redirect_uris=['https://a.example/cb'], client_name='A\u0000\u00e9 vendor',
                                               client_secret='never'), b'Agent/1.0\r\nX-Injected: 1', 't0')
    record.record('invalid_redirect_uri', body(redirect_uris=['https://a.example/cb'], client_name='A\u0000\u00e9 vendor'),
                  b'Agent/1.0\r\nX-Injected: 1', 't1')
    first, = record.entries()
    assert first == dict(error='invalid_redirect_uri', redirect_uris=['https://a.example/cb'], hidden_redirect_uris=0,
                         client_name='A vendor', user_agent='Agent/1.0X-Injected: 1', first_seen='t0', last_seen='t1',
                         count=2)
    assert 'never' not in json.dumps(record.entries())
    long_uri = 'https://b.example/' + 'x' * 600
    record.record('invalid_client_metadata', body(redirect_uris=['https://b.example/\u00e9', long_uri, 7, 'https://ok/'] + ['https://more/'] * 3,
                                                   client_name='n' * 300), b'u' * 300, 't2')
    latest = record.entries()[0]
    assert latest['redirect_uris'] == ['https://ok/'] and latest['hidden_redirect_uris'] == 6
    assert len(latest['client_name']) == 64 and len(latest['user_agent']) == 128
    for garbage in (b'not json', b'[1]', b''):
        record.record('invalid_client_metadata', garbage, None, 't3')
    assert len(record.entries()) == 2
    for index in range(20):
        record.record('invalid_redirect_uri', body(redirect_uris=[f'https://c{index}.example/cb']), None, f'u{index}')
    entries = record.entries()
    assert len(entries) == RefusedRegistrations.CAPACITY == 16
    assert entries[0]['redirect_uris'] == ['https://c19.example/cb'] and entries[-1]['redirect_uris'] == ['https://c4.example/cb']
    record.record('invalid_redirect_uri', body(redirect_uris=['https://c4.example/cb']), None, 'v')
    assert record.entries()[0]['redirect_uris'] == ['https://c4.example/cb'] and len(record.entries()) == 16


def test_dcr_request_validates_json_and_redirects_before_policy_matching():
    from live_mem.core.auth_oauth_values import MAX_DCR_BYTES, dcr_registration_metadata

    base = {'redirect_uris': [CHATGPT_REDIRECT]}
    minimal = json.dumps(base).encode()
    largest = minimal.ljust(MAX_DCR_BYTES, b' ')
    assert dcr_registration_metadata(largest).redirect_uris == (CHATGPT_REDIRECT,)
    for body in (b'[]', minimal[:-1] + b',"redirect_uris":[]}', largest + b' '):
        with pytest.raises(ValueError, match='^invalid_client_metadata$'):
            dcr_registration_metadata(body)

    redirects = (None, [], [CHATGPT_REDIRECT, CHATGPT_REDIRECT], ['http://client.test/callback'], [False])
    for uris in redirects:
        with pytest.raises(ValueError, match='^invalid_redirect_uri$'):
            dcr_registration_metadata(json.dumps({'redirect_uris': uris}).encode())

    for invalid in ({'client_id': 'caller-selected'}, {'client_secret': 'synthetic'},
                    {'token_endpoint_auth_method': None}, {'scope': 16},
                    {'grant_types': ['authorization_code', 'authorization_code']}, {'response_types': [[]]}):
        with pytest.raises(ValueError, match='^invalid_client_metadata$'):
            dcr_registration_metadata(json.dumps(base | invalid).encode())


def test_policy_and_cimd_document_are_closed():
    from live_mem.core.auth_oauth_values import load_policy, cimd_document, CimdDocumentPolicy, rules_for, redirect_allowed
    from live_mem.core.control_errors import ControlError
    assert load_policy(json.dumps(policy()).encode()).resource == ISSUER + '/mcp'
    assert load_policy(json.dumps(policy()).encode()).dcr is None
    for change in (dict(issuer='http://core.test'), dict(issuer='https://core.test/path'), dict(code_lifetime_seconds=601),
                   dict(access_lifetime_seconds=90000), dict(extra=1),
                   dict(cimd_documents=[dict(client_id='https://a.test/', client_kind='native_public')]),
                   # #3055: the lower bounds stay, and the access lifetime still cannot outlive the family.
                   dict(family_lifetime_seconds=3599, access_lifetime_seconds=300), dict(family_lifetime_seconds=7200, access_lifetime_seconds=7201),
                   dict(max_active_families=0), dict(max_active_families_per_agent=0), dict(max_active_families=True),
                   dict(family_lifetime_seconds=7776000.0), dict(max_active_families='500')):
        with pytest.raises(ControlError):
            load_policy(json.dumps(policy(**change)).encode())
    profile = {'client_id': '00000000-0000-4000-8000-000000000021', 'redirect_uri': CHATGPT_REDIRECT}
    dcr = {'tenant_id': '00000000-0000-4000-8000-000000000020', 'clients': [profile]}
    assert load_policy(json.dumps(policy(dcr=dcr)).encode()).dcr.clients[0].redirect_uri == CHATGPT_REDIRECT
    for changes in (dict(dcr=None), dict(dcr=dcr, static_clients=False),
                    dict(dcr=dcr | {'clients': [profile, profile]}),
                    dict(dcr=dcr | {'clients': [profile | {'extra': True}]}),
                    dict(dcr=dcr | {'clients': [profile | {'redirect_uri': 'http://localhost/callback'}]})):
        with pytest.raises(ControlError):
            load_policy(json.dumps(policy(**changes)).encode())
    # #3055: no product ceiling on the family lifetime or the family quotas. The documented defaults
    # (90 d / 500 / 16), the former maxima exceeded, a per-agent quota above the tenant one, and values
    # far above (10 years, 100000 families) all load with the declared values.
    from live_mem.core.auth_oauth_values import MAX_FAMILY_LIFETIME_SECONDS, OAuthFamilyLifetimeUnrepresentable
    for values in (dict(family_lifetime_seconds=7776000, max_active_families=500, max_active_families_per_agent=16),
                   dict(family_lifetime_seconds=31 * 86400, max_active_families=257, max_active_families_per_agent=17),
                   dict(family_lifetime_seconds=3600, max_active_families=4, max_active_families_per_agent=16),
                   dict(family_lifetime_seconds=10 * 365 * 86400, max_active_families=100000, max_active_families_per_agent=100000),
                   dict(family_lifetime_seconds=MAX_FAMILY_LIFETIME_SECONDS, max_active_families=10 ** 30, max_active_families_per_agent=10 ** 30)):
        loaded = load_policy(json.dumps(policy(**values)).encode())
        assert {name: getattr(loaded, name) for name in values} == values
    # An expiry the stamp cannot hold is refused when the file loads, by name, never at a later code exchange.
    from datetime import datetime, timedelta
    from live_mem.core.auth_oauth import later
    assert later('2099-12-31T23:59:59.999999Z', MAX_FAMILY_LIFETIME_SECONDS) <= datetime.max.strftime('%Y-%m-%dT%H:%M:%S.%fZ')
    with pytest.raises(OverflowError):
        later('2099-12-31T23:59:59.999999Z', MAX_FAMILY_LIFETIME_SECONDS + 86400)
    for lifetime in (MAX_FAMILY_LIFETIME_SECONDS + 1, 10 ** 15, 10 ** 30):
        with pytest.raises(OAuthFamilyLifetimeUnrepresentable) as refused:
            load_policy(json.dumps(policy(family_lifetime_seconds=lifetime)).encode())
        assert str(refused.value) == 'control_input'
    assert datetime(2100, 1, 1) + timedelta(seconds=MAX_FAMILY_LIFETIME_SECONDS) <= datetime.max
    entry = CimdDocumentPolicy(CLAUDE_CODE, 'native_public')
    assert cimd_document(entry, CLAUDE_CODE_DOCUMENT).client_kind == 'native_public'
    document = json.loads(CLAUDE_CODE_DOCUMENT)
    for change in (dict(client_id='https://claude.ai/other'), dict(token_endpoint_auth_method='client_secret_basic'),
                   dict(application_type='web'), dict(redirect_uris=['claude://callback']), dict(response_types=['token'])):
        with pytest.raises(ControlError):
            cimd_document(entry, json.dumps(dict(document, **change)).encode())
        # #2295: an unknown member never rescues a document whose known members are invalid.
        with pytest.raises(ControlError):
            cimd_document(entry, json.dumps(dict(document, unknown=True, **change)).encode())
    # #2295: an unknown member is ignored; the validated client is the same apart from the body hash.
    plain, extended = cimd_document(entry, CLAUDE_CODE_DOCUMENT), cimd_document(entry, json.dumps(dict(document, unknown=True)).encode())
    assert (extended.document_uri, extended.client_kind, extended.redirect_uris) == (plain.document_uri, plain.client_kind, plain.redirect_uris)
    assert extended.metadata_sha256 != plain.metadata_sha256
    without = dict(document)
    without.pop('token_endpoint_auth_method')
    with pytest.raises(ControlError):
        cimd_document(entry, json.dumps(without).encode())
    # #1264: Codex CLI 0.162.1's published document (fetched 2026-10-25) is admitted.
    codex = CimdDocumentPolicy(CODEX, 'native_public')
    accepted = cimd_document(codex, CODEX_DOCUMENT)
    assert accepted.redirect_uris == ('http://127.0.0.1/callback', 'http://localhost/callback')
    for change in (dict(token_endpoint_auth_methods_supported=['client_secret_basic']),
                   dict(token_endpoint_auth_methods_supported='none'),
                   dict(token_endpoint_auth_methods_supported=[])):
        with pytest.raises(ControlError):
            cimd_document(codex, json.dumps(dict(json.loads(CODEX_DOCUMENT), **change)).encode())
        with pytest.raises(ControlError):
            cimd_document(codex, json.dumps(dict(json.loads(CODEX_DOCUMENT), unknown=True, **change)).encode())
    assert cimd_document(codex, json.dumps(dict(json.loads(CODEX_DOCUMENT), unknown=True)).encode()).redirect_uris == accepted.redirect_uris
    # #2299: a capability intersection selects none without enabling the legacy preference.
    from hashlib import sha256
    chatgpt = CimdDocumentPolicy(CHATGPT, 'web_public')
    accepted = cimd_document(chatgpt, CHATGPT_DOCUMENT)
    assert (accepted.document_uri, accepted.client_kind, accepted.redirect_uris, accepted.metadata_sha256) == (
        CHATGPT, 'web_public', (CHATGPT_REDIRECT,), sha256(CHATGPT_DOCUMENT).hexdigest())
    chatgpt_document = json.loads(CHATGPT_DOCUMENT)
    for methods in (['none'], ['private_key_jwt', 'none'], ['none'] + ['method_' + str(i) for i in range(7)]):
        for preferred in ('none', 'private_key_jwt', 'client_secret_basic'):
            candidate = dict(chatgpt_document, token_endpoint_auth_method=preferred,
                             token_endpoint_auth_methods_supported=methods)
            assert cimd_document(chatgpt, json.dumps(candidate).encode()).redirect_uris == (CHATGPT_REDIRECT,)
        candidate.pop('token_endpoint_auth_method')
        assert cimd_document(chatgpt, json.dumps(candidate).encode()).redirect_uris == (CHATGPT_REDIRECT,)
    for methods in (None, [], 'none', ['private_key_jwt'], ['none', 'none'], ['none', None], ['none', 1],
                    ['none', ['nested']], ['none', {}], ['none', ''], ['none', 'bad method'], ['none', 'méthod'],
                    ['none', 'bad\nmethod'], ['none', 'x' * 65], ['none'] + ['method_' + str(i) for i in range(8)]):
        # An explicit singular none must not rescue an invalid plural capability list.
        with pytest.raises(ControlError, match='control_input'):
            cimd_document(chatgpt, json.dumps(dict(chatgpt_document, token_endpoint_auth_method='none',
                          token_endpoint_auth_methods_supported=methods)).encode())
    for preferred in (None, [], {}, 1, '', 'bad method', 'méthod', 'bad\nmethod', 'x' * 65):
        with pytest.raises(ControlError, match='control_input'):
            cimd_document(chatgpt, json.dumps(dict(chatgpt_document, token_endpoint_auth_method=preferred)).encode())
    legacy = dict(chatgpt_document)
    legacy.pop('token_endpoint_auth_methods_supported')
    for preferred in ('private_key_jwt', 'client_secret_basic'):
        with pytest.raises(ControlError, match='control_input'):
            cimd_document(chatgpt, json.dumps(dict(legacy, token_endpoint_auth_method=preferred)).encode())
    legacy['token_endpoint_auth_method'] = 'none'
    assert cimd_document(chatgpt, json.dumps(legacy).encode()).redirect_uris == (CHATGPT_REDIRECT,)
    legacy.pop('token_endpoint_auth_method')
    with pytest.raises(ControlError, match='control_input'):
        cimd_document(chatgpt, json.dumps(legacy).encode())
    # Signing metadata is inert; it cannot redirect the client or change its operator-declared kind.
    for change in (dict(client_id=CODEX), dict(application_type='native'),
                   dict(redirect_uris=['http://localhost/callback']), dict(response_types=['token'])):
        with pytest.raises(ControlError, match='control_input'):
            cimd_document(chatgpt, json.dumps(dict(chatgpt_document, **change)).encode())
    # #2295: declared grants Hivemind does not issue no longer refuse a document; they confer nothing
    # (the validated client has no grant field). The list itself stays bounded and well formed.
    from hashlib import sha256
    connector = CimdDocumentPolicy(CLAUDE_CONNECTOR, 'web_public')
    accepted = cimd_document(connector, CLAUDE_CONNECTOR_DOCUMENT)
    assert (accepted.document_uri, accepted.client_kind, accepted.redirect_uris, accepted.metadata_sha256) == (
        CLAUDE_CONNECTOR, 'web_public', (CLAUDE_CONNECTOR_REDIRECT,), sha256(CLAUDE_CONNECTOR_DOCUMENT).hexdigest())
    connector_document = json.loads(CLAUDE_CONNECTOR_DOCUMENT)
    for grants in (['authorization_code'], ['refresh_token', 'authorization_code'],
                   ['authorization_code', 'client_credentials', 'device_code', JWT_BEARER, 'https://grant.example/x'],
                   ['authorization_code'] + ['grant-' + str(i) for i in range(7)]):
        assert cimd_document(connector, json.dumps(dict(connector_document, grant_types=grants)).encode()).redirect_uris
    for grants in ([JWT_BEARER, 'refresh_token'], [], 'authorization_code', ['authorization_code', 'refresh_token', 'refresh_token'],
                   ['authorization_code', ''], ['authorization_code', None], ['authorization_code', 1], ['authorization_code', ['x']],
                   ['authorization_code', 'bad grant'], ['authorization_code', 'x' * 65], ['authorization_code', 'urn:'],
                   ['authorization_code', 'urn:x' + 'y' * 192], ['authorization_code', 'urn:aé'], ['authorization_code', 'urn:a b'],
                   ['authorization_code', '1urn:x'], ['authorization_code'] + ['grant-' + str(i) for i in range(8)]):
        with pytest.raises(ControlError):
            cimd_document(connector, json.dumps(dict(connector_document, grant_types=grants)).encode())
    # The relaxed grant list leaves every other check of the connector document closed.
    for change in (dict(client_id=CLAUDE_CODE), dict(token_endpoint_auth_method='client_secret_basic'),
                   dict(application_type='native'), dict(response_types=['code', 'token']),
                   dict(redirect_uris=['http://localhost/callback']), dict(client_name=''), dict(client_name=1),
                   dict(token_endpoint_auth_methods_supported=['private_key_jwt'])):
        with pytest.raises(ControlError):
            cimd_document(connector, json.dumps(dict(connector_document, **change)).encode())
    with pytest.raises(ControlError):
        cimd_document(connector, CLAUDE_CONNECTOR_DOCUMENT + b' ' * (64 * 1024))
    # #2295 scope extension (decision 20261110T225754): unknown members are ignored, whatever their value,
    # up to 64 top-level members; they never change the validated client.
    unknown = dict(software_statement='x', jwks_uri='https://claude.ai/jwks', scope=7, future=dict(nested=[None, True]),
                   logo_uri=None, **{'x-vendor': ['a']})
    extended = cimd_document(connector, json.dumps(dict(connector_document, **unknown)).encode())
    assert (extended.document_uri, extended.client_kind, extended.redirect_uris) == (CLAUDE_CONNECTOR, 'web_public', (CLAUDE_CONNECTOR_REDIRECT,))
    filler = len(connector_document)
    assert cimd_document(connector, json.dumps(dict(connector_document, **{'m' + str(i): i for i in range(64 - filler)})).encode())
    for change in (dict(client_secret='published'), dict(client_secret_expires_at=0),
                   {'m' + str(i): i for i in range(65 - filler)}):
        with pytest.raises(ControlError):
            cimd_document(connector, json.dumps(dict(connector_document, **change)).encode())
    # Strict decoding still refuses what it refused: duplicate members and floats, even in unknown members.
    for raw in (CLAUDE_CONNECTOR_DOCUMENT[:-1] + b',"client_name":"Other"}', CLAUDE_CONNECTOR_DOCUMENT[:-1] + b',"x":1.5}',
                CLAUDE_CONNECTOR_DOCUMENT[:-1] + b',"x":1,"x":2}'):
        with pytest.raises(ControlError):
            cimd_document(connector, raw)
    # Web clients never redirect to loopback; native loopback ignores only the port.
    with pytest.raises(ControlError):
        rules_for(('https://127.0.0.1/cb',), 'web_public')
    with pytest.raises(ControlError):
        rules_for(('http://127.0.0.1/cb',), 'web_public')
    native = rules_for(('http://127.0.0.1/cb',), 'native_public')
    assert redirect_allowed(native, 'native_public', 'http://127.0.0.1:5000/cb')
    assert not redirect_allowed(native, 'native_public', 'http://127.0.0.1/cb')
    assert not redirect_allowed(native, 'native_public', 'http://localhost:5000/cb')
    assert not redirect_allowed(native, 'native_public', 'http://127.0.0.1:5000/cb/')
    assert not redirect_allowed(native, 'web_public', 'http://127.0.0.1:5000/cb')
    exact = rules_for(('https://claude.ai/api/mcp/auth_callback',), 'web_public')
    assert redirect_allowed(exact, 'web_public', 'https://claude.ai/api/mcp/auth_callback')
    assert not redirect_allowed(exact, 'web_public', 'https://claude.ai/api/mcp/auth_callback/x')
