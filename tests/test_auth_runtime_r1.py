"""R1 remediations on real retained runtime and legacy token services."""
import hashlib
import pytest
from tests.test_lm2_11_access_roles import wired, _token, _seed_store, TOKENS_KEY


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['rows', 'name'])
async def test_legacy_load_migrate_validate_and_purge_keep_unbounded_contract(wired, case):
    storage, service = wired
    secret = 'lm_runtime_r1_legacy'
    tokens = [_token('n'+str(i), 'a', permissions=['read']) for i in range(2001 if case=='rows' else 1)]
    for i, token in enumerate(tokens):
        token.hash = 'sha256:'+hashlib.sha256((secret if i==0 else str(i)).encode()).hexdigest()
    if case == 'name':
        tokens[0].name = 'n'*4097
    _seed_store(storage, *tokens)
    assert len((await service._load_store()).tokens) == len(tokens)
    await service.migrate_empty_space_ids([])
    assert await service.validate_token(secret) is not None
    assert (await service.purge_tokens(revoked_only=False))['deleted'] == len(tokens)


@pytest.mark.asyncio
async def test_legacy_raw_dispatch_keeps_duplicate_keys_and_over_32mib(wired):
    from live_mem.core.auth_runtime import read_store
    storage, _ = wired
    storage.objects[TOKENS_KEY] = '{"version":1,"version":2,"tokens":[],"name":"'+('x'*(32*1024*1024))+'"}'
    raw = await read_store(storage)
    assert raw['version'] == 2 and len(raw['name']) == 32*1024*1024


@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['installation','configured','runtime'])
@pytest.mark.parametrize('raw',[b'{"version":1,"tokens":[]}',b'{"version":2,"tokens":[]}',b'{"version":3,"version":2,"tokens":[]}'])
async def test_native_reader_refuses_legacy_or_duplicate_downgrade(wired,monkeypatch,mode,raw):
    from live_mem.core import auth_runtime
    from live_mem.config import get_settings
    from live_mem.core.auth_policy import RuntimeRefusal
    storage,service = wired
    storage.objects[TOKENS_KEY] = raw.decode()
    if mode=='runtime':
        monkeypatch.setattr(auth_runtime,'_runtime',object())
    if mode=='configured':
        settings = get_settings().model_copy(update={'auth_runtime_install_file':'explicit-native-installation'})
        monkeypatch.setattr('live_mem.config.get_settings',lambda:settings)
    before = dict(storage.objects)
    with pytest.raises(RuntimeRefusal,match='^auth_runtime_document$'):
        await auth_runtime.read_store(storage,installed=mode=='installation')
    if mode!='installation':
        with pytest.raises(RuntimeRefusal,match='^auth_runtime_document$'):
            await service.migrate_empty_space_ids([])
        with pytest.raises(RuntimeRefusal,match='^auth_runtime_document$'):
            await service._save_store(__import__('live_mem.core.models',fromlist=['TokensStore']).TokensStore())
    assert storage.objects == before
