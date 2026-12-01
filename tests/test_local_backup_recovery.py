"""SQLite primitives the former LS4 local backup relied on (#1434), kept after #1731.

The LS4 local backup and recovery bundle was built on the retired JSON Root
registry and the 1.6 upgrade engine and was removed with the ledger engine
(#1731). These cases pin the still-shipped primitives it exercised: the
read-only SQLite reader binds reads to the listed revision and never writes,
and a maintenance installation binds each role to its own SQLite database.
"""
import asyncio
import json
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest

from hivemind_storage.sqlite import SQLiteObjectStore

ROOT = '_system/tokens.json'


def private(path, data, mode=0o600):
    path.write_bytes(data)
    path.chmod(mode)
    return str(path)


def graph_settings(path, deployment, create):
    from mcp_memory.config import Settings
    return Settings(_env_file=None, graph_storage_backend='sqlite', graph_sqlite_path=str(path),
                    graph_sqlite_deployment_id=deployment, graph_sqlite_create=create)


class Deployment:
    """Two real databases bound by a real SQLite maintenance installation."""

    def __init__(self, tmp_path, monkeypatch):
        from hivemind_inference import maintenance as m
        from live_mem.core.memory_id import derive_memory_id
        from live_mem.core.models import GraphMemoryConfig, SpaceMeta
        from tests.test_graph_local_storage import _env
        _env(monkeypatch)
        self.tmp = tmp_path
        self.memory = derive_memory_id('team')
        for name in ('core', 'graph', 'deployment'):
            (tmp_path / name).mkdir(mode=0o700)
        self.core_path, self.graph_path = tmp_path / 'core' / 'core.db', tmp_path / 'graph' / 'graph.db'
        self.core_id, self.graph_id = str(uuid4()), str(uuid4())
        self.core = SQLiteObjectStore(self.core_path, deployment_id=self.core_id, create=True)
        meta = SpaceMeta(space_id='team', description='d', graph_memory=GraphMemoryConfig(memory_id=self.memory))
        self.core.put('team/_meta.json', meta.model_dump_json().encode(), content_type='application/json')
        for note in ('n1.md', 'n2.md', 'n3.md'):
            self.core.put(f'team/live/{note}', f'note {note}'.encode(), content_type='text/markdown')
        from mcp_memory.core.storage import SQLiteStorageService
        graph = SQLiteStorageService(graph_settings(self.graph_path, self.graph_id, True))
        asyncio.run(graph.upload_document(self.memory, 'report.pdf', b'%PDF original bytes'))
        graph._store.close()
        self.graph = SQLiteObjectStore(self.graph_path, deployment_id=self.graph_id)
        storage = dict(backend='sqlite', root=ROOT, core_path=str(self.core_path), core_deployment_id=self.core_id,
                       graph_path=str(self.graph_path), graph_deployment_id=self.graph_id)
        directory = tmp_path / 'deployment'
        config = dict(version=1, deployment_id=str(uuid4()), directory=str(directory),
                      directory_device=directory.stat().st_dev, directory_inode=directory.stat().st_ino,
                      storage=storage, builds=dict(core='c' * 64, graph='d' * 64))
        self.maintenance_config = private(tmp_path / 'maintenance.json', json.dumps(config).encode())
        self.installation = m.Installation(self.maintenance_config)
        self.installation.initialize()
        self.settings = SimpleNamespace(storage_backend='sqlite', sqlite_path=str(self.core_path),
                                        sqlite_deployment_id=self.core_id)

    def close(self):
        self.installation.close()
        self.core.close()
        self.graph.close()


@pytest.fixture
def local(tmp_path, monkeypatch):
    value = Deployment(tmp_path, monkeypatch)
    yield value
    value.close()


def test_readonly_source_never_writes_and_reads_bind_to_the_listed_revision(local):
    before = local.core_path.read_bytes()
    from hivemind_storage.sqlite import StoreError
    reader = SQLiteObjectStore(local.core_path, deployment_id=local.core_id, readonly=True)
    try:
        rows, truncated = reader.inventory_page('team/live/')
        assert [r.key for r in rows] == ['team/live/n1.md', 'team/live/n2.md', 'team/live/n3.md'] and not truncated
        row = rows[0]
        assert reader.read_range(row.key, offset=2, length=3, revision=row.revision) == b'te '
        with pytest.raises(StoreError, match='store_readonly'):
            reader.put('x', b'y')
        local.core.put(row.key, b'replaced')
        # Another revision is never returned for the listed one.
        assert reader.read_range(row.key, offset=0, length=3, revision=row.revision) is None
    finally:
        reader.close()
    local.core.put('team/live/n1.md', b'note n1.md', content_type='text/markdown')
    assert local.core_path.read_bytes() != before  # only the writer above changed it
    snapshot = local.core_path.read_bytes()
    SQLiteObjectStore(local.core_path, deployment_id=local.core_id, readonly=True).close()
    assert local.core_path.read_bytes() == snapshot


def test_sqlite_binding_matches_each_role_own_database_only(local, tmp_path):
    from hivemind_inference import maintenance as m
    storage = local.installation.config['storage']
    graph = SimpleNamespace(storage_backend='sqlite', graph_storage_backend='sqlite',
                            graph_sqlite_path=str(local.graph_path), graph_sqlite_deployment_id=local.graph_id)
    assert m.storage_matches(storage, local.settings, 'core')
    assert m.storage_matches(storage, graph, 'graph')
    # Each role is compared with its own database: Core settings never satisfy the Graph role.
    assert not m.storage_matches(storage, local.settings, 'graph')
    assert not m.storage_matches(storage, SimpleNamespace(**dict(vars(local.settings), sqlite_deployment_id=str(uuid4()))), 'core')
    assert not m.storage_matches(storage, SimpleNamespace(**dict(vars(local.settings), sqlite_path=str(tmp_path / 'x.db'))), 'core')
    # Mixed backends never match: Graph documents local, Core authority on S3.
    assert not m.storage_matches(storage, SimpleNamespace(**dict(vars(graph), storage_backend='s3')), 'graph')
    assert not m.storage_matches(storage, SimpleNamespace(**dict(vars(local.settings), storage_backend='s3')), 'core')
    config = json.loads(open(local.maintenance_config).read())
    for broken in (dict(config, version=2, backup_key_file='/k', backup_key_sha256='a' * 64, backend_adapter='x'),
                   dict(config, storage=dict(storage, graph_path=storage['core_path'])),
                   dict(config, storage=dict(storage, graph_deployment_id=storage['core_deployment_id'])),
                   dict(config, storage=dict(storage, core_path='relative/core.db')),
                   dict(config, storage=dict(storage, core_deployment_id='not-a-uuid'))):
        path = private(tmp_path / f'broken-{uuid4()}.json', json.dumps(broken).encode())
        with pytest.raises(m.MaintenanceError, match='maintenance_config'):
            m.Installation(path)
