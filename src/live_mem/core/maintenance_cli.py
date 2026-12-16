"""Store-backed operator maintenance: snapshot, audit, restore, auth mode and online pauses."""
import argparse
import asyncio
from datetime import datetime, timezone
import os

from hivemind_inference.maintenance import MaintenanceError, private
from hivemind_authority.protocol import AUTHORITY_SCHEMA_VERSION


def read_credential(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        private(fd)
        secret = os.pread(fd, 4097, 0).decode().strip()
    except UnicodeError:
        raise MaintenanceError('maintenance_authority') from None
    finally:
        os.close(fd)
    if not secret or len(secret) > 4096:
        raise MaintenanceError('maintenance_authority')
    return secret


async def store_maintenance(action, store, sink, *, directory=None, snapshot_path=None,
                            recovery_sink=None, settings_path=None, staging=None):
    """Run the store-backed maintenance commands on already opened resources."""
    from hivemind_authority.export import AuditExporter, verify_store_and_exports
    if action == 'verify-audit':
        return await verify_store_and_exports(store, sink)
    if action == 'export-audit':
        return await AuditExporter(store, sink).export(shutdown=True)
    if action == 'snapshot' and directory is not None:
        from hivemind_authority.snapshot import write_snapshot
        from hivemind_authority.snapshot_remote import _settle
        await verify_store_and_exports(store, sink)
        return await _settle(asyncio.create_task(asyncio.to_thread(write_snapshot, store, directory)))
    if action == 'restore' and snapshot_path is not None:
        from datetime import datetime, timezone
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from uuid import uuid4
        from hivemind_authority.protocol import StoreError
        from hivemind_authority.snapshot import read_snapshot
        from hivemind_authority.snapshot_remote import _settle, prepare_recovery_snapshot, verify_staged, verify_temporary_sqlite
        image = await asyncio.to_thread(read_snapshot, snapshot_path)
        if image.deployment_id != store.deployment_id or image.format != store.dialect:
            raise ValueError('maintenance_input')
        if store.dialect == 'postgres':
            if (staging is None or staging is store or staging.deployment_id != store.deployment_id
                    or staging.dialect != 'postgres' or staging.schema == store.schema
                    or staging.store_version != 0 or staging.verify_audit() != staging.deployment_id):
                raise ValueError('maintenance_staging')
        elif store.dialect != 'sqlite' or staging is not None:
            raise ValueError('maintenance_staging')
        if recovery_sink is not None:
            if settings_path is None or os.path.lexists(settings_path):
                raise ValueError('maintenance_input')
            if store.store_version != 0 or store.verify_audit() != store.deployment_id:
                raise StoreError('snapshot')
            async def recover():
                at = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
                if staging is not None:
                    bound = await prepare_recovery_snapshot(image, staging, sink, recovery_sink, at=at, event_id=str(uuid4()))
                else:
                    from hivemind_authority.sqlite import SQLiteAuthority
                    with TemporaryDirectory(prefix='.authority-restore-', dir=store.path.parent) as folder:
                        temp = SQLiteAuthority(Path(folder) / 'authority.sqlite', store.deployment_id)
                        try:
                            bound = await prepare_recovery_snapshot(image, temp, sink, recovery_sink, at=at, event_id=str(uuid4()))
                        finally:
                            temp.close()
                await _settle(asyncio.create_task(asyncio.to_thread(store.restore, bound)))
                def publish_settings():
                    path = Path(settings_path)
                    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, 'w') as output:
                        output.write('AUTHORITY_AUDIT_PREFIX=' + recovery_sink.prefix + '\n')
                        output.flush()
                        os.fsync(output.fileno())
                    fd = os.open(path.parent, os.O_RDONLY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                await _settle(asyncio.create_task(asyncio.to_thread(publish_settings)))
                return 'restored'
            return await _settle(asyncio.create_task(recover()))
        if settings_path is not None:
            raise ValueError('maintenance_input')
        if staging is None:
            await verify_temporary_sqlite(image, sink, directory=store.path.parent)
        else:
            await verify_staged(image, staging, sink)
        await _settle(asyncio.create_task(asyncio.to_thread(store.restore, image)))
        return 'restored'
    raise ValueError('maintenance_input')


def authority_main(argv):
    """Open a guarded local store and perform one store maintenance action."""
    import json
    from pathlib import Path
    from hivemind_authority.export import StorageAuditSink
    from hivemind_authority.schema import open_postgres, open_sqlite
    from .storage import get_storage
    parser = argparse.ArgumentParser(description='Authority store maintenance')
    parser.add_argument('action', choices=('snapshot', 'verify-audit', 'export-audit', 'restore', 'auth-mode', 'pending-users', 'email-collisions',
                                           'oidc-bindings-review', 'migrate', 'migrate-preflight', 'claude-domains'))
    backend = parser.add_mutually_exclusive_group(required=True)
    backend.add_argument('--store-path')
    backend.add_argument('--postgres-dsn-file')
    parser.add_argument('--postgres-schema', default='hivemind_authority')
    parser.add_argument('--staging-schema')
    parser.add_argument('--audit-prefix', default=os.environ.get('AUTHORITY_AUDIT_PREFIX', '_system/audit/'))
    parser.add_argument('--output-directory')
    parser.add_argument('--snapshot')
    parser.add_argument('--audit-namespace')
    parser.add_argument('--settings-output')
    parser.add_argument('--mode', choices=('on', 'off'))
    parser.add_argument('--owner-email', help='First owner when enabling a fresh off-mode store')
    parser.add_argument('--confirm-core-stopped', action='store_true')
    parser.add_argument('--resume-report', action='store_true')
    parser.add_argument('--to-version', type=int)
    parser.add_argument('--tenant', help='Tenant whose Claude Auto-connect domains claude-domains reads or sets')
    parser.add_argument('--domain', action='append', default=[],
                        help='Lowercase domain admitted by Claude Auto-connect (repeat; replaces the list)')
    parser.add_argument('--clear', action='store_true', help='Admit no Claude Auto-connect address in the tenant')
    parser.add_argument('--connections-file',
                        help='OIDC connections file whose pending_user_connections and pending_domain_connections'
                             ' oidc-bindings-review compares'
                             ' (default: AUTH_OIDC_CONNECTIONS_FILE)')
    args = parser.parse_args(argv)
    if args.resume_report and (args.action != 'auth-mode' or args.mode != 'on' or not args.confirm_core_stopped):
        parser.error('--resume-report requires auth-mode --mode on --confirm-core-stopped')
    if (args.action in ('snapshot', 'migrate')) != bool(args.output_directory):
        parser.error('--output-directory is required only for snapshot and migrate')
    if (args.action == 'restore') != bool(args.snapshot):
        parser.error('--snapshot is required only for restore')
    if bool(args.audit_namespace) != bool(args.settings_output) or (args.audit_namespace and args.action != 'restore'):
        parser.error('--audit-namespace and --settings-output are required together for restore')
    if args.action == 'migrate':
        if not args.to_version or not args.confirm_core_stopped or args.mode:
            parser.error('migrate requires --to-version and --confirm-core-stopped')
    elif args.action == 'migrate-preflight':
        if not args.to_version or args.confirm_core_stopped or args.mode:
            parser.error('migrate-preflight requires --to-version and changes nothing')
    elif args.action == 'auth-mode':
        if not args.mode or not args.confirm_core_stopped:
            parser.error('auth-mode requires --mode and --confirm-core-stopped')
    elif args.action == 'claude-domains':
        if not args.tenant or args.mode or args.domain and args.clear:
            parser.error('claude-domains requires --tenant, and at most one of --domain or --clear')
        if bool(args.domain or args.clear) != args.confirm_core_stopped:
            parser.error('claude-domains changes require --confirm-core-stopped; a read takes neither')
    elif args.mode or args.confirm_core_stopped:
        parser.error('--mode and --confirm-core-stopped are only valid for auth-mode or migrate')
    if (args.tenant or args.domain or args.clear) and args.action != 'claude-domains':
        parser.error('--tenant, --domain and --clear are only valid for claude-domains')
    if args.to_version and args.action not in ('migrate', 'migrate-preflight'):
        parser.error('--to-version is only valid for migrate and migrate-preflight')
    if args.connections_file and args.action != 'oidc-bindings-review':
        parser.error('--connections-file is only valid for oidc-bindings-review')
    if args.action == 'oidc-bindings-review' and not args.connections_file:
        args.connections_file = os.environ.get('AUTH_OIDC_CONNECTIONS_FILE') or None
    if args.owner_email and (args.action != 'auth-mode' or args.mode != 'on' or args.resume_report):
        parser.error('--owner-email is only valid when enabling auth')
    if args.postgres_dsn_file and args.action == 'restore':
        if not args.staging_schema or args.staging_schema == args.postgres_schema:
            parser.error('restore requires a distinct empty --staging-schema')
    elif args.staging_schema:
        parser.error('--staging-schema is only valid for PostgreSQL restore')
    async def run():
        if args.action == 'migrate-preflight':
            # Read-only preflight of every requested step. For schema 7,
            # how many 1.7 consents become a space setting and how many are dropped (#3721's rule).
            from hivemind_authority.schema import preflight_postgres, preflight_sqlite
            if args.postgres_dsn_file:
                report = preflight_postgres(read_credential(args.postgres_dsn_file), args.postgres_schema, args.to_version)
            else:
                report = preflight_sqlite(Path(args.store_path), args.to_version)
            print(json.dumps({'status': 'ok', 'to_version': args.to_version, 'migration_allowed': True} | report))
            return
        if args.action == 'migrate':
            from datetime import datetime, timezone
            from uuid import uuid4
            from hivemind_authority.schema import migrate_postgres, migrate_sqlite
            at = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
            options = dict(at=at, event_id=str(uuid4()), snapshot_directory=Path(args.output_directory))
            if args.postgres_dsn_file:
                before, after = migrate_postgres(read_credential(args.postgres_dsn_file), args.postgres_schema,
                                                 args.to_version, **options)
            else:
                before, after = migrate_sqlite(Path(args.store_path), args.to_version, **options)
            print(json.dumps({'status': 'ok', 'from_version': before, 'to_version': after}))
            return
        dsn = read_credential(args.postgres_dsn_file) if args.postgres_dsn_file else None
        if args.action == 'restore' and args.store_path:
            target = Path(args.store_path)
            if (not target.is_absolute() or '..' in target.parts
                    or any(path.is_symlink() for path in (target, *target.parents))):
                raise ValueError('maintenance_input')
            if not os.path.lexists(target):
                from hivemind_authority.snapshot import read_snapshot
                from hivemind_authority.sqlite import SQLiteAuthority
                image = read_snapshot(args.snapshot)
                if image.format != 'sqlite' or image.schema_version != AUTHORITY_SCHEMA_VERSION:
                    raise ValueError('maintenance_input')
                fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
                os.close(fd)
                store = SQLiteAuthority(target, image.deployment_id)
            else:
                store = open_sqlite(target, supported_version=AUTHORITY_SCHEMA_VERSION)
        else:
            store = (open_postgres(dsn, args.postgres_schema, supported_version=AUTHORITY_SCHEMA_VERSION) if dsn else
                     open_sqlite(Path(args.store_path), supported_version=AUTHORITY_SCHEMA_VERSION))
        storage, staging = None, None
        try:
            if args.action == 'pending-users':
                from datetime import datetime, timezone
                from hivemind_authority.import_v2 import pending_users
                at = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
                print(json.dumps({'status': 'ok', 'pending_users': pending_users(store, at)}))
                return
            if args.action == 'claude-domains':
                # #2778: the tenant's Claude Auto-connect domains; an empty list admits nobody.
                from datetime import datetime, timezone
                from .auth_claude_domains import parse_claude_domains, store_claude_domains, store_set_claude_domains
                if args.domain or args.clear:
                    at = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
                    current, changed = store_set_claude_domains(store, args.tenant, parse_claude_domains(args.domain), at)
                else:
                    current, changed = store_claude_domains(store, args.tenant), False
                print(json.dumps({'status': 'ok', 'changed': changed} | current))
                return
            if args.action == 'email-collisions':
                # ADR-0038, read-only: accounts written before the rule whose
                # addresses differ only by case. Every case-insensitive lookup
                # refuses them until an operator changes or deletes all but one.
                from hivemind_identity.email import fold_email_key
                def collisions(q):
                    groups = {}
                    for row in q.scan('users'):
                        if row['status'] != 'deleted':
                            groups.setdefault(fold_email_key(row['email_normalized']), []).append(
                                dict(user_id=row['user_id'], status=row['status'], origin=row['origin']))
                    return [dict(email=key, users=sorted(users, key=lambda u: u['user_id']))
                            for key, users in sorted(groups.items()) if len(users) > 1]
                print(json.dumps({'status': 'ok', 'email_collisions': store.read(None, collisions)}))
                return
            if args.action == 'oidc-bindings-review':
                # #2763, read-only. Before #2464 a pending installed or imported
                # account could be claimed through any active connection. That
                # binding stays active and later sign-ins take the bound path,
                # which never re-checks the assignment, so list every active
                # binding of such an account that is not on the connection the
                # connections file assigns to it (all of them when no file is
                # given: over-reporting is safe, under-reporting is not).
                # Revoking stays an explicit operator action. The assignment is
                # resolved like the first sign-in: entry, else domain rule (#3702).
                from .auth_oidc_secrets import load_oidc_connections_file, pending_connection_for
                by_user, by_domain = {}, {}
                if args.connections_file:
                    document = load_oidc_connections_file(args.connections_file)
                    by_user = dict(document['pending_user_connections'])
                    by_domain = dict(document['pending_domain_connections'])
                def assigned(user):
                    return pending_connection_for(user['user_id'], user['email_normalized'], by_user, by_domain)
                def review(q):
                    users = {row['user_id']: row for row in q.scan('users')}
                    connections = {row['connection_id']: row['status'] for row in q.scan('oidc_connections')}
                    result = []
                    for binding in q.scan('oidc_bindings'):
                        user = users.get(binding['user_id'])
                        if (binding['status'] != 'active' or user is None
                                or user['origin'] not in ('install', 'import_1_6')
                                or assigned(user) == binding['connection_id']):
                            continue
                        result.append(dict(user_id=user['user_id'], email=user['email'], origin=user['origin'],
                                           user_status=user['status'], connection_id=binding['connection_id'],
                                           connection_status=connections.get(binding['connection_id']),
                                           subject=binding['subject'], linked_at=binding['linked_at'],
                                           assigned_connection_id=assigned(user)))
                    return sorted(result, key=lambda row: (row['linked_at'], row['connection_id'], row['subject']))
                print(json.dumps({'status': 'ok', 'assignments_read': bool(args.connections_file),
                                  'oidc_bindings_to_review': store.read(None, review)}))
                return
            if args.action == 'auth-mode':
                from datetime import datetime, timezone
                from uuid import uuid4
                from hivemind_authority.protocol import Audit
                from hivemind_authority.audit import digest, encode
                def ungranted(q):
                    result = []
                    for tenant in q.scan('tenants'):
                        scoped = q.scoped(tenant['tenant_id'])
                        granted = {g['scope_id'] for g in scoped.scan('grants')
                                   if g['scope_kind'] == 'space' and g['revoked_at'] is None}
                        result.extend(s['space_id'] for s in scoped.scan('spaces')
                                      if s['kind'] == 'common' and s['space_id'] not in granted)
                    return sorted(result)
                current = store.read(None, lambda q: q.auth_mode)
                report = {}
                if args.resume_report:
                    from hivemind_authority.repository import latest_mode_transition
                    def resume(q):
                        spaces = ungranted(q)
                        raw = latest_mode_transition(q)
                        if (q.auth_mode != 'on' or raw is None or json.loads(raw) !=
                                {'ungranted_spaces_count': len(spaces), 'ungranted_spaces_digest': digest(spaces)}):
                            raise ValueError('auth_mode_report_changed')
                        return spaces
                    spaces = store.read(None, resume)
                    print(json.dumps({'status': 'ok', 'mode': 'on', 'changed': False, 'ungranted_spaces': spaces}))
                    return
                if current != args.mode:
                    at = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
                    deployment = store.deployment_id
                    if args.mode == 'off':
                        import re
                        from hivemind_authority.protocol import StoreError
                        version, spaces = store.read(None, lambda q: (q.store_version, [dict(space)
                            for tenant in q.scan('tenants') for space in q.scoped(tenant['tenant_id']).scan('spaces')]))
                        storage = get_storage()
                        # One paged walk of the whole bucket (#3748): only the Mesh space set
                        # is kept, and no object count refuses the inventory.
                        from .exact_io import walk_exact
                        mesh = {match[1] async for row in walk_exact(storage, '') if
                                (match := re.match(r'^([A-Za-z0-9][A-Za-z0-9_-]{0,63})/_hivemind/', row.key))}
                        if not mesh <= {row['space_id'] for row in spaces}:
                            raise StoreError('auth_mode_off_unsafe')
                        # Absence is not release evidence: only mark newly observed Mesh spaces.
                        changed = [row | {'mesh_bound': 1} for row in spaces
                                   if row['space_id'] in mesh and not row['mesh_bound']]
                        sealed = bool(mesh or any(row['mesh_bound'] for row in spaces))
                        action = 'authority.mesh_inventory' if sealed else 'authority.auth_mode'
                        audit = Audit(str(uuid4()), at, 'system', deployment, 'system', deployment,
                                      action, 'deployment', deployment, 'success')
                        def reconcile(tx):
                            for row in changed:
                                tx.scoped(row['tenant_id']).put('spaces', row)
                            if not sealed:
                                tx.set_auth_mode('off')
                        if changed or not sealed:
                            store.transact(None, version, audit, reconcile)
                        if sealed:
                            raise StoreError('auth_mode_off_unsafe')
                    else:
                        version, spaces, users, tenant = store.read(None, lambda q:
                            (q.store_version, ungranted(q), q.scan('users'), q.default_tenant_id))
                        setup = access = owner = email = None
                        if not users:
                            if not args.owner_email or not args.store_path:
                                raise ValueError('auth_mode_owner_required')
                            from uuid import NAMESPACE_URL, uuid5
                            from hivemind_identity.email import EmailPolicy, normalize_email
                            from .auth_private_stores import open_private_stores
                            from ..auth_install_cli import _prepare_local_setup
                            email = normalize_email(args.owner_email, EmailPolicy(str(uuid5(NAMESPACE_URL, 'hivemind-import-v2')))).key[2]
                            owner = str(uuid4())
                            private = open_private_stores(Path(args.store_path).parent, deployment)
                            try:
                                setup, access = _prepare_local_setup(private, owner, at)
                            finally:
                                private.close()
                        elif args.owner_email:
                            raise ValueError('auth_mode_owner_exists')
                        detail = encode({'ungranted_spaces_count': len(spaces),
                                         'ungranted_spaces_digest': digest(spaces)}).decode()
                        audit = Audit(str(uuid4()), at, 'system', deployment, 'system', deployment,
                                      'authority.auth_mode', 'deployment', deployment, 'success', detail)
                        def switch(tx):
                            if (ungranted(tx) != spaces or tx.auth_mode != 'off' or
                                    tx.scan('users') != users or tx.default_tenant_id != tenant):
                                raise ValueError('auth_mode_report_changed')
                            if owner is not None:
                                tx.put('users', dict(user_id=owner, status='pending', origin='install', email=args.owner_email,
                                    email_normalized=email, created_at=at, updated_at=at))
                                tx.scoped(tenant).put('tenant_members', dict(tenant_id=tenant, user_id=owner, role='manager'))
                                tx.put('operator_grants', dict(user_id=owner, created_by=None, revoked_at=None))
                                tx.put('local_challenges', setup)
                            tx.set_auth_mode('on')
                        store.transact(None, version, audit, switch)
                        report['ungranted_spaces'] = spaces
                        if access is not None:
                            report.update(owner_id=owner, local_setup=access)
                print(json.dumps({'status': 'ok', 'mode': args.mode, 'changed': current != args.mode} | report))
                return
            if args.staging_schema:
                staging = open_postgres(dsn, args.staging_schema, supported_version=AUTHORITY_SCHEMA_VERSION)
            storage = get_storage()
            sink = StorageAuditSink(storage, prefix=args.audit_prefix)
            recovery = StorageAuditSink(storage, prefix=args.audit_namespace) if args.audit_namespace else None
            result = await store_maintenance(args.action, store, sink, directory=args.output_directory,
                                             snapshot_path=args.snapshot, recovery_sink=recovery,
                                             settings_path=args.settings_output, staging=staging)
            print(json.dumps({'status': 'ok', 'result': str(result) if args.action == 'snapshot' else result}))
        finally:
            try:
                if staging is not None:
                    staging.close()
            finally:
                try:
                    store.close()
                finally:
                    if storage is not None:
                        await storage.close_exact_io()
    try:
        asyncio.run(run())
    except Exception as error:
        from hivemind_authority.snapshot_remote import SnapshotError
        from hivemind_authority.protocol import StoreError
        if isinstance(error, SnapshotError) and str(error) == 'audit_tip_ahead':
            parser.exit(1, f'audit_tip_ahead export_seq={error.export_tip} snapshot_seq={error.snapshot_tip}\n')
        if type(error) is StoreError and str(error) == 'auth_mode_off_unsafe':
            parser.exit(1, 'auth_mode_off_unsafe\n')
        from .auth_oidc_secrets import OidcConfigurationRefusal
        if type(error) is OidcConfigurationRefusal:
            # A fixed code: never a path, a secret or a parser message.
            parser.exit(1, error.code + '\n')
        if args.action == 'claude-domains' and type(error) is ValueError and str(error) in (
                'claude_domains', 'claude_domains_tenant'):
            parser.exit(1, str(error) + '\n')
        from hivemind_authority.schema import MigrationFailure
        if args.action == 'migrate' and type(error) is MigrationFailure:
            parser.exit(1, str(error) + '\n')
        parser.exit(1, 'maintenance_refused\n')


def online_main(argv):
    """Send an online controller action using the existing local internal secret."""
    import json
    from urllib.parse import urlsplit
    from ..config import get_settings
    from .embedded_secret import resolve_embedded_token
    parser = argparse.ArgumentParser(description='Online authority maintenance')
    parser.add_argument('action', choices=('pause', 'status', 'resume', 'settle'))
    parser.add_argument('--endpoint', default=None)
    parser.add_argument('--operation-id')
    parser.add_argument('--scope', action='append')
    parser.add_argument('--mode', choices=('background', 'all', 'cutover'))
    parser.add_argument('--event')
    parser.add_argument('--outcome', choices=('refused', 'committed'))
    parser.add_argument('--reason')
    args = parser.parse_args(argv)
    if args.action == 'pause':
        if not args.operation_id or not args.scope or not args.mode or args.event or args.outcome or args.reason:
            parser.error('pause requires --operation-id, --scope and --mode')
        body = dict(action='pause', operation_id=args.operation_id, scopes=args.scope, mode=args.mode)
    elif args.action == 'status':
        if args.scope or args.mode or args.event or args.outcome or args.reason:
            parser.error('status accepts only --operation-id')
        body = {'action': 'status'}
        if args.operation_id:
            body['operation_id'] = args.operation_id
    elif args.action == 'resume':
        if not args.operation_id or args.scope or args.mode or args.event or args.outcome or args.reason:
            parser.error('resume requires --operation-id')
        body = dict(action='resume', operation_id=args.operation_id)
    else:
        if not args.event or not args.outcome or not args.reason or args.operation_id or args.scope or args.mode:
            parser.error('settle requires --event, --outcome and --reason')
        body = dict(action='settle', event_id=args.event, outcome=args.outcome, reason=args.reason)
    settings = get_settings()
    endpoint = args.endpoint or f'http://127.0.0.1:{settings.mcp_server_port}'
    parsed = urlsplit(endpoint)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ('', '/') or parsed.query or parsed.fragment
            or parsed.scheme == 'http' and parsed.hostname not in ('localhost', '127.0.0.1', '::1')):
        parser.exit(1, 'maintenance_endpoint_invalid\n')
    secret = resolve_embedded_token(settings, generate=False)
    if not secret:
        parser.exit(1, 'maintenance_authority\n')
    import httpx
    try:
        with httpx.Client(base_url=endpoint, timeout=60, follow_redirects=False, trust_env=False) as client:
            response = client.post('/api/maintenance', json=body, headers={'Authorization': 'Bearer ' + secret})
        result = response.json()
        if type(result) is not dict or response.status_code != 200 or result.get('status') != 'ok':
            code = result.get('error') if type(result) is dict else None
            allowed = {'maintenance_input', 'maintenance_conflict', 'maintenance_authority',
                       'maintenance_foreign_operation', 'maintenance_unsettled', 'maintenance_unavailable', 'settle_too_early', 'maintenance_proof_required'}
            parser.exit(1, (code if code in allowed else 'maintenance_refused') + '\n')
    except (httpx.HTTPError, ValueError) as error:
        # #3187: a request Core may have received can still commit after the
        # client gives up; only a request that never left is a plain failure.
        undelivered = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout,
                       httpx.LocalProtocolError, httpx.UnsupportedProtocol, httpx.ProxyError)
        if args.action != 'status' and not isinstance(error, undelivered):
            parser.exit(1, 'maintenance_outcome_unknown\n')
        parser.exit(1, 'maintenance_unavailable\n')
    print(json.dumps(result, sort_keys=True))



