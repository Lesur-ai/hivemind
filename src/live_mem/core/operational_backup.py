"""OP7 (#1493): back up, restore and bind the instance operational database.

The operational DB holds the only durable copy of accepted, not yet exported
Analytics rows (``pending``) next to rebuildable read models. This module adds
no backup engine or scheduler: the scheduled capture is one more job of Core's
existing authority housekeeping, published through the same verified
snapshot primitive, and the offline commands follow ``maintenance_cli``'s
rules (explicit empty target, manifest first checked, fixed error codes).

The canonical binding object ties one operational instance to the object store
it serves. Startup refuses a foreign or re-initialized volume and a missing
binding it had recorded, and invalidates derived tables, never ``pending``,
when it cannot prove they were built from the current object-store generation.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from hivemind_storage.operational import (SCHEMA_VERSION, CaptureInfo, OperationalStore,
                                          ProjectionCheckpoint)
from hivemind_storage.sqlite import StoreError, _local_filesystem, _private

from .operational import DATABASE, MARKER, _instance, operational_directory

logger = logging.getLogger(__name__)

PREFIX = '_system/operational/snapshots/'
BINDING_KEY = '_system/operational/instance.json'
# OP7's own checkpoint: its revision records the object-store generation the
# derived tables were validated against. It carries no projection rows.
BINDING = 'operational.binding'
POSITION = 'op7-binding/1'
# A restored image keeps the generation it was validated against under this
# position: startup rebuilds its derived tables, but only for that same store.
RESTORED = 'op7-restored/1'
UNBOUND = 'unbound'
# OP5's replay obligations stay meaningful for the same object store.
OBLIGATIONS = 'analytics.obligations'
KIND = 'hivemind-operational'
PART_BYTES = 16 * 1024 * 1024
MANIFEST_LIMIT = 65536
_STAMP = re.compile(r'\d{8}T\d{6}\.\d{6}Z')
_HEX = re.compile(r'[0-9a-f]{64}')


@dataclass(frozen=True, slots=True)
class Binding:
    instance_id: str
    generation: str
    etag: str | None


def _encode(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      allow_nan=False).encode()


def _uuid(value) -> bool:
    try:
        return type(value) is str and str(UUID(value)) == value
    except ValueError:
        return False


def _stamp(now: datetime) -> str:
    if type(now) is not datetime or now.tzinfo is None or now.utcoffset() is None:
        raise StoreError('operational_input')
    return now.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')


def _binding_bytes(instance_id: str, generation: str) -> bytes:
    return _encode({'version': 1, 'instance_id': instance_id, 'generation': generation})


def _parse_binding(raw: bytes, etag) -> Binding:
    try:
        value = json.loads(raw)
        if (type(value) is not dict or set(value) != {'version', 'instance_id', 'generation'}
                or type(value['version']) is not int or value['version'] != 1
                or not _uuid(value['instance_id']) or not _uuid(value['generation'])
                or _encode(value) != raw):
            raise ValueError
    except (ValueError, TypeError, UnicodeError):
        raise StoreError('operational_binding') from None
    return Binding(value['instance_id'], value['generation'], etag)


async def read_binding(storage) -> Binding | None:
    """The canonical binding, ``None`` only on a successful absent read."""
    from .exact_io import ExactStorageIOError
    try:
        observed = await storage.read_exact_observation(BINDING_KEY, max_bytes=1024)
    except ExactStorageIOError as error:
        if str(error) == 'exact_io_limit':
            raise StoreError('operational_binding') from None
        raise StoreError('operational_binding_unavailable') from None
    except StoreError:
        raise StoreError('operational_binding_unavailable') from None
    if observed is None:
        return None
    return _parse_binding(observed.content, observed.etag)


async def _create_binding(storage, instance_id: str) -> Binding | None:
    """Create-once; ``None`` when another writer created it first."""
    generation = str(uuid4())
    try:
        created = await storage.put_create_once(BINDING_KEY, _binding_bytes(instance_id, generation).decode())
    except Exception:
        raise StoreError('operational_binding_unavailable') from None
    return Binding(instance_id, generation, None) if created else None


async def _done(operation):
    """Await an owned operation; on cancellation wait for its real outcome first."""
    cancelled = False
    while True:
        try:
            result = await operation.wait()
            break
        except asyncio.CancelledError:
            cancelled = True
            if operation.done:
                break
    if cancelled:
        raise asyncio.CancelledError
    return result


async def _rebuild_same_store(runtime) -> int:
    """Rebuild derived tables known to come from this object store.

    OP5 rebuilds its index through its own reset, which first turns every
    absorbed or pending segment of a day checkpoint into a durable obligation
    (a visible gap until history lists it); a bulk delete would lose them.
    The other derived tables are then reset in one transaction.
    """
    from .analytics.persistent import NAME as INDEX, PersistentIndex
    index = PersistentIndex(runtime.begin)
    await index.open()
    await index.rebuild()
    return await _done(runtime.begin('reset_derived', keep=(BINDING, INDEX, OBLIGATIONS)))


async def verify_binding(runtime, storage, *, fence) -> str:
    """Startup gate before catalog/Analytics: identity first, then derived validity.

    ``fence`` is awaited immediately before every mutation (binding creation,
    derived rebuild, record): Core passes its validated deployment-wide lease,
    so a competing process can never rebuild state another one is serving.

    Returns ``unchanged``, ``bound`` (first binding, nothing rebuilt),
    ``restored`` (same object store: derived tables rebuilt, OP5 obligations
    carried) or ``generation_changed`` (every derived table rebuilt).
    Refusals are fixed ``StoreError`` codes and change nothing.
    """
    instance = runtime.status.instance_id
    if not _uuid(instance):
        raise StoreError('operational_not_started')
    record = await _done(runtime.begin('checkpoint', BINDING))
    if record is None:
        state, recorded = 'never', None
    elif record.reset:
        state, recorded = 'restored', UNBOUND  # legacy anchor: no proven generation
    elif record.position == POSITION and _uuid(record.revision):
        state, recorded = 'bound', record.revision
    elif record.position == RESTORED and (record.revision == UNBOUND or _uuid(record.revision)):
        state, recorded = 'restored', record.revision
    else:
        raise StoreError('operational_binding')
    binding = await read_binding(storage)
    if binding is None:
        if state != 'never':
            # Validated (or restored) against an object store that no longer
            # has its binding: wiped, replaced or wrong. Never adopt it without
            # an explicit `rebind --acknowledge object-store-change`.
            raise StoreError('operational_binding_missing')
        await fence()
        binding = await _create_binding(storage, instance) or await read_binding(storage)
        if binding is None:
            raise StoreError('operational_binding_unavailable')
    if binding.instance_id != instance:
        raise StoreError('operational_instance_mismatch')
    if state == 'bound' and recorded == binding.generation:
        return 'unchanged'
    if state == 'never':
        # A volume that served this object store before OP7 recorded nothing:
        # its derived tables follow the owners' ordinary restart reconciliation.
        outcome, reset = 'bound', 0
        await fence()
    elif recorded not in (UNBOUND, binding.generation):
        # Built from another object-store generation: its OP5 obligations name
        # segments of that store too, so every derived table is rebuilt.
        outcome = 'generation_changed'
        await fence()
        reset = await _done(runtime.begin('reset_derived', keep=(BINDING,)))
    else:
        outcome = 'restored'
        await fence()
        reset = await _rebuild_same_store(runtime)
    prior = await _done(runtime.begin('checkpoint', BINDING))
    checkpoint = ProjectionCheckpoint(BINDING, prior.generation if prior is not None else uuid4().hex,
                                      binding.generation, POSITION)
    await fence()
    await _done(runtime.begin('apply_projection', checkpoint, (), expected=prior))
    logger.warning('operational binding %s; %d derived projections reset, pending rows kept', outcome, reset)
    return outcome


def _manifest(info: CaptureInfo, captured_at: str, **location) -> dict:
    return dict(version=1, kind=KIND, instance_id=info.instance_id, schema_version=info.schema_version,
                size=info.size, sha256=info.sha256, pending_rows=info.pending_rows,
                exported_rows=info.exported_rows, captured_at=captured_at, **location)


def _read_part(path: Path, offset: int, length: int) -> bytes:
    with open(path, 'rb') as stream:
        stream.seek(offset)
        return stream.read(length)


async def publish(runtime, storage, *, now: datetime) -> str:
    """Capture through the owned runtime, publish verified parts, manifest last.

    Each call is one attempt with a fresh base key; a retry never reuses one.
    Parts without a manifest are an incomplete set and are never restored.
    """
    stamp = _stamp(now)
    base = PREFIX + stamp + '-' + str(uuid4())
    directory = operational_directory(runtime.settings)
    # Staging lives on the operational volume (same private filesystem); a
    # crash can leave this private directory, which is never adopted.
    with TemporaryDirectory(prefix='.capture-', dir=directory) as folder:
        image = Path(folder) / DATABASE
        info = await _done(runtime.begin('capture', image))
        objects, digest = [], sha256()
        for index, offset in enumerate(range(0, info.size, PART_BYTES)):
            data = await asyncio.to_thread(_read_part, image, offset, PART_BYTES)
            part = sha256(data).hexdigest()
            key = f'{base}.part-{index:04d}'
            if await storage.publish_authority_snapshot(key, data) != part:
                raise StoreError('operational_snapshot')
            digest.update(data)
            objects.append(dict(key=key, size=len(data), sha256=part))
        if digest.hexdigest() != info.sha256 or sum(o['size'] for o in objects) != info.size:
            raise StoreError('operational_snapshot')
    captured_at = now.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    raw = _encode(_manifest(info, captured_at, objects=objects))
    if len(raw) > MANIFEST_LIMIT:
        raise StoreError('operational_snapshot')
    key = base + '.manifest.json'
    if await storage.publish_authority_snapshot(key, raw) != sha256(raw).hexdigest():
        raise StoreError('operational_snapshot')
    logger.info('operational snapshot published: %d bytes, %d pending rows', info.size, info.pending_rows)
    return key


def scheduled_job(storage):
    """The housekeeping job for Core's started runtime, or ``None`` elsewhere."""
    from .operational import get_operational_runtime
    try:
        get_operational_runtime()
    except StoreError:
        return None

    async def job(*, now):
        # Resolved per run: a closed runtime refuses instead of capturing a stale owner.
        await publish(get_operational_runtime(), storage, now=now)
    return job


