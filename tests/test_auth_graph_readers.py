"""Current native Graph READ decisions, consumed over the real Core HTTP stack."""
import json
import pytest


def uid(n):
    return f"00000000-0000-4000-8000-{n:012x}"


@pytest.mark.asyncio
@pytest.mark.parametrize('case',['legacy-v2','unconfigured-v3','partial-config',
                                'mode-denied','mode-corrupt','undeclared','legacy-with-binding'])
async def test_graph_startup_dispatch_preserves_legacy_and_fails_closed(case, monkeypatch):
    # Exercise the real S3 mode observation before registry/config dispatch:
    # exact absence is on/0, denied or corrupt is never an absent record.
    from botocore.exceptions import ClientError
    from hivemind_identity.local_mode_values import MODE_RECORD_KEY
    from tests.exact_storage_fixtures import Body
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.config import get_settings
    sdk_settings = get_settings().model_copy(update=dict(storage_backend='s3', s3_bucket_name='test-bucket'))
    monkeypatch.setattr('mcp_memory.config.get_settings', lambda: sdk_settings)
    calls, bodies = [], []
    class Client:
        def get_object(self, *, Bucket, Key):
            assert Bucket == 'test-bucket' and Key == MODE_RECORD_KEY
            calls.append('mode-get')
            if case == 'mode-corrupt':
                body = Body(b'{"mode":"off"}')
                bodies.append(body)
                return {'Body': body}
            code = 'AccessDenied' if case == 'mode-denied' else 'NoSuchKey'
            raise ClientError({'Error': {'Code': code}}, 'GetObject')
        def close(self):
            calls.append('mode-close')
    monkeypatch.setattr('boto3.client', lambda *args, **kwargs: Client())
    from types import SimpleNamespace
    from mcp_memory.auth.native_reader import NativeCoreReader,NativeReadRefusal
    from mcp_memory.auth.s3_token_validator import S3TokenValidator
    documents={'legacy-v2':'{"version":2,"tokens":[]}','unconfigured-v3':'{"version":3}',
        'partial-config':'{"version":2,"tokens":[]}',
        'mode-denied':'{"version":2,"tokens":[]}','mode-corrupt':'{"version":2,"tokens":[]}',
        'undeclared':'{"version":2,"tokens":[]}','legacy-with-binding':'{"version":2,"tokens":[]}'}
    async def read():
        calls.append('registry-read')
        return documents[case]
    settings=SimpleNamespace(hivemind_auth_core_url=None,hivemind_auth_deployment_id=None,hivemind_auth_transport_token=None)
    if case in ('partial-config','legacy-with-binding'):
        settings.hivemind_auth_core_url='http://core.internal'
    # #2776: 1.6 authentication is a declared mode, never the meaning of a missing binding.
    if case not in ('partial-config','undeclared'):
        settings.graph_auth_mode='legacy'
    reader=NativeCoreReader(settings,validator=S3TokenValidator(read_tokens_json=read))
    try:
        if case=='legacy-v2':
            await reader.start();assert reader.started and not reader.native
            assert reader.mode_context == ('on', 0)
        elif case in ('undeclared','legacy-with-binding'):
            from mcp_memory.auth.native_reader import AuthModeRefused
            expected='no Core authority binding' if case=='undeclared' else 'conflicts with'
            with pytest.raises(AuthModeRefused,match=expected):
                await reader.start()
            assert not reader.started and reader.client is None
        else:
            with pytest.raises(NativeReadRefusal,match='^auth17_read_refused$'):
                await reader.start()
            assert not reader.started and reader.client is None
    finally:
        await reader.close()
    if case in ('mode-denied', 'mode-corrupt'):
        assert calls == ['mode-get', 'mode-close']
        assert reader.mode_context is None
    elif case in ('partial-config','undeclared','legacy-with-binding'):
        assert calls == []  # Refused before any S3 read: incomplete, undeclared or ambiguous.
    else:
        assert calls == ['mode-get', 'mode-close', 'registry-read']
    assert all(body.closed == 1 for body in bodies)


def test_native_reader_is_import_light_without_core_or_provider_clients():
    import subprocess,sys,os
    result=subprocess.run([sys.executable,'-c',
        "import sys;import mcp_memory.auth.native_reader;assert not any(m.startswith(('live_mem','boto3','httpx','neo4j')) for m in sys.modules)"],
        capture_output=True,text=True,env=dict(os.environ,PYTHONPATH=os.pathsep.join(sys.path)))
    assert result.returncode==0,result.stderr


