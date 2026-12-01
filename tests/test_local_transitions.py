"""Mode-epoch context of authenticated and local work (LOCAL-2/3 residual witnesses, #1731)."""
import asyncio
from hashlib import sha256

import pytest

from hivemind_identity import local_mode_values as v
from live_mem.core import local_mode
from tests.test_local_declared import ExactMemoryStorage
from tests.test_local_declared import local_app  # noqa: F401 -- real ASGI fixture


def test_old_tab_context_is_refused_before_a_tool_effect(local_app):
    client, tool, storage = local_app
    document = client.get('/admin')
    assert document.headers['x-hivemind-mode'] == 'off'
    assert document.headers['x-hivemind-epoch'] == '1'
    assert 'data-hivemind-auth="off"' in document.text
    before = dict(storage.objects)
    response = client.post('/api/tool', headers={'X-Hivemind-Context': 'on:0'},
        json={'tool': 'space_create', 'arguments': {'space_id': 'from-old-tab', 'description': 'old context'}})
    assert response.status_code == 409 and response.json()['error'] == 'mode_changed'
    assert storage.objects == before
    assert tool('space_create', space_id='current', description='current context')['status'] == 'created'


def test_legacy_cookie_requires_server_bound_epoch_but_explicit_bearer_survives(monkeypatch):
    from live_mem.auth.middleware import AuthMiddleware, _epoch_cookie_value
    monkeypatch.setattr(local_mode, '_state', local_mode.ModeState('on', 2))
    auth = AuthMiddleware(None)
    token = 'synthetic-cookie-fixture'
    def scope(cookie, headers=()):
        return {'headers': [(b'cookie', cookie.encode()), *headers], 'query_string': b''}
    assert auth._extract_token(scope('livemem_auth=' + token)) is None
    assert auth._extract_token(scope(f'livemem_auth={token}; livemem_mode_epoch=2')) is None
    old = _epoch_cookie_value(token, 0)
    assert auth._extract_token(scope(f'livemem_auth={token}; livemem_mode_epoch={old}')) is None
    current = _epoch_cookie_value(token, 2)
    assert auth._extract_token(scope(f'livemem_auth={token}; livemem_mode_epoch={current}')) == token
    assert auth._extract_token(scope('livemem_auth=' + token, [(b'authorization', b'Bearer ' + token.encode())])) == token


def test_new_authenticated_epoch_work_runs_while_old_inputs_stay_held(monkeypatch):
    from live_mem.core import storage as storage_module
    from live_mem.core.graph_bridge import _with_submission
    async def run():
        store = ExactMemoryStorage()
        # #1731: the LOCAL-3 transition and its S3 record admission are removed; seed the
        # admitted on/epoch-2 state they produced (an off -> on round trip).
        store._store(v.MODE_RECORD_KEY, v.ModeRecord('on', 2, 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', (),
            '2026-10-28T00:00:00Z', None).to_bytes())
        monkeypatch.setattr(local_mode, '_state', local_mode.ModeState('on', 2))
        monkeypatch.setattr(storage_module, '_storage', store)
        context = local_mode.capture_job_context()
        assert context == {'auth_mode': 'on', 'mode_epoch': 2}
        assert await local_mode.job_hold(None, storage=store) == 'mode_changed'
        assert await local_mode.job_hold(context, storage=store) is None
        documents, refused = _with_submission([{'source_path': 'current'}], None)
        assert refused is None and documents[0]['metadata'] == {'hivemind_mode': context}
        _, refused = _with_submission([{'metadata': {'hivemind_mode': context}}], None)
        assert refused['code'] == 'reserved_metadata'
        guarded = local_mode.EpochJobStorage(store, context, 'ordinary')
        await guarded.put('ordinary/bank/current.md', 'new authenticated work')
        before = dict(store.objects)
        store._store(v.MODE_RECORD_KEY, v.ModeRecord('off', 3, 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', (),
            '2026-10-28T00:00:00Z', sha256(before[v.MODE_RECORD_KEY]).hexdigest()).to_bytes())
        with pytest.raises(local_mode.LocalModeError, match='mode_changed'):
            await guarded.put('ordinary/bank/forbidden.md', 'old work')
        assert 'ordinary/bank/forbidden.md' not in store.objects
    asyncio.run(run())
