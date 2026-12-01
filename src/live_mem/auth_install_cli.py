"""Create a fresh SQLite authority store and its first owner."""
import argparse
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

from hivemind_authority.install import InstallError, bootstrap
from hivemind_authority.protocol import AUTHORITY_SCHEMA_VERSION, Audit, Snapshot


def write_graph_environment(directory_fd, deployment_id, internal_secret):
    """Publish one private Compose env file without printing its bearer."""
    from hivemind_identity.values import canonical_uuid
    from hivemind_inference.maintenance import private
    from hivemind_inference.migration_crypto import write_new
    canonical_uuid(deployment_id)
    private(directory_fd, directory=True)
    if (type(internal_secret) is not str or not internal_secret
            or any(ord(char) < 32 or ord(char) == 127 for char in internal_secret)):
        raise InstallError('install_input')
    def quoted(value):
        # Compose expands dollars even in double-quoted dotenv values.
        return json.dumps(value, ensure_ascii=False).replace('$', '$$')
    data = ('HIVEMIND_AUTH_CORE_URL=http://hivemind:8002\n'
            + 'HIVEMIND_AUTH_DEPLOYMENT_ID=' + deployment_id + '\n'
            + 'HIVEMIND_AUTH_TRANSPORT_TOKEN=' + quoted(internal_secret) + '\n').encode()
    write_new(directory_fd, 'graph.env', data)


# #1796: the Core private volume is the single backup unit. Next to the
# authority store it holds Core's embedded Graph transport credential and the
# binding Graph mounts read-only (only this subdirectory, never the store).
CORE_SECRETS_DIRECTORY = 'secrets'
GRAPH_BINDING_DIRECTORY = 'graph'
EMBEDDED_TOKEN_BASENAME = 'long_embedded_token'


