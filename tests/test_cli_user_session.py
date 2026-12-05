"""Human CLI transport: identity separation, private storage and native API reuse (#1678).

Existing CLI parity and MCP2 transport tests cover the unchanged agent path.
These cases add the previously absent user-session path, never an agent stub.
"""
import json
import os
from pathlib import Path
from uuid import UUID
import sys

import pytest
import httpx2

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from cli.user_session import SessionStore, SessionUnavailable, UserSessionClient

COOKIE = 's' * 43
CSRF = 'c' * 43
ORIGIN = 'https://hivemind.example'


def test_origin_bound_private_store_and_explicit_clear(tmp_path):
    store = SessionStore(tmp_path / 'sessions')
    assert store.load(ORIGIN) is None
    assert not store.directory.exists(), 'reads must not create credential directories'
    store.save(ORIGIN, COOKIE, CSRF)
    assert store.load(ORIGIN) == {'origin': ORIGIN, 'cookie': COOKIE, 'csrf': CSRF}
    assert store.load('https://another.example') is None
    assert store.directory.stat().st_mode & 0o777 == 0o700
    path = next(store.directory.iterdir())
    assert path.stat().st_mode & 0o777 == 0o600
    # Even a credential copied under another origin's filename cannot select it.
    other = next(iter([p for p in store.directory.iterdir()]))
    value = json.loads(other.read_text());value['origin'] = 'https://another.example';other.write_text(json.dumps(value))
    with pytest.raises(SessionUnavailable):
        store.load(ORIGIN)
    store.clear(ORIGIN)
    assert store.load(ORIGIN) is None


@pytest.mark.parametrize('fault', ['symlink_file', 'public_file', 'symlink_directory', 'public_directory', 'malformed', 'header_injection'])
def test_store_refuses_unsafe_credentials(tmp_path, fault):
    store = SessionStore(tmp_path / 'sessions')
    store.save(ORIGIN, COOKIE, CSRF)
    path = next(store.directory.iterdir())
    if fault == 'symlink_file':
        saved = tmp_path / 'saved';path.rename(saved);path.symlink_to(saved)
    elif fault == 'public_file':
        path.chmod(0o644)
    elif fault == 'symlink_directory':
        saved = tmp_path / 'saved';store.directory.rename(saved);store.directory.symlink_to(saved, target_is_directory=True)
    elif fault == 'public_directory':
        store.directory.chmod(0o755)
    elif fault == 'malformed':
        path.write_text('{')
    else:
        path.write_text(json.dumps(dict(origin=ORIGIN,cookie='x\r\nAuthorization: Bearer injected',csrf=CSRF)))
    with pytest.raises(SessionUnavailable):
        store.load(ORIGIN)


@pytest.mark.parametrize('url', ['http://hivemind.example', 'https://u:p@hivemind.example', ORIGIN+'/other', ORIGIN+'?redirect=elsewhere', ORIGIN+'#fragment'])
def test_user_secret_never_selects_an_unsafe_origin(tmp_path, url):
    with pytest.raises(SessionUnavailable):
        SessionStore(tmp_path).save(url, COOKIE, CSRF)


async def test_user_transport_uses_cookie_csrf_and_exact_native_operation(tmp_path):
    store = SessionStore(tmp_path / 'sessions');store.save(ORIGIN, COOKIE, CSRF)
    seen=[]
    action_request={'name':'engineering'}
    def handler(request):
        assert request.url.host == 'hivemind.example'
        assert 'authorization' not in request.headers
        assert f'__Host-hivemind_session={COOKIE}' in request.headers['cookie']
        assert request.headers['origin'] == ORIGIN
        if request.method == 'POST':
            assert request.headers['x-hivemind-csrf'] == CSRF
        data=json.loads(request.content) if request.content else None
        seen.append((request.url.path,data))
        return httpx2.Response(200,json={'status':'committed' if request.url.path.endswith('/actions') else 'ok'})
    client = UserSessionClient(ORIGIN, store=store, transport=httpx2.MockTransport(handler))
    assert (await client.call_tool('space_list', {}))['status']=='ok'
    assert (await client.native_action('groups', action_request))['status']=='committed'
    action_request['name']='changed after the call'
    # #1731: one exact command with a client-chosen UUIDv4 parent; no preparation route.
    assert [path for path, _ in seen] == ['/api/tool', '/api/auth17/browser/access/actions']
    assert seen[0][1] == {'tool':'space_list','arguments':{}}
    body = seen[1][1]
    assert body == {'route':'groups','request':{'name':'engineering'},'parent_request_id':body['parent_request_id']}
    assert UUID(body['parent_request_id']).version == 4


async def test_expired_user_session_never_falls_back_to_a_key_or_retries(tmp_path, monkeypatch):
    store=SessionStore(tmp_path/'sessions');store.save(ORIGIN,COOKIE,CSRF)
    monkeypatch.setenv('MCP_TOKEN','must-not-be-used')
    seen=[]
    def handler(request):
        seen.append(request)
        return httpx2.Response(403,json={'error':'control_authority'})
    client=UserSessionClient(ORIGIN,store=store,transport=httpx2.MockTransport(handler))
    result=await client.call_tool('space_list',{})
    assert result['status']=='error'
    assert len(seen)==1
    assert all('authorization' not in r.headers for r in seen)
    assert COOKIE not in json.dumps(result) and CSRF not in json.dumps(result)


