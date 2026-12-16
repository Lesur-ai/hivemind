"""1.6 import cases; synthetic fixtures until a sanitized real export is supplied."""
import json
import asyncio

import pytest

from hivemind_authority.protocol import AUTHORITY_SCHEMA_VERSION


def token(**overrides):
    return dict(hash='sha256:' + 'a' * 64, name='agent', email='ops@example.org',
                permissions=['read', 'write'], space_ids=['team'],
                expires_at='2030-01-01T01:00:00+01:00', revoked=False) | overrides


def source(tokens):
    return json.dumps({'version': 2, 'tokens': tokens}).encode()


def test_import_internal_credential_uses_secret_hash_not_legacy_name():
    from hashlib import sha256
    from hivemind_authority.import_v2 import ImportError, prepare
    secret = 'internal-secret-for-test'
    digest = 'sha256:' + sha256(secret.encode()).hexdigest()
    data = source([token(hash=digest, name='renamed', email='', revoked=True),
                   token(hash='sha256:' + 'b' * 64, name='internal-long', email='')])
    plan = prepare(data, deployment_id='00000000-0000-0000-0000-000000000001',
                   tenant_id='00000000-0000-0000-0000-000000000002', spaces=('team',),
                   now='2026-11-02T20:00:00.000000Z', internal_secret=secret)
    internal = next(row for row in plan.rows['credentials'] if row['secret_hash'] == digest)
    other = next(row for row in plan.rows['credentials'] if row['secret_hash'] != digest)
    assert internal['kind'] == 'internal' and internal['revoked_at'] is not None and internal['not_after']
    assert other['kind'] == 'agent'
    with pytest.raises(ImportError, match='^import_internal_credential$'):
        prepare(source([token(hash=digest)]), deployment_id=plan.deployment_id, tenant_id=plan.tenant_id,
                spaces=('team',), now=plan.imported_at, internal_secret=secret)
    active = prepare(source([token(hash=digest, email='')]), deployment_id=plan.deployment_id,
                     tenant_id=plan.tenant_id, spaces=('team',), now=plan.imported_at, internal_secret=secret)
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import apply
    from hivemind_authority.protocol import Audit
    from live_mem.core.auth_policy import RuntimeRefusal, store_admit, store_internal_admit
    store = FakeAuthority(plan.deployment_id)
    audit = Audit('00000000-0000-0000-0000-000000000101', plan.imported_at, 'system', plan.deployment_id,
                  'system', plan.deployment_id, 'import_v2', 'deployment', plan.deployment_id, 'success')
    apply(store, active, active.review_sha256, audit)
    agent = active.rows['agents'][0]['agent_id']
    assert store.read(None, lambda q: q.get('agent_operator_grants', (agent,)))['origin'] == 'install'
    with pytest.raises(RuntimeRefusal):
        store.read(None, lambda q: store_admit(q, 'credential', digest, plan.imported_at))
    assert store.read(None, lambda q: store_internal_admit(q, digest, plan.imported_at)).mode == 'internal'
    with pytest.raises(RuntimeRefusal):
        store.read(None, lambda q: store_internal_admit(q, digest, '2030-01-01T00:00:00.000000Z'))


def test_import_mode_is_part_of_reviewed_plan():
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import ImportError, apply, prepare
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    plan = prepare(source([token()]), deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now,
                   auth_mode='off')
    assert plan.report['auth_mode'] == 'off'
    from uuid import UUID
    assert UUID(plan.report['instance_id']).version == 4 and plan.report['instance_id'] != deployment
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    plan.report['auth_mode'] = 'on'
    with pytest.raises(ImportError, match='^import_review_mismatch$'):
        apply(FakeAuthority(deployment), plan, plan.review_sha256, audit)
    plan.report['auth_mode'] = 'off'
    store = FakeAuthority(deployment)
    apply(store, plan, plan.review_sha256, audit)
    assert store.read(None, lambda q: (q.auth_mode, q.auth_mode_epoch)) == ('off', 1) and store.verify_audit()
    assert store.read(None, lambda q: q.instance_id) == plan.report['instance_id']


def test_import_records_mesh_inventory_and_refuses_mesh_in_local_mode():
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import ImportError, apply, prepare
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    plan = prepare(source([token()]), deployment_id=deployment, tenant_id=tenant, spaces=('team',),
                   mesh_spaces=('team',), now=now)
    assert plan.report['mesh_spaces'] == ['team']
    assert plan.rows['spaces'][0]['mesh_bound'] == 1
    store = FakeAuthority(deployment)
    event = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    apply(store, plan, plan.review_sha256, event)
    assert store.read(tenant, lambda q: q.get('spaces', ('team',)))['mesh_bound'] == 1
    with pytest.raises(ImportError, match='^import_mesh_off_unsafe$'):
        prepare(source([token()]), deployment_id=deployment, tenant_id=tenant, spaces=('team',),
                mesh_spaces=('team',), now=now, auth_mode='off')