@pytest.mark.asyncio
async def test_legacy_first_bootstrap_absent_store_and_later_v3_never_bypass(monkeypatch):
    import httpx
    from botocore.exceptions import ClientError
    from types import SimpleNamespace
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    from tests.test_asgi_lifespan_integration import _lifespan
    from hivemind_inference.asgi_lifespan import LifespanGuard
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory import server
    from mcp_memory.config import get_settings
    from mcp_memory.auth import native_reader
    settings=get_settings().model_copy(update={'admin_bootstrap_key':'legacy-first-bootstrap-test-only',
        'graph_auth_mode':'legacy',
        'hivemind_auth_core_url':None,'hivemind_auth_deployment_id':None,'hivemind_auth_transport_token':None})
    from tests.fakes.inference_fakes import prime_graph_settings_consumers
    prime_graph_settings_consumers()
    monkeypatch.setattr('mcp_memory.config.get_settings',lambda:settings)
    monkeypatch.setattr('mcp_memory.auth.middleware.get_settings',lambda:settings)
    monkeypatch.setattr(server,'settings',settings)
    root=None;calls=[];error_code='NoSuchKey'
    class Client:
        def get_object(self,**kwargs):
            calls.append('get')
            if root is None:
                raise ClientError({'Error':{'Code':error_code}},'GetObject')
            return {'Body':SimpleNamespace(read=lambda *args:root,close=lambda:calls.append('body-close'))}
    monkeypatch.setattr('boto3.client',lambda *args,**kwargs:Client())
    async def unrelated():pass
    for name in ('_validate_inference_startup','_initialize_graph_document_schema','_close_llm_singletons','_close_inference_runtime'):
        monkeypatch.setattr(server,name,unrelated)
    app=server._create_app();assert isinstance(app,LifespanGuard)
    life=_lifespan(app);await life.startup()
    try:
        assert not life.should_exit and native_reader.get_native_reader().started
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='https://graph.test') as client:
            headers={'Authorization':'Bearer '+settings.admin_bootstrap_key,
                     'Accept':'application/json, text/event-stream'}
            initialize={'jsonrpc':'2.0','id':1,'method':'initialize','params':{
                'protocolVersion':'2025-11-25','capabilities':{},
                'clientInfo':{'name':'authority-regression','version':'1'}}}
            for document in (None,b'{"version":2,"tokens":[]}'):
                root=document
                result=await client.post('/mcp',headers=headers,json=initialize)
                assert result.status_code==200 and 'serverInfo' in result.json()['result']
            root=b'{"version":3}'
            result=await client.post('/mcp',headers=headers,json=initialize)
            assert result.status_code==403 and result.json()=={'error':'auth17_read_refused'}
            assert settings.admin_bootstrap_key not in result.text
            root=None;error_code='AccessDenied'
            result=await client.post('/mcp',headers=headers,json=initialize)
            assert result.status_code==403 and result.json()=={'error':'auth17_read_refused'}
        assert calls.count('body-close')==2
    finally:
        await life.shutdown()
    assert native_reader.get_native_reader() is None


@pytest.mark.asyncio
async def test_native_debug_logging_never_prints_caller_suffix(capsys,monkeypatch):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.auth.middleware import LoggingMiddleware
    secret='caller-secret-that-must-remain-private-tail'
    async def app(scope,receive,send):
        await send({'type':'http.response.start','status':200,'headers':[]})
        await send({'type':'http.response.body','body':b'{}'})
    async def receive():return {'type':'http.request','body':b''}
    async def send(message):pass
    scope={'type':'http','method':'POST','path':'/mcp','query_string':b'',
        'headers':[(b'authorization',('Bearer '+secret).encode())],'auth':{'type':'auth17'}}
    await LoggingMiddleware(app,debug=True)(scope,receive,send)
    output=capsys.readouterr().err
    assert secret not in output and secret[-4:] not in output
    assert '[Auth: ***]' in output


@pytest.mark.asyncio
@pytest.mark.parametrize('carrier', ['cookie','query'])
@pytest.mark.parametrize('mode', ['native','legacy'])
async def test_graph_rejects_nonheader_before_reader_and_app(monkeypatch,carrier,mode,capsys):
    from types import SimpleNamespace
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.auth import middleware,native_reader
    calls=[]
    settings=SimpleNamespace(hivemind_auth_core_url='http://core.internal',hivemind_auth_deployment_id=uid(900),hivemind_auth_transport_token='internal-secret')
    if mode == 'legacy':
        settings=SimpleNamespace(hivemind_auth_core_url=None,hivemind_auth_deployment_id=None,hivemind_auth_transport_token=None,
                                 graph_auth_mode='legacy')
    monkeypatch.setattr(middleware,'get_settings',lambda:settings)
    async def check(token):
        calls.append('reader');return {'type':'auth17'}
    monkeypatch.setattr(native_reader,'get_native_reader',lambda:SimpleNamespace(check=check) if mode == 'native' else None)
    async def app(scope,receive,send):calls.append('app')
    async def receive():return {'type':'http.request','body':b''}
    messages=[]
    async def send(message):messages.append(message)
    secret='caller-secret-not-in-errors'
    scope=dict(type='http',method='POST',path='/mcp',scheme='http',headers=[(b'host',b'localhost')],query_string=b'')
    if carrier=='cookie':scope['headers'].append((b'cookie',('graphmem_auth='+secret).encode()))
    else:scope['query_string']=('token='+secret).encode()
    await middleware.AuthMiddleware(app,debug=True)(scope,receive,send)
    assert calls==[], 'non-header credential reached reader/application'
    expected='auth17_read_refused' if mode == 'native' else 'Authorization header required'
    assert messages[0]['status']==401 and json.loads(messages[1]['body'])=={'error':expected}
    assert secret not in repr(messages)+capsys.readouterr().err