def core_directory(root, name):
    """Open one private child of the Core volume, creating it once with mode 0700."""
    from hivemind_inference.maintenance import private
    from .core.auth_oidc_secrets import no_symlinks
    root_fd = os.open(no_symlinks(root), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        private(root_fd, directory=True)
        try:
            os.mkdir(name, 0o700, dir_fd=root_fd)
            os.fsync(root_fd)
        except FileExistsError:
            pass
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
        try:
            private(fd, directory=True)
        except BaseException:
            os.close(fd)
            raise
        return fd
    finally:
        os.close(root_fd)


def publish_graph_environment(store_path, deployment_id, internal_secret):
    """Write Graph's binding on the Core volume, next to the store it binds."""
    fd = core_directory(Path(store_path).parent, GRAPH_BINDING_DIRECTORY)
    try:
        write_graph_environment(fd, deployment_id, internal_secret)
    finally:
        os.close(fd)


def install(path: Path, owner_email: str, store_factory, *, auth_mode='on', internal_secret=None):
    """Serialize initialization on the private volume, including local stores."""
    import fcntl
    from hivemind_inference.maintenance import private
    from .core.auth_oidc_secrets import no_symlinks
    path = no_symlinks(path)
    parent = os.open(no_symlinks(path.parent), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        private(parent, directory=True)
        fcntl.flock(parent, fcntl.LOCK_EX)
        if os.path.lexists(path):
            raise InstallError('install_target_exists')
        return _install_locked(path, owner_email, store_factory, auth_mode=auth_mode, internal_secret=internal_secret)
    finally:
        os.close(parent)


def _prepare_local_setup(private, owner, now):
    import secrets
    from datetime import timedelta
    from hashlib import sha256
    from .core.auth_browser import hashed
    from .core.auth_local_store import _ref
    challenge, token = str(uuid4()), secrets.token_urlsafe(32)
    content = b'{"version":1}'
    expires = (datetime.fromisoformat(now.replace('Z', '+00:00')) + timedelta(hours=24)).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    setup = dict(challenge_id=challenge, user_id=owner, operation='setup', sealed_ref=challenge,
                 sealed_sha256=sha256(content).hexdigest(), secret_hash=hashed(token), failed_attempts=0,
                 created_at=now, expires_at=expires, consumed_at=None, revoked_at=None)
    private.local.publish(_ref(private.local, challenge), challenge, content)
    return setup, challenge + '.' + token


def _install_locked(path: Path, owner_email: str, store_factory, *, auth_mode='on', internal_secret=None):
    """Publish a validated image atomically; never replace an existing target."""
    from .core.auth_private_stores import create_private_stores
    deployment, tenant, owner, instance = (str(uuid4()) for _ in range(4))
    now = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    audit = Audit(str(uuid4()), now, 'system', deployment, 'system', deployment,
                  'install', 'deployment', deployment, 'success')
    private = create_private_stores(path.parent, deployment)
    try:
        setup, access = _prepare_local_setup(private, owner, now) if auth_mode == 'on' else (None, None)
    finally:
        private.close()
    with TemporaryDirectory(prefix='.hivemind-install-', dir=path.parent) as directory:
        store = store_factory(Path(directory) / 'authority.sqlite', deployment)
        try:
            bootstrap(store, deployment_id=deployment, tenant_id=tenant, user_id=owner,
                      owner_email=owner_email, now=now, audit=audit, auth_mode=auth_mode,
                      internal_secret=internal_secret, instance_id=instance, local_setup=setup)
            if auth_mode == 'on':
                store.append_audit(Audit(str(uuid4()), now, 'system', 'installer', 'system', 'installer',
                                         'local_bind', 'user', owner, 'success'))
            image = store.snapshot()
            if (type(image) is not Snapshot or image.deployment_id != deployment
                    or image.schema_version != AUTHORITY_SCHEMA_VERSION or image.store_version != 1 or image.format != 'sqlite'):
                raise InstallError('install_snapshot')
        finally:
            close = getattr(store, 'close', None)
            if close is not None:
                close()
        staging = Path(directory) / 'published.sqlite'
        fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as output:
            output.write(image.data)
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(staging, path)
        except FileExistsError:
            raise InstallError('install_target_exists') from None
        try:
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            # A link may already be durable. Preserve it for operator inspection.
            raise InstallError('install_publication_uncertain') from None
    result = dict(status='ok', deployment_id=deployment, tenant_id=tenant, instance_id=instance)
    if auth_mode == 'on':
        result.update(owner_id=owner, local_setup=access)
    return result


async def install_destination(settings, output, target, owner_email, internal_secret, *,
                              storage_profile='strict', destination_bucket=None, allocation_prefix='hivemind-', progress=None):
    """Admit a new S3 destination before publishing the local authority store."""
    import re
    from urllib.parse import urlsplit
    from hivemind_identity.email import EmailPolicy, normalize_email
    from hivemind_inference.migration_crypto import write_new
    from .core.s3_destination import _backend_admission, _directory, observe_stale_condition
    from .core.s3_destination import prepare_destination
    from .core.storage import StorageService
    from hivemind_authority.sqlite import SQLiteAuthority
    from uuid import NAMESPACE_URL, uuid5
    target, output = Path(target), Path(output)
    if os.path.lexists(output):
        raise InstallError('install_output_exists')
    try:
        if settings.hivemind_auth == 'on':
            normalize_email(owner_email, EmailPolicy(str(uuid5(NAMESPACE_URL, 'hivemind-import-v2'))))
        endpoint = urlsplit(settings.s3_endpoint_url)
        if (settings.storage_backend != 's3' or storage_profile not in ('strict', 'portable')
                or not target.is_absolute() or '..' in target.parts or os.path.lexists(target)
                or any(p.is_symlink() for p in (target, *target.parents))
                or not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,29}-', allocation_prefix)
                or destination_bucket is not None and (storage_profile != 'portable' or allocation_prefix != 'hivemind-'
                    or not re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]', destination_bucket)
                    or '..' in destination_bucket)
                or endpoint.scheme not in ('http', 'https') or not endpoint.hostname or endpoint.username is not None
                or endpoint.password is not None or endpoint.query or endpoint.fragment or endpoint.path not in ('', '/')
                or settings.s3_signature_mode not in ('sigv4', 'dual') or not internal_secret
                or any(ord(char) < 32 or ord(char) == 127 for char in internal_secret)):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise InstallError('install_input') from None
    seed, operation = str(uuid4()), str(uuid4())
    bucket = destination_bucket or allocation_prefix + seed.replace('-', '')
    intent = json.dumps(dict(version=1, operation_id=operation, allocation_id=seed, bucket=bucket,
                             endpoint=settings.s3_endpoint_url, store_path=str(target)),
                        sort_keys=True, separators=(',', ':')).encode()
    try:
        path, fd = _directory(output)
    except FileExistsError:
        raise InstallError('install_output_exists') from None
    storage = None
    try:
        write_new(fd, 'intent.json', intent)
        if progress is not None:
            progress['intent'] = True
        storage = StorageService(settings.model_copy(update={'s3_bucket_name': bucket}))
        if storage_profile == 'strict':
            await storage.allocate_fresh_bucket(seed, region=settings.s3_region_name, prefix=allocation_prefix)
            owned = await _backend_admission(storage, f'_system/auth-fresh/{operation}/')
        else:
            owned, _ = await prepare_destination(storage, operation_id=operation, intent=intent,
                region=settings.s3_region_name, allocation_id=None if destination_bucket else seed,
                allocation_prefix=allocation_prefix, probe_delete=False)
        honored = await observe_stale_condition(storage, owned)
        entries = await storage.list_exact_objects('', max_objects=100)
        if {entry.key: entry.size for entry in entries} != {key: len(data) for key, data in owned.items()}:
            raise InstallError('install_foreign_objects')
        for key, data in owned.items():
            if await storage.read_exact_bytes(key, max_bytes=32 * 1024 * 1024) != data:
                raise InstallError('install_readback')
        result = install(target, owner_email, SQLiteAuthority, auth_mode=settings.hivemind_auth,
                         internal_secret=internal_secret) | {'bucket': bucket, 'storage_conditions_honored': honored}
        publish_graph_environment(target, result['deployment_id'], internal_secret)
        write_new(fd, 'complete.json', json.dumps({k: v for k, v in result.items() if k != 'local_setup'},
                                                 sort_keys=True, separators=(',', ':')).encode())
        return result
    finally:
        os.close(fd)
        if storage is not None:
            try:
                await storage.close_exact_io()
            finally:
                await storage.close_legacy_io()



