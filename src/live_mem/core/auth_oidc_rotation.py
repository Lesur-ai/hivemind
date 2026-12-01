"""Offline sealed OIDC rotation; SQL alone authorizes the version transition."""
import hmac
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from hivemind_authority.install import InstallError
from hivemind_authority.protocol import AUTHORITY_SCHEMA_VERSION, Audit
from hivemind_authority.schema import open_sqlite
from hivemind_identity.values import canonical_uuid
from hivemind_inference.migration_crypto import read_private, write_new

from .auth_oidc_secrets import (
    MAX_PLAINTEXT, encoded, format_secret_ref, no_symlinks,
    parse_secret_ref, seal_oidc_secret,
)
from .auth_private_stores import PrivateStoreError, open_private_stores


def _reference(private, text, purpose):
    ref = parse_secret_ref(text, purpose)
    if not text.startswith('sealed:'):
        raise InstallError('oidc_rotation_not_sealed')
    if ref.store_id != private.store_id:
        raise InstallError('oidc_rotation_foreign_store')
    return ref


def _client_reference(private, text):
    if not text.startswith('sealed:'):
        raise InstallError('oidc_rotation_not_sealed')
    ref = _reference(private, text, 'oidc_client_secret')
    # Purpose is authenticated by resolve_exact, never trusted from metadata.
    frame = json.loads(private._file(ref.secret_id + '.' + ref.secret_version_id + '.sealed'))
    purpose = frame.get('purpose')
    if purpose not in ('oidc_client_secret', 'oidc_client_private_key'):
        raise InstallError('oidc_rotation_refused')
    ref = _reference(private, text, purpose)
    return ref, private.resolve_exact(ref)


def _detail(intent):
    return encoded(dict(from_version=intent['old'], to_version=intent['new'],
                        reason=intent['purpose'])).decode()


def _prepared_content(private, ref):
    """Authenticate a candidate even if publishing stopped at its pending link."""
    private._inventory()
    held = None
    for suffix in ('sealed', 'pending'):
        try:
            frame = private._file(ref.secret_id + '.' + ref.secret_version_id + '.' + suffix)
        except FileNotFoundError:
            continue
        content = private._decode(frame, private._binding(ref, ref.secret_version_id))
        if held is not None and not hmac.compare_digest(held, content):
            raise InstallError('oidc_rotation_conflict')
        held = content
    return held


def _discard_prepared(store, private, directory, name, intent, row):
    """Abandon only this exact, still-uncommitted private candidate."""
    new = _reference(private, intent['new'], intent['purpose'])
    def uncommitted(q):
        if (dict(q.get('oidc_connections', (intent['connection_id'],)) or {}) != dict(row)
                or row['secret_ref'] != intent['old'] or q.audit_event(new.secret_version_id) is not None
                or any(r['secret_ref'] == intent['new'] for r in q.scan('oidc_connections'))):
            raise InstallError('oidc_rotation_conflict')
    store.read(None, uncommitted)
    # Retire before forgetting the intent. A crash leaves either the same
    # authenticated candidate or a missing candidate that this path discards
    # again; it can never republish retired bytes under the old version ID.
    private.retire_exact(new)
    os.unlink(name, dir_fd=directory)
    os.fsync(directory)


def _finish(store, private, directory, name, intent):
    old = _reference(private, intent['old'], intent['purpose'])
    new = _reference(private, intent['new'], intent['purpose'])
    private.resolve_exact(new)
    def committed(q):
        row = q.get('oidc_connections', (intent['connection_id'],))
        event = q.audit_event(new.secret_version_id)
        if (row is None or row['secret_ref'] != intent['new'] or event is None
                or any(event[k] != v for k, v in dict(
                    actor_kind='system', actor_id=store.deployment_id,
                    credential_kind='system', credential_id=store.deployment_id,
                    action='oidc_secret_rotate', target_kind='oidc_connection',
                    target_id=intent['connection_id'], outcome='success', detail=_detail(intent)).items())
                or any(r['connection_id'] != intent['connection_id'] and r['secret_ref'] == intent['old']
                       for r in q.scan('oidc_connections'))):
            raise InstallError('oidc_rotation_conflict')
    store.read(None, committed)
    # Neither the private intent nor a missing row is permission to delete.
    # The audited SQL transition above is the positive retirement evidence.
    private.retire_exact(old)
    os.unlink(name, dir_fd=directory)
    os.fsync(directory)