async def test_upgrade_cli_dry_run_apply_and_resume(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from live_mem.upgrade_cli import import_v2_command
    from live_mem.core import storage as storage_module, embedded_secret
    from hivemind_authority.schema import open_sqlite
    from live_mem.core.storage_probe import StorageProbe, ProbeResult
    from hashlib import sha256
    secret = 'internal-secret-for-upgrade-test'
    bearer = 'legacy-mcp-bearer-for-test'
    legacy_hash = 'sha256:' + sha256(bearer.encode()).hexdigest()
    data = source([token(hash=legacy_hash, space_ids=['team', 'gone']),
                   token(hash='sha256:' + sha256(secret.encode()).hexdigest(), email='', name='internal')])
    class Storage:
        def __init__(self):
            self.objects = {'_system/tokens.json': data, 'team/_meta.json': b'{}'}
            self.reads = []
            self.fail_archive = False
            self.fail_read = None
            self.pages = 0
        async def list_exact_page(self, prefix, *, start_after, max_keys):
            # Two keys per page whatever is asked: the whole inventory below is
            # read over many pages, never in one listing (#3748).
            assert prefix == ''
            self.pages += 1
            rows = [SimpleNamespace(key=key) for key in sorted(self.objects) if key > start_after]
            return rows[:min(max_keys, 2)], len(rows) > 2
        async def read_exact_bytes(self, key, *, max_bytes):
            self.reads.append(key)
            if self.fail_read == key:
                raise RuntimeError('synthetic storage read failure')
            return self.objects.get(key)
        def begin_conditional_put(self, key, content, *, max_bytes, content_type, if_none_match):
            async def wait_local():
                if key in self.objects:
                    raise RuntimeError('exact_io_condition_failed')
                self.objects[key] = content
                if self.fail_archive and key == '_system/archive/tokens-1.6.json':
                    self.fail_archive = False
                    raise RuntimeError('ambiguous archive reply')
            return SimpleNamespace(wait_local=wait_local)
        async def close_exact_io(self):
            pass
        async def close_legacy_io(self):
            pass
    storage = Storage()
    qualified_import_storage(storage)
    async def qualified(self):
        return ProbeResult(True, None, '_system/storage-probes/test/')
    monkeypatch.setattr(StorageProbe, 'establish', qualified)
    monkeypatch.setattr(storage_module, 'get_storage', lambda: storage)
    monkeypatch.setattr(embedded_secret, 'resolve_embedded_token', lambda settings, *, generate: secret)
    monkeypatch.setattr('live_mem.config.get_settings', lambda: SimpleNamespace(hivemind_auth='on'))
    report, target = tmp_path / 'report.json', tmp_path / 'authority.sqlite'
    args = SimpleNamespace(report=str(report), store_path=str(target), confirm_stopped=True, resume=False, dry_run=True)
    args.instance_id = '00000000-0000-4000-8000-000000000211'
    from hivemind_authority.import_v2 import ImportError
    for metadata in (b'{"owner_user_id":"private-owner"}', b'{"kind":"personal"}',
                     b'{"owner_user_id":"private-owner","owner_user_id":null}', b'{}',
                     b'{"space_id":"other","created_at":"2026-01-01T00:00:00Z"}',
                     b'{"space_id":"team","created_at":"invalid"}'):
        storage.objects['team/_meta.json'] = metadata
        with pytest.raises(ImportError, match='^import_space$'):
            await import_v2_command(args)
        assert not report.exists() and not target.exists()
    storage.objects['team/_meta.json'] = b'{"space_id":"team","created_at":"2026-01-01T00:00:00Z"}'
    # Existing v1 SHORT receipt codec creates a representative live note and terminal.
    from live_mem.core import short_event as ev
    from uuid import UUID
    agent = str(UUID(int=33, version=4))
    event = ev.parse_event_id(f'v1:1793650000000:{UUID(int=34, version=4)}')
    marker = ev.marker_value(agent, event.digest, ev.incarnation(storage.objects['team/_meta.json'], 'team'))
    content = ev.render_note('team', agent, ev.parse_payload('observation', 'note body', ''), event.ms, marker)
    note_key = ev.note_key('team', agent, 'observation', event.ms, str(UUID(int=35, version=4)))
    terminal_key = ev.terminal_key('team', marker['incarnation_sha256'], agent, event.digest)
    storage.objects[note_key] = content.encode()
    storage.objects['other/_meta.json'] = b'{"space_id":"other","created_at":"2026-01-01T00:00:00Z"}'
    storage.objects['other/live/unsettled.txt'] = content.encode()
    storage.objects['team/live/ordinary.md'] = b'---\ncategory: observation\n---\n\nordinary'
    with pytest.raises(ImportError, match='^import_unresolved_receipts$') as rejected:
        await import_v2_command(args)
    assert rejected.value.notes == {'other': ['other/live/unsettled.txt'], 'team': [note_key]}
    assert not report.exists() and not target.exists()
    del storage.objects['other/_meta.json'], storage.objects['other/live/unsettled.txt']
    storage.fail_read = note_key
    with pytest.raises(ImportError, match='^import_unresolved_receipts$') as rejected:
        await import_v2_command(args)
    assert rejected.value.notes == {'team': [note_key]}
    storage.fail_read = None
    terminal = ev.terminal_record(b'admission', event, 'committed', event.ms,
        dict(key=note_key, sha256=sha256(content.encode()).hexdigest(), body_sha256=ev.body_digest(content)),
        dict(kind='note', etag='"revision"'))
    storage.objects[terminal_key] = ev.encode(dict(terminal, note=dict(terminal['note'], body_sha256='b' * 64)))
    with pytest.raises(ImportError, match='^import_unresolved_receipts$'):
        await import_v2_command(args)
    storage.objects[note_key] = content.replace('\n---\n\n', '\n').encode()
    storage.objects[terminal_key] = ev.encode(terminal)
    with pytest.raises(ImportError, match='^import_unresolved_receipts$'):
        await import_v2_command(args)
    storage.objects[note_key] = content.encode()
    storage.objects[terminal_key] = ev.encode(terminal)
    storage.objects[terminal_key] = ev.encode(dict(terminal, note=dict(terminal['note'], sha256='c' * 64)))
    with pytest.raises(ImportError, match='^import_unresolved_receipts$'):
        await import_v2_command(args)
    storage.objects[terminal_key] = ev.encode(terminal)
    storage.objects['team/_meta.json'] = b'{"space_id":"team","created_at":"2026-02-01T00:00:00Z"}'
    with pytest.raises(ImportError, match='^import_unresolved_receipts$'):
        await import_v2_command(args)
    storage.objects['team/_meta.json'] = b'{"space_id":"team","created_at":"2026-01-01T00:00:00Z"}'
    storage.fail_read = terminal_key
    with pytest.raises(ImportError, match='^import_unresolved_receipts$') as rejected:
        await import_v2_command(args)
    assert rejected.value.notes == {'team': [note_key]}
    storage.fail_read = None
    args.report = str(tmp_path / 'mesh-report.json')
    storage.objects['team/_hivemind/membership.json'] = b'{}'
    storage.objects['orphan/live/note.md'] = b'preserved data'
    pages = storage.pages
    mesh_report = await import_v2_command(args)
    assert storage.pages - pages >= len(storage.objects) // 2  # one walk, two keys per page
    assert mesh_report['report']['mesh_spaces'] == ['team']
    assert mesh_report['report']['orphan_spaces'] == ['orphan']
    assert json.loads((tmp_path / 'mesh-report.json').read_text())['orphan_spaces'] == ['orphan']
    args.dry_run = False
    storage.objects['another/live/note.md'] = b'more data'
    with pytest.raises(ImportError, match='^import_space_changed$'):
        await import_v2_command(args)
    assert not target.exists()
    del storage.objects['another/live/note.md'], storage.objects['orphan/live/note.md']
    del storage.objects['team/_hivemind/membership.json']
    with pytest.raises(ImportError, match='^import_space_changed$'):
        await import_v2_command(args)
    assert not target.exists()
    # #2810: a 1.6 metadata file with its free owner label, now the space's "created by".
    labelled = json.dumps(dict(space_id='team', description='Team', owner='Alice (1.6 label)',
                               created_at='2026-01-01T00:00:00Z'), indent=2).encode()
    storage.objects['team/_meta.json'] = labelled
    args.report, args.dry_run = str(report), True
    first = await import_v2_command(args)
    assert first['status'] == 'dry-run' and not target.exists()
    stale = [dict(name='agent', space='gone', level='write')]
    strip = lambda rows: [{k: v for k, v in row.items() if k != 'agent_id'} for row in rows]
    assert strip(first['report']['dropped_space_references']) == stale
    assert strip(json.loads(report.read_text())['report']['dropped_space_references']) == stale
    assert not (tmp_path / 'oidc').exists() and not (tmp_path / 'local').exists()
    assert json.loads(report.read_bytes())['instance_id'] == args.instance_id
    assert report.stat().st_mode & 0o777 == 0o600 and secret.encode() not in report.read_bytes()
    args.dry_run = False
    del storage.objects[note_key]
    storage.objects['team/_meta.json'] = b'{"space_id":"team","created_at":"2026-02-01T00:00:00Z"}'
    with pytest.raises(ImportError, match='^import_space_changed$'):
        await import_v2_command(args)
    assert not target.exists()
    storage.objects['team/_meta.json'] = labelled
    storage.objects[note_key] = content.encode()
    storage.objects[terminal_key] = ev.encode(dict(terminal, outcome='rejected'))
    with pytest.raises(ImportError, match='^import_unresolved_receipts$') as rejected:
        await import_v2_command(args)
    assert rejected.value.notes == {'team': [note_key]}
    assert '_system/archive/tokens-1.6.importing' not in storage.objects
    storage.objects[terminal_key] = ev.encode(terminal)
    args.instance_id = '00000000-0000-4000-8000-000000000212'
    with pytest.raises(ImportError, match='^import_review_mismatch$'):
        await import_v2_command(args)
    assert not target.exists()
    args.instance_id = '00000000-0000-4000-8000-000000000211'
    original_report = report.read_bytes()
    invalid_report = json.loads(original_report)
    invalid_report['run_id'] = 'invalid'
    report.write_text(json.dumps(invalid_report))
    with pytest.raises(ImportError, match='^import_report$'):
        await import_v2_command(args)
    assert not target.exists()
    report.write_bytes(original_report)
    storage.objects['_system/tokens.json'] = source([token(hash=legacy_hash, name='changed'),
        token(hash='sha256:' + sha256(secret.encode()).hexdigest(), email='', name='internal')])
    with pytest.raises(ImportError, match='^import_review_mismatch$'):
        await import_v2_command(args)
    assert not target.exists()
    storage.objects['_system/tokens.json'] = data
    # Simulate interruption after creating the empty SQLite file, before either
    # private store. A reservation or partial directory must never be adopted.
    from hivemind_authority.sqlite import SQLiteAuthority
    deployment = json.loads(report.read_bytes())['deployment_id']
    SQLiteAuthority(target, deployment).close()
    args.resume = True
    reservation = '_system/archive/tokens-1.6.importing'
    storage.objects[reservation] = b'foreign reservation'
    with pytest.raises(ImportError, match='^import_target$'):
        await import_v2_command(args)
    assert not (tmp_path / 'oidc').exists() and not (tmp_path / 'local').exists()
    del storage.objects[reservation]
    (tmp_path / 'local').mkdir(mode=0o700)
    from live_mem.core.auth_private_stores import PrivateStoreError
    with pytest.raises(PrivateStoreError, match='^private_store_missing$'):
        await import_v2_command(args)
    (tmp_path / 'local').rename(tmp_path / 'retained-partial-local')
    storage.fail_archive = True
    with pytest.raises(ImportError, match='^import_archive_uncertain$'):
        await import_v2_command(args)
    assert target.exists()
    from live_mem.core.auth_private_stores import open_private_stores, PrivateStoreError
    deployment = json.loads(report.read_bytes())['deployment_id']
    private = open_private_stores(tmp_path, deployment)
    private.close()
    (tmp_path / 'local').rename(tmp_path / 'retained-local')
    args.resume = True
    with pytest.raises(PrivateStoreError, match='^private_store_missing$'):
        await import_v2_command(args)
    assert not (tmp_path / 'local').exists()
    (tmp_path / 'retained-local').rename(tmp_path / 'local')
    storage.reads.clear()
    args.resume = True
    result = await import_v2_command(args)
    assert result['status'] == 'imported'
    # #2810: the import writes nothing inside a space prefix; the label stays as recorded.
    assert storage.objects['team/_meta.json'] == labelled
    from live_mem.core.space import created_by_view
    # Shown as the legacy label: a 1.6 space has no creation grant (#2810).
    assert created_by_view(json.loads(labelled)) == {'created_by': {'source': 'legacy_owner', 'kind': None, 'id': None, 'name': 'Alice (1.6 label)'}}
    assert strip(result['report']['dropped_space_references']) == stale
    # #1796: written next to the store on the Core volume, not next to the report.
    assert not (report.parent / 'graph.env').exists()
    graph_env = target.parent / 'graph' / 'graph.env'
    assert graph_env.stat().st_mode & 0o777 == 0o600
    assert secret.encode() in graph_env.read_bytes() and secret not in json.dumps(result)
    assert '_system/tokens.json' not in storage.reads
    store = open_sqlite(target, supported_version=AUTHORITY_SCHEMA_VERSION)
    assert store.read(None, lambda q: len(q.scan('users'))) == 1 and store.verify_audit()
    assert not store.read(None, lambda q: q.scan('local_challenges'))
    import sqlite3
    with sqlite3.connect(f'file:{target}?mode=ro', uri=True) as raw:
        row = raw.execute("SELECT detail FROM audit_events WHERE action = 'import_v2'").fetchone()
    assert json.loads(row[0])['dropped_space_references'] == 1
    assert {g['scope_id'] for g in store.read(store.read(None, lambda q: q.default_tenant_id), lambda q: q.scan('grants'))} == {'team'}
    assert store.read(None, lambda q: q.instance_id) == args.instance_id
    from datetime import datetime
    imported_space = store.read(store.read(None, lambda q: q.default_tenant_id), lambda q: q.get('spaces', ('team',)))
    assert datetime.fromisoformat(imported_space['created_at']) == datetime.fromisoformat(
        json.loads(storage.objects['team/_meta.json'])['created_at'])
    from live_mem.auth.middleware import AuthMiddleware
    from live_mem.config import Settings
    from live_mem.core import auth_runtime
    runtime = auth_runtime.AuthRuntime(Settings.model_construct(), storage, None, lambda: '2026-11-03T14:00:00.000000Z', authority=store)
    runtime.state = 'ready'
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)
    info = await AuthMiddleware(None)._validate_token(bearer)
    assert info is not None and set(runtime.managed_actions(info, 'team')) >= {'read', 'write'}
    store.close()
    # Restart the imported image using the real startup path and private stores.
    class Jobs:
        def start(self): pass
        async def stop(self): pass
        async def close(self): pass
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    store = open_sqlite(target, supported_version=AUTHORITY_SCHEMA_VERSION)
    runtime = auth_runtime.AuthRuntime(Settings.model_construct(authority_store_path=str(target)), storage,
                                       None, lambda: now, authority=store)
    context = auth_runtime.make_authority_context(store, storage, image_digest='sha256:' + 'a' * 64,
                                                 storage_mode='sqlite', jobs_factory=lambda *a, **kw: Jobs())
    await runtime.start(authority_context=context)
    assert runtime.state == 'ready' and runtime.native.human is not None
    await runtime.close()
    storage.reads.clear()
    args.resume = True
    assert (await import_v2_command(args))['status'] == 'already-imported'
    assert '_system/tokens.json' not in storage.reads
    from hivemind_authority.import_v2 import prepare
    recorded = json.loads(report.read_bytes())
    different = '00000000-0000-4000-8000-000000000212'
    changed_plan = prepare(data, deployment_id=recorded['deployment_id'], tenant_id=recorded['tenant_id'],
                           spaces=tuple(recorded['spaces']), now=recorded['imported_at'], internal_secret=secret,
                           auth_mode='on', instance_id=different, space_created_at=recorded['space_created_at'])
    recorded['instance_id'], recorded['report'] = different, changed_plan.report
    report.write_text(json.dumps(recorded))
    args.instance_id = None
    with pytest.raises(ImportError, match='^import_review_mismatch$'):
        await import_v2_command(args)
    recorded['instance_id'] = '00000000-0000-4000-8000-000000000211'
    changed_plan = prepare(data, deployment_id=recorded['deployment_id'], tenant_id=recorded['tenant_id'],
                           spaces=('other', 'team'), now=recorded['imported_at'], internal_secret=secret,
                           auth_mode='on', instance_id=recorded['instance_id'],
                           space_created_at=recorded['space_created_at'] | {'other': recorded['imported_at']})
    recorded['spaces'], recorded['report'] = ['other', 'team'], changed_plan.report
    recorded['space_created_at']['other'] = recorded['imported_at']
    report.write_text(json.dumps(recorded))
    with pytest.raises(ImportError, match='^import_reservation_mismatch$'):
        await import_v2_command(args)