def oidc_provision_main(argv):
    """Provision initial OIDC rows; use rotate-secret for existing sealed clients."""
    import re
    from uuid import UUID, uuid5
    import idna
    from hivemind_authority.schema import open_sqlite
    from .core.auth_oidc_secrets import (OidcConfigurationRefusal, _configured,
        load_oidc_connections_file, parse_secret_ref, provision_oidc_connection)
    parser = argparse.ArgumentParser(description='Provision initial OIDC connections offline')
    parser.add_argument('--store-path', required=True)
    parser.add_argument('--connections-file', required=True)
    parser.add_argument('--secret-ref', action='append', default=[])
    parser.add_argument('--secret-env', action='append', default=[])
    parser.add_argument('--allowed-domain', action='append', default=[])
    args = parser.parse_args(argv)
    store = private = None
    try:
        def parse(items, repeated=False):
            result = {}
            for item in items:
                if '=' not in item:
                    raise InstallError('oidc_provision_input')
                key, value = item.split('=', 1)
                if not key or not value or (key in result and not repeated):
                    raise InstallError('oidc_provision_input')
                if repeated:
                    result.setdefault(key, []).append(value)
                else:
                    result[key] = value
            return result
        refs, secrets, domains = (parse(args.secret_ref), parse(args.secret_env), parse(args.allowed_domain, True))
        document = load_oidc_connections_file(args.connections_file)
        connections = document['connections']
        if (not connections or set(refs) & set(secrets) or set(refs) | set(secrets) != set(connections)
                or set(domains) != set(connections) or not Path(args.store_path).is_absolute()):
            raise InstallError('oidc_provision_input')
        for values in domains.values():
            if (len(values) != len(set(values)) or any(not value or
                    idna.encode(value, uts46=True, transitional=False, std3_rules=True).decode('ascii').lower() != value
                    for value in values)):
                raise InstallError('oidc_provision_input')
        if any(not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}', name) for name in secrets.values()):
            raise InstallError('oidc_provision_input')
        if any(value != 'none' and not re.fullmatch(r'env:[A-Za-z_][A-Za-z0-9_]{0,127}', value)
               for value in refs.values()):
            raise InstallError('oidc_provision_input')
        store = open_sqlite(Path(args.store_path), supported_version=AUTHORITY_SCHEMA_VERSION)
        store.verify_audit()
        if store.read(None, lambda q: q.auth_mode) != 'on':
            raise InstallError('oidc_provision_input')
        if secrets:
            from .core.auth_private_stores import open_private_stores
            private = open_private_stores(Path(args.store_path).parent, store.deployment_id)
            for key in secrets:
                secret_id = uuid5(UUID(private.oidc.store_id), 'oidc-client:' + key)
                version_id = uuid5(secret_id, 'initial')
                refs[key] = f'sealed:{private.oidc.store_id}/{secret_id}/{version_id}'
                existing = store.read(None, lambda q: q.get('oidc_connections', (key,)))
                if existing is not None and existing['secret_ref'].startswith('sealed:'):
                    held = parse_secret_ref(existing['secret_ref'], 'oidc_client_secret')
                    # Provisioning replays the current version; rotation owns
                    # version changes. A different store is loss recovery only.
                    if held.store_id == private.oidc.store_id:
                        refs[key] = existing['secret_ref']
        planned = {}
        for key, raw in connections.items():
            client = raw.get('client') if type(raw) is dict else None
            if type(client) is not dict:
                raise InstallError('oidc_provision_input')
            row = dict(connection_id=key, issuer=raw.get('issuer'), client_id=client.get('client_id'),
                       allowed_email_domains=json.dumps(sorted(domains[key]), ensure_ascii=True, separators=(',', ':')),
                       secret_ref=refs[key], status='active')
            _configured(key, raw, row)
            value = os.environ.get(secrets[key]) if key in secrets else None
            if key in secrets and (not value or len(value.encode()) > 1024 * 1024):
                raise InstallError('oidc_provision_input')
            purpose = 'oidc_client_private_key' if client.get('token_endpoint_auth_method') == 'private_key_jwt' else 'oidc_client_secret'
            planned[key] = (row, value, purpose)
        def check(q):
            missing = []
            for key, (row, value, purpose) in planned.items():
                existing = q.get('oidc_connections', (key,))
                if existing is None:
                    missing.append(key)
                elif (existing['status'] == 'disabled' and existing['secret_ref'].startswith('sealed:')
                      and key in secrets and row['secret_ref'].startswith('sealed:')
                      and existing['secret_ref'] != row['secret_ref']
                      and parse_secret_ref(existing['secret_ref'], purpose).store_id != private.oidc.store_id
                      and all(existing[field] == row[field] for field in
                              ('issuer', 'client_id', 'allowed_email_domains'))):
                    missing.append(key)
                elif dict(existing) != row:
                    raise InstallError('oidc_connection_exists')
                elif value is not None:
                    from .core.auth_oidc_secrets import resolve_secret_ref
                    import hmac
                    held = resolve_secret_ref(row['secret_ref'], purpose=purpose, sealed_store=private.oidc,
                                              deployment_id=store.deployment_id)
                    if not hmac.compare_digest(held, value):
                        raise InstallError('oidc_connection_exists')
            return q.store_version, missing
        version, missing = store.read(None, check)
        if missing:
            now = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
            audit = Audit(str(uuid4()), now, 'system', store.deployment_id, 'system', store.deployment_id,
                          'oidc_provision', 'deployment', store.deployment_id, 'success')
            def create(tx):
                if check(tx)[1] != missing:
                    raise InstallError('oidc_connection_exists')
                for key in missing:
                    row, value, purpose = planned[key]
                    previous = tx.get('oidc_connections', (key,))
                    provision_oidc_connection(tx, None if private is None else private.oidc,
                        connection_id=key, issuer=row['issuer'], client_id=row['client_id'],
                        allowed_email_domains=domains[key], secret_ref=row['secret_ref'], secret=value, purpose=purpose,
                        activate_disabled=previous is not None)
            store.transact(None, version, audit, create)
        result = {'status': 'ok', 'created': len(missing)}
    except Exception as error:
        code = str(error) if type(error) is InstallError else error.code if isinstance(error, OidcConfigurationRefusal) else 'oidc_provision_refused'
        result = {'refused': code}
    finally:
        for resource in (private, store):
            if resource is not None:
                try:
                    resource.close()
                except Exception:
                    result = {'refused': 'oidc_provision_refused'}
    print(json.dumps(result))
    return 0 if result.get('status') == 'ok' else 1