# ── #2776: the authentication mode is declared; a missing binding never selects 1.6 ──

@pytest.mark.parametrize('declared,bound,expected', [
    (None, True, 'native'), ('native', True, 'native'), ('legacy', False, 'legacy'),
    (None, False, 'no Core authority binding'), ('native', False, 'no Core authority binding'),
    ('legacy', True, 'conflicts with'), ('off', False, 'GRAPH_AUTH_MODE'), ('', False, 'GRAPH_AUTH_MODE'),
])
def test_graph_auth_mode_is_declared_never_inferred(monkeypatch, declared, bound, expected):
    from types import SimpleNamespace
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.auth.native_reader import AuthModeRefused, auth_mode
    secret = 'transport-secret-never-in-a-refusal'
    settings = SimpleNamespace(hivemind_auth_core_url=None, hivemind_auth_deployment_id=None,
                               hivemind_auth_transport_token=secret if bound else None)
    if declared is not None:
        settings.graph_auth_mode = declared
    if expected in ('native', 'legacy'):
        assert auth_mode(settings) == expected
        return
    with pytest.raises(AuthModeRefused, match=expected) as refused:
        auth_mode(settings)
    assert secret not in str(refused.value)


@pytest.mark.parametrize('value', ['native', 'legacy', 'Legacy', 'on', ''])
def test_graph_settings_accept_only_the_two_declared_modes(monkeypatch, value):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from pydantic import ValidationError
    from mcp_memory.config import Settings
    assert Settings(_env_file=None).graph_auth_mode == 'native'  # absent means native, never legacy
    if value in ('native', 'legacy'):
        assert Settings(_env_file=None, graph_auth_mode=value).graph_auth_mode == value
        return
    with pytest.raises(ValidationError, match='GRAPH_AUTH_MODE must be exactly native or legacy'):
        Settings(_env_file=None, graph_auth_mode=value)


@pytest.mark.asyncio
@pytest.mark.parametrize('backend', ['s3', 'sqlite'])
async def test_graph_factory_refuses_to_start_without_binding_or_declared_legacy(monkeypatch, backend):
    """A 1.7 deployment whose Graph lost its binding stops; it does not serve 1.6 authentication."""
    import httpx
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env, prime_graph_settings_consumers
    from tests.test_asgi_lifespan_integration import _lifespan
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory import server
    from mcp_memory.config import get_settings
    from mcp_memory.auth import native_reader
    key = 'bootstrap-key-of-the-shared-environment-file'
    settings = get_settings().model_copy(update={'admin_bootstrap_key': key, 'storage_backend': backend,
        'hivemind_core_internal_url': 'http://core.internal:8003',
        'hivemind_auth_core_url': None, 'hivemind_auth_deployment_id': None, 'hivemind_auth_transport_token': None})
    assert settings.graph_auth_mode == 'native'
    prime_graph_settings_consumers()
    monkeypatch.setattr('mcp_memory.config.get_settings', lambda: settings)
    monkeypatch.setattr('mcp_memory.auth.middleware.get_settings', lambda: settings)
    monkeypatch.setattr(server, 'settings', settings)
    calls = []
    def client(*args, **kwargs):
        calls.append('s3')
        raise AssertionError('an unbound Graph must not read the 1.6 authority')
    monkeypatch.setattr('boto3.client', client)
    async def unrelated():
        calls.append('startup-resource')
    for name in ('_validate_inference_startup', '_initialize_graph_document_schema',
                 '_close_llm_singletons', '_close_inference_runtime'):
        monkeypatch.setattr(server, name, unrelated)
    app = server._create_app()
    life = _lifespan(app)
    await life.startup()
    try:
        assert life.should_exit
        failed = [m for m in life.sent if m['type'] == 'lifespan.startup.failed']
        assert len(failed) == 1 and 'no Core authority binding' in failed[0]['message']
        assert 'docker-compose.auth17.yml' in failed[0]['message'] and key not in failed[0]['message']
        # Refused as pure validation: before the process window, inference, schema and any S3 read.
        assert calls == [] and native_reader.get_native_reader() is None
    finally:
        await life.shutdown()
    # Defense in depth: even a served request never reaches 1.6 authentication or an internal route.
    reached = []
    async def inner(scope, receive, send):
        reached.append(scope['path'])
        await send({'type': 'http.response.start', 'status': 200, 'headers': []})
        await send({'type': 'http.response.body', 'body': b'{}'})
    from mcp_memory.auth.middleware import AuthMiddleware
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=AuthMiddleware(inner)),
                                 base_url='https://graph.test') as http:
        for path in ('/mcp', '/internal/operator-configuration', '/internal/space-backup',
                     '/internal/ontology-library'):
            result = await http.post(path, headers={'Authorization': 'Bearer ' + key}, json={})
            assert result.status_code == 503 and result.json() == {'error': 'graph_auth_unbound'}
        assert (await http.get('/health')).status_code == 200  # liveness carries no memory data
    assert reached == ['/health'] and calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize('backend', ['s3', 'sqlite'])