@pytest.mark.parametrize('failure', ['transport','503','503-partial','504','pending'])
async def test_native_uncertainty_keeps_exact_parent_and_has_no_blind_retry(tmp_path, failure):
    store=SessionStore(tmp_path/'sessions');store.save(ORIGIN,COOKIE,CSRF)
    seen=[]
    def handler(request):
        seen.append((request.url.path, json.loads(request.content)))
        if failure == '503': return httpx2.Response(503,json={'error':'control_state','reference':'opaque-ref'})
        if failure == '503-partial': return httpx2.Response(503,json={'status':'partial','operation_id':'retained-operation'})
        if failure == '504': return httpx2.Response(504,text='gateway unavailable')
        if failure == 'pending': return httpx2.Response(202,json={'status':'pending','operation_id':'running-operation'})
        raise httpx2.ReadTimeout('private transport detail', request=request)
    result=await UserSessionClient(ORIGIN,store=store,transport=httpx2.MockTransport(handler)).native_action('groups',{})
    # #1731: the receipt keeps the exact parent the client sent; there is no envelope.
    assert result['status']=='unknown' and result['parent_request_id']==seen[0][1]['parent_request_id']
    assert 'operation_envelope' not in result
    if failure=='503-partial': assert result['server_status']=='partial' and result['operation_id']=='retained-operation'
    assert [path for path, _ in seen] == ['/api/auth17/browser/access/actions']
    assert COOKIE not in json.dumps(result) and 'private transport detail' not in json.dumps(result)


async def test_streamed_archive_download_no_overwrite_and_import_acceptance(tmp_path):
    from cli.user_session import download_archive, import_archive
    import hashlib
    store=SessionStore(tmp_path/'sessions');store.save(ORIGIN,COOKIE,CSRF)
    payload=b'archive-part-'*200000
    class ArchiveStream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            for offset in range(0,len(payload),65536):
                yield payload[offset:offset+65536]
    seen=[]
    def handler(request):
        assert request.url.path=='/api/backups/archive'
        assert request.url.params['backup_id']=='space/full-'+'1'*32
        assert 'authorization' not in request.headers
        seen.append(request.method)
        if request.method=='POST':
            assert request.headers['x-hivemind-archive']=='1'
            assert request.headers['content-type']=='application/gzip'
            assert request.headers['content-length']==str(len(payload))
            assert request.content==payload
            return httpx2.Response(202,json={'status':'accepted','state':'restoring','operation_id':'restore-id'})
        return httpx2.Response(200,headers={'content-type':'application/gzip','content-length':str(len(payload))},stream=ArchiveStream())
    client=UserSessionClient(ORIGIN,store=store,transport=httpx2.MockTransport(handler))
    target=tmp_path/'complete.tar.gz'
    backup='space/full-'+'1'*32
    result=await download_archive(client,backup,target)
    assert result['status']=='ok' and result['bytes']==len(payload)
    assert result['sha256']==hashlib.sha256(payload).hexdigest()
    assert target.stat().st_mode & 0o777==0o600
    assert (await download_archive(client,backup,target))['status']=='error'
    assert target.read_bytes()==payload
    restored=await import_archive(client,backup,target)
    assert restored=={'status':'accepted','state':'restoring','operation_id':'restore-id'}
    assert seen==['GET','POST']
    assert not list(tmp_path.glob('.hivemind-download-*'))