def test_upgrade_cli_requires_explicit_offline_confirmation(monkeypatch, capsys):
    from live_mem import upgrade_cli
    calls = []
    async def run(args):
        calls.append(args)
        return {'status': 'dry-run'}
    monkeypatch.setattr(upgrade_cli, 'import_v2_command', run)
    base = ['import-v2', '--report', '/private/report.json', '--store-path', '/data/authority.sqlite', '--dry-run']
    with pytest.raises(SystemExit):
        upgrade_cli.main(base)
    assert not calls
    assert upgrade_cli.main(base + ['--confirm-stopped']) == 0
    assert calls[0].dry_run and json.loads(capsys.readouterr().out)['status'] == 'dry-run'
    from hivemind_authority.import_v2 import ImportError
    async def unresolved(args):
        error = ImportError('import_unresolved_receipts')
        error.notes = {'team': ['team/live/note.md']}
        raise error
    monkeypatch.setattr(upgrade_cli, 'import_v2_command', unresolved)
    assert upgrade_cli.main(base + ['--confirm-stopped']) == 1
    assert json.loads(capsys.readouterr().out) == {'refused': 'import_unresolved_receipts',
                                                   'notes': {'team': ['team/live/note.md']}}
    # #1824: the storage witness code is printed next to the generic refusal; free text never is.
    for detail, printed in (('storage_replace_unqualified', True), ('raw backend detail', False)):
        async def unqualified(args, detail=detail):
            error = ImportError('import_storage_unqualified')
            error.diagnostic = detail
            raise error
        monkeypatch.setattr(upgrade_cli, 'import_v2_command', unqualified)
        assert upgrade_cli.main(base + ['--confirm-stopped']) == 1
        assert json.loads(capsys.readouterr().out) == dict(refused='import_storage_unqualified',
                                                           **({'diagnostic': detail} if printed else {}))


def qualified_import_storage(storage):
    """Equip existing exact-object doubles with revision reads and a qualified probe."""
    from hashlib import sha256
    from types import SimpleNamespace
    from live_mem.core.storage_probe import ProbeResult, StorageProbe
    async def observation(key, *, max_bytes):
        value = await storage.read_exact_bytes(key, max_bytes=max_bytes)
        return None if value is None else SimpleNamespace(content=value, etag=sha256(value).hexdigest())
    async def attributes(key, *, if_match):
        value = storage.objects.get(key)
        return {} if value is not None and sha256(value).hexdigest() == if_match else None
    storage.read_exact_observation, storage.read_exact_attributes = observation, attributes
    probe = StorageProbe(storage)
    async def establish():
        return ProbeResult(True, None, '_system/storage-probes/test/')
    probe.establish = establish
    return probe


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['before-archive', 'after-archive', 'foreign', 'missing', 'after-commit'])
async def test_resume_reserved_import_after_interruption(stage):
    from types import SimpleNamespace
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import ImportError, apply_held, prepare
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    data = source([token()])
    plan = prepare(data, deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now)
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    store = FakeAuthority(deployment)
    class Barrier:
        async def verify(self):
            return True
    class Storage:
        def __init__(self):
            self.objects, self.reads = {'_system/tokens.json': data}, []
        async def read_exact_bytes(self, key, *, max_bytes):
            self.reads.append(key)
            return self.objects.get(key)
        def begin_conditional_put(self, key, content, *, max_bytes, content_type, if_none_match):
            async def wait_local():
                if key in self.objects:
                    raise RuntimeError('exact_io_condition_failed')
                self.objects[key] = content
            return SimpleNamespace(wait_local=wait_local)
    storage = Storage()
    probe = qualified_import_storage(storage)
    reservation = dict(deployment_id=deployment, run_id=audit.event_id, report_sha256=plan.review_sha256,
                       started_at=now)
    if stage == 'foreign':
        reservation['report_sha256'] = '0' * 64
    if stage != 'missing':
        storage.objects['_system/archive/tokens-1.6.importing'] = json.dumps(reservation, sort_keys=True,
                                                                            separators=(',', ':')).encode()
    if stage in ('after-archive', 'after-commit'):
        storage.objects['_system/archive/tokens-1.6.json'] = data
    if stage == 'after-commit':
        from hivemind_authority.import_v2 import apply
        apply(store, plan, plan.review_sha256, audit)
    if stage in ('foreign', 'missing'):
        with pytest.raises(ImportError, match='^import_reservation_mismatch$'):
            await apply_held(store, storage, Barrier(), plan, plan.review_sha256, audit, probe=probe, resume=True)
        assert store.store_version == 0 and '_system/tokens.json' not in storage.reads
        return
    result = await apply_held(store, storage, Barrier(), plan, plan.review_sha256, audit,
                              archive_now=now, probe=probe, resume=True)
    assert result is (stage != 'after-commit')
    assert store.store_version == 3
    assert len(store.read(None, lambda q: q.scan('legacy_imports'))) == 1
    if stage != 'before-archive':
        assert '_system/tokens.json' not in storage.reads


@pytest.mark.parametrize('case', ['success', 'source-changed', 'review-mismatch', 'populated', 'unqualified', 'invalid-audit'])
async def test_stopped_import_archives_before_commit_and_rechecks_source_etag(case):
    from types import SimpleNamespace
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import ImportError, apply_held, prepare
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    data = source([token()])
    plan = prepare(data, deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now)
    store = FakeAuthority(deployment)
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    if case == 'populated':
        store.transact(None, 0, audit, lambda tx: tx.put('tenants', dict(tenant_id=tenant, name='Existing', status='active')))
    class Stopped:
        async def verify(self):
            return True
    class Storage:
        def __init__(self):
            self.objects = {'_system/tokens.json': data}
            self.actions = []
        async def read_exact_bytes(self, key, *, max_bytes):
            self.actions.append(('read', key))
            return self.objects.get(key)
        async def read_exact_observation(self, key, *, max_bytes):
            self.actions.append(('observe', key))
            return SimpleNamespace(content=self.objects[key], etag='"revision"')
        async def read_exact_attributes(self, key, *, if_match):
            self.actions.append(('head', key))
            assert if_match == '"revision"'
            return None if case == 'source-changed' else {'metadata': {}, 'content_type': 'application/json'}
        def begin_conditional_put(self, key, content, *, max_bytes, content_type, if_none_match):
            assert if_none_match == '*'
            self.actions.append(('create', key))
            async def wait_local():
                if key in self.objects:
                    raise RuntimeError('exact_io_condition_failed')
                self.objects[key] = content
            return SimpleNamespace(wait_local=wait_local)
    storage = Storage()
    from live_mem.core.storage_probe import ProbeResult, StorageProbe
    probe = StorageProbe(storage)
    async def establish():
        return ProbeResult(case != 'unqualified', 'storage_replace_unqualified' if case == 'unqualified' else None,
                           '_system/storage-probes/test/')
    probe.establish = establish
    original = store.transact
    def transact(*args):
        assert storage.objects.get('_system/archive/tokens-1.6.json') == data
        assert ('head', '_system/tokens.json') in storage.actions
        return original(*args)
    store.transact = transact
    if case == 'populated':
        with pytest.raises(ImportError, match='^import_target_not_empty$'):
            await apply_held(store, storage, Stopped(), plan, plan.review_sha256, audit, archive_now=now)
        assert '_system/archive/tokens-1.6.json' not in storage.objects
        assert store.store_version == 1
    elif case == 'review-mismatch':
        with pytest.raises(ImportError, match='^import_review_mismatch$'):
            await apply_held(store, storage, Stopped(), plan, 'wrong', audit, archive_now=now)
        assert '_system/archive/tokens-1.6.json' not in storage.objects
        assert store.store_version == 0
    elif case == 'unqualified':
        with pytest.raises(ImportError, match='^import_storage_unqualified$') as refused:
            await apply_held(store, storage, Stopped(), plan, plan.review_sha256, audit, archive_now=now, probe=probe)
        assert refused.value.diagnostic == 'storage_replace_unqualified'
        assert not any(operation == 'create' for operation, _ in storage.actions)
        assert store.store_version == 0
    elif case == 'invalid-audit':
        from dataclasses import replace
        with pytest.raises(ImportError, match='^import_audit$'):
            await apply_held(store, storage, Stopped(), plan, plan.review_sha256,
                             replace(audit, event_id='bad'), archive_now=now, probe=probe)
        assert not any(operation == 'create' for operation, _ in storage.actions)
        assert store.store_version == 0
    elif case == 'source-changed':
        with pytest.raises(ImportError, match='^import_source_changed$'):
            await apply_held(store, storage, Stopped(), plan, plan.review_sha256, audit, archive_now=now, probe=probe)
        assert store.store_version == 0
    else:
        assert await apply_held(store, storage, Stopped(), plan, plan.review_sha256, audit, archive_now=now, probe=probe)
        assert storage.actions.index(('create', '_system/archive/tokens-1.6.importing')) < storage.actions.index(('observe', '_system/tokens.json'))
        assert storage.actions.index(('create', '_system/archive/tokens-1.6.json')) < storage.actions.index(('head', '_system/tokens.json'))
        storage.actions.clear()
        assert not await apply_held(store, storage, Stopped(), plan, plan.review_sha256, audit, archive_now=now)
        assert all(key != '_system/tokens.json' for _, key in storage.actions)


@pytest.mark.parametrize('fault', ['ignore', 'replace'])
async def test_import_real_probe_admits_ignored_conditions_and_rejects_lost_writes(fault):
    """#1827: import-v2 uses the same minimum contract as Core startup."""
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import ImportError, apply_held, prepare
    from hivemind_authority.protocol import Audit
    from live_mem.core.storage_probe import StorageProbe
    from tests.test_storage_probe import ExactStorage
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    data = source([token()])
    plan = prepare(data, deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now)
    store, storage = FakeAuthority(deployment), ExactStorage(fault=fault)
    storage.objects['_system/tokens.json'] = (data, 'source-etag')
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    class Stopped:
        async def verify(self):
            return True
    if fault == 'ignore':
        await apply_held(store, storage, Stopped(), plan, plan.review_sha256, audit, probe=StorageProbe(storage))
        assert store.read(None, lambda q: q.get('legacy_imports', ('1.6',)))['archived_at'] is not None
        assert storage.objects['_system/archive/tokens-1.6.json'][0] == data
    else:
        with pytest.raises(ImportError, match='^import_storage_unqualified$') as refused:
            await apply_held(store, storage, Stopped(), plan, plan.review_sha256, audit, probe=StorageProbe(storage))
        assert refused.value.diagnostic == 'storage_replace_unqualified'
        assert store.store_version == 0
        assert '_system/archive/tokens-1.6.importing' not in storage.objects
        assert '_system/archive/tokens-1.6.json' not in storage.objects
    assert storage.objects['_system/tokens.json'] == (data, 'source-etag')


def test_parse_legacy_source_preserves_credential_and_normalizes_expiry():
    from hivemind_authority.import_v2 import parse_source
    parsed = parse_source(source([token()]))
    assert parsed[0].secret_hash == token()['hash']
    assert parsed[0].not_after == '2030-01-01T00:00:00.000000Z'
    assert token()['hash'] not in repr(parsed)