def _fsync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_new(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _private_directory(path, *, empty: bool) -> Path:
    path = Path(path)
    try:
        if not path.is_absolute() or path.resolve(strict=True) != path:
            raise StoreError('operational_target')
        _private(path.stat(), directory=True)
        filesystem = _local_filesystem(path)
        if empty and (filesystem == 'overlay' or any(path.iterdir())):
            # Like first creation: never materialize a DB on an image layer.
            raise StoreError('operational_target')
    except (OSError, ValueError):
        raise StoreError('operational_target') from None
    return path


def write_local_snapshot(settings, output_directory, *, now: datetime) -> Path:
    """Offline/online manual capture beside the live volume; never a file copy."""
    output = _private_directory(output_directory, empty=False)
    directory = operational_directory(settings)
    instance = _instance(directory)
    name = f'{_stamp(now)}-{instance}.operational.sqlite'
    store = OperationalStore(directory / DATABASE, deployment_id=instance, readonly=True)
    try:
        info = store.capture(output / name)
    finally:
        store.close()
    captured_at = now.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    _write_new(output / (name + '.manifest.json'), _encode(_manifest(info, captured_at, file=name)))
    _fsync_directory(output)
    return output / name


def _check_manifest(raw: bytes, *, remote_key: str | None):
    try:
        if type(raw) is not bytes or len(raw) > MANIFEST_LIMIT:
            raise ValueError
        value = json.loads(raw)
        location = 'objects' if remote_key is not None else 'file'
        if (type(value) is not dict or _encode(value) != raw
                or set(value) != {'version', 'kind', 'instance_id', 'schema_version', 'size', 'sha256',
                                  'pending_rows', 'exported_rows', 'captured_at', location}
                or value['version'] != 1 or type(value['version']) is not int or value['kind'] != KIND
                or not _uuid(value['instance_id']) or type(value['captured_at']) is not str
                or type(value['size']) is not int or value['size'] < 1
                or type(value['sha256']) is not str or not _HEX.fullmatch(value['sha256'])
                or any(type(value[k]) is not int or value[k] < 0 for k in ('pending_rows', 'exported_rows'))
                or type(value['schema_version']) is not int):
            raise ValueError
        if remote_key is not None:
            base = remote_key.removesuffix('.manifest.json')
            rows = value['objects']
            if (type(rows) is not list or not rows or sum(
                    r['size'] if type(r) is dict and type(r.get('size')) is int else -1 for r in rows) != value['size']):
                raise ValueError
            for index, row in enumerate(rows):
                if (type(row) is not dict or set(row) != {'key', 'size', 'sha256'} or row['key'] != f'{base}.part-{index:04d}'
                        or not 0 < row['size'] <= PART_BYTES or type(row['sha256']) is not str
                        or not _HEX.fullmatch(row['sha256'])):
                    raise ValueError
        elif type(value['file']) is not str or '/' in value['file'] or not value['file'].endswith('.operational.sqlite'):
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError):
        raise StoreError('operational_snapshot') from None
    if value['schema_version'] != SCHEMA_VERSION:
        # Downgrade and unknown upgrades both refuse: no cross-version restore.
        raise StoreError('operational_snapshot_schema')
    return value