async def test_graph_factory_validation_admits_a_bound_graph(monkeypatch, backend):
    """Counterpart: with its binding (overlay file or environment values) Graph starts as before.

    No existing test ran the real factory with a binding; the Core rendezvous
    itself is proven on the reader (tests/test_graph_store_authority.py), so the
    reader hook is recorded here instead of faking Core.
    """
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env, prime_graph_settings_consumers
    from tests.test_asgi_lifespan_integration import _lifespan
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory import server
    from mcp_memory.config import get_settings
    from mcp_memory.auth import native_reader
    settings = get_settings().model_copy(update={'storage_backend': backend,
        'hivemind_core_internal_url': 'http://core.internal:8003', 'hivemind_auth_core_url': 'http://core.internal:8002',
        'hivemind_auth_deployment_id': uid(2776), 'hivemind_auth_transport_token': 'internal-transport-test-only'})
    assert settings.graph_auth_mode == 'native' and native_reader.auth_mode(settings) == 'native'
    prime_graph_settings_consumers()
    monkeypatch.setattr('mcp_memory.config.get_settings', lambda: settings)
    monkeypatch.setattr(server, 'settings', settings)
    calls = []
    def hook(name):
        async def recorded():
            calls.append(name)
        return recorded
    for name in ('_validate_inference_startup', '_initialize_graph_document_schema',
                 '_close_llm_singletons', '_close_inference_runtime'):
        monkeypatch.setattr(server, name, hook(name))
    monkeypatch.setattr(native_reader, 'start_native_reader', hook('core-reader-start'))
    monkeypatch.setattr(native_reader, 'close_native_reader', hook('core-reader-close'))
    life = _lifespan(server._create_app())
    await life.startup()
    try:
        assert not life.should_exit and not life.startup_failed
        assert calls == ['_validate_inference_startup', '_initialize_graph_document_schema', 'core-reader-start']
    finally:
        await life.shutdown()
    assert calls[3:] == ['core-reader-close', '_close_llm_singletons', '_close_inference_runtime']
    # The guard sits in front of every internal route. A bound Graph, the local
    # profile included (``sqlite``: #2914's backup proofs, #2962's local capture),
    # still reaches each one, judged by the same binding predicate as the reader.
    import httpx
    from mcp_memory import configuration, ontology_library, space_backup
    from mcp_memory.auth import middleware
    reached = []
    def route(name):
        async def endpoint(owner, scope, receive, send):
            reached.append((name, native_reader.configured(owner._settings)))
            await send({'type': 'http.response.start', 'status': 200, 'headers': []})
            await send({'type': 'http.response.body', 'body': b'{}'})
        return endpoint
    monkeypatch.setattr(space_backup, 'endpoint', route('/internal/space-backup'))
    monkeypatch.setattr(configuration, 'diagnostic', route('/internal/operator-configuration'))
    monkeypatch.setattr(ontology_library, 'endpoint', route('/internal/ontology-library'))
    monkeypatch.setattr(middleware, 'get_settings', lambda: settings)
    async def inner(scope, receive, send):
        raise AssertionError('an internal route never falls through to the MCP app')
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=middleware.AuthMiddleware(inner)),
                                 base_url='https://graph.test') as http:
        for path in ('/internal/space-backup', '/internal/operator-configuration', '/internal/ontology-library'):
            assert (await http.post(path, json={})).status_code == 200
    assert reached == [('/internal/space-backup', True), ('/internal/operator-configuration', True),
                       ('/internal/ontology-library', True)]


# ── #1280 (ACCESS-1d-1): commit tickets owned by a remote worker ──

# ── #1281 (ACCESS-1d-2): Core's bridge carries a bound managed caller to native Graph ──