def test_import_accepts_a_registry_serialized_by_the_legacy_token_model():
    from hashlib import sha256
    from live_mem.core.models import TokenInfo, TokensStore
    from hivemind_authority.import_v2 import prepare

    internal_secret = 'synthetic-internal-secret'
    legacy = TokensStore(tokens=[
        TokenInfo(**token(created_at='2024-01-01T00:00:00Z', last_used_at='2025-01-01T00:00:00Z')),
        TokenInfo(**token(hash='sha256:' + 'b' * 64, email='', name='service',
                          permissions=['admin'], space_ids=[], expires_at=None)),
        TokenInfo(**token(hash='sha256:' + 'c' * 64, name='second', email='ops@EXAMPLE.org',
                          permissions=['manage'], space_ids=['team', 'other'], expires_at=None)),
        TokenInfo(**token(hash='sha256:' + 'd' * 64, name='human-admin',
                          permissions=['admin'], space_ids=[], expires_at=None)),
        TokenInfo(**token(hash='sha256:' + 'e' * 64, name='expired', email='',
                          permissions=['read'], expires_at='2025-01-01T00:00:00Z')),
        TokenInfo(**token(hash='sha256:' + 'f' * 64, name='revoked', email='',
                          permissions=['write'], revoked=True, expires_at=None)),
        TokenInfo(**token(hash='sha256:' + sha256(internal_secret.encode()).hexdigest(),
                          name='internal-long', email='', expires_at=None)),
    ])
    plan = prepare(legacy.model_dump_json().encode(),
                   deployment_id='00000000-0000-0000-0000-000000000001',
                   tenant_id='00000000-0000-0000-0000-000000000002', spaces=('team', 'other'),
                   now='2026-11-02T20:00:00.000000Z', internal_secret=internal_secret)
    assert len(plan.rows['users']) == 1
    assert len(plan.rows['agents']) == len(plan.rows['credentials']) == 7
    assert plan.rows['credentials'][0]['not_after'] == '2030-01-01T00:00:00.000000Z'
    assert plan.rows['agent_operator_grants'][0]['agent_id'] == plan.rows['agents'][1]['agent_id']
    assert plan.report['imported_operators'][0]['name'] == 'service'
    assert plan.report['pending_users'] == ['ops@example.org']
    assert plan.rows['agents'][0]['owner_user_id'] == plan.rows['agents'][2]['owner_user_id']
    assert plan.rows['operator_grants'][0]['user_id'] == plan.rows['users'][0]['user_id']
    assert plan.rows['credentials'][4]['not_after'] < plan.imported_at
    assert plan.rows['credentials'][5]['revoked_at'] == plan.imported_at
    assert plan.rows['credentials'][6]['kind'] == 'internal'
    assert {row['level'] for row in plan.rows['grants']} == {'read', 'write', 'manage'}
    assert {row['scope_id'] for row in plan.rows['grants']} == {'team', 'other'}
    assert 'last_used_at' not in repr(plan.rows)


@pytest.mark.parametrize('payload', [
    b'{"version":2,"version":3,"tokens":[]}',
    b'{"version":3,"tokens":[]}',
    source([token(), token()]),
    source([token(expires_at='not-a-date')]),
    source([token(permissions=['admin'], space_ids=['team'])]),
    source([token(permissions=['read', 'read'])]),
    source([token(space_ids=['../bad'])]),
    source([token(revoked='false')]),
    source([token(name='\ud800')]),
    source([token(unexpected='data')]),
])
def test_parse_rejects_unsafe_or_ambiguous_input(payload):
    from hivemind_authority.import_v2 import ImportError
    from hivemind_authority.import_v2 import parse_source
    with pytest.raises(ImportError, match='^import_source$'):
        parse_source(payload)


def test_dry_run_maps_shared_owner_and_system_operator_without_exposing_hashes():
    from hivemind_authority.import_v2 import prepare
    rows = [token(), token(hash='sha256:' + 'b' * 64, name='second', email='ops@EXAMPLE.ORG', permissions=['manage']),
            token(hash='sha256:' + 'c' * 64, name='system-admin', email='',
                  permissions=['admin'], space_ids=[])]
    plan = prepare(source(rows), deployment_id='00000000-0000-0000-0000-000000000001',
                   tenant_id='00000000-0000-0000-0000-000000000002', spaces=('team',),
                   now='2026-11-02T20:00:00.000000Z')
    assert len(plan.rows['users']) == 1 and len(plan.rows['agents']) == 3
    assert len(plan.rows['credentials']) == 3
    grants = plan.rows['grants']
    assert sorted((g['subject_kind'], g['level']) for g in grants) == [
        ('agent', 'manage'), ('agent', 'write'), ('user', 'manage')]
    assert len(plan.rows['agent_operator_grants']) == 1
    assert plan.report['pending_users'] == ['ops@example.org']
    assert plan.report['imported_operators'][0]['name'] == 'system-admin'
    assert all(row['hash'] not in repr(plan.report) for row in rows)
    with_orphan = prepare(source(rows), deployment_id=plan.deployment_id, tenant_id=plan.tenant_id,
        spaces=('team',), now=plan.imported_at, instance_id=plan.report['instance_id'],
        orphan_spaces=('orphan',))
    assert with_orphan.report['orphan_spaces'] == ['orphan']
    assert with_orphan.review_sha256 != plan.review_sha256


@pytest.mark.parametrize('order', ['mixed_first', 'lowercase_first'])
def test_import_merges_email_local_part_case_variants_into_one_user(order):
    # ADR-0038 (#2977): emails compare case-insensitively, so 1.6 tokens whose
    # addresses differ only by case belong to one user. This replaces the
    # former split of distinct local-part cases.
    from uuid import UUID, uuid5
    from hivemind_authority.import_v2 import prepare
    rows = [token(email=' Ops@Example.org', permissions=['admin'], space_ids=[], revoked=True),
            token(hash='sha256:' + 'b' * 64, email='OPS@example.org', permissions=['admin'], space_ids=[]),
            token(hash='sha256:' + 'c' * 64, email='ops@example.org', permissions=['read'], space_ids=['other']),
            token(hash='sha256:' + 'd' * 64, email='ops@example.org', permissions=['manage'], space_ids=['solo'],
                  revoked=True),
            token(hash='sha256:' + 'e' * 64, email='other@example.org')]
    if order == 'lowercase_first':
        rows = rows[2:4] + rows[:2] + rows[4:]
    deployment = '00000000-0000-0000-0000-000000000001'
    plan = prepare(source(rows), deployment_id=deployment,
                   tenant_id='00000000-0000-0000-0000-000000000002', spaces=('other', 'solo', 'team'),
                   now='2026-11-02T20:00:00.000000Z')
    users = {row['email_normalized']: row for row in plan.rows['users']}
    assert sorted(users) == ['ops@example.org', 'other@example.org']
    merged = users['ops@example.org']
    # The key is folded whatever the order; the display is the first token's
    # spelling; user_id derives from the folded key.
    assert merged['email'] == (' Ops@Example.org' if order == 'mixed_first' else 'ops@example.org')
    assert merged['user_id'] == str(uuid5(UUID(deployment), 'user\x1fops@example.org'))
    assert [row['user_id'] for row in plan.rows['tenant_members']].count(merged['user_id']) == 1
    owned = [agent for agent in plan.rows['agents'] if agent['owner_user_id'] == merged['user_id']]
    assert len(owned) == 4
    owner_grants = {row['scope_id']: (row['level'], row['revoked_at']) for row in plan.rows['grants']
                    if row['subject_kind'] == 'user' and row['subject_id'] == merged['user_id']}
    # Existing max-level rule on the merged user: the active admin variant
    # gives manage everywhere; revoked rows never elevate.
    assert owner_grants == {'other': ('manage', None), 'solo': ('manage', None), 'team': ('manage', None)}
    # A revoked admin variant must not hide the active admin on another variant.
    assert plan.rows['operator_grants'] == [dict(user_id=merged['user_id'], created_by=None, revoked_at=None)]
    assert plan.report['pending_users'] == ['ops@example.org', 'other@example.org']
    assert plan.report['merged_email_variants'] == [dict(
        email='ops@example.org', variants=['OPS@example.org', 'Ops@Example.org', 'ops@example.org'])]


def test_import_revoked_variants_keep_inactive_operator_and_grants():
    from hivemind_authority.import_v2 import prepare
    rows = [token(email='Ops@example.org', permissions=['admin'], space_ids=[], revoked=True),
            token(hash='sha256:' + 'b' * 64, email='ops@EXAMPLE.org', permissions=['write'], revoked=True)]
    plan = prepare(source(rows), deployment_id='00000000-0000-0000-0000-000000000001',
                   tenant_id='00000000-0000-0000-0000-000000000002', spaces=('team',),
                   now='2026-11-02T20:00:00.000000Z')
    user_id, = [row['user_id'] for row in plan.rows['users']]
    assert plan.rows['operator_grants'] == [dict(user_id=user_id, created_by=None, revoked_at='2026-11-02T20:00:00.000000Z')]
    owner, = [row for row in plan.rows['grants'] if row['subject_kind'] == 'user']
    assert (owner['level'], owner['revoked_at']) == ('manage', '2026-11-02T20:00:00.000000Z')


def test_import_case_variants_are_bound_by_the_review_digest():
    from uuid import uuid4
    from hivemind_authority.import_v2 import _reviewed_rows, prepare
    def plan_for(rows):
        return prepare(source(rows), deployment_id='00000000-0000-0000-0000-000000000001',
                       tenant_id='00000000-0000-0000-0000-000000000002', spaces=('team',),
                       now='2026-11-02T20:00:00.000000Z', instance_id=instance)
    instance = str(uuid4())
    rows = [token(email='oPs@example.org'), token(hash='sha256:' + 'b' * 64, email='Ops@example.org')]
    # A single mixed-case address is stored folded and lists no variant.
    single = plan_for(rows[:1])
    assert single.rows['users'][0]['email_normalized'] == 'ops@example.org'
    assert single.report['merged_email_variants'] == []
    plan = plan_for(rows)
    assert plan.report['merged_email_variants'] == [dict(email='ops@example.org', variants=['Ops@example.org', 'oPs@example.org'])]
    plan.report['merged_email_variants'][0]['variants'].pop()
    with pytest.raises(Exception, match='import_review_mismatch'):
        _reviewed_rows(plan, plan.review_sha256)


def test_dry_run_retains_revocation_and_maps_email_admin_to_user():
    from hivemind_authority.import_v2 import prepare
    row = token(permissions=['admin'], space_ids=[], revoked=True, expires_at=None)
    plan = prepare(source([row]), deployment_id='00000000-0000-0000-0000-000000000001',
                   tenant_id='00000000-0000-0000-0000-000000000002', spaces=(),
                   now='2026-11-02T20:00:00.000000Z')
    assert plan.rows['credentials'][0]['revoked_at'] == '2026-11-02T20:00:00.000000Z'
    assert plan.rows['credentials'][0]['not_after'] is None
    assert plan.rows['operator_grants'][0]['user_id'] == plan.rows['users'][0]['user_id']
    assert plan.rows['operator_grants'][0]['revoked_at'] == '2026-11-02T20:00:00.000000Z'
    assert plan.rows['agent_operator_grants'] == []
    assert plan.report['imported_operators'] == []


@pytest.mark.parametrize(('revoked', 'expires_at', 'grant_revoked'), [
    (False, None, False),
    (True, None, True),
    (False, '2026-11-01T20:00:00Z', True),
])
def test_import_commits_system_operator_and_its_bearer_hash(revoked, expires_at, grant_revoked):
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import apply, prepare
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    legacy = token(email='', name='system-operator', permissions=['admin'], space_ids=[],
                   revoked=revoked, expires_at=expires_at)
    plan = prepare(source([legacy]), deployment_id=deployment, tenant_id=tenant, spaces=(), now=now)
    store = FakeAuthority(deployment)
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    assert apply(store, plan, plan.review_sha256, audit)
    assert store.read(None, lambda q: q.default_tenant_id) == tenant
    credential = store.read(None, lambda q: q.resolve('credential', legacy['hash']))
    grant = store.read(None, lambda q: q.get('agent_operator_grants', (credential['principal_id'],)))
    assert grant['origin'] == 'import_1_6' and (grant['revoked_at'] is not None) == grant_revoked
    assert plan.report['imported_operators'] == [dict(agent_id=credential['principal_id'], name='system-operator')]
    assert (credential['revoked_at'] is not None) == revoked
    assert credential['not_after'] == ('2026-11-01T20:00:00.000000Z' if expires_at else None)
    assert store.verify_audit() and not apply(store, plan, plan.review_sha256, audit)


