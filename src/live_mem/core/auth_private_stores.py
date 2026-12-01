"""Deployment-bound private stores for local authentication and OIDC flows."""
import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

from hivemind_identity.values import canonical_uuid
from hivemind_inference.maintenance import private, read
from .auth_oidc_flows import OidcFlowStore
from .auth_oidc_secrets import StandaloneOidcStore, no_symlinks


class PrivateStoreError(ValueError):
    """Fixed diagnostic; never disclose private paths or cryptographic material."""


class PrivateStores:
    def __init__(self, oidc, local, flows):
        self.oidc, self.local, self.flows = oidc, local, flows

    def close(self):
        error = None
        for store in (self.flows, self.local, self.oidc):
            try:
                store.close()
            except Exception as exc:
                error = exc
        if error is not None:
            raise PrivateStoreError('private_store_missing') from None


class StoreHumanAdmission:
    """Own private flow workers until the store-backed runtime has drained them."""
    def __init__(self, runtime, stores, proxy_url):
        self.runtime, self.stores, self.proxy_url = runtime, stores, proxy_url
        self.store, self.flows = stores.local, stores.flows
        self.flow_lock, self.active_flows = asyncio.Lock(), set()
        self.tasks, self.begins = set(), set()

    async def private_call(self, call, *args):
        task = asyncio.create_task(asyncio.to_thread(call, *args))
        self.tasks.add(task)
        task.add_done_callback(lambda t: (self.tasks.discard(t), None if t.cancelled() else t.exception()))
        return await asyncio.shield(task)

    def close(self):
        self.stores.close()


def _directory(path):
    path = no_symlinks(path)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        private(fd, directory=True)
    finally:
        os.close(fd)
    return path


def _manifest(path, deployment_id, kind):
    fd = os.open(no_symlinks(path / 'manifest.json'), os.O_RDONLY | os.O_NOFOLLOW)
    try:
        data = read(fd)
    finally:
        os.close(fd)
    if (type(data) is not dict or set(data) != {'version', 'deployment_id', 'store_id', 'kind'}
            or type(data['version']) is not int or data['version'] != 1
            or data['deployment_id'] != deployment_id or data['kind'] != kind):
        raise ValueError
    canonical_uuid(data['store_id'])
    return data['store_id']


def _write_manifest(path, deployment_id, store_id, kind):
    data = json.dumps(dict(version=1, deployment_id=deployment_id, store_id=store_id, kind=kind),
                      sort_keys=True, separators=(',', ':')).encode()
    fd = os.open(path / 'manifest.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb', closefd=False) as output:
            output.write(data)
            output.flush()
        os.fsync(fd)
    finally:
        os.close(fd)
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def create_private_stores(root, deployment_id):
    """Create once; an interrupted or conflicting creation remains untouched."""
    opened = []
    try:
        canonical_uuid(deployment_id)
        root = _directory(Path(root))
        if any(os.path.lexists(root / kind) for kind in ('oidc', 'local')):
            raise ValueError
        for kind in ('oidc', 'local'):
            directory = root / kind
            os.mkdir(directory, 0o700)
            store_id = str(uuid4())
            store = StandaloneOidcStore(directory / 'frames', directory / 'key', deployment_id, store_id, create=True)
            opened.append(store)
            if kind == 'oidc':
                flows = OidcFlowStore(store)
                opened.append(flows)
            _write_manifest(directory, deployment_id, store_id, kind)
        parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        return PrivateStores(opened[0], opened[2], opened[1])
    except Exception:
        for store in reversed(opened):
            try:
                store.close()
            except Exception:
                pass
        raise PrivateStoreError('private_store_create') from None


def open_private_stores(root, deployment_id):
    """Open existing stores only; never initialize or repair a missing store."""
    opened = []
    try:
        canonical_uuid(deployment_id)
        root = _directory(Path(root))
        for kind in ('oidc', 'local'):
            directory = _directory(root / kind)
            try:
                store_id = _manifest(directory, deployment_id, kind)
            except OSError:
                raise
            except Exception:
                raise PrivateStoreError('private_store_foreign') from None
            if kind == 'oidc':
                _directory(directory / 'frames.flows')
            store = StandaloneOidcStore(directory / 'frames', directory / 'key', deployment_id, store_id)
            opened.append(store)
            if kind == 'oidc':
                flows = OidcFlowStore(store)
                opened.append(flows)
        if opened[0].store_id == opened[2].store_id:
            raise ValueError
        return PrivateStores(opened[0], opened[2], opened[1])
    except Exception as error:
        for store in reversed(opened):
            try:
                store.close()
            except Exception:
                pass
        code = str(error) if type(error) is PrivateStoreError and str(error) == 'private_store_foreign' else 'private_store_missing'
        raise PrivateStoreError(code) from None