async def restore(storage, target, *, snapshot_path=None, manifest_key=None) -> dict:
    """Materialize a verified snapshot into an empty private directory.

    The instance marker is written last and is the completion point: an
    interrupted restore leaves a directory Core and a rerun both refuse, and
    nothing outside this command's own staging directory is ever removed.
    """
    if (snapshot_path is None) == (manifest_key is None):
        raise StoreError('operational_input')
    target = _private_directory(target, empty=True)
    if manifest_key is not None:
        if (type(manifest_key) is not str or not manifest_key.startswith(PREFIX)
                or not re.fullmatch(re.escape(PREFIX) + _STAMP.pattern + r'-[0-9a-f-]{36}\.manifest\.json', manifest_key)):
            raise StoreError('operational_input')
        try:
            raw = await storage.read_exact_bytes(manifest_key, max_bytes=MANIFEST_LIMIT)
        except Exception:
            raise StoreError('operational_snapshot') from None
        if raw is None:
            raise StoreError('operational_snapshot')
        manifest = _check_manifest(raw, remote_key=manifest_key)
    else:
        source = Path(snapshot_path)
        try:
            raw = Path(str(source) + '.manifest.json').read_bytes()
        except OSError:
            raise StoreError('operational_snapshot') from None
        manifest = _check_manifest(raw, remote_key=None)
        if manifest['file'] != source.name:
            raise StoreError('operational_snapshot')
    instance = manifest['instance_id']
    binding = await read_binding(storage)
    if binding is not None and binding.instance_id != instance:
        raise StoreError('operational_instance_mismatch')
    staging = target / ('.restore-' + uuid4().hex)
    staging.mkdir(mode=0o700)
    os.chmod(staging, 0o700)  # the store refuses a staging directory the umask widened
    staged = staging / DATABASE
    digest, size = sha256(), 0
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        if manifest_key is not None:
            for row in manifest['objects']:
                # One bounded exact read per part (parts never exceed Core's
                # 32 MiB exact-I/O bound), checked against its manifest row.
                try:
                    data = await storage.read_exact_bytes(row['key'], max_bytes=row['size'])
                except Exception:
                    raise StoreError('operational_snapshot') from None
                if (type(data) is not bytes or len(data) != row['size']
                        or sha256(data).hexdigest() != row['sha256']):
                    raise StoreError('operational_snapshot')
                stream.write(data)
                digest.update(data)
                size += len(data)
        else:
            try:
                with open(source, 'rb') as image:
                    while chunk := image.read(1024 * 1024):
                        stream.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
            except OSError:
                raise StoreError('operational_snapshot') from None
        stream.flush()
        os.fsync(stream.fileno())
    if size != manifest['size'] or digest.hexdigest() != manifest['sha256']:
        raise StoreError('operational_snapshot')
    try:
        store = OperationalStore(staged, deployment_id=instance)
    except StoreError:
        raise StoreError('operational_snapshot') from None
    try:
        stats = store.pending_stats()
        if (stats.rows, stats.exported_rows) != (manifest['pending_rows'], manifest['exported_rows']):
            raise StoreError('operational_snapshot')
        # Keep the recorded object-store generation as restore evidence: the
        # next start rebuilds derived tables only against that same store and
        # refuses a missing binding (pending rows are untouched).
        record = store.checkpoint(BINDING)
        recorded = record.revision if record is not None and not record.reset and _uuid(record.revision) else UNBOUND
        marker = ProjectionCheckpoint(BINDING, record.generation if record is not None else uuid4().hex,
                                      recorded, RESTORED)
        store.apply_projection(marker, (), expected=record)
    finally:
        store.close()
    os.replace(staged, target / DATABASE)
    _fsync_directory(target)
    shutil.rmtree(staging)
    _write_new(target / MARKER, json.dumps({'version': 1, 'instance_id': instance}).encode())
    _fsync_directory(target)
    return {'instance_id': instance, 'pending_rows': stats.rows, 'exported_rows': stats.exported_rows,
            'size': size}