def oidc_rotate_secret_main(argv):
    """Rotate an installed sealed client offline without exposing its secret."""
    from .core.auth_oidc_rotation import rotate_secret
    class Parser(argparse.ArgumentParser):
        def error(self, message):
            # argparse normally echoes rejected argv, including variable names.
            raise InstallError('oidc_rotation_input')
    parser = Parser(description='Rotate one sealed OIDC client secret with Core stopped')
    parser.add_argument('--store-path', required=True)
    parser.add_argument('--secret-env', required=True)
    try:
        args = parser.parse_args(argv)
        connection, separator, variable = args.secret_env.partition('=')
        if not separator or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}', variable):
            raise InstallError('oidc_rotation_input')
        result = rotate_secret(args.store_path, connection, variable)
    except Exception as error:
        result = {'refused': str(error) if type(error) is InstallError else 'oidc_rotation_refused'}
    print(json.dumps(result))
    return 0 if result.get('status') == 'ok' else 1


def local_setup_main(argv):
    """Issue one offline local setup challenge and revoke earlier challenges."""
    from uuid import NAMESPACE_URL, uuid5
    from hivemind_identity.email import EmailPolicy, normalize_email
    from hivemind_authority.schema import open_sqlite
    from .core.auth_private_stores import open_private_stores
    parser = argparse.ArgumentParser(description='Issue an offline local setup challenge')
    parser.add_argument('--store-path', required=True)
    parser.add_argument('--user', required=True, help='Existing user email')
    args = parser.parse_args(argv)
    store = private = None
    try:
        path = Path(args.store_path)
        if not path.is_absolute() or '..' in path.parts or any(p.is_symlink() for p in (path, *path.parents)):
            raise InstallError('local_setup_input')
        email = normalize_email(args.user, EmailPolicy(str(uuid5(NAMESPACE_URL, 'hivemind-import-v2')))).key[2]
        store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
        store.verify_audit()
        def selected(q):
            # ADR-0038: case-insensitive; two accounts differing only by case refuse.
            from hivemind_identity.email import select_email_row
            from hivemind_identity.values import IdentityValidationError
            try:
                user = select_email_row(q.scan('users'), email, args.user)
            except IdentityValidationError:
                raise InstallError('local_setup_refused') from None
            users = [] if user is None else [dict(user)]
            if len(users) != 1 or users[0]['status'] not in ('pending', 'active') or q.get('local_credentials', (users[0]['user_id'],)) is not None:
                raise InstallError('local_setup_refused')
            return q.store_version, users[0]['user_id']
        version, user_id = store.read(None, selected)
        private = open_private_stores(path.parent, store.deployment_id)
        now = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
        setup, access = _prepare_local_setup(private, user_id, now)
        audit = Audit(str(uuid4()), now, 'system', 'installer', 'system', 'installer', 'local_bind', 'user', user_id, 'success')
        def issue(tx):
            if selected(tx)[1] != user_id:
                raise InstallError('local_setup_refused')
            for row in tx.scan('local_challenges'):
                if row['user_id'] == user_id and row['operation'] == 'setup' and row['revoked_at'] is None and row['consumed_at'] is None:
                    tx.put('local_challenges', dict(row) | {'revoked_at': now})
            tx.put('local_challenges', setup)
        store.transact(None, version, audit, issue)
        result = {'status': 'ok', 'user_id': user_id, 'local_setup': access}
    except Exception as error:
        result = {'refused': str(error) if type(error) is InstallError else 'local_setup_refused'}
    finally:
        for resource in (private, store):
            if resource is not None:
                try:
                    resource.close()
                except Exception:
                    result = {'refused': 'local_setup_refused'}
    print(json.dumps(result))
    return 0 if result.get('status') == 'ok' else 1