async def test_interrupted_archive_is_not_published_as_a_complete_backup(tmp_path):
    from cli.user_session import download_archive
    store=SessionStore(tmp_path/'sessions');store.save(ORIGIN,COOKIE,CSRF)
    class Interrupted(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield b'partial'
            raise httpx2.ReadError('private details')
    client=UserSessionClient(ORIGIN,store=store,transport=httpx2.MockTransport(lambda request:
        httpx2.Response(200,headers={'content-type':'application/gzip','content-length':'100'},stream=Interrupted())))
    target=tmp_path/'backup.tar.gz'
    result=await download_archive(client,'space/full-'+'1'*32,target)
    assert result['status']=='error' and 'private details' not in str(result)
    assert not target.exists() and not list(tmp_path.glob('.hivemind-download-*'))


def test_click_and_shell_share_user_access_without_selecting_an_agent(monkeypatch,tmp_path):
    import asyncio
    from click.testing import CliRunner
    from cli import commands, shell, user_session
    calls=[]
    class Human:
        def __init__(self,url):
            assert url==ORIGIN
        async def call_tool(self,name,args):
            calls.append(('tool',name,args));return {'status':'ok'}
        async def native_action(self,route,request):
            calls.append(('action',route,request));return {'status':'ok'}
        async def retry_native(self,request,receipt):
            calls.append(('retry',request,receipt));return {'status':'committed'}
        async def request(self,method,path,body=None):
            calls.append((method,path,body));return {'status':'ok', **({'user_id':'viewer'} if path.endswith('/session') else {})}
    def forbidden(*args,**kwargs):
        pytest.fail('Explicit human mode must never instantiate an MCP client')
    monkeypatch.setattr(commands,'MCPClient',forbidden)
    monkeypatch.setattr(user_session,'UserSessionClient',Human)
    args=tmp_path/'args.json';args.write_text('{"space_id":"mine"}')
    runner=CliRunner()
    for tail in (['tool','long_document_list',str(args)],['access','inventory'],['access','action','groups',str(args),'--confirm'], ['access','local','create',str(args),'--confirm'], ['personal','ensure','--confirm'], ['personal','read','mid','0:0'], ['access','retry',str(args),str(args),'--confirm']):
        result=runner.invoke(commands.cli,['--url',ORIGIN,'--user',*tail],env={'MCP_TOKEN':'never-used'})
        assert result.exit_code==0,result.output
    before=list(calls)
    human=Human(ORIGIN)
    for line in (f'tool long_document_list {args}','access inventory',f'access action groups {args} --confirm', f'access local create {args} --confirm', 'personal ensure --confirm', 'personal read mid 0:0',f'access retry {args} {args} --confirm'):
        asyncio.run(shell.dispatch(human,line,True))
    assert calls==before+before
    refused=runner.invoke(commands.cli,['--url',ORIGIN,'--user','--token','explicit-agent-key','space','list'])
    assert refused.exit_code!=0 and 'Choose --user or --token' in refused.output
    assert 'explicit-agent-key' not in refused.output


async def test_native_refusal_is_preserved_and_never_retried(tmp_path):
    store=SessionStore(tmp_path/'sessions');store.save(ORIGIN,COOKIE,CSRF)
    seen=[]
    def handler(request):
        seen.append(request.url.path)
        return httpx2.Response(403,json={'status':'error','code':'auth17_step_up_required','reference':'operator-ref','parent_request_id':'must-not-apply'})
    client=UserSessionClient(ORIGIN,store=store,transport=httpx2.MockTransport(handler))
    result=await client.native_action('groups',{})
    assert result['code']=='auth17_step_up_required' and result['reference']=='operator-ref'
    assert result['http_status']==403 and seen==['/api/auth17/browser/access/actions']


@pytest.mark.parametrize("flags,grants", [
    (["--all-spaces"], [("space", "alpha", ["read"]), ("space", "beta", ["read"])]),
    (["--all-spaces", "--level", "manage"],
     [("space", "alpha", ["manage", "read", "write"]), ("space", "beta", ["read"])]),
    (["--grant", "p_owner:read"], [("space", "p_owner", ["read"])]),
    (["--grant", "alpha:manage", "--grant", "beta:read", "--project", "project-1:write"],
     [("space", "alpha", ["manage", "read", "write"]), ("space", "beta", ["read"]),
      ("project", "project-1", ["read", "write"])]),
    (["--no-access"], []),
])
def test_owned_agent_create_click_and_shell_submit_reviewed_snapshot(monkeypatch, tmp_path, capsys, flags, grants):
    import asyncio
    from click.testing import CliRunner
    from cli import commands, shell

    spaces = [{"space_id": "alpha", "actions": ["read", "write", "manage"]},
              {"space_id": "beta", "actions": ["read"]}, {"space_id": "operator-only", "actions": []},
              {"space_id": "p_owner", "actions": ["manage", "read", "write"]}]
    actions = []

    class Human:
        base_url = ORIGIN

        async def request(self, method, path):
            assert (method, path) == ("GET", "/api/auth17/browser/access")
            return {"user_id": "viewer", "spaces": spaces, "personal_spaces": [{"space_id": "p_owner"}],
                    "projects": [{"project_id": "project-1", "actions": ["read", "write"]}]}

        async def native_action(self, route, request):
            actions.append((route, request))
            return {"status": "committed", "agent_id": "agent-1"}

    client = Human()
    monkeypatch.setattr(commands, "_client", lambda ctx: client)
    runner = CliRunner()
    expected = {"name": "Assistant", "resources": [
        {"resource_kind": kind, "resource_id": resource, "actions": levels}
        for kind, resource, levels in grants
    ]}
    prepare = ["agent", "create", "Assistant", *flags, "--prepare"]
    draft = runner.invoke(commands.cli, ["--user", *prepare])
    assert draft.exit_code == 0, draft.output
    assert json.loads(draft.stdout) == expected
    asyncio.run(shell.dispatch(client, " ".join(prepare), False))
    assert json.loads(capsys.readouterr().out) == expected
    assert actions == []

    request_file = tmp_path / "agent.json"
    request_file.write_text(draft.stdout)
    spaces.append({"space_id": "new-space", "actions": ["read"]})
    submit = ["agent", "create", "--request", str(request_file), "--confirm"]
    receipt = runner.invoke(commands.cli, ["--user", *submit, "--json"])
    assert receipt.exit_code == 0, receipt.output
    receipt_data = json.loads(receipt.stdout)
    assert receipt_data["token_portal"] == f"{ORIGIN}/#/account/agents"
    assert receipt_data["token_command"] == "agent issue-token agent-1"
    asyncio.run(shell.dispatch(client, " ".join(submit), False))
    output = capsys.readouterr().out
    assert "agent-1" in output and "Issue API token" in output
    assert actions == [("self.agents", expected), ("self.agents", expected)]


def test_owned_agent_create_preserves_unknown_receipt_and_retries_exact_payload(tmp_path, monkeypatch):
    from click.testing import CliRunner
    from cli import commands

    store = SessionStore(tmp_path / "sessions")
    store.save(ORIGIN, COOKIE, CSRF)
    attempts = []

    def handler(request):
        if request.method == "GET":
            assert request.url.path == "/api/auth17/browser/access"
            return httpx2.Response(200, json={"user_id": "viewer", "spaces": [], "projects": [], "personal_spaces": []})
        assert request.url.path == "/api/auth17/browser/access/actions"
        attempts.append(json.loads(request.content))
        if len(attempts) == 1:
            return httpx2.Response(503, json={"status": "unavailable"})
        return httpx2.Response(200, json={"status": "committed", "agent_id": "agent-1"})

    client = UserSessionClient(ORIGIN, store=store, transport=httpx2.MockTransport(handler))
    monkeypatch.setattr(commands, "_client", lambda ctx: client)
    request = tmp_path / "agent.json"
    request.write_text('{"name":"Assistant","resources":[]}')
    runner = CliRunner()
    result = runner.invoke(commands.cli, ["--user", "agent", "create", "--request", str(request), "--confirm", "--json"])
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert len(attempts) == 1 and payload["parent_request_id"] == attempts[0]["parent_request_id"]
    assert payload["prepared_request"] == json.loads(request.read_text())
    assert "token_portal" not in payload
    receipt = tmp_path / "receipt.json"
    receipt.write_text(result.stdout)
    retried = runner.invoke(commands.cli, ["--user", "access", "retry", str(request), str(receipt), "--confirm"])
    assert retried.exit_code == 0, retried.output
    assert attempts[0] == attempts[1]


def test_owned_agent_create_refuses_unreviewed_and_stale_grants(monkeypatch, tmp_path):
    from click.testing import CliRunner
    from cli import commands

    class Human:
        async def request(self, method, path):
            return {"user_id": "viewer", "spaces": [{"space_id": "alpha", "actions": ["read"]}],
                    "projects": [], "personal_spaces": []}

        async def native_action(self, route, request):
            pytest.fail("Unreviewed or stale grants reached native submission")

    monkeypatch.setattr(commands, "_client", lambda ctx: Human())
    request = tmp_path / "stale.json"
    request.write_text('{"name":"Assistant","resources":[{"resource_kind":"space","resource_id":"beta","actions":["read"]}]}')
    runner = CliRunner()
    for flags, message in (
        (["Assistant", "--all-spaces", "--confirm"], "--confirm requires --request"),
        (["Assistant", "--prepare"], "an explicit access mode"),
        (["Assistant", "--all-spaces", "--no-access", "--prepare"], "Choose one access mode"),
        (["Assistant", "--all-spaces", "--level", "manage", "--prepare"], "Cannot grant the requested access to any shared space"),
        (["--request", str(request)], "--request FILE --confirm"),
        (["--request", str(request), "--confirm"], "Cannot grant the requested access to space beta"),
    ):
        result = runner.invoke(commands.cli, ["--user", "agent", "create", *flags])
        assert result.exit_code != 0 and message in result.stderr, result.output

    key_mode = runner.invoke(commands.cli, ["agent", "create", "Assistant", "--no-access", "--prepare"])
    assert key_mode.exit_code != 0 and "Use --user" in key_mode.stderr


@pytest.mark.parametrize("spaces,inputs,confirmed", [
    ([{"space_id": "alpha", "actions": ["read", "write"]}], "\n\nn\n", False),
    ([], "\ny\n", True),
    ([{"space_id": "p_owner", "actions": ["manage", "read", "write"]}], "\ny\n", True),
])
def test_owned_agent_create_interactive_defaults_and_confirmation(monkeypatch, spaces, inputs, confirmed):
    import click
    from click.testing import CliRunner
    from cli import commands

    calls = []

    class Human:
        base_url = ORIGIN

        async def request(self, method, path):
            return {"user_id": "viewer", "spaces": spaces, "projects": [],
                    "personal_spaces": [{"space_id": "p_owner"}] if spaces and spaces[0]["space_id"] == "p_owner" else []}

        async def native_action(self, route, request):
            calls.append((route, request))
            return {"status": "committed", "agent_id": "agent-1"}

    class Terminal:
        def isatty(self):
            return True

    stream = click.get_text_stream
    monkeypatch.setattr(click, "get_text_stream", lambda name: Terminal() if name == "stdin" else stream(name))
    monkeypatch.setattr(commands, "_client", lambda ctx: Human())
    result = CliRunner().invoke(commands.cli, ["--user", "agent", "create", "Assistant"], input=inputs)
    assert result.exit_code == 0, result.output
    if confirmed:
        assert "[none]" in result.stderr
        assert calls == [("self.agents", {"name": "Assistant", "resources": []})]
    else:
        assert "[all]" in result.stderr and "space alpha — Read" in result.stderr
        assert "Agent creation cancelled" in result.stderr and calls == []


def test_complete_backup_and_immutable_ontology_arguments_match_in_click_and_shell(monkeypatch,tmp_path,capsys):
    import asyncio
    from click.testing import CliRunner
    from cli import commands, shell, user_session
    calls=[]
    answers={}
    class Human(user_session.UserSessionClient):
        def __init__(self,*args,**kwargs):
            pass
        async def call_tool(self,name,args):
            calls.append((name,args))
            if name in answers:
                return answers[name](args)
            return {'status':'accepted' if name=='backup_create' else 'created', 'state':'preparing'}
    monkeypatch.setattr(user_session,'UserSessionClient',Human)
    runner=CliRunner()
    created=runner.invoke(commands.cli,['--url',ORIGIN,'--user','backup','create','mine'])
    assert created.exit_code==0 and 'preparing' in created.output and '0 files' not in created.output
    assert calls[-1]==('backup_create',{'space_id':'mine','description':'','complete':True})
    asyncio.run(shell.dispatch(Human(),'backup create mine',True))
    assert calls[-1]==('backup_create',{'space_id':'mine','complete':True})
    for args in (['space','create','mine','--ontology','medical'],['space','create','mine']):
        result=runner.invoke(commands.cli,['--url',ORIGIN,'--user',*args])
        assert result.exit_code==0,result.output
    assert calls[-2][1]['ontology']=='medical' and 'ontology' not in calls[-1][1]
    # Shell sends the same explicit model, or leaves the automatic default to Core.
    asyncio.run(shell.dispatch(Human(),'space create mine --ontology medical',True))
    assert calls[-1][1]['ontology']=='medical'
    asyncio.run(shell.dispatch(Human(),'space create mine',True))
    assert 'ontology' not in calls[-1][1]
    # #2810: --owner no longer exists; the CLI refuses it before any call.
    sent=len(calls)
    for args in (['space','create','mine','--owner','Alice'],['space','update','mine','-o','Alice']):
        owned=runner.invoke(commands.cli,['--url',ORIGIN,'--user',*args])
        assert owned.exit_code==2 and 'No such option' in owned.output
    assert len(calls)==sent
    # The shell refuses an unknown flag too, instead of reading it as a positional value.
    for line in ('space create team --owner Alice','space create team -o Alice d r',
                 'space create team d r --owner Alice','space update team -d new --owner Alice',
                 'space update team -o Alice'):
        asyncio.run(shell.dispatch(Human(),line,False))
    assert len(calls)==sent
    asyncio.run(shell.dispatch(Human(),'space update team -d new',False))
    assert calls[-1]==('space_update',{'space_id':'team','description':'new'})
    for command in ('create','update'):
        assert '--owner' not in runner.invoke(commands.cli,['space',command,'--help']).output
    failed=runner.invoke(commands.cli,['--url',ORIGIN,'--user','backup','create','--all'])
    assert failed.exit_code!=0
    # #3430: the display name is an explicit option of space create and space update, the
    # same in Click and the shell. Search: this test is the only one that drives both
    # surfaces for space create/update arguments (test_cli_surface_sync covers create's
    # recovery and help text only, never a display name), so it is extended here.
    answers['space_create']=lambda a:{'status':'created','space_id':a['space_id'],'description':a['description'],
        'rules_size':0,**({'display_name':a['display_name']} if a.get('display_name') else {})}
    answers['space_update']=lambda a:{'status':'ok','space_id':a['space_id'],
        'updated_fields':[k for k in ('description','display_name') if k in a],'description':a.get('description','old'),
        **({'display_name':a['display_name']} if 'display_name' in a else {})}
    user=['--url',ORIGIN,'--user']
    named={'space_id':'mine','description':'','rules':'','display_name':'Équipe Recherche'}
    cases=(
        (['space','create','mine','--display-name','Équipe Recherche'],'space create mine --display-name "Équipe Recherche"',
         ('space_create',named),'Display name : Équipe Recherche'),
        (['space','create','mine','-n','Équipe Recherche'],'space create mine -n "Équipe Recherche"',('space_create',named),'Équipe Recherche'),
        (['space','create','mine'],'space create mine',('space_create',{'space_id':'mine','description':'','rules':''}),'mine'),
        (['space','update','team','--display-name','New name'],'space update team --display-name "New name"',
         ('space_update',{'space_id':'team','display_name':'New name'}),'Display name → New name'),
        (['space','update','team','-d','new','-n','New name'],'space update team -d new -n "New name"',
         ('space_update',{'space_id':'team','description':'new','display_name':'New name'}),'Description → new'),
        (['space','update','team','-n',''],'space update team -n ""',
         ('space_update',{'space_id':'team','display_name':''}),'Display name → (cleared)'),
    )
    for argv,line,call,shown in cases:
        result=runner.invoke(commands.cli,[*user,*argv])
        assert result.exit_code==0,result.output
        assert calls[-1]==call and shown in result.output
        capsys.readouterr()
        asyncio.run(shell.dispatch(Human(),line,False))
        assert calls[-1]==call and shown in capsys.readouterr().out
    # Without the option the create call is exactly what it was before #3430.
    assert 'Display name' not in runner.invoke(commands.cli,[*user,'space','create','mine']).output
    # Neither option: nothing is sent and both options are named.
    sent=len(calls)
    nothing=runner.invoke(commands.cli,[*user,'space','update','team'])
    assert '--description' in nothing.output and '--display-name' in nothing.output
    asyncio.run(shell.dispatch(Human(),'space update team',False))
    assert '--display-name' in capsys.readouterr().out and len(calls)==sent
    # The CLI does not judge the name: the server's refusal is shown with its message.
    refusal='Enter a display name of up to 120 printable characters.'
    answers['space_update']=lambda a:{'status':'error','code':'space_display_name_invalid','message':refusal}
    refused=runner.invoke(commands.cli,[*user,'space','update','team','-n','x'*200])
    assert calls[-1]==('space_update',{'space_id':'team','display_name':'x'*200}) and refusal in refused.output
    asyncio.run(shell.dispatch(Human(),'space update team -n bad',False))
    assert calls[-1]==('space_update',{'space_id':'team','display_name':'bad'}) and refusal in capsys.readouterr().out
    for command in ('create','update'):
        assert '--display-name' in runner.invoke(commands.cli,['space',command,'--help']).output
        assert '--display-name' in shell.SHELL_COMMANDS['space '+command]


@pytest.mark.parametrize('created_by,shown', [
    ({'source': 'recorded', 'kind': 'user', 'id': 'u-2', 'name': 'Ada Lovelace'}, 'Created by : Ada Lovelace (user u-2)'),
    ({'source': 'recorded', 'kind': 'user', 'id': 'u-5', 'name': None}, 'Created by : (no name) (user u-5)'),
    ({'source': 'recorded', 'kind': 'local', 'id': None, 'name': 'claude'}, 'Created by : claude'),
    ({'source': 'legacy_owner', 'kind': None, 'id': None, 'name': '[red]Team[/red]'},
     'Created by : [red]Team[/red] (from legacy Owner field)'),
    ({'source': 'restored', 'kind': None, 'id': None, 'name': None}, 'Created by : Restored from an archive'),
    ({'source': 'restored', 'kind': 'agent', 'id': 'a-1', 'name': 'builder'},
     'Created by : Restored from an archive — builder (agent a-1)'),
    ({'source': 'default', 'kind': 'user', 'id': 'u-2', 'name': 'Ada Lovelace'},
     'Created by : Ada Lovelace (user u-2) (default attribution)'),
    ({'source': 'default', 'kind': 'system', 'id': None, 'name': 'System'},
     'Created by : System (default attribution)'),
])
def test_space_info_shows_created_by_with_its_provenance(created_by, shown):
    """#2810: `space info` shows the creator and its provenance; markup in a label stays text.
    No equivalent existed (search: show_space_info, Created by in tests/)."""
    from rich.console import Console
    from cli import display as cli_display
    console, original = Console(record=True, width=200, no_color=True), cli_display.console
    cli_display.console = console
    try:
        cli_display.show_space_info({'space_id': 'team', 'description': 'd', 'created_by': created_by})
        cli_display.show_space_info({'space_id': 'mine', 'description': 'd', 'kind': 'personal', 'owner': 'Ada'})
    finally:
        cli_display.console = original
    text = console.export_text()
    lines = [line.strip().strip('│').strip() for line in text.splitlines()]
    assert shown in lines and text.count('Created by') == 1


@pytest.mark.parametrize('rate_limited',[False,True])
async def test_browser_login_validates_server_url_and_never_exports_terminal_verifier(tmp_path,rate_limited):
    from cli.user_session import browser_login
    store=SessionStore(tmp_path/'sessions')
    if not rate_limited:store.save(ORIGIN,COOKIE,CSRF)
    checked=[]
    opened=[];calls=[]
    identifier='a'*32
    loopback={}
    def handler(request):
        if request.method=='GET':
            checked.append(request.url.path)
            return httpx2.Response(403,json={'error':'browser_auth_refused'}) if request.url.path.endswith('/session') else httpx2.Response(401,json={'error':'browser_session_required'})
        data=json.loads(request.content)
        calls.append((request.url.path,data))
        if request.url.path.endswith('/start'):
            loopback.update(data)
            return httpx2.Response(200,json={'request_id':identifier,'code':'ABC123','verification_uri':ORIGIN+'/api/auth17/cli/open/'+identifier})
        if rate_limited and len(calls)==2: return httpx2.Response(429,json={'error':'rate_limited'})
        return httpx2.Response(200,json={'status':'ok','cookie':COOKIE,'csrf':CSRF})
    def opened_browser(url,code):
        from urllib.request import urlopen
        from urllib.parse import urlencode
        opened.append((url,code))
        target='http://127.0.0.1:'+str(loopback['loopback_port'])+'/callback?'+urlencode({'state':loopback['loopback_state'],'proof':'p'*43})
        with urlopen(target,timeout=2) as response: assert response.status==200
    await browser_login(ORIGIN,opened_browser,store=store,transport=httpx2.MockTransport(handler))
    assert store.load(ORIGIN)['cookie']==COOKIE
    assert checked==([] if rate_limited else ['/api/auth17/browser/session','/api/spaces'])
    assert len(calls)==(3 if rate_limited else 2)
    assert all(row[1]['verifier']==calls[0][1]['verifier'] and row[1]['loopback_proof']=='p'*43 for row in calls[1:])
    assert calls[0][1]['verifier'] not in str(opened)
    def malicious(request):
        return httpx2.Response(200,json={'request_id':identifier,'code':'ABC123','verification_uri':'https://foreign.example/login'})
    with pytest.raises(SessionUnavailable):
        await browser_login(ORIGIN,lambda *args:pytest.fail('Never open a cross-origin login URL'),store=SessionStore(tmp_path/'fresh'),transport=httpx2.MockTransport(malicious))


@pytest.mark.parametrize('status,value,expected',[(409,{'status':'partial','code':'backup_recovery_required','operation_id':'kept'},'partial'),(429,{'status':'error','code':'backup_transfer_busy'},'error'),(503,{'error':'control_state'},'unknown'),(503,{'status':'partial','operation_id':'retained-import'},'unknown'),(504,None,'unknown')])
async def test_import_preserves_owner_receipt_and_gateway_uncertainty(tmp_path,status,value,expected):
    from cli.user_session import import_archive
    store=SessionStore(tmp_path/'sessions');store.save(ORIGIN,COOKIE,CSRF)
    source=tmp_path/'archive.tar.gz';source.write_bytes(b'archive')
    def handler(request):
        return httpx2.Response(status,json=value) if value else httpx2.Response(status,text='gateway details')
    client=UserSessionClient(ORIGIN,store=store,transport=httpx2.MockTransport(handler))
    result=await import_archive(client,'space/full-'+'1'*32,source)
    assert result['status']==expected and result['http_status']==status
    if value:
        for key in ('code','operation_id','error'):
            if key in value: assert result[key]==value[key]
    if status>=500 and value and 'status' in value: assert result['server_status']==value['status']
    assert 'gateway details' not in str(result)


async def test_retry_uses_the_same_parent_and_refuses_changed_request_or_origin(tmp_path):
    store=SessionStore(tmp_path/'sessions');store.save(ORIGIN,COOKIE,CSRF)
    calls=[]
    def handler(request):
        data=json.loads(request.content);calls.append((request.url.path,data))
        if len(calls)==1: return httpx2.Response(503,json={'error':'control_state'})
        return httpx2.Response(200,json={'status':'committed'})
    client=UserSessionClient(ORIGIN,store=store,transport=httpx2.MockTransport(handler))
    request={'display_name':'Engineering','purpose':'team'}
    receipt=await client.native_action('groups',request)
    assert receipt['status']=='unknown'
    assert (await client.retry_native(request,receipt))['status']=='committed'
    assert calls[0]==calls[1] and len(calls)==2
    with pytest.raises(SessionUnavailable): await client.retry_native({'display_name':'changed'},receipt)
    with pytest.raises(SessionUnavailable): await UserSessionClient('https://another.example',store=store).retry_native(request,receipt)
    assert len(calls)==2


@pytest.mark.parametrize('status,probe_status,probe_body,cleared',[(200,None,None,True),(401,401,{'error':'browser_session_required'},True),(403,401,{'error':'browser_session_required'},True),(403,200,{'spaces':[]},False),(403,503,{'error':'auth_runtime_state'},False),(503,None,None,False)])
def test_logout_removes_ended_credentials_but_keeps_uncertain_session(tmp_path,monkeypatch,status,probe_status,probe_body,cleared):
    from click.testing import CliRunner
    from cli import commands,user_session
    store=SessionStore(tmp_path/'sessions');store.save(ORIGIN,COOKIE,CSRF)
    calls=[]
    def handler(request):
        calls.append((request.method,request.url.path))
        if request.url.path=='/api/spaces':return httpx2.Response(probe_status,json=probe_body)
        return httpx2.Response(status,json={'status':'ok'} if status==200 else {'error':'control_authority' if status<500 else 'control_state'})
    client=UserSessionClient(ORIGIN,store=store,transport=httpx2.MockTransport(handler))
    monkeypatch.setattr(user_session,'UserSessionClient',lambda *args,**kwargs:client)
    result=CliRunner().invoke(commands.cli,['--url',ORIGIN,'logout'])
    assert calls==[('POST','/api/auth17/browser/logout')]+([('GET','/api/spaces')] if probe_status else [])
    assert (store.load(ORIGIN) is None)==cleared
    assert (result.exit_code==0)==cleared
    assert COOKIE not in result.output and CSRF not in result.output


async def test_login_does_not_replace_a_live_or_unconfirmed_session(tmp_path,monkeypatch):
    from cli import loopback
    from cli.user_session import browser_login
    store=SessionStore(tmp_path/'sessions');store.save(ORIGIN,COOKIE,CSRF)
    monkeypatch.setattr(loopback,'LoopbackReceiver',lambda:pytest.fail('Do not start another login over a live/unconfirmed session'))
    for status,body in [(200,{'user_id':'current-user'}),(503,{'error':'control_state'}),(403,{'error':'browser_auth_refused'})]:
        calls=[]
        def handler(request):
            calls.append(request.url.path)
            return httpx2.Response(200,json={'spaces':[]}) if request.url.path=='/api/spaces' else httpx2.Response(status,json=body)
        with pytest.raises(SessionUnavailable):
            await browser_login(ORIGIN,lambda *args:pytest.fail('No new login'),store=store,transport=httpx2.MockTransport(handler))
        assert calls==['/api/auth17/browser/session']+(['/api/spaces'] if status==403 else [])
        assert store.load(ORIGIN)['cookie']==COOKIE


async def test_loopback_requires_numeric_host_private_state_and_one_use():
    from cli.loopback import LoopbackReceiver
    import asyncio
    receiver=LoopbackReceiver()
    try:
        async with httpx2.AsyncClient(trust_env=False) as client:
            url=f'http://127.0.0.1:{receiver.port}/callback'
            for params,headers in [({'state':'wrong','proof':'p'*43},{}),({'state':receiver.state,'proof':'p'*43},{'Host':'foreign.example'}),({'state':receiver.state,'proof':'invalid'}, {})]:
                assert (await client.get(url,params=params,headers=headers)).status_code==403
                assert not receiver.proof.done()
            response=await client.get(url,params={'state':receiver.state,'proof':'p'*43})
            assert response.status_code==200
            assert 'p'*43 not in response.text and receiver.state not in response.text
            assert await asyncio.wait_for(receiver.proof,1)=='p'*43
            assert (await client.get(url,params={'state':receiver.state,'proof':'p'*43})).status_code==403
    finally:
        await asyncio.to_thread(receiver.close)
    assert not receiver.thread.is_alive()


def test_pending_native_command_exits_unconfirmed_with_a_reusable_json_receipt(tmp_path,monkeypatch):
    from click.testing import CliRunner
    from cli import commands,user_session
    store=SessionStore(tmp_path/'sessions');store.save(ORIGIN,COOKIE,CSRF)
    request=tmp_path/'request.json';request.write_text('{"display_name":"Engineering","purpose":"team"}')
    sent=[]
    def handler(call):
        sent.append(json.loads(call.content))
        return httpx2.Response(202,json={'status':'pending','operation_id':'running'})
    client=UserSessionClient(ORIGIN,store=store,transport=httpx2.MockTransport(handler))
    monkeypatch.setattr(user_session,'UserSessionClient',lambda *args,**kwargs:client)
    result=CliRunner().invoke(commands.cli,['--url',ORIGIN,'--user','access','action','groups',str(request),'--confirm'])
    assert result.exit_code==1
    receipt=json.loads(result.output)
    assert len(sent)==1 and receipt['status']=='unknown' and receipt['parent_request_id']==sent[0]['parent_request_id']
    assert 'operation_envelope' not in receipt and receipt['retry']['origin']==ORIGIN


async def test_retry_without_local_session_reports_login_and_sends_nothing(tmp_path):
    client=UserSessionClient(ORIGIN,store=SessionStore(tmp_path/'sessions'),transport=httpx2.MockTransport(lambda request:pytest.fail('No HTTP without a credential')))
    request={'name':'unchanged'}
    receipt={'parent_request_id':'original','retry':{'origin':ORIGIN,'route':'groups','request_sha256':client._request_digest('groups',request)}}
    result=await client.retry_native(request,receipt)
    assert result['status']=='error' and 'Run login first' in result['message']


_TOKEN_AGENT = "00000000-0000-4000-8000-000000000003"


def _token_handoff_client(tmp_path, *, owner="account", status="active", unavailable=False):
    store = SessionStore(tmp_path / "sessions")
    store.save(ORIGIN, COOKIE, CSRF)
    reads = []

    def handler(request):
        assert (request.method, request.url.path) == ("GET", "/api/auth17/browser/access")
        reads.append(request.url.path)
        if unavailable:
            return httpx2.Response(503, json={"error": "control_state"})
        return httpx2.Response(200, json={"user_id": "account", "operator": True, "agents": [{
            "agent_id": _TOKEN_AGENT, "display_name": "Research assistant", "status": status,
            "association_kind": "user", "associated_principal_id": owner,
        }]})

    return UserSessionClient(ORIGIN, store=store, transport=httpx2.MockTransport(handler)), reads


@pytest.mark.parametrize("days", [1, 7, 30, 90, 365, 45])
def test_agent_token_portal_handoff_matches_click_and_shell(tmp_path, monkeypatch, capsys, days):
    import asyncio
    from click.testing import CliRunner
    from cli import commands, shell

    client, reads = _token_handoff_client(tmp_path)
    monkeypatch.setattr(commands, "_client", lambda ctx: client)
    options = ["agent", "issue-token", _TOKEN_AGENT, "--days", str(days), "--portal", "--json"]
    result = CliRunner().invoke(commands.cli, ["--user", *options])
    assert result.exit_code == 0, result.output
    handoff = json.loads(result.stdout)
    assert handoff == {
        "status": "portal_confirmation_required", "agent_id": _TOKEN_AGENT, "agent_name": "Research assistant",
        "expires_in_days": days, "portal": f"{ORIGIN}/#/account/agents",
    }

    asyncio.run(shell.dispatch(client, " ".join(options), False))
    assert json.loads(capsys.readouterr().out) == handoff
    assert len(reads) == 2


@pytest.mark.parametrize("answers,status,days", [
    ("\n\n", "deferred", 1),
    ("custom\n366\n45.5\n45\nportal\n", "portal_confirmation_required", 45),
    ("7\nlater\n", "deferred", 7),
])
def test_agent_token_interactive_review_has_portal_presets_and_later(tmp_path, monkeypatch, answers, status, days):
    from click.testing import CliRunner
    from cli import commands

    client, reads = _token_handoff_client(tmp_path)
    monkeypatch.setattr(commands, "_client", lambda ctx: client)
    result = CliRunner().invoke(commands.cli, ["--user", "agent", "issue-token", _TOKEN_AGENT, "--json"], input=answers)
    assert result.exit_code == 0, result.output
    assert "1/7/30/90/365/custom" in result.stderr
    assert "Research assistant" in result.stderr and "Later" in result.stderr
    outcome = json.loads(result.stdout)
    assert outcome["status"] == status and outcome["expires_in_days"] == days
    assert ("Enter a whole number" in result.stderr) == ("366" in answers)
    assert ("portal" in outcome) == (status == "portal_confirmation_required")
    assert len(reads) == 1


@pytest.mark.parametrize("owner,status,unavailable,extra,expected_reads", [
    ("another-account", "active", False, ["--days", "1"], 1),
    ("account", "suspended", False, ["--days", "1"], 1),
    ("account", "active", True, ["--days", "1"], 1),
    ("account", "active", False, ["--days", "366"], 0),
    ("account", "active", False, ["--days", "0"], 0),
    ("account", "active", False, ["--days", "1.5"], 0),
    ("account", "active", False, [], 0),
])
def test_agent_token_handoff_refuses_unavailable_agents_and_invalid_duration(
    tmp_path, monkeypatch, owner, status, unavailable, extra, expected_reads,
):
    from click.testing import CliRunner
    from cli import commands

    client, reads = _token_handoff_client(tmp_path, owner=owner, status=status, unavailable=unavailable)
    monkeypatch.setattr(commands, "_client", lambda ctx: client)
    result = CliRunner().invoke(commands.cli, ["--user", "agent", "issue-token", _TOKEN_AGENT, "--portal", "--json", *extra])
    assert result.exit_code != 0 and not result.stdout
    assert "/#/account/agents" not in result.stderr
    assert len(reads) == expected_reads
