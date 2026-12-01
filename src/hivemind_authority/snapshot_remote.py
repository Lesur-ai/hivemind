"""Immutable, verified remote authority snapshot sets."""
import asyncio
import base64
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from .protocol import Snapshot, canonical_utc


class SnapshotError(ValueError):
    """Fixed failure code without storage or snapshot contents."""

    def __init__(self, code, *, export_tip=None, snapshot_tip=None):
        super().__init__(code)
        self.export_tip, self.snapshot_tip = export_tip, snapshot_tip


PREFIX = '_system/authority/snapshots/'
LIMIT = 65536


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def _sql(data):
    try:
        payload = json.loads(data)
        if set(payload) != {'dump', 'dump_sha256', 'rows', 'deployment'} or _encode(payload) != data:
            raise ValueError
        dump = base64.b64decode(payload['dump'], validate=True)
        if not dump or sha256(dump).hexdigest() != payload['dump_sha256']:
            raise ValueError
        return dump
    except (ValueError, TypeError, KeyError, UnicodeError):
        raise SnapshotError('snapshot_format') from None


async def _settle(task):
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            break
    if cancelled:
        if not task.cancelled():
            task.exception()
        raise asyncio.CancelledError
    return task.result()


async def verify_staged(snapshot, staging, audit_sink):
    """Restore to caller-owned empty staging and verify the combined audit chain."""
    from .audit import EMPTY_ANCHOR, checkpoint, encode, verify_chain
    from .export import _audit_view, _exports, verify_store_and_exports
    from .protocol import StoreError
    await _settle(asyncio.create_task(asyncio.to_thread(staging.restore, snapshot)))
    exported = await _exports(audit_sink)
    if sorted(exported) != list(range(1, len(exported) + 1)):
        raise StoreError('audit')
    if exported:
        verify_chain(staging.deployment_id, [exported[n] for n in sorted(exported)])
    local, anchor = await asyncio.to_thread(_audit_view, staging)
    snapshot_tip = local[-1]['seq'] if local else anchor['audit_anchor_seq']
    if len(exported) > snapshot_tip:
        if any(exported.get(row['seq']) != row for row in local):
            raise StoreError('audit')
        if anchor != EMPTY_ANCHOR:
            seq = anchor['audit_anchor_seq']
            rows = [exported[n] for n in range(1, seq + 1)]
            try:
                pins = json.loads(anchor['audit_anchor_pins'])
                if (checkpoint(staging.deployment_id, verify_chain(staging.deployment_id, rows), pins,
                               at_utc=rows[-1]['at_utc']) != anchor
                        or any(rows[n - 1]['hash'] != digest for n, digest in pins)):
                    raise ValueError
            except (ValueError, TypeError, KeyError, IndexError):
                raise StoreError('audit') from None
            prefix = getattr(audit_sink, 'prefix', '_system/audit/')
            key = prefix + '_anchors/' + str(seq) + '-' + anchor['audit_anchor_digest'] + '.json'
            if await audit_sink.get(key) != encode(dict(deployment_id=staging.deployment_id, schema_version=1, **anchor)):
                raise StoreError('audit')
        raise SnapshotError('audit_tip_ahead', export_tip=len(exported), snapshot_tip=snapshot_tip)
    await verify_store_and_exports(staging, audit_sink)
    return True