def private_stores_reinit_main(argv):
    """Explicitly retire credentials lost with both private stores, then recreate them."""
    import fcntl
    from hivemind_inference.maintenance import private as check_private
    from hivemind_authority.schema import open_sqlite
    from .core.auth_private_stores import create_private_stores
    parser = argparse.ArgumentParser(description='Recover after loss of both private stores')
    parser.add_argument('--store-path', required=True)
    parser.add_argument('--acknowledge-loss', action='store_true')
    args = parser.parse_args(argv)
    store = private = None
    parent_fd = None
    try:
        path = Path(args.store_path)
        if (not args.acknowledge_loss or not path.is_absolute() or '..' in path.parts
                or any(p.is_symlink() for p in (path, *path.parents))):
            raise InstallError('private_store_reinit_refused')
        parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        check_private(parent_fd, directory=True)
        fcntl.flock(parent_fd, fcntl.LOCK_EX)
        if any(os.path.lexists(path.parent / name) for name in ('oidc', 'local')):
            raise InstallError('private_store_reinit_refused')
        store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
        store.verify_audit()
        now = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
        def inventory(q):
            local = [dict(row) for row in q.scan('local_credentials')]
            challenges = {table: [dict(row) for row in q.scan(table)
                          if row['consumed_at'] is None and row['revoked_at'] is None]
                          for table in ('local_challenges', 'oidc_challenges')}
            sessions = [dict(row) for row in q.scan('browser_sessions') if row['revoked_at'] is None]
            for tenant in q.scan('tenants'):
                sessions.extend(dict(row) for row in q.scoped(tenant['tenant_id']).scan('browser_sessions')
                                if row['revoked_at'] is None)
            sealed = [dict(row) for row in q.scan('oidc_connections') if row['secret_ref'].startswith('sealed:')]
            return local, challenges, sessions, sealed
        version, state = store.read(None, lambda q: (q.store_version, inventory(q)))
        local, challenges, sessions, sealed = state
        reason = 'secret_lost:' + ','.join(sorted(row['connection_id'] for row in sealed))
        detail = json.dumps({'reason': reason}, sort_keys=True, separators=(',', ':'))
        if len(detail.encode()) > 2048:
            raise InstallError('private_store_reinit_refused')
        audit = Audit(str(uuid4()), now, 'system', store.deployment_id, 'system', store.deployment_id,
                      'private_store_reinit', 'deployment', store.deployment_id, 'success', detail)
        def retire(tx):
            if inventory(tx) != state:
                raise InstallError('private_store_reinit_refused')
            for row in local:
                tx.delete('local_credentials', (row['user_id'],))
            for table, rows in challenges.items():
                for row in rows:
                    tx.put(table, row | {'revoked_at': now})
            for row in sessions:
                scope = tx if row['tenant_id'] is None else tx.scoped(row['tenant_id'])
                scope.put('browser_sessions', row | {'revoked_at': now})
            for row in sealed:
                if row['status'] == 'active':
                    tx.put('oidc_connections', row | {'status': 'disabled'})
        with store._session() as db:
            last = db.execute("SELECT action FROM audit_events WHERE action IN "
                              "('private_store_reinit','private_store_reinit_complete') ORDER BY seq DESC LIMIT 1").fetchone()
        already_retired = (not (local or sessions or any(row['status'] == 'active' for row in sealed)
                                or any(challenges.values())) and last and last[0] == 'private_store_reinit')
        if not already_retired:
            store.transact(None, version, audit, retire)
        private = create_private_stores(path.parent, store.deployment_id)
        store.append_audit(Audit(str(uuid4()), now, 'system', store.deployment_id, 'system', store.deployment_id,
                                 'private_store_reinit_complete', 'deployment', store.deployment_id, 'success'))
        result = {'status': 'ok'}
    except Exception:
        result = {'refused': 'private_store_reinit_refused'}
    finally:
        for resource in (private, store):
            if resource is not None:
                try:
                    resource.close()
                except Exception:
                    result = {'refused': 'private_store_reinit_refused'}
        if parent_fd is not None:
            os.close(parent_fd)
    print(json.dumps(result))
    return 0 if result.get('status') == 'ok' else 1