def test_first_loader_snapshot_includes_instance_scoped_import_receipt():
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import apply, prepare
    from hivemind_authority.loader import SnapshotLoader
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    plan = prepare(source([token()]), deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now)
    store = FakeAuthority(deployment)
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    apply(store, plan, plan.review_sha256, audit)
    loader = SnapshotLoader(store)
    snapshot = loader.load()
    assert snapshot.store_version == 1 and len(snapshot.tables['legacy_imports']) == 1
    assert snapshot.tables['legacy_imports'][0]['source_sha256'] == plan.source_sha256
    assert len(snapshot.tables['credentials']) == 1 and loader.load() is snapshot
    with pytest.raises(TypeError):
        snapshot.tables['legacy_imports'][0]['source_sha256'] = 'mutated'
    user = dict(store.read(None, lambda q: q.scan('users'))[0])
    store.transact(None, 1, Audit('00000000-0000-0000-0000-000000000102', now, 'system', deployment,
                                  'system', deployment, 'activate', 'user', user['user_id'], 'success'),
                   lambda tx: tx.put('users', user | {'status': 'active'}))
    refreshed = loader.load()
    assert refreshed is not snapshot and refreshed.store_version == 2
    assert refreshed.tables['users'][0]['status'] == 'active' and snapshot.tables['users'][0]['status'] == 'pending'


@pytest.mark.asyncio
async def test_imported_system_operator_bearer_retains_mcp_rights_and_revocation(monkeypatch):
    import hashlib
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import apply, prepare
    from hivemind_authority.protocol import Audit
    from live_mem.auth.middleware import AuthMiddleware
    from live_mem.config import Settings
    from live_mem.core import auth_runtime
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    secret = 'synthetic-system-operator-test-only'
    legacy = token(hash='sha256:' + hashlib.sha256(secret.encode()).hexdigest(), email='',
                   name='system-operator', permissions=['admin'], space_ids=[])
    plan = prepare(source([legacy]), deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now)
    store = FakeAuthority(deployment)
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    apply(store, plan, plan.review_sha256, audit)
    runtime = auth_runtime.AuthRuntime(Settings.model_construct(), None, None, lambda: now, authority=store)
    runtime.state = 'ready'
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)
    middleware = AuthMiddleware(None)
    info = await middleware._validate_token(secret)
    assert info is not None
    assert set(runtime.managed_actions(info, 'team')) == {'read', 'write', 'manage'}
    # Counterpart of test_imported_email_admin_bearer_retains_common_space_access:
    # no per-space grant is written, and a space created later is reached too.
    assert plan.rows['grants'] == []
    later = dict(space_id='later', tenant_id=tenant, owner_user_id=None, kind='common', created_at=now,
                 retired_at=None, status='active', status_changed_at=now)
    store.transact(tenant, store.store_version, Audit('00000000-0000-4000-8000-000000000103', now, 'system', deployment,
                                                      'system', deployment, 'space.create', 'space', 'later', 'success'),
                   lambda tx: tx.put('spaces', later))
    assert set(runtime.managed_actions(info, 'later')) == {'read', 'write', 'manage'}
    credential = store.read(None, lambda q: q.resolve('credential', legacy['hash']))
    revoked = dict(credential) | {'revoked_at': now}
    store.transact(tenant, store.store_version, Audit('00000000-0000-0000-0000-000000000102', now, 'system', deployment,
                                  'system', deployment, 'revoke', 'credential', credential['credential_id'], 'success'),
                   lambda tx: tx.put('credentials', revoked))
    assert await middleware._validate_token(secret) is None


def test_revoked_token_does_not_elevate_shared_owner_grant():
    from hivemind_authority.import_v2 import prepare
    rows = [token(permissions=['manage'], revoked=True),
            token(hash='sha256:' + 'b' * 64, permissions=['read'])]
    plan = prepare(source(rows), deployment_id='00000000-0000-0000-0000-000000000001',
                   tenant_id='00000000-0000-0000-0000-000000000002', spaces=('team',),
                   now='2026-11-02T20:00:00.000000Z')
    owner = next(row for row in plan.rows['grants'] if row['subject_kind'] == 'user')
    assert owner['level'] == 'read' and owner['revoked_at'] is None
    retired = next(row for row in plan.rows['grants'] if row['subject_kind'] == 'agent' and row['level'] == 'manage')
    assert retired['revoked_at'] == '2026-11-02T20:00:00.000000Z'


def test_imported_credential_expiry_does_not_revoke_owner_grants():
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import apply, prepare
    from hivemind_authority.protocol import Audit
    from live_mem.core.auth_policy import RuntimeRefusal, store_admit, store_user_actions
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now, expiry = '2026-11-02T20:00:00.000000Z', '2026-11-02T20:01:00.000000Z'
    legacy = token(expires_at=expiry, permissions=['write'])
    plan = prepare(source([legacy]), deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now)
    store = FakeAuthority(deployment)
    apply(store, plan, plan.review_sha256, Audit('00000000-0000-0000-0000-000000000101', now,
        'system', deployment, 'system', deployment, 'import_v2', 'deployment', deployment, 'success'))
    assert store.read(None, lambda q: store_admit(q, 'credential', legacy['hash'], now))
    with pytest.raises(RuntimeRefusal):
        store.read(None, lambda q: store_admit(q, 'credential', legacy['hash'], expiry))
    owner = plan.rows['users'][0]['user_id']
    assert store.read(tenant, lambda q: store_user_actions(q, owner, 'team', allow_pending=True)) == {'read', 'write'}


def test_import_admin_grants_share_owner_without_revoked_elevation():
    from hivemind_authority.import_v2 import prepare
    rows = [token(permissions=['admin'], space_ids=[], revoked=True),
            token(hash='sha256:' + 'b' * 64, permissions=['read']),
            token(hash='sha256:' + 'c' * 64, permissions=['admin'], space_ids=[])]
    plan = prepare(source(rows), deployment_id='00000000-0000-0000-0000-000000000001',
                   tenant_id='00000000-0000-0000-0000-000000000002', spaces=('team', 'other'),
                   now='2026-11-02T20:00:00.000000Z')
    owners = [row for row in plan.rows['grants'] if row['subject_kind'] == 'user']
    assert len(owners) == 2 and all(row['level'] == 'manage' and row['revoked_at'] is None for row in owners)
    assert [(entry['agent_grants'], entry['owner_grants']) for entry in plan.report['admin_grants']] == [(2, 2), (2, 0)]
    assert len(plan.rows['operator_grants']) == 1 and plan.rows['operator_grants'][0]['revoked_at'] is None


def test_dry_run_reports_and_drops_stale_token_space_references():
    from hivemind_authority.import_v2 import prepare
    gone = token(hash='sha256:' + 'b' * 64, name='ghost', email='', space_ids=['gone'], permissions=['read'])
    plan = prepare(source([token(space_ids=['team', 'gone']), gone]),
                   deployment_id='00000000-0000-0000-0000-000000000001',
                   tenant_id='00000000-0000-0000-0000-000000000002', spaces=('team',),
                   now='2026-11-02T20:00:00.000000Z')
    assert [(g['scope_id'], g['level']) for g in plan.rows['grants'] if g['subject_kind'] == 'agent'] == [('team', 'write')]
    assert [(d['name'], d['space'], d['level']) for d in plan.report['dropped_space_references']] == [
        ('agent', 'gone', 'write'), ('ghost', 'gone', 'read')]
    assert len(plan.rows['agents']) == 2 and len(plan.rows['credentials']) == 2
    revoked = prepare(source([token(hash='sha256:' + 'c' * 64, name='old', email='old@example.org', space_ids=['gone'], revoked=True)]),
                      deployment_id='00000000-0000-0000-0000-000000000001',
                      tenant_id='00000000-0000-0000-0000-000000000002', spaces=('team',),
                      now='2026-11-02T20:00:00.000000Z')
    assert [d['space'] for d in revoked.report['dropped_space_references']] == ['gone']
    assert revoked.rows['grants'] == [] and revoked.rows['credentials'][0]['revoked_at'] is not None
    assert token()['hash'] not in repr(plan.report)
    clean = prepare(source([token()]), deployment_id='00000000-0000-0000-0000-000000000001',
                    tenant_id='00000000-0000-0000-0000-000000000002', spaces=('team',),
                    now='2026-11-02T20:00:00.000000Z')
    assert clean.report['dropped_space_references'] == [] and clean.review_sha256 != plan.review_sha256


def test_malformed_space_inventory_still_refuses_import_space():
    from hivemind_authority.import_v2 import ImportError, prepare
    with pytest.raises(ImportError, match='^import_space$'):
        prepare(source([token()]), deployment_id='00000000-0000-0000-0000-000000000001',
                tenant_id='00000000-0000-0000-0000-000000000002', spaces=('team',),
                now='2026-11-02T20:00:00.000000Z', space_created_at={'other': '2026-01-01T00:00:00.000000Z'})


def test_import_transaction_is_idempotent_and_preserves_later_changes():
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import apply, prepare
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    plan = prepare(source([token()]), deployment_id=deployment, tenant_id=tenant,
                   spaces=('team',), now=now)
    store = FakeAuthority(deployment)
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    assert apply(store, plan, plan.review_sha256, audit) is True
    assert store.store_version == 1 and store.verify_audit()
    detail = json.loads(store._db.execute('SELECT detail FROM audit_events').fetchone()[0])
    assert detail['imported_operator'] is False and token()['hash'] not in repr(detail)
    assert detail['dropped_space_references'] == 0
    agent = store.read(tenant, lambda q: q.scan('agents'))[0]
    credential = store.read(None, lambda q: q.resolve('credential', token()['hash']))
    assert credential['principal_id'] == agent['agent_id']
    grant = dict(store.read(tenant, lambda q: q.scan('grants'))[0])
    store.transact(tenant, 1, Audit('00000000-0000-0000-0000-000000000102', now, 'system', deployment,
                                   'system', deployment, 'revoke', 'grant', grant['grant_id'], 'success'),
                   lambda tx: tx.put('grants', grant | {'revoked_at': now}))
    assert apply(store, plan, plan.review_sha256, audit) is False
    assert store.store_version == 2
    assert store.read(tenant, lambda q: q.get('grants', (grant['grant_id'],)))['revoked_at'] == now


def test_import_refuses_review_mismatch_wrong_deployment_and_rolls_back_bad_audit():
    from dataclasses import replace
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import ImportError, apply, prepare
    from hivemind_authority.protocol import Audit, StoreError
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    plan = prepare(source([token()]), deployment_id=deployment, tenant_id=tenant,
                   spaces=('team',), now=now)
    store = FakeAuthority(deployment)
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    with pytest.raises(ImportError, match='^import_review_mismatch$'):
        apply(store, plan, '0' * 64, audit)
    with pytest.raises(ImportError, match='^import_audit$'):
        apply(store, plan, plan.review_sha256, replace(audit, target_id=tenant))
    plan.rows['agents'][0]['name'] = 'changed after review'
    with pytest.raises(ImportError, match='^import_review_mismatch$'):
        apply(store, plan, plan.review_sha256, audit)
    plan.rows['agents'][0]['name'] = 'agent'
    with pytest.raises(ImportError, match='^import_target_not_empty$'):
        apply(FakeAuthority(tenant), plan, plan.review_sha256, audit)
    with pytest.raises(StoreError, match='^input$'):
        apply(store, plan, plan.review_sha256, replace(audit, detail='{"password":"secret"}'))
    assert store.store_version == 0
    assert store.read(None, lambda q: q.scan('users')) == ()
    assert store.read(None, lambda q: q.scan('legacy_imports')) == ()