async def seed_audit_namespace(staging, old_sink, new_sink):
    """Copy the verified prefix through the snapshot tip into an empty namespace."""
    from .audit import checkpoint, encode, verify_chain
    from .export import AuditExporter, PREFIX, _audit_view, _claim, _claims, _exports, _ndjson, verify_store_and_exports
    from .protocol import StoreError
    old_prefix, new_prefix = getattr(old_sink, 'prefix', PREFIX), getattr(new_sink, 'prefix', PREFIX)
    if (type(old_prefix) is not str or type(new_prefix) is not str or old_prefix == new_prefix
            or old_prefix.startswith(new_prefix) or new_prefix.startswith(old_prefix) or await new_sink.keys()):
        raise StoreError('audit')
    exported = await _exports(old_sink)
    if sorted(exported) != list(range(1, len(exported) + 1)):
        raise StoreError('audit')
    local, anchor = await asyncio.to_thread(_audit_view, staging)
    tip = local[-1]['seq'] if local else anchor['audit_anchor_seq']
    combined = dict(exported)
    for row in local:
        if row['seq'] in combined and combined[row['seq']] != row:
            raise StoreError('audit')
        combined[row['seq']] = row
    rows = [combined[n] for n in sorted(combined)]
    verify_chain(staging.deployment_id, rows)
    claims = await _claims(staging, old_sink, rows, len(exported))
    selected = []
    for key in await old_sink.keys():
        if not key.startswith(old_prefix):
            raise StoreError('audit')
        suffix = key[len(old_prefix):]
        data = await old_sink.get(key)
        match = re.fullmatch(r'(\d{4}-\d{2}-\d{2})/([1-9]\d*)-([1-9]\d*)\.ndjson', suffix)
        claim_match = re.fullmatch(r'_batches/([1-9]\d*)\.json', suffix)
        anchor_match = re.fullmatch(r'_anchors/([1-9]\d*)-([0-9a-f]{64})\.json', suffix)
        if match:
            first, last = int(match[2]), int(match[3])
            if last > len(exported) or data != _ndjson([exported[n] for n in range(first, last + 1)]):
                raise StoreError('audit')
            include = last <= tip
        elif claim_match:
            claim, _ = _claim(staging, data, rows)
            if claims.get(int(claim_match[1])) != claim:
                raise StoreError('audit')
            include = claim['last'] <= tip
        elif anchor_match:
            seq = int(anchor_match[1])
            try:
                payload = json.loads(data)
                pins = json.loads(payload['audit_anchor_pins'])
                if (type(pins) is not list or any(type(pin) is not list or len(pin) != 2
                        or type(pin[0]) is not int or not 1 <= pin[0] <= seq
                        or pin[1] != rows[pin[0] - 1]['hash'] for pin in pins)
                        or len({pin[0] for pin in pins}) != len(pins)):
                    raise ValueError
                state = checkpoint(staging.deployment_id, verify_chain(staging.deployment_id, rows[:seq]), pins,
                                   at_utc=rows[seq-1]['at_utc'])
                if (seq > len(rows) or payload != dict(deployment_id=staging.deployment_id, schema_version=1, **state)
                        or state['audit_anchor_seq'] != seq or state['audit_anchor_digest'] != anchor_match[2]
                        or encode(payload) != data):
                    raise ValueError
            except (ValueError, TypeError, KeyError, IndexError):
                raise StoreError('audit') from None
            include = seq <= tip
        else:
            raise StoreError('audit')
        if include:
            selected.append((new_prefix + suffix, data))
    for key, data in selected:
        if not await new_sink.create(key, data) or await new_sink.get(key) != data:
            raise StoreError('audit')
    await verify_store_and_exports(staging, new_sink)
    await AuditExporter(staging, new_sink).export(shutdown=True)
    if len(await _exports(new_sink)) != tip:
        raise StoreError('audit')
    await verify_store_and_exports(staging, new_sink)
    return tip


async def prepare_recovery_snapshot(snapshot, staging, old_sink, new_sink, *, at, event_id):
    """Prepare the bound, audited recovery image before touching the target store."""
    from .export import PREFIX, StorageAuditSink
    from .protocol import Audit
    try:
        if (type(snapshot) is not Snapshot or snapshot.deployment_id != staging.deployment_id
                or type(at) is not str or not canonical_utc(at) or str(UUID(event_id)) != event_id):
            raise ValueError
        old_prefix, new_prefix = getattr(old_sink, 'prefix', PREFIX), getattr(new_sink, 'prefix', PREFIX)
        StorageAuditSink(None, prefix=old_prefix)
        StorageAuditSink(None, prefix=new_prefix)
    except (ValueError, TypeError, AttributeError):
        raise SnapshotError('snapshot_input') from None
    await _settle(asyncio.create_task(asyncio.to_thread(staging.restore, snapshot)))
    tip = await seed_audit_namespace(staging, old_sink, new_sink)
    reason = f'old={old_prefix};new={new_prefix};from_seq={tip + 1}'
    audit = Audit(event_id, at, 'system', staging.deployment_id, 'system', staging.deployment_id,
                  'authority.restore', 'deployment', staging.deployment_id, 'success', _encode({'reason': reason}).decode())
    def bind(tx):
        tx.put('audit_bindings', dict(binding_id='current', prefix=new_prefix, restored_at=at))
    await _settle(asyncio.create_task(asyncio.to_thread(staging.transact, None, staging.store_version, audit, bind)))
    return await _settle(asyncio.create_task(asyncio.to_thread(staging.snapshot)))


async def verify_temporary_sqlite(snapshot, audit_sink, *, directory, store_factory=None):
    """Verify in a private temporary SQLite store and remove only that staging directory."""
    if type(snapshot) is not Snapshot or snapshot.format != 'sqlite':
        raise SnapshotError('snapshot_format')
    if store_factory is None:
        from .sqlite import SQLiteAuthority
        store_factory = SQLiteAuthority
    with TemporaryDirectory(prefix='.authority-restore-', dir=directory) as folder:
        staging = store_factory(Path(folder) / 'authority.sqlite', snapshot.deployment_id)
        try:
            return await _settle(asyncio.create_task(verify_staged(snapshot, staging, audit_sink)))
        finally:
            staging.close()