def core_volume_adopt_main(argv):
    """Move the Graph transport credential and Graph's binding onto the Core volume.

    Never generates a credential: a new one would not match the internal
    credential recorded by the store or a 1.6 registry. Reruns, including after
    an interruption, are idempotent; a different credential already on the
    Core volume refuses. With an existing store, the credential Core will use
    must be the store's active internal credential before Graph is bound to it.
    """
    from hashlib import sha256
    from hivemind_authority.schema import open_sqlite
    from .core.auth_policy import RuntimeRefusal, store_internal_admit
    from .core.embedded_secret import _resolve_file_token, adopt_file_token
    from .core.models import EMBEDDED_TOKEN_SENTINEL
    parser = argparse.ArgumentParser(description='Adopt Core credentials onto the Core volume')
    parser.add_argument('--store-path', required=True)
    parser.add_argument('--legacy-secret', help='Embedded credential file of the retired secret volume')
    args = parser.parse_args(argv)
    store = None
    result = {'status': 'ok', 'adopted': False, 'graph_binding': False}
    try:
        path = Path(args.store_path)
        legacy = None if args.legacy_secret is None else Path(args.legacy_secret)
        if any(p is not None and (not p.is_absolute() or '..' in p.parts) for p in (path, legacy)):
            raise InstallError('core_volume_adopt_input')
        token_path = path.parent / CORE_SECRETS_DIRECTORY / EMBEDDED_TOKEN_BASENAME
        # Core reads its credential file from its own setting; a store outside
        # that volume root would bind Graph to a credential Core never reads.
        configured = (os.environ.get('LONG_EMBEDDED_TOKEN_FILE') or '').strip()
        if configured and Path(configured) != token_path:
            raise InstallError('core_volume_layout')
        # Same precedence as Core: a non-empty LONG_EMBEDDED_TOKEN wins over any
        # file, so such a deployment has no file to adopt, only a binding.
        environment = (os.environ.get('LONG_EMBEDDED_TOKEN') or '').strip()
        if environment == EMBEDDED_TOKEN_SENTINEL:
            raise InstallError('core_volume_adopt_input')
        if legacy is not None and not environment:
            token = _resolve_file_token(str(legacy), generate=False)
            if not token:
                raise InstallError('core_volume_legacy_secret')
            os.close(core_directory(path.parent, CORE_SECRETS_DIRECTORY))
            existed = _resolve_file_token(str(token_path), generate=False) is not None
            if adopt_file_token(str(token_path), token) != token:
                raise InstallError('core_volume_secret_conflict')
            result['adopted'] = not existed
        if os.path.lexists(path):
            secret = environment or _resolve_file_token(str(token_path), generate=False)
            if not secret:
                raise InstallError('core_volume_secret_missing')
            store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
            now = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
            digest = 'sha256:' + sha256(secret.encode()).hexdigest()
            try:
                store.read(None, lambda q: store_internal_admit(q, digest, now))
            except RuntimeRefusal:
                raise InstallError('core_volume_secret_mismatch') from None
            publish_graph_environment(path, store.deployment_id, secret)
            result['graph_binding'] = True
    except Exception as error:
        result = {'refused': str(error) if type(error) is InstallError else 'core_volume_adopt_refused'}
    finally:
        if store is not None:
            try:
                store.close()
            except Exception:
                result = {'refused': 'core_volume_adopt_refused'}
    print(json.dumps(result, sort_keys=True))
    return 0 if result.get('status') == 'ok' else 1