async def rebind(settings, storage, *, acknowledge: str) -> Binding:
    """Explicit operator replacement of the canonical binding; nothing else changes.

    ``instance-loss``: the bound volume is lost and this re-initialized volume
    becomes a new installation. ``object-store-change``: the object store
    deliberately changed; every derived table is rebuilt at the next start.
    """
    if acknowledge not in ('instance-loss', 'object-store-change'):
        raise StoreError('operational_input')
    directory = operational_directory(settings)
    instance = _instance(directory)
    OperationalStore(directory / DATABASE, deployment_id=instance, readonly=True).close()
    binding = await read_binding(storage)
    if acknowledge == 'instance-loss':
        if binding is None or binding.instance_id == instance:
            raise StoreError('operational_rebind_unneeded')
        generation = str(uuid4())
        from .exact_io import ExactStorageIOError
        handle = storage.begin_conditional_put(BINDING_KEY, _binding_bytes(instance, generation), max_bytes=1024,
                                               content_type='application/json', if_match=binding.etag)
        try:
            await handle.wait_local()
        except ExactStorageIOError:
            raise StoreError('operational_binding_conflict') from None
        return Binding(instance, generation, None)
    if binding is not None:
        raise StoreError('operational_rebind_unneeded')
    created = await _create_binding(storage, instance)
    if created is None:
        raise StoreError('operational_binding_conflict')
    return created