def test_reviewed_rows_are_stable_while_target_is_checked():
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import apply, prepare
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    plan = prepare(source([token()]), deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now)
    store = FakeAuthority(deployment)
    original_snapshot = store.snapshot
    def changing_snapshot():
        plan.rows['agents'][0]['name'] = 'changed during import'
        plan.report['auth_mode'] = 'off'
        return original_snapshot()
    store.snapshot = changing_snapshot
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    apply(store, plan, plan.review_sha256, audit)
    assert store.read(tenant, lambda q: q.scan('agents'))[0]['name'] == 'agent'
    assert store.read(None, lambda q: q.auth_mode) == 'on'


def test_pending_users_are_listed_after_90_days_without_mutation():
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import apply, pending_users, prepare
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    at = '2026-11-02T20:00:00.000000Z'
    plan = prepare(source([token()]), deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=at)
    store = FakeAuthority(deployment)
    audit = Audit('00000000-0000-0000-0000-000000000101', at, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    apply(store, plan, plan.review_sha256, audit)
    assert pending_users(store, '2027-01-31T19:59:59.000000Z') == []
    assert pending_users(store, '2027-01-31T20:00:00.000000Z') == ['ops@example.org']
    assert store.store_version == 1 and store.read(None, lambda q: q.scan('users'))[0]['status'] == 'pending'
    user = dict(store.read(None, lambda q: q.scan('users'))[0])
    activation = Audit('00000000-0000-0000-0000-000000000102', at, 'system', deployment,
                       'system', deployment, 'activate', 'user', user['user_id'], 'success')
    store.transact(None, 1, activation, lambda tx: tx.put('users', user | {'status': 'active'}))
    assert pending_users(store, '2027-01-31T20:00:00.000000Z') == []
    assert store.read(None, lambda q: q.get('users', (user['user_id'],))) is not None


def test_pending_users_maintenance_cli_reports_without_mutation(tmp_path, capsys):
    from hivemind_authority.import_v2 import apply, prepare
    from hivemind_authority.protocol import Audit
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.core.maintenance_cli import authority_main
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    at = '2000-01-01T00:00:00.000000Z'
    path = tmp_path / 'authority.sqlite'
    store = SQLiteAuthority(path, deployment)
    plan = prepare(source([token()]), deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=at)
    apply(store, plan, plan.review_sha256, Audit('00000000-0000-0000-0000-000000000101', at,
          'system', deployment, 'system', deployment, 'import_v2', 'deployment', deployment, 'success'))
    store.close()
    authority_main(['pending-users', '--store-path', str(path)])
    assert json.loads(capsys.readouterr().out)['pending_users'] == ['ops@example.org']
    authority_main(['email-collisions', '--store-path', str(path)])
    assert json.loads(capsys.readouterr().out)['email_collisions'] == []
    # ADR-0038: a key written before the rule that differs only by case is
    # listed with the imported account, read-only; a deleted one is not.
    store = SQLiteAuthority(path, deployment)
    legacy, deleted = '00000000-0000-4000-8000-000000002981', '00000000-0000-4000-8000-000000002982'
    def seed(tx):
        tx.put('users', dict(user_id=legacy, status='active', origin='local', email='OPS@example.org',
                             email_normalized='OPS@example.org', created_at=at, updated_at=at))
        tx.put('users', dict(user_id=deleted, status='deleted', origin='local', email='Ops@example.org',
                             email_normalized='Ops@example.org', created_at=at, updated_at=at))
    store.transact(None, 1, Audit('00000000-0000-0000-0000-000000000102', at, 'system', deployment, 'system',
                                  deployment, 'seed', 'deployment', deployment, 'success'), seed)
    store.close()
    authority_main(['email-collisions', '--store-path', str(path)])
    imported = plan.rows['users'][0]['user_id']
    assert json.loads(capsys.readouterr().out)['email_collisions'] == [dict(email='ops@example.org', users=sorted([
        dict(user_id=imported, status='pending', origin='import_1_6'),
        dict(user_id=legacy, status='active', origin='local')], key=lambda u: u['user_id']))]
    reopened = SQLiteAuthority(path, deployment)
    assert reopened.store_version == 2 and reopened.verify_audit()
    reopened.close()


def test_oidc_bindings_review_lists_unassigned_claims_without_mutation(tmp_path, capsys, monkeypatch):
    """#2763: bindings a pending install/import account got before #2464 are listed, never revoked.

    The pending-users and email-collisions reports above never look at
    bindings; this oracle is the binding/assignment comparison itself.
    """
    from hivemind_authority.import_v2 import apply, prepare
    from hivemind_authority.protocol import Audit
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.core.maintenance_cli import authority_main
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    at = '2026-11-02T20:00:00.000000Z'
    assigned, other = '00000000-0000-4000-8000-000000002763', '00000000-0000-4000-8000-000000002764'
    install, jit, disabled, unassigned = (f'00000000-0000-4000-8000-00000000277{n}' for n in range(4))
    path = tmp_path / 'authority.sqlite'
    store = SQLiteAuthority(path, deployment)
    plan = prepare(source([token()]), deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=at)
    apply(store, plan, plan.review_sha256, Audit('00000000-0000-0000-0000-000000000101', at,
          'system', deployment, 'system', deployment, 'import_v2', 'deployment', deployment, 'success'))
    imported = plan.rows['users'][0]['user_id']
    def seed(tx):
        for connection_id in (assigned, other):
            tx.put('oidc_connections', dict(connection_id=connection_id, issuer='https://' + connection_id[-4:] + '.example',
                client_id='client', secret_ref='sealed', allowed_email_domains='["example.org"]', status='active'))
        tx.put('users', dict(tx.get('users', (imported,))) | {'status': 'active'})
        for user_id, origin in ((install, 'install'), (jit, 'oidc'), (disabled, 'import_1_6'), (unassigned, 'install')):
            tx.put('users', dict(user_id=user_id, status='active', origin=origin, email=user_id[-4:] + '@example.org',
                                 email_normalized=user_id[-4:] + '@example.org', created_at=at, updated_at=at))
        for connection_id, subject, user_id, status, linked_at in (
                (other, 'claimed-elsewhere', imported, 'active', '2026-11-10T08:00:00.000000Z'),
                (assigned, 'claimed-assigned', install, 'active', '2026-11-11T08:00:00.000000Z'),
                (other, 'jit', jit, 'active', '2026-11-09T08:00:00.000000Z'),
                (other, 'already-revoked', disabled, 'disabled', '2026-11-08T08:00:00.000000Z'),
                (assigned, 'no-assignment', unassigned, 'active', '2026-11-12T08:00:00.000000Z')):
            tx.put('oidc_bindings', dict(connection_id=connection_id, subject=subject, user_id=user_id,
                                         status=status, linked_at=linked_at))
    store.transact(None, 1, Audit('00000000-0000-0000-0000-000000000102', at, 'system', deployment, 'system',
                                  deployment, 'seed', 'deployment', deployment, 'success'), seed)
    store.close()
    connections = tmp_path / 'connections.toml'
    connections.write_text(f'version = 1\n[connections."{assigned}"]\nissuer = "a"\n[connections."{other}"]\nissuer = "b"\n'
                           f'[pending_user_connections]\n"{imported}" = "{assigned}"\n"{install}" = "{assigned}"\n')
    connections.chmod(0o600)
    def row(user_id, email, origin, connection_id, subject, linked_at, assignment):
        return dict(user_id=user_id, email=email, origin=origin, user_status='active', connection_id=connection_id,
                    connection_status='active', subject=subject, linked_at=linked_at, assigned_connection_id=assignment)
    claimed = row(imported, 'ops@example.org', 'import_1_6', other, 'claimed-elsewhere', '2026-11-10T08:00:00.000000Z', assigned)
    kept = row(install, '2770@example.org', 'install', assigned, 'claimed-assigned', '2026-11-11T08:00:00.000000Z', assigned)
    orphan = row(unassigned, '2773@example.org', 'install', assigned, 'no-assignment', '2026-11-12T08:00:00.000000Z', None)
    monkeypatch.delenv('AUTH_OIDC_CONNECTIONS_FILE', raising=False)
    authority_main(['oidc-bindings-review', '--store-path', str(path), '--connections-file', str(connections)])
    assert json.loads(capsys.readouterr().out) == dict(status='ok', assignments_read=True,
                                                         oidc_bindings_to_review=[claimed, orphan])
    # The runtime's own variable is the default; without any file every
    # binding of such an account is listed, the assigned one included.
    monkeypatch.setenv('AUTH_OIDC_CONNECTIONS_FILE', str(connections))
    authority_main(['oidc-bindings-review', '--store-path', str(path)])
    assert json.loads(capsys.readouterr().out)['oidc_bindings_to_review'] == [claimed, orphan]
    monkeypatch.delenv('AUTH_OIDC_CONNECTIONS_FILE')
    authority_main(['oidc-bindings-review', '--store-path', str(path)])
    assert json.loads(capsys.readouterr().out) == dict(status='ok', assignments_read=False, oidc_bindings_to_review=[
        claimed | {'assigned_connection_id': None}, kept | {'assigned_connection_id': None}, orphan])
    # A connections file a foreign user can write is refused with its fixed code only.
    connections.chmod(0o622)
    with pytest.raises(SystemExit) as refused:
        authority_main(['oidc-bindings-review', '--store-path', str(path), '--connections-file', str(connections)])
    assert refused.value.code == 1 and capsys.readouterr().err == 'oidc_config_file\n'
    with pytest.raises(SystemExit):
        authority_main(['pending-users', '--store-path', str(path), '--connections-file', str(connections)])
    assert '--connections-file is only valid for oidc-bindings-review' in capsys.readouterr().err
    # #3702: the review resolves the assignment like the first sign-in does. A
    # domain rule naming the bound connection resolves the unassigned link; a
    # per-account entry still wins over a rule naming another connection.
    for rule, expected in ((assigned, [claimed]),
                           (other, [claimed, orphan | {'assigned_connection_id': other}])):
        connections.write_text(f'version = 1\n[connections."{assigned}"]\nissuer = "a"\n[connections."{other}"]\nissuer = "b"\n'
                               f'[pending_user_connections]\n"{imported}" = "{assigned}"\n"{install}" = "{assigned}"\n'
                               f'[pending_domain_connections]\n"example.org" = "{rule}"\n')
        connections.chmod(0o600)
        authority_main(['oidc-bindings-review', '--store-path', str(path), '--connections-file', str(connections)])
        assert json.loads(capsys.readouterr().out) == dict(status='ok', assignments_read=True,
                                                             oidc_bindings_to_review=expected)
    reopened = SQLiteAuthority(path, deployment)
    assert reopened.store_version == 2 and reopened.verify_audit()
    assert {b['subject']: b['status'] for b in reopened.read(None, lambda q: q.scan('oidc_bindings'))}['claimed-elsewhere'] == 'active'
    reopened.close()


@pytest.mark.asyncio
async def test_archive_completion_after_commit_never_reads_source_again():
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import ImportError, apply, apply_held, archive, prepare, verify_archive
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    data = source([token()])
    plan = prepare(data, deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now)
    store = FakeAuthority(deployment)
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    apply(store, plan, plan.review_sha256, audit)

    class Storage:
        def __init__(self):
            self.objects = {'_system/tokens.json': data}
            self.reads = []
        async def read_exact_bytes(self, key, *, max_bytes):
            self.reads.append(key)
            return self.objects.get(key)
        def begin_conditional_put(self, key, content, *, max_bytes, content_type, if_none_match):
            assert if_none_match == '*' and key not in self.objects
            self.objects[key] = content
            class Handle:
                async def wait_local(self):
                    raise OSError('lost acknowledgement')
            return Handle()

    storage = Storage()
    with pytest.raises(ImportError, match='^import_archive_incomplete$'):
        await verify_archive(store, storage)
    storage.reads.clear()
    with pytest.raises(ImportError, match='^import_archive_conflict$'):
        await archive(store, storage)
    assert storage.reads == ['_system/archive/tokens-1.6.json']
    assert '_system/archive/tokens-1.6.json' not in storage.objects
    storage.objects['_system/archive/tokens-1.6.json'] = data
    await archive(store, storage)
    assert storage.objects['_system/archive/tokens-1.6.json'] == data
    with pytest.raises(ImportError, match='^import_archive_incomplete$'):
        await verify_archive(store, storage)
    class Barrier:
        async def verify(self):
            return True
    assert await apply_held(store, storage, Barrier(), None, None, audit, archive_now=now) is False
    storage.reads.clear()
    await verify_archive(store, storage)
    assert storage.reads == ['_system/archive/tokens-1.6.json']
    storage.reads.clear()
    await archive(store, storage)
    assert storage.reads == ['_system/archive/tokens-1.6.json']
    storage.objects['_system/archive/tokens-1.6.json'] = b'conflict'
    with pytest.raises(ImportError, match='^import_archive_conflict$'):
        await archive(store, storage)
    del storage.objects['_system/archive/tokens-1.6.json']
    storage.reads.clear()
    with pytest.raises(ImportError, match='^import_archive_conflict$'):
        await archive(store, storage)
    assert storage.reads == ['_system/archive/tokens-1.6.json']


@pytest.mark.asyncio
async def test_import_requires_held_cutover_and_resume_does_not_reread_source():
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import ImportError, apply_held, prepare
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    data = source([token()])
    plan = prepare(data, deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now)
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    store = FakeAuthority(deployment)
    class Barrier:
        allowed = False
        async def verify(self):
            return self.allowed
    class Storage:
        def __init__(self):
            self.objects = {'_system/tokens.json': data}
            self.reads = []
        async def read_exact_bytes(self, key, *, max_bytes):
            self.reads.append(key)
            return self.objects.get(key)
        def begin_conditional_put(self, key, content, *, max_bytes, content_type, if_none_match):
            assert if_none_match == '*' and key not in self.objects
            self.objects[key] = content
            class Handle:
                async def wait_local(self):
                    pass
            return Handle()
    barrier, storage = Barrier(), Storage()
    probe = qualified_import_storage(storage)
    with pytest.raises(ImportError, match='^import_cutover_unheld$'):
        await apply_held(store, storage, barrier, plan, plan.review_sha256, audit, probe=probe)
    assert store.store_version == 0 and storage.reads == []
    barrier.allowed = True
    storage.objects['_system/tokens.json'] = b'drift'
    with pytest.raises(ImportError, match='^import_source_changed$'):
        await apply_held(store, storage, barrier, plan, plan.review_sha256, audit, probe=probe)
    assert store.store_version == 0
    assert '_system/archive/tokens-1.6.importing' in storage.objects
    storage.objects['_system/tokens.json'] = data
    assert await apply_held(store, storage, barrier, plan, plan.review_sha256, audit,
                            archive_now=now, probe=probe, resume=True) is True
    assert store.store_version == 3
    store = FakeAuthority(deployment)
    storage = Storage()  # A distinct disposable source for the successful path.
    probe = qualified_import_storage(storage)
    assert await apply_held(store, storage, barrier, plan, plan.review_sha256, audit, probe=probe) is True
    storage.reads.clear()
    other = prepare(source([token(name='other')]), deployment_id=deployment, tenant_id=tenant,
                    spaces=('team',), now=now)
    with pytest.raises(ImportError, match='^import_source_changed$'):
        await apply_held(store, storage, barrier, other, other.review_sha256, audit)
    assert storage.reads == []
    other_deployment = prepare(data, deployment_id=tenant, tenant_id=tenant, spaces=('team',), now=now)
    with pytest.raises(ImportError, match='^import_target_not_empty$'):
        await apply_held(store, storage, barrier, other_deployment, other_deployment.review_sha256, audit)
    assert storage.reads == []
    assert await apply_held(store, storage, barrier, None, None, audit) is False
    assert storage.reads == ['_system/archive/tokens-1.6.json'] and store.store_version == 3


@pytest.mark.asyncio
async def test_lost_cutover_after_commit_never_enables_incomplete_import():
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import ImportError, apply_held, prepare, verify_archive
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    data = source([token()])
    plan = prepare(data, deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now)
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    store = FakeAuthority(deployment)
    class Barrier:
        count = 0
        async def verify(self):
            self.count += 1
            return self.count < 4
    class Storage:
        def __init__(self):
            self.objects = {'_system/tokens.json': data}
        async def read_exact_bytes(self, key, *, max_bytes):
            return self.objects.get(key)
        def begin_conditional_put(self, key, content, **kwargs):
            self.objects[key] = content
            class Handle:
                async def wait_local(self):
                    pass
            return Handle()
    storage = Storage()
    probe = qualified_import_storage(storage)
    with pytest.raises(ImportError, match='^import_cutover_unheld$'):
        await apply_held(store, storage, Barrier(), plan, plan.review_sha256, audit, probe=probe)
    assert store.store_version == 1
    with pytest.raises(ImportError, match='^import_archive_incomplete$'):
        await verify_archive(store, storage)


@pytest.mark.asyncio
async def test_lost_cutover_during_archive_completion_cannot_enable_startup():
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import ImportError, apply_held, prepare, verify_archive
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    data = source([token()])
    plan = prepare(data, deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now)
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    store = FakeAuthority(deployment)
    class Barrier:
        allowed = True
        async def verify(self):
            return self.allowed
    class Storage:
        def __init__(self):
            self.objects = {'_system/tokens.json': data}
        async def read_exact_bytes(self, key, *, max_bytes):
            return self.objects.get(key)
        def begin_conditional_put(self, key, content, **kwargs):
            self.objects[key] = content
            class Handle:
                async def wait_local(self):
                    pass
            return Handle()
    barrier, storage = Barrier(), Storage()
    probe = qualified_import_storage(storage)
    original = store.transact
    def concurrent_resume(scope, version, row, command):
        result = original(scope, version, row, command)
        if row.action == 'import_archive':
            barrier.allowed = False
            storage.objects['_system/tokens.json'] = b'source-changed-after-resume'
        return result
    store.transact = concurrent_resume
    with pytest.raises(ImportError, match='^import_cutover_unheld$'):
        await apply_held(store, storage, barrier, plan, plan.review_sha256, audit, archive_now=now, probe=probe)
    with pytest.raises(ImportError, match='^import_archive_incomplete$'):
        await verify_archive(store, storage)


@pytest.mark.asyncio
@pytest.mark.parametrize('pause_at', ['barrier', 'source_read', 'barrier_mismatch'])
async def test_concurrent_import_does_not_read_legacy_source_after_other_import_commits(pause_at):
    from types import SimpleNamespace
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import ImportError, apply_held, prepare
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    data = source([token()])
    plan = prepare(data, deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now)
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    store, entered, release = FakeAuthority(deployment), asyncio.Event(), asyncio.Event()
    class Barrier:
        def __init__(self, delayed=False):
            self.delayed = delayed
        async def verify(self):
            if self.delayed:
                self.delayed = False
                entered.set()
                await release.wait()
            return True
    class Storage:
        def __init__(self):
            self.objects = {'_system/tokens.json': data}
            self.reads = []
            self.delay = pause_at == 'source_read'
        async def read_exact_bytes(self, key, *, max_bytes):
            self.reads.append(key)
            return self.objects.get(key)
        async def read_exact_observation(self, key, *, max_bytes):
            if self.delay:
                self.delay = False
                entered.set()
                await release.wait()
            self.reads.append(key)
            return SimpleNamespace(content=self.objects[key], etag='"revision"')
        async def read_exact_attributes(self, key, *, if_match):
            return {'metadata': {}}
        def begin_conditional_put(self, key, content, **kwargs):
            class Handle:
                async def wait_local(self):
                    if key in storage.objects:
                        raise RuntimeError('exact_io_condition_failed')
                    storage.objects[key] = content
            return Handle()
    storage = Storage()
    from live_mem.core.storage_probe import ProbeResult, StorageProbe
    probe = StorageProbe(storage)
    async def establish():
        return ProbeResult(True, None, '_system/storage-probes/test/')
    probe.establish = establish
    first_plan = (prepare(data, deployment_id=deployment, tenant_id=tenant, spaces=('team', 'extra'), now=now,
                          instance_id=plan.report['instance_id']) if pause_at == 'barrier_mismatch' else plan)
    first = asyncio.create_task(apply_held(store, storage, Barrier(delayed=pause_at != 'source_read'), first_plan,
                                           first_plan.review_sha256, audit, archive_now=now, probe=probe))
    await entered.wait()
    try:
        if pause_at != 'source_read':
            assert await apply_held(store, storage, Barrier(), plan, plan.review_sha256, audit, archive_now=now, probe=probe)
            reads_before_resume = storage.reads.count('_system/tokens.json')
            assert reads_before_resume == 1
        else:
            with pytest.raises(ImportError, match='^import_already_done$'):
                await apply_held(store, storage, Barrier(), plan, plan.review_sha256, audit, archive_now=now, probe=probe)
            assert storage.reads.count('_system/tokens.json') == 0
    finally:
        release.set()
    if pause_at == 'source_read':
        assert await first
        reads_before_resume = storage.reads.count('_system/tokens.json')
        assert reads_before_resume == 1
        assert not await apply_held(store, storage, Barrier(), plan, plan.review_sha256, audit, archive_now=now, probe=probe)
    elif pause_at == 'barrier_mismatch':
        with pytest.raises(ImportError, match='^import_reservation_mismatch$'):
            await first
    else:
        assert not await first
    assert storage.reads.count('_system/tokens.json') == reads_before_resume


@pytest.mark.asyncio
async def test_lost_cutover_after_copy_requires_audited_completion_before_startup():
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import ImportError, apply_held, prepare, verify_archive
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    data = source([token()])
    plan = prepare(data, deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now)
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    store = FakeAuthority(deployment)
    class Barrier:
        count = 0
        fail = True
        async def verify(self):
            self.count += 1
            return not self.fail or self.count < 4
    class Storage:
        def __init__(self):
            self.objects = {'_system/tokens.json': data}
            self.reads = []
        async def read_exact_bytes(self, key, *, max_bytes):
            self.reads.append(key)
            return self.objects.get(key)
        def begin_conditional_put(self, key, content, *, max_bytes, content_type, if_none_match):
            assert if_none_match == '*' and key not in self.objects
            self.objects[key] = content
            class Handle:
                async def wait_local(self):
                    pass
            return Handle()
    storage, barrier = Storage(), Barrier()
    probe = qualified_import_storage(storage)
    with pytest.raises(ImportError, match='^import_cutover_unheld$'):
        await apply_held(store, storage, barrier, plan, plan.review_sha256, audit, archive_now=now, probe=probe)
    assert storage.objects['_system/archive/tokens-1.6.json'] == data
    with pytest.raises(ImportError, match='^import_archive_incomplete$'):
        await verify_archive(store, storage)
    barrier.fail = False
    storage.reads.clear()
    assert await apply_held(store, storage, barrier, None, None, audit, archive_now=now) is False
    await verify_archive(store, storage)
    assert '_system/tokens.json' not in storage.reads
    assert store.store_version == 3
    receipt = store.read(None, lambda q: q.get('legacy_imports', ('1.6',)))
    assert receipt['archived_at'] == now and receipt['activated_at'] == now and store.verify_audit()
    assert store._db.execute('SELECT action FROM audit_events ORDER BY seq DESC').fetchone()[0] == 'import_activate'


@pytest.mark.asyncio
async def test_cancelled_archive_drains_the_submitted_put_and_remains_incomplete():
    from types import SimpleNamespace
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.import_v2 import ImportError, apply_held, prepare
    from hivemind_authority.protocol import Audit
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    data = source([token()])
    plan = prepare(data, deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now)
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    store = FakeAuthority(deployment)
    entered, release = asyncio.Event(), asyncio.Event()
    class Stopped:
        async def verify(self):
            return True
    class Storage:
        def __init__(self):
            self.objects = {'_system/tokens.json': data}
        async def read_exact_bytes(self, key, *, max_bytes):
            return self.objects.get(key)
        async def read_exact_observation(self, key, *, max_bytes):
            return SimpleNamespace(content=self.objects[key], etag='"revision"')
        def begin_conditional_put(self, key, content, *, max_bytes, content_type, if_none_match):
            class Handle:
                async def wait_local(inner):
                    if key.endswith('tokens-1.6.json'):
                        entered.set()
                        await release.wait()
                    self.objects[key] = content
            return Handle()
    storage = Storage()
    from live_mem.core.storage_probe import ProbeResult, StorageProbe
    probe = StorageProbe(storage)
    async def establish():
        return ProbeResult(True, None, '_system/storage-probes/test/')
    probe.establish = establish
    task = asyncio.create_task(apply_held(store, storage, Stopped(), plan, plan.review_sha256, audit, probe=probe))
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert storage.objects['_system/archive/tokens-1.6.json'] == data
    assert store.store_version == 0
    with pytest.raises(ImportError, match='^import_already_done$'):
        await apply_held(store, storage, Stopped(), plan, plan.review_sha256, audit, probe=probe)


@pytest.mark.asyncio
async def test_cold_start_of_development_sized_import_avoids_journal_list(tmp_path):
    from dataclasses import replace
    from time import perf_counter
    from live_mem.core.models import TokenInfo, TokensStore
    from hivemind_authority.import_v2 import prepare, apply
    from hivemind_authority.protocol import Audit
    from hivemind_authority.sqlite import SQLiteAuthority
    from hivemind_authority.schema import open_sqlite
    from hivemind_authority.loader import SnapshotLoader
    from hivemind_authority.startup import start_authority
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    spaces = tuple(f'team{i}' for i in range(18))
    rows = [TokenInfo(**token(hash='sha256:' + f'{i + 1:064x}', name=f'agent{i}',
              email=f'user{i % 30}@example.org', space_ids=[spaces[i % len(spaces)]])) for i in range(100)]
    data = TokensStore(tokens=rows).model_dump_json().encode()
    plan = prepare(data, deployment_id=deployment, tenant_id=tenant, spaces=spaces, now=now)
    event = Audit('00000000-0000-4000-8000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    path = tmp_path / 'authority.sqlite'
    store = SQLiteAuthority(path, deployment)
    apply(store, plan, plan.review_sha256, event)
    for index, (field, action) in enumerate((('archived_at', 'import_archive'), ('activated_at', 'import_activate')), 2):
        receipt = store.read(None, lambda q: dict(q.get('legacy_imports', ('1.6',))))
        store.transact(None, store.store_version, replace(event, event_id=f'00000000-0000-4000-8000-{index:012d}', action=action),
                       lambda tx, row=receipt, key=field: tx.put('legacy_imports', row | {key: now}))
    store.close()
    class Storage:
        async def read_exact_bytes(self, key, *, max_bytes):
            assert key == '_system/archive/tokens-1.6.json'
            return data
        def __getattr__(self, name):
            raise AssertionError('unexpected object storage call: ' + name)
    started = perf_counter()
    reopened = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    result = await start_authority(reopened, Storage(), SnapshotLoader(reopened), deployment_id=deployment,
        image_digest='sha256:' + 'a' * 64, now=now,
        event_id='00000000-0000-4000-8000-000000000105', storage_mode='sqlite')
    elapsed = perf_counter() - started
    assert len(result.snapshot.tables['agents']) == 100
    assert len(result.snapshot.tables['spaces']) == 18
    assert elapsed < 5, f'cold store startup took {elapsed:.3f}s'
    reopened.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('backend', ['fake', 'sqlite'])
async def test_imported_email_admin_bearer_retains_common_space_access(monkeypatch, tmp_path, backend):
    import hashlib
    from dataclasses import replace
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.sqlite import SQLiteAuthority
    from hivemind_authority.import_v2 import prepare, apply
    from hivemind_authority.protocol import Audit
    from live_mem.auth.middleware import AuthMiddleware
    from live_mem.config import Settings
    from live_mem.core import auth_runtime
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    now = '2026-11-02T20:00:00.000000Z'
    secret = 'synthetic-owned-admin-token'
    legacy = token(hash='sha256:' + hashlib.sha256(secret.encode()).hexdigest(),
                   email='owner@example.org', permissions=['admin'], space_ids=[])
    plan = prepare(source([legacy]), deployment_id=deployment, tenant_id=tenant, spaces=('team',), now=now)
    store = FakeAuthority(deployment) if backend == 'fake' else SQLiteAuthority(tmp_path / 'authority.sqlite', deployment)
    event = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2', 'deployment', deployment, 'success')
    apply(store, plan, plan.review_sha256, event)
    runtime = auth_runtime.AuthRuntime(Settings.model_construct(), None, None, lambda: now, authority=store)
    runtime.state = 'ready'
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)
    info = await AuthMiddleware(None)._validate_token(secret)
    assert info is not None
    assert set(runtime.managed_actions(info, 'team')) == {'read', 'write', 'manage'}
    assert plan.report['admin_grants'][0]['agent_grants'] == 1
    assert plan.report['admin_grants'][0]['owner_grants'] == 1
    new_space = dict(space_id='later', tenant_id=tenant, owner_user_id=None, kind='common', created_at=now,
                     retired_at=None, status='active', status_changed_at=now)
    store.transact(tenant, store.store_version, replace(event, event_id='00000000-0000-4000-8000-000000000102', action='space.create'),
                   lambda tx: tx.put('spaces', new_space))
    assert not runtime.managed_actions(info, 'later')
    user, agent = plan.rows['users'][0]['user_id'], plan.rows['agents'][0]['agent_id']
    def grant(tx):
        for index, (kind, identifier) in enumerate((('user', user), ('agent', agent)), 1):
            tx.put('grants', dict(grant_id=f'00000000-0000-4000-8000-{index:012d}', tenant_id=tenant,
                subject_kind=kind, subject_id=identifier, scope_kind='space', scope_id='later',
                level='manage', created_by=None, revoked_at=None))
    store.transact(tenant, store.store_version, replace(event, event_id='00000000-0000-4000-8000-000000000103', action='grant'), grant)
    assert set(runtime.managed_actions(info, 'later')) == {'read', 'write', 'manage'}
    if backend == 'sqlite':
        store.close()


from tests.test_authority_store import authority_factory
from uuid import UUID

AT = '2026-11-02T20:00:00.000000Z'


def uid(n):
    return str(UUID(int=n))


def test_imported_owner_first_verified_login_preserves_bearer(authority_factory):
    import json
    from hashlib import sha256
    from hivemind_authority.import_v2 import prepare, apply
    from hivemind_authority.protocol import Audit
    from live_mem.core.auth_oidc_flows import store_begin_oidc_challenge, store_oidc_bound_signin
    from live_mem.core.auth_policy import store_admit
    store = authority_factory(uid(1))
    secret_hash = 'sha256:' + sha256(b'synthetic-legacy-bearer').hexdigest()
    data = json.dumps({'version': 2, 'tokens': [dict(hash=secret_hash, name='agent', email='u@outside.example',
        permissions=['read', 'write'], space_ids=['team'], revoked=False)]}).encode()
    plan = prepare(data, deployment_id=uid(1), tenant_id=uid(3), spaces=('team',), now=AT)
    event = Audit(uid(20), AT, 'system', uid(1), 'system', uid(1), 'import_v2', 'deployment', uid(1), 'success')
    apply(store, plan, plan.review_sha256, event)
    user_id = plan.rows['users'][0]['user_id']
    assert store.read(None, lambda q: q.get('users', (user_id,)))['status'] == 'pending'
    assert store.read(None, lambda q: store_admit(q, 'credential', secret_hash, AT)).principal_id == plan.rows['agents'][0]['agent_id']
    def seed(tx):
        tx.put('oidc_connections', dict(connection_id=uid(5), issuer='https://id.example', client_id='client',
            secret_ref='sealed', allowed_email_domains='["outside.example"]', status='active'))
    store.transact(None, store.store_version, Audit(uid(40), AT, 'system', uid(1), 'system', uid(1),
                   'seed', 'deployment', uid(1), 'success'), seed)
    doc = {'state':'state', 'browser':'browser', 'nonce':'nonce', 'verifier':'verifier',
           'login_context': {'version':4, 'profile':'standard', 'session_seconds':3600, 'absolute_seconds':7200, 'confirmation_parent':None},
           'connection': {'issuer':'https://id.example', 'oidc_connection_id':uid(5),
                          'client':{'client_id':'client', 'redirect_uri':'https://core.example/callback'}}}
    sealed = json.dumps(doc).encode()
    store_begin_oidc_challenge(store, AT, uid(44), uid(6), uid(5), 'state', 'browser', 'nonce', 'verifier',
        'secret-ref', sha256(sealed).hexdigest(), 'https://id.example', 'https://core.example/callback',
        '2026-11-02T20:05:00.000000Z', sealed_content=sealed)
    now = '2026-11-02T20:01:00.000000Z'
    claims = dict(issuer='https://id.example', subject='new-subject', email='u@outside.example',
                  email_verified=True, confirmed_at=1793649630)
    result = store_oidc_bound_signin(store, now, uid(45), 'state', 'browser', 'nonce', 'verifier',
        'https://core.example/callback', claims, 3600, absolute_seconds=7200, sealed_content=sealed,
        configured_profile='standard', pending_user_connections={user_id: uid(5)}, total=1024, clock=lambda: now)
    assert result['user_id'] == user_id
    user = store.read(None, lambda q: q.get('users', (user_id,)))
    assert user['status'] == 'active' and user['origin'] == 'import_1_6'
    assert store.read(None, lambda q: store_admit(q, 'credential', secret_hash, now)).principal_id == plan.rows['agents'][0]['agent_id']