_REFUSAL_CODE = re.compile(r'(fresh_install|s3_destination|exact_io)_[a-z0-9_]+')


def _refusal_diagnostic(error):
    """The fixed admission/witness code of a refusal; raw backend detail never qualifies."""
    try:
        from .core.s3_destination import FreshInstallError
        from .core.storage import ExactStorageIOError
    except Exception:
        return None
    code = str(error)
    if isinstance(error, (FreshInstallError, ExactStorageIOError)) and _REFUSAL_CODE.fullmatch(code):
        return code
    return None


def main(argv=None, *, store_factory=None):
    import sys
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:2] == ['oidc', 'provision']:
        return oidc_provision_main(argv[2:])
    if argv[:2] == ['oidc', 'rotate-secret']:
        return oidc_rotate_secret_main(argv[2:])
    if argv[:2] == ['local', 'setup']:
        return local_setup_main(argv[2:])
    if argv[:2] == ['private-stores', 'reinit']:
        return private_stores_reinit_main(argv[2:])
    if argv[:2] == ['core-volume', 'adopt']:
        return core_volume_adopt_main(argv[2:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store-path', required=True, help='New SQLite store path on the durable Core volume')
    parser.add_argument('--owner-email', help='First owner email, required in on mode')
    parser.add_argument('--output-directory', help='New private directory for S3 admission intent')
    parser.add_argument('--storage-profile', choices=('strict', 'portable'))
    parser.add_argument('--destination-bucket')
    parser.add_argument('--bucket-prefix')
    args = parser.parse_args(argv)
    if (not args.output_directory and any((args.storage_profile, args.destination_bucket, args.bucket_prefix))
            or args.destination_bucket and (args.storage_profile != 'portable' or args.bucket_prefix is not None)
            or args.bucket_prefix == ''):
        parser.error('S3 destination options require a compatible --output-directory and profile')
    progress = {'intent': False}
    previous_logging = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        if args.output_directory and os.path.lexists(args.output_directory):
            raise InstallError('install_output_exists')
        from hivemind_identity.email import EmailPolicy, normalize_email
        from uuid import NAMESPACE_URL, uuid5
        path = Path(args.store_path)
        if (not path.is_absolute() or '..' in path.parts
                or any(p.is_symlink() for p in (path, *path.parents))):
            raise InstallError('install_input')
        if os.path.lexists(path):
            raise InstallError('install_target_exists')
        from .config import get_settings
        from .core.embedded_secret import resolve_embedded_token
        settings = get_settings()
        try:
            if settings.hivemind_auth == 'on':
                normalize_email(args.owner_email, EmailPolicy(str(uuid5(NAMESPACE_URL, 'hivemind-import-v2'))))
        except (ValueError, TypeError):
            raise InstallError('install_input') from None
        if store_factory is None:
            from hivemind_authority.sqlite import SQLiteAuthority
            store_factory = SQLiteAuthority
        token_file = Path((getattr(settings, 'long_embedded_token_file', '') or '').strip() or '/')
        if (not (getattr(settings, 'long_embedded_token', '') or '').strip()
                and token_file.parent == path.parent / CORE_SECRETS_DIRECTORY):
            # A fresh Core volume has no credential directory yet.
            os.close(core_directory(path.parent, CORE_SECRETS_DIRECTORY))
        internal_secret = resolve_embedded_token(settings, generate=True)
        if not internal_secret:
            raise InstallError('install_internal_secret')
        if args.output_directory:
            import asyncio
            result = asyncio.run(install_destination(settings, args.output_directory, args.store_path,
                args.owner_email, internal_secret, storage_profile=args.storage_profile or 'strict',
                destination_bucket=args.destination_bucket, allocation_prefix=args.bucket_prefix or 'hivemind-',
                progress=progress))
        else:
            result = install(Path(args.store_path), args.owner_email, store_factory,
                             auth_mode=settings.hivemind_auth, internal_secret=internal_secret)
            # An interruption here leaves a published store without a binding;
            # `core-volume adopt --store-path` republishes it from the store.
            publish_graph_environment(path, result['deployment_id'], internal_secret)
    except Exception as error:
        if args.output_directory:
            output_exists = type(error) is InstallError and str(error) == 'install_output_exists'
            code = ('install_output_exists' if output_exists else
                    'install_retained_intent' if progress['intent'] else 'install_refused_before_submission')
            guidance = ('a new install needs a fresh output directory and target; retain the private operation directory and bucket; do not replay'
                        if output_exists else 'retain the private operation directory and bucket; do not replay'
                        if progress['intent'] else 'before backend submission')
            refusal = dict(refused=code, guidance=guidance)
            diagnostic = _refusal_diagnostic(error)
            if diagnostic:
                refusal['diagnostic'] = diagnostic
            print(json.dumps(refusal))
        else:
            code = str(error) if type(error) is InstallError else 'install_refused'
            print(json.dumps(dict(refused=code)))
        return 1
    finally:
        logging.disable(previous_logging)
    print(json.dumps(result, sort_keys=True))
    if result.get('storage_delete_qualified') is False:
        print('warning: MID commits unavailable: storage_delete_unqualified')
    if result.get('storage_conditions_honored') is False:
        print('warning: the S3 service applies stale conditional writes; a late write can overwrite '
              'a newer object. QNAP is for local/development use only, not production (see docs/S3_SUPPORT.md)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