def core_lease_main(argv):
    """Explicit offline emergency override; the operator asserts Core is stopped."""
    import json
    from pathlib import Path
    from uuid import uuid4
    from hivemind_authority.schema import open_sqlite
    from hivemind_authority.core_lease import CoreLease
    parser = argparse.ArgumentParser(description='Break a stopped Core serving lease')
    parser.add_argument('action', choices=('break',))
    parser.add_argument('--store-path', required=True)
    parser.add_argument('--confirm-core-stopped', action='store_true')
    args = parser.parse_args(argv)
    if not args.confirm_core_stopped:
        parser.error('break requires --confirm-core-stopped')
    try:
        store = open_sqlite(Path(args.store_path), supported_version=AUTHORITY_SCHEMA_VERSION)
        try:
            at = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
            CoreLease(store).break_stopped(at, str(uuid4()))
        finally:
            store.close()
    except Exception:
        parser.exit(1, 'maintenance_refused\n')
    print(json.dumps({'status': 'ok'}))

def main():
    import sys
    if sys.argv[1:2] == ['core-lease']:
        return core_lease_main(sys.argv[2:])
    if sys.argv[1:2] and sys.argv[1] in ('pause', 'status', 'resume', 'settle'):
        return online_main(sys.argv[1:])
    return authority_main(sys.argv[1:])


if __name__ == '__main__':
    main()