async def publish(store, storage, *, now, capture=None):
    """Publish data first, then a manifest; unmanifested effects are never adopted.

    Each call is one attempt with its own timestamp/UUID4 base; a retry is a
    new call and therefore a new base, never a reuse of a failed attempt's keys.
    """
    if type(now) is not str or not canonical_utc(now):
        raise SnapshotError('snapshot_input')
    task = asyncio.create_task(asyncio.to_thread(store.snapshot) if capture is None else capture())
    snapshot = await _settle(task)
    try:
        if (type(snapshot) is not Snapshot or str(UUID(snapshot.deployment_id)) != snapshot.deployment_id
                or snapshot.deployment_id != store.deployment_id or snapshot.format not in ('sqlite', 'postgres')
                or type(snapshot.schema_version) is not int or snapshot.schema_version < 1
                or type(snapshot.store_version) is not int or snapshot.store_version < 0
                or type(snapshot.data) is not bytes or not snapshot.data):
            raise ValueError
        stamp = datetime.fromisoformat(now).strftime('%Y%m%dT%H%M%S.%fZ')
    except (ValueError, TypeError, AttributeError):
        raise SnapshotError('snapshot_input') from None
    base = PREFIX + stamp + '-' + str(uuid4())
    artifacts = [('.sqlite' if snapshot.format == 'sqlite' else '.pgsnapshot', snapshot.data)]
    if snapshot.format == 'postgres':
        artifacts.append(('.sql', _sql(snapshot.data)))
    objects = []
    for suffix, data in artifacts:
        key = base + suffix
        digest = sha256(data).hexdigest()
        if await storage.publish_authority_snapshot(key, data) != digest:
            raise SnapshotError('snapshot_integrity')
        objects.append(dict(key=key, size=len(data), sha256=digest))
    manifest = dict(version=1, deployment_id=snapshot.deployment_id, schema_version=snapshot.schema_version,
                    store_version=snapshot.store_version, format=snapshot.format, objects=objects)
    raw, key = _encode(manifest), base + '.manifest.json'
    if len(raw) > LIMIT:
        raise SnapshotError('snapshot_input')
    # Same owned-attempt publication as the data: fresh key, verified readback,
    # and the storage boundary admits only objects it verified for this base.
    from live_mem.core.exact_io import ExactStorageIOError
    try:
        published = await storage.publish_authority_snapshot(key, raw)
    except ExactStorageIOError:
        raise SnapshotError('snapshot_manifest') from None
    if published != sha256(raw).hexdigest():
        raise SnapshotError('snapshot_manifest')
    return key


async def restore(store, storage, manifest_key, *, max_bytes, verify):
    """Verify a staged snapshot and external audit before empty-store adoption."""
    if (type(manifest_key) is not str or not re.fullmatch(re.escape(PREFIX) +
            r'\d{8}T\d{6}\.\d{6}Z-[0-9a-f-]{36}\.manifest\.json', manifest_key)
            or type(max_bytes) is not int or max_bytes < 1 or not callable(verify)):
        raise SnapshotError('snapshot_input')
    raw = await storage.read_exact_bytes(manifest_key, max_bytes=LIMIT)
    try:
        manifest = json.loads(raw)
        if (type(raw) is not bytes or _encode(manifest) != raw or type(manifest) is not dict
                or set(manifest) != {'version', 'deployment_id', 'schema_version', 'store_version', 'format', 'objects'}
                or type(manifest['version']) is not int or manifest['version'] != 1
                or str(UUID(manifest['deployment_id'])) != manifest['deployment_id']
                or manifest['deployment_id'] != store.deployment_id
                or type(manifest['schema_version']) is not int or manifest['schema_version'] < 1
                or type(manifest['store_version']) is not int or manifest['store_version'] < 0
                or manifest['format'] not in ('sqlite', 'postgres') or type(manifest['objects']) is not list):
            raise ValueError
        base = manifest_key.removesuffix('.manifest.json')
        suffixes = ('.sqlite',) if manifest['format'] == 'sqlite' else ('.pgsnapshot', '.sql')
        if len(manifest['objects']) != len(suffixes):
            raise ValueError
        total = 0
        for row, suffix in zip(manifest['objects'], suffixes):
            if (type(row) is not dict or set(row) != {'key', 'size', 'sha256'} or row['key'] != base + suffix
                    or type(row['size']) is not int or row['size'] < 1 or type(row['sha256']) is not str
                    or not re.fullmatch(r'[0-9a-f]{64}', row['sha256'])):
                raise ValueError
            total += row['size']
        if total > max_bytes:
            raise ValueError
    except (TypeError, ValueError, KeyError, UnicodeError, AttributeError, OverflowError):
        raise SnapshotError('snapshot_manifest') from None
    data = []
    for row in manifest['objects']:
        data.append(await storage.read_authority_snapshot(row['key'], size=row['size'],
                                                          sha256=row['sha256'], max_bytes=row['size']))
    if manifest['format'] == 'postgres' and _sql(data[0]) != data[1]:
        raise SnapshotError('snapshot_integrity')
    snapshot = Snapshot(manifest['deployment_id'], manifest['schema_version'],
                        manifest['store_version'], manifest['format'], data[0])
    try:
        if await verify(snapshot) is not True:
            raise ValueError
    except SnapshotError:
        raise
    except Exception:
        raise SnapshotError('snapshot_verification') from None
    store.restore(snapshot)