def rotate_secret(path, connection_id, variable):
    """Rotate one installed client, preserving its row identity and bindings."""
    store = private = None
    directory = None
    try:
        path = no_symlinks(Path(path))
        try:
            canonical_uuid(connection_id)
        except (ValueError, TypeError):
            raise InstallError('oidc_rotation_input') from None
        value = os.environ.get(variable, '')
        content = value.encode('utf-8')
        if not 0 < len(content) <= MAX_PLAINTEXT:
            raise InstallError('oidc_rotation_value')
        store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
        store.verify_audit()
        version, row = store.read(None, lambda q: (q.store_version, q.get('oidc_connections', (connection_id,))))
        if row is None:
            raise InstallError('oidc_rotation_unknown_connection')
        if store.read(None, lambda q: q.auth_mode) != 'on' or row['status'] not in ('active', 'disabled'):
            raise InstallError('oidc_rotation_refused')
        if not row['secret_ref'].startswith('sealed:'):
            raise InstallError('oidc_rotation_not_sealed')
        private = open_private_stores(path.parent, store.deployment_id)
        directory = os.open(no_symlinks(path.parent / 'oidc'), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        current, held = _client_reference(private.oidc, row['secret_ref'])
        if store.read(None, lambda q: any(r['connection_id'] != connection_id and r['secret_ref'] == row['secret_ref']
                                         for r in q.scan('oidc_connections'))):
            raise InstallError('oidc_rotation_shared_secret')
        name = 'rotation-' + connection_id + '.json'
        raw = read_private(directory, name, 2048)
        if raw is not None:
            intent = json.loads(raw)
            if (type(intent) is not dict or set(intent) != {'version', 'deployment_id', 'connection_id', 'old', 'new', 'purpose'}
                    or type(intent['version']) is not int or intent['version'] != 1
                    or intent['deployment_id'] != store.deployment_id or intent['connection_id'] != connection_id
                    or intent['purpose'] != current.purpose or raw != encoded(intent)):
                raise InstallError('oidc_rotation_conflict')
            old = _reference(private.oidc, intent['old'], current.purpose)
            new = _reference(private.oidc, intent['new'], current.purpose)
            if old.secret_id != new.secret_id or old == new:
                raise InstallError('oidc_rotation_conflict')
            if row['secret_ref'] == intent['new']:
                _finish(store, private.oidc, directory, name, intent)
                raw = None
            elif row['secret_ref'] != intent['old']:
                raise InstallError('oidc_rotation_conflict')
            else:
                prepared = _prepared_content(private.oidc, new)
                if prepared is None or not hmac.compare_digest(prepared, content):
                    _discard_prepared(store, private.oidc, directory, name, intent, row)
                    raw = None
        if raw is None:
            if hmac.compare_digest(held, content):
                return dict(status='ok', rotated=0)
            new = type(current)(current.store_kind, current.store_id, current.secret_id, str(uuid4()), current.purpose)
            intent = dict(version=1, deployment_id=store.deployment_id, connection_id=connection_id,
                          old=row['secret_ref'], new=format_secret_ref(new), purpose=current.purpose)
            write_new(directory, name, encoded(intent))
        # Same-value retries finish the pinned version's pending publication.
        # A superseded uncommitted version has already been safely discarded.
        seal_oidc_secret(private.oidc, intent['new'], value, purpose=current.purpose,
                         deployment_id=store.deployment_id)
        audit = Audit(new.secret_version_id, datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z'),
                      'system', store.deployment_id, 'system', store.deployment_id,
                      'oidc_secret_rotate', 'oidc_connection', connection_id, 'success', _detail(intent))
        def change(tx):
            if dict(tx.get('oidc_connections', (connection_id,)) or {}) != dict(row):
                raise InstallError('oidc_rotation_conflict')
            tx.put('oidc_connections', dict(row) | {'secret_ref': intent['new']})
        store.transact(None, version, audit, change)
        _finish(store, private.oidc, directory, name, intent)
        return dict(status='ok', rotated=1)
    except PrivateStoreError as error:
        raise InstallError('oidc_rotation_foreign_store' if str(error) == 'private_store_foreign'
                           else 'oidc_rotation_private_store') from None
    finally:
        if directory is not None:
            os.close(directory)
        try:
            if private is not None:
                private.close()
        finally:
            if store is not None:
                store.close()
