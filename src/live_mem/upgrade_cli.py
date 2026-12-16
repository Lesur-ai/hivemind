"""Operator command for the offline 1.6 to 1.7 import into the authority store.

    python -m live_mem.upgrade_cli import-v2 --report /data/install/report.json \\
        --store-path /data/core/authority.sqlite --dry-run --confirm-stopped

Output is one JSON object on stdout. Exit codes: 0 done, 1 refused.
Diagnostics are fixed codes; no credential or backend detail is printed.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import stat
import sys

from hivemind_inference.maintenance import closed_pairs
from hivemind_authority.protocol import AUTHORITY_SCHEMA_VERSION
from hivemind_inference.migration_crypto import MaintenanceError

MAX_SECRET = 64 * 1024


def refuse(code='upgrade_config'):
    raise MaintenanceError(code)


def private_file(path, max_bytes=MAX_SECRET):
    """Bytes of an operator-owned 0600 regular file reached without symlinks."""
    if type(path) is not str or not os.path.isabs(path):
        refuse()
    if any(parent.is_symlink() for parent in Path(path).parents):
        refuse('maintenance_private')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        refuse()
    try:
        value = os.fstat(fd)
        if (not stat.S_ISREG(value.st_mode) or value.st_uid != os.getuid()
                or stat.S_IMODE(value.st_mode) != 0o600):
            refuse('maintenance_private')
        data = os.pread(fd, max_bytes + 1, 0)
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        refuse()
    return data


def closed_json(data):
    try:
        return json.loads(data, object_pairs_hook=closed_pairs)
    except (ValueError, UnicodeError, MaintenanceError):
        refuse()


async def import_v2_command(args):
    """Offline, reviewed 1.6 import; the operator must stop all old writers."""
    from datetime import datetime, timezone
    from hashlib import sha256
    from pathlib import Path
    from uuid import UUID, uuid4
    import os
    import re
    from hivemind_authority.import_v2 import ImportError, apply_held, prepare
    from hivemind_authority.protocol import Audit, canonical_utc, normalize_instant
    from hivemind_authority.schema import open_sqlite
    from hivemind_authority.sqlite import SQLiteAuthority
    from .config import get_settings
    from .core.embedded_secret import resolve_embedded_token
    from .core.auth_private_stores import create_private_stores, open_private_stores
    from .core.storage import get_storage
    from .core.storage_probe import StorageProbe
    if args.confirm_stopped is not True or not Path(args.report).is_absolute() or not Path(args.store_path).is_absolute():
        raise ImportError('import_offline_required')
    settings = get_settings()
    secret = resolve_embedded_token(settings, generate=False)
    if not secret or any(ord(char) < 32 or ord(char) == 127 for char in secret):
        raise ImportError('import_internal_credential')
    storage, store, private = get_storage(), None, None
    archive_key, source_key = '_system/archive/tokens-1.6.json', '_system/tokens.json'
    reservation_key = '_system/archive/tokens-1.6.importing'
    limit = 32 * 1024 * 1024
    class Stopped:
        async def verify(self):
            return args.confirm_stopped is True
    async def inventory():
        from .core import short_event as ev
        from .core.live_note_format import split_live_note_front_matter
        found = []
        metadata, created_at = {}, {}
        # One paged walk of the whole bucket (#3748): keep only what the checks
        # below read, never the full inventory, and no object count refuses it.
        from .core.exact_io import walk_exact
        mesh, prefixes, meta_keys, note_keys = set(), set(), [], []
        async for row in walk_exact(storage, ''):
            if match := re.match(r'^([A-Za-z0-9][A-Za-z0-9_-]{0,63})/', row.key):
                prefixes.add(match[1])
            if match := re.match(r'^([A-Za-z0-9][A-Za-z0-9_-]{0,63})/_hivemind/', row.key):
                mesh.add(match[1])
            if re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9_-]{0,63})/_meta\.json', row.key):
                meta_keys.append(row.key)
            elif re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9_-]{0,63})/live/[^/]+', row.key) and not row.key.endswith('.keep'):
                note_keys.append(row.key)
        for key in meta_keys:
            match = re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9_-]{0,63})/_meta\.json', key)
            if match:
                raw = await storage.read_exact_bytes(key, max_bytes=limit)
                try:
                    meta = closed_json(raw)
                    if (type(meta) is not dict or meta.get('space_id') != match[1]
                            or meta.get('owner_user_id') not in (None, '')
                            or meta.get('kind') == 'personal'):
                        raise ValueError
                    normalize_instant(meta.get('created_at'))
                except (ValueError, TypeError, UnicodeError, OverflowError, MaintenanceError):
                    raise ImportError('import_space') from None
                found.append(match[1])
                metadata[match[1]] = raw
                created_at[match[1]] = meta['created_at']
        if len(found) != len(set(found)) or not mesh <= set(found):
            raise ImportError('import_space')
        unresolved = {}
        for key in note_keys:
            space = re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9_-]{0,63})/live/[^/]+', key)[1]
            try:
                raw = await storage.read_exact_bytes(key, max_bytes=ev.MAX_NOTE_BYTES)
                content = raw.decode('utf-8')
                marker = ev.note_marker(content)
                if (marker is None and content.startswith('---') and split_live_note_front_matter(content) is None
                        and re.search(r'(?m)^\s*short_event\s*:', content)):
                    marker = ev.INVALID
            except Exception:
                marker = ev.INVALID
            if marker is None:
                continue
            if marker is not ev.INVALID and space in found:
                try:
                    terminal = await storage.read_exact_bytes(ev.terminal_key(space, marker['incarnation_sha256'],
                        marker['agent_id'], marker['event_sha256']), max_bytes=ev.MAX_TERMINAL_BYTES)
                except Exception:
                    terminal = None
                try:
                    meta_raw = metadata[space]
                    record = ev.parse_terminal(terminal, event_digest=marker['event_sha256'])
                    if (len(meta_raw) <= 65536 and ev.incarnation(meta_raw, space) == marker['incarnation_sha256']
                            and record['outcome'] == 'committed' and record['note']['key'] == key
                            and record['note']['body_sha256'] == ev.body_digest(content)
                            and record['note']['sha256'] == sha256(raw).hexdigest()):
                        continue
                except (ev.ReceiptError, TypeError, ValueError):
                    pass
            unresolved.setdefault(space, []).append(key)
        if unresolved:
            error = ImportError('import_unresolved_receipts')
            error.notes = {space: sorted(notes) for space, notes in sorted(unresolved.items())}
            raise error
        orphan_spaces = tuple(sorted(prefixes - set(found)))
        return tuple(sorted(found)), tuple(sorted(mesh)), created_at, orphan_spaces
    try:
        archived = await storage.read_exact_bytes(archive_key, max_bytes=limit)
        if args.dry_run:
            if archived is not None or await storage.read_exact_bytes(reservation_key, max_bytes=4096) is not None:
                raise ImportError('import_already_done')
            raw = await storage.read_exact_bytes(source_key, max_bytes=limit)
            spaces, mesh_spaces, space_created_at, orphan_spaces = await inventory()
            deployment, tenant, run = (str(uuid4()) for _ in range(3))
            instance_id = getattr(args, 'instance_id', None)
            if instance_id is None:
                instance_id = str(uuid4())
            now = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
            plan = prepare(raw, deployment_id=deployment, tenant_id=tenant, spaces=spaces, now=now,
                           internal_secret=secret, auth_mode=settings.hivemind_auth, instance_id=instance_id,
                           mesh_spaces=mesh_spaces, space_created_at=space_created_at, orphan_spaces=orphan_spaces)
            if not any(row['kind'] == 'internal' for row in plan.rows['credentials']):
                raise ImportError('import_internal_credential')
            report = dict(version=1, deployment_id=deployment, tenant_id=tenant, run_id=run, instance_id=instance_id,
                          imported_at=now, spaces=list(spaces), mesh_spaces=list(mesh_spaces), space_created_at=space_created_at,
                          source_sha256=plan.source_sha256, orphan_spaces=list(orphan_spaces), report=plan.report)
            payload = json.dumps(report, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
            path = Path(args.report)
            if any(parent.is_symlink() for parent in path.parents):
                raise ImportError('import_report')
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            return dict(status='dry-run', report=plan.report,
                        precondition='stop all 1.6 services and other importers')
        report = closed_json(private_file(args.report, max_bytes=limit))
        if type(report) is not dict or set(report) != {'version', 'deployment_id', 'tenant_id', 'run_id', 'instance_id',
                'imported_at', 'spaces', 'mesh_spaces', 'space_created_at', 'source_sha256', 'orphan_spaces', 'report'} or type(report['version']) is not int or report['version'] != 1:
            raise ImportError('import_report')
        try:
            if (type(report['run_id']) is not str or str(UUID(report['run_id'])) != report['run_id']
                    or type(report['imported_at']) is not str or not canonical_utc(report['imported_at'])
                    or type(report['spaces']) is not list or type(report['mesh_spaces']) is not list or type(report['report']) is not dict
                    or type(report['orphan_spaces']) is not list or any(type(v) is not str or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', v) for v in report['orphan_spaces'])
                    or report['orphan_spaces'] != sorted(set(report['orphan_spaces']))
                    or type(report['source_sha256']) is not str or not re.fullmatch('[0-9a-f]{64}', report['source_sha256'])):
                raise ValueError
        except (TypeError, ValueError, AttributeError):
            raise ImportError('import_report') from None
        if getattr(args, 'instance_id', None) is not None and args.instance_id != report['instance_id']:
            raise ImportError('import_review_mismatch')
        raw = archived if archived is not None else await storage.read_exact_bytes(source_key, max_bytes=limit)
        plan = prepare(raw, deployment_id=report['deployment_id'], tenant_id=report['tenant_id'],
                       spaces=tuple(report['spaces']), now=report['imported_at'], internal_secret=secret,
                       auth_mode=settings.hivemind_auth, instance_id=report['instance_id'],
                       mesh_spaces=tuple(report['mesh_spaces']), space_created_at=report['space_created_at'],
                       orphan_spaces=tuple(report['orphan_spaces']))
        if (sha256(raw).hexdigest() != report['source_sha256'] or plan.report != report['report']
                or not any(row['kind'] == 'internal' for row in plan.rows['credentials'])):
            raise ImportError('import_review_mismatch')
        target = Path(args.store_path)
        if target.is_symlink() or any(parent.is_symlink() for parent in target.parents):
            raise ImportError('import_target')
        if target.exists():
            store = open_sqlite(target, supported_version=AUTHORITY_SCHEMA_VERSION)
        receipt = None if store is None else store.read(None, lambda q: q.get('legacy_imports', ('1.6',)))
        if receipt is None and (tuple(report['spaces']), tuple(report['mesh_spaces']), report['space_created_at'], tuple(report['orphan_spaces'])) != await inventory():
            raise ImportError('import_space_changed')
        preintent_resume = False
        if store is not None and args.resume and receipt is None and archived is None:
            preintent_resume = (store.deployment_id == plan.deployment_id and store.store_version == 0
                and store.verify_audit() == plan.deployment_id
                and store.read(None, lambda q: q.audit_tail()) is None
                and await storage.read_exact_bytes(reservation_key, max_bytes=4096) is None)
        if store is None:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            os.close(fd)
            store = SQLiteAuthority(target, plan.deployment_id)
            private = create_private_stores(target.parent, plan.deployment_id)
        else:
            absent = all(not os.path.lexists(target.parent / kind) for kind in ('oidc', 'local'))
            if absent and args.resume and receipt is None:
                if not preintent_resume:
                    raise ImportError('import_target')
                private = create_private_stores(target.parent, plan.deployment_id)
            else:
                private = open_private_stores(target.parent, plan.deployment_id)
        audit = Audit(report['run_id'], report['imported_at'], 'system', plan.deployment_id,
                      'system', plan.deployment_id, 'import_v2', 'deployment', plan.deployment_id, 'success')
        changed = await apply_held(store, storage, Stopped(), plan, plan.review_sha256, audit,
                                   probe=StorageProbe(storage), resume=args.resume and not preintent_resume)
        # #1796: Graph's binding lives on the Core volume, next to the store.
        from .auth_install_cli import publish_graph_environment
        publish_graph_environment(target, plan.deployment_id, secret)
        return dict(status='imported' if changed else 'already-imported', report=plan.report)
    finally:
        try:
            if private is not None:
                private.close()
        finally:
            try:
                if store is not None:
                    store.close()
            finally:
                try:
                    await storage.close_exact_io()
                finally:
                    await storage.close_legacy_io()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == 'import-v2':
        parser = argparse.ArgumentParser(prog='python -m live_mem.upgrade_cli import-v2')
        parser.add_argument('--report', required=True, help='Private dry-run report path')
        parser.add_argument('--store-path', required=True, help='New or already imported SQLite store')
        parser.add_argument('--instance-id', help='Optional existing instance UUID, fixed by the dry-run report')
        actions = parser.add_mutually_exclusive_group(required=True)
        actions.add_argument('--dry-run', action='store_true')
        actions.add_argument('--apply', action='store_true')
        parser.add_argument('--resume', action='store_true', help='Resume an interrupted reserved import')
        parser.add_argument('--confirm-stopped', action='store_true',
                            help='All 1.6 Core/Graph services and other importers are stopped')
        args = parser.parse_args(argv[1:])
        if not args.confirm_stopped or (args.resume and args.dry_run):
            parser.error('--confirm-stopped is required; --resume requires --apply')
        import logging
        import re
        from hivemind_authority.import_v2 import ImportError
        previous_logging = logging.root.manager.disable
        logging.disable(logging.CRITICAL)
        try:
            result = asyncio.run(import_v2_command(args))
        except Exception as error:
            code = str(error) if type(error) is ImportError and str(error).startswith('import_') else 'import_refused'
            result = {'refused': code}
            if code == 'import_unresolved_receipts':
                result['notes'] = error.notes
            diagnostic = getattr(error, 'diagnostic', None)
            if type(diagnostic) is str and re.fullmatch(r'storage_[a-z_]+', diagnostic):
                result['diagnostic'] = diagnostic
            print(json.dumps(result, sort_keys=True))
            return 1
        finally:
            logging.disable(previous_logging)
        print(json.dumps(result, sort_keys=True))
        return 0
    print(json.dumps({'refused': 'upgrade_command'}, sort_keys=True))
    return 1


if __name__ == '__main__':
    sys.exit(main())