def main(argv=None) -> None:
    import argparse
    import sys
    parser = argparse.ArgumentParser(description='Operational store backup and recovery (OP7)')
    sub = parser.add_subparsers(dest='action', required=True)
    snap = sub.add_parser('snapshot', help='Write a validated local snapshot and manifest')
    snap.add_argument('--output-directory', required=True)
    rest = sub.add_parser('restore', help='Restore a snapshot into an empty private directory')
    rest.add_argument('--target', required=True)
    source = rest.add_mutually_exclusive_group(required=True)
    source.add_argument('--snapshot')
    source.add_argument('--manifest-key')
    rest.add_argument('--confirm-core-stopped', action='store_true')
    bind = sub.add_parser('rebind', help='Replace the canonical binding after an acknowledged loss')
    bind.add_argument('--acknowledge', required=True, choices=('instance-loss', 'object-store-change'))
    bind.add_argument('--confirm-core-stopped', action='store_true')
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.action != 'snapshot' and not args.confirm_core_stopped:
        parser.error(f'{args.action} requires --confirm-core-stopped')

    async def run():
        from ..config import get_settings
        settings = get_settings()
        if args.action == 'snapshot':
            path = await asyncio.to_thread(write_local_snapshot, settings, args.output_directory,
                                           now=datetime.now(timezone.utc))
            return {'snapshot': str(path)}
        from .storage import get_storage
        storage = get_storage()
        try:
            if args.action == 'restore':
                return await restore(storage, args.target, snapshot_path=args.snapshot,
                                     manifest_key=args.manifest_key)
            bound = await rebind(settings, storage, acknowledge=args.acknowledge)
            return {'instance_id': bound.instance_id}
        finally:
            try:
                await storage.close_exact_io()
            finally:
                await storage.close_legacy_io()
    try:
        result = asyncio.run(run())
    except StoreError as error:
        code = str(error)
        parser.exit(1, (code if code.startswith(('operational_', 'store_')) else 'operational_backup_refused') + '\n')
    except Exception:
        parser.exit(1, 'operational_backup_refused\n')
    print(json.dumps({'status': 'ok'} | result, sort_keys=True))


if __name__ == '__main__':
    main()
