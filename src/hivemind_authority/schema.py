"""Read-only schema preflight; never create or silently repair an authority DB."""
from contextlib import closing
from dataclasses import dataclass
from functools import partial
from pathlib import Path
import os
import re
import sqlite3
import stat
from uuid import UUID

from .protocol import AUTHORITY_SCHEMA_VERSION, StoreError


class SchemaError(ValueError):
    """Stable refusal without database paths or underlying driver details."""


@dataclass(frozen=True)
class SchemaInfo:
    deployment_id: str
    schema_version: int


@dataclass(frozen=True)
class SQLiteMigration:
    open_store: object
    apply: object
    verify: object
    snapshot: object


_ADDITIONS = {
    2: ('CREATE TABLE claude_tenant_trust (', 'CREATE TABLE legacy_imports ('),
    3: ('CREATE TABLE claude_verified_emails (', 'CREATE TABLE claude_provisioned_users ('),
    4: ('CREATE TABLE claude_provisioned_users (', 'CREATE TABLE claude_tenant_domains ('),
    5: ('CREATE TABLE claude_tenant_domains (', 'CREATE TABLE publications ('),
}


def _addition(ddl, version):
    start, end = _ADDITIONS[version]
    return ddl[ddl.index(start):ddl.index(end)]


def schema_ddl(ddl, version):
    additions = [_addition(ddl, target) for target in _ADDITIONS if target > version]
    for addition in additions:
        ddl = ddl.replace(addition, '')
    return ddl.replace(f'CHECK(schema_version={AUTHORITY_SCHEMA_VERSION})', f'CHECK(schema_version={version})')


def schema_v1_ddl(ddl):
    return schema_ddl(ddl, 1)


def _add_tables(db, ddl, version):
    for statement in _addition(ddl, version).split(';'):
        if statement.strip():
            db.execute(statement.strip())


def _apply_sqlite(db, version):
    from .sqlite import DDL
    db.execute('ALTER TABLE deployment RENAME TO deployment_v1')
    ddl = schema_ddl(DDL, version)
    db.execute('CREATE TABLE deployment (' + ddl.split('CREATE TABLE deployment (', 1)[1].split(';', 1)[0])
    columns = [row['name'] for row in db.execute('PRAGMA table_info(deployment)')]
    projection = [str(version) if name == 'schema_version' else name for name in columns]
    db.execute('INSERT INTO deployment (' + ','.join(columns) + ') SELECT '
               + ','.join(projection) + ' FROM deployment_v1')
    db.execute('DROP TABLE deployment_v1')
    _add_tables(db, DDL, version)


def _open_legacy_sqlite(path, deployment_id, version):
    from .sqlite import SQLiteAuthority
    return SQLiteAuthority(path, deployment_id, _migration_version=version)


def _verify_sqlite(db, version):
    from .sqlite import DDL, reference, schema
    return schema(db) == reference(schema_ddl(DDL, version))[0]


def _migration_snapshot(store, directory):
    from .snapshot import read_snapshot, write_snapshot
    head = store.verify_audit()
    version = read_snapshot(write_snapshot(store, directory)).store_version
    if store.verify_audit() != head:
        raise SchemaError('authority_schema_conflict')
    return version, head


SQLITE_MIGRATIONS = {
    (target - 1, target): SQLiteMigration(partial(_open_legacy_sqlite, version=target - 1),
        partial(_apply_sqlite, version=target), partial(_verify_sqlite, version=target), _migration_snapshot)
    for target in _ADDITIONS
}


def checkpoint_path(settings):
    """Core's verification checkpoint file for the configured store (#3433), or None.

    SQLite keeps it beside the store; PostgreSQL in the directory of
    AUTHORITY_STORE_PATH, Core's data volume in every Compose file.
    """
    backend = getattr(settings, 'authority_backend', None)
    path = getattr(settings, 'authority_store_path', None)
    if type(path) is not str or not path or not Path(path).is_absolute():
        return None
    if backend == 'sqlite':
        return Path(path).with_name(Path(path).name + '.verified.json')
    schema = getattr(settings, 'authority_postgres_schema', None)
    if backend == 'postgres' and type(schema) is str and re.fullmatch(r'[a-z][a-z0-9_]{0,62}', schema):
        return Path(path).parent / f'authority-postgres-{schema}.verified.json'
    return None


def open_configured(settings):
    """Open the configured existing authority, without creating or logging credentials.

    Only this Core path gives the store its verification checkpoint (#3433);
    operator, install and migration commands keep full verification.
    """
    backend = getattr(settings, 'authority_backend', None)
    checkpoint = checkpoint_path(settings)
    if backend == 'sqlite':
        path = getattr(settings, 'authority_store_path', None)
        if type(path) is not str or not path or not Path(path).is_absolute():
            raise SchemaError('authority_schema_input')
        return open_sqlite(Path(path), supported_version=AUTHORITY_SCHEMA_VERSION, verification_checkpoint=checkpoint)
    if backend == 'postgres':
        path = getattr(settings, 'authority_postgres_dsn_file', None)
        try:
            if type(path) is not str or not path or not Path(path).is_absolute():
                raise ValueError
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
                    raise ValueError
                dsn = os.read(fd, 4097).decode('utf-8').strip()
            finally:
                os.close(fd)
            if not dsn or len(dsn) > 4096:
                raise ValueError
        except (OSError, UnicodeError, ValueError, TypeError):
            raise SchemaError('authority_schema_input') from None
        return open_postgres(dsn, getattr(settings, 'authority_postgres_schema', None),
                             supported_version=AUTHORITY_SCHEMA_VERSION, verification_checkpoint=checkpoint)
    raise SchemaError('authority_schema_input')


def _recheck(store, expected, supported_version):
    try:
        with store._session() as db:
            rows = db.execute('SELECT deployment_id,schema_version FROM deployment WHERE singleton=1').fetchall()
        if len(rows) != 1 or len(rows[0]) != 2 or rows[0][0] != expected.deployment_id or type(rows[0][1]) is not int:
            raise SchemaError('authority_schema_unavailable')
        if rows[0][1] > supported_version:
            raise SchemaError('authority_schema_newer')
        if rows[0][1] < supported_version:
            raise SchemaError('authority_schema_migration_required')
        return store
    except BaseException as error:
        try:
            store.close()
        except Exception:
            raise SchemaError('authority_schema_unavailable') from None
        if isinstance(error, Exception) and not isinstance(error, SchemaError):
            raise SchemaError('authority_schema_unavailable') from None
        raise


def _sqlite_info(path: Path) -> SchemaInfo:
    try:
        uri = Path(path).absolute().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
            rows = db.execute('SELECT deployment_id,schema_version FROM deployment WHERE singleton=1').fetchall()
        if len(rows) != 1:
            raise ValueError
        deployment, version = rows[0]
        if (type(deployment) is not str or str(UUID(deployment)) != deployment
                or type(version) is not int or version < 0):
            raise ValueError
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError):
        raise SchemaError('authority_schema_unavailable') from None
    return SchemaInfo(deployment, version)


def inspect_sqlite(path: Path, *, supported_version: int) -> SchemaInfo:
    """Refuse missing, newer or not-yet-migrated stores before backend open."""
    if type(supported_version) is not int or supported_version < 1:
        raise SchemaError('authority_schema_input')
    info = _sqlite_info(path)
    if info.schema_version > supported_version:
        raise SchemaError('authority_schema_newer')
    if info.schema_version < supported_version:
        raise SchemaError('authority_schema_migration_required')
    return info


def migrate_sqlite(path, target_version, *, at, event_id, snapshot_directory):
    """Apply only a registered offline migration and audit it in one transaction."""
    import json
    from .audit import validate_audit
    from .protocol import Audit
    if (type(target_version) is not int or target_version < 1 or not Path(path).is_absolute()
            or not Path(snapshot_directory).is_absolute()):
        raise SchemaError('authority_schema_input')
    info = _sqlite_info(path)
    migration = SQLITE_MIGRATIONS.get((info.schema_version, target_version))
    if (type(migration) is not SQLiteMigration or target_version != info.schema_version + 1
            or not all(callable(value) for value in (migration.open_store, migration.apply, migration.verify, migration.snapshot))):
        raise SchemaError('authority_schema_migration_required')
    audit = Audit(event_id, at, 'system', info.deployment_id, 'system', info.deployment_id,
                  'authority.migrate', 'deployment', info.deployment_id, 'success',
                  json.dumps({'from_version': info.schema_version, 'to_version': target_version},
                             sort_keys=True, separators=(',', ':')))
    validate_audit(audit)
    store = migration.open_store(path, info.deployment_id)
    try:
        store.verify_audit()
        snapshot = migration.snapshot(store, Path(snapshot_directory))
        with store._session(True) as db:
            head = store._verify_current()
            before = store.store_version
            if snapshot is not None and (before, head) != snapshot:
                raise SchemaError('authority_schema_conflict')
            current = db.execute('SELECT deployment_id,schema_version FROM deployment WHERE singleton=1').fetchone()
            if current is None or tuple(current) != (info.deployment_id, info.schema_version):
                raise SchemaError('authority_schema_conflict')
            migration.apply(db)
            current = db.execute('SELECT deployment_id,schema_version FROM deployment WHERE singleton=1').fetchone()
            if (current is None or tuple(current) != (info.deployment_id, target_version)
                    or migration.verify(db) is not True or db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok'
                    or db.execute('PRAGMA foreign_key_check').fetchone() is not None):
                raise SchemaError('authority_schema_migration_failed')
            db.execute('UPDATE deployment SET store_version=? WHERE singleton=1', (before + 1,))
            store._append(audit, before, before + 1)
            tail = db.execute('SELECT event_id,prev_hash FROM audit_events ORDER BY seq DESC LIMIT 1').fetchone()
            if tail is None or (tail[0], tail[1]) != (event_id, head):
                raise SchemaError('authority_schema_migration_failed')
    finally:
        store.close()
    return info.schema_version, target_version


def open_sqlite(path: Path, *, supported_version: int, store_factory=None, verification_checkpoint=None):
    """Open an existing store only after a guarded version check and recheck."""
    expected = inspect_sqlite(path, supported_version=supported_version)
    if store_factory is None:
        from .sqlite import SQLiteAuthority
        store_factory = SQLiteAuthority
    options = {} if verification_checkpoint is None else {'verification_checkpoint': verification_checkpoint}
    try:
        store = store_factory(path, expected.deployment_id, **options)
    except Exception as exc:
        # Preserve the version-specific refusal if the image changed during open.
        inspect_sqlite(path, supported_version=supported_version)
        if isinstance(exc, StoreError) and str(exc) == 'schema_mismatch':
            raise SchemaError('schema_mismatch') from None
        raise SchemaError('authority_schema_unavailable') from None
    return _recheck(store, expected, supported_version)


def inspect_postgres(dsn, schema, *, supported_version, connect=None):
    """Read an existing Postgres schema without creating or changing it."""
    if (type(schema) is not str or not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', schema)
            or schema.startswith('pg_') or schema == 'information_schema'
            or type(supported_version) is not int or supported_version < 1):
        raise SchemaError('authority_schema_input')
    try:
        if connect is None:
            from psycopg import connect
        with connect(dsn, connect_timeout=5) as db:
            db.execute('SET TRANSACTION READ ONLY')
            rows = db.execute(f'SELECT deployment_id,schema_version FROM "{schema}".deployment WHERE singleton=1').fetchall()
        if len(rows) != 1:
            raise ValueError
        deployment, version = rows[0]
        if (type(deployment) is not str or str(UUID(deployment)) != deployment
                or type(version) is not int or version < 0):
            raise ValueError
    except Exception:
        raise SchemaError('authority_schema_unavailable') from None
    if version > supported_version:
        raise SchemaError('authority_schema_newer')
    if version < supported_version:
        raise SchemaError('authority_schema_migration_required')
    return SchemaInfo(deployment, version)


def open_postgres(dsn, schema, *, supported_version, store_factory=None, connect=None, verification_checkpoint=None):
    """Open only a pre-existing schema and recheck it in a backend transaction."""
    expected = inspect_postgres(dsn, schema, supported_version=supported_version, connect=connect)
    if store_factory is None:
        from .postgres import PostgresAuthority
        store_factory = PostgresAuthority
    options = {} if verification_checkpoint is None else {'verification_checkpoint': verification_checkpoint}
    try:
        store = store_factory(dsn, expected.deployment_id, schema=schema, **options)
    except Exception as exc:
        inspect_postgres(dsn, schema, supported_version=supported_version, connect=connect)
        if isinstance(exc, StoreError) and str(exc) == 'schema_mismatch':
            raise SchemaError('schema_mismatch') from None
        raise SchemaError('authority_schema_unavailable') from None
    return _recheck(store, expected, supported_version)


def migrate_postgres(dsn, schema, target_version, *, at, event_id, snapshot_directory):
    """Upgrade the stopped v1 authority after taking a verified PostgreSQL snapshot."""
    import json
    from importlib.resources import files
    from uuid import uuid4
    from .postgres import PostgresAuthority
    from .protocol import Audit

    if type(target_version) is not int or target_version not in _ADDITIONS or not Path(snapshot_directory).is_absolute():
        raise SchemaError('authority_schema_input')
    previous_version = target_version - 1
    info = inspect_postgres(dsn, schema, supported_version=previous_version)
    audit = Audit(event_id, at, 'system', info.deployment_id, 'system', info.deployment_id,
                  'authority.migrate', 'deployment', info.deployment_id, 'success',
                  json.dumps({'from_version': previous_version, 'to_version': target_version},
                             sort_keys=True, separators=(',', ':')))
    store = PostgresAuthority(dsn, info.deployment_id, schema=schema, _migration_version=previous_version)
    try:
        snapshot = _migration_snapshot(store, Path(snapshot_directory))
        ddl = files('hivemind_authority').joinpath('ddl/postgres.sql').read_text()
        with store._session(True) as db:
            head = store._verify_current()
            version = store.store_version
            if (version, head) != snapshot:
                raise SchemaError('authority_schema_conflict')
            db.execute('ALTER TABLE deployment DROP CONSTRAINT deployment_schema_version_check')
            db.execute('UPDATE deployment SET schema_version=?, store_version=store_version+1 WHERE singleton=1',
                       (target_version,))
            db.execute(f'ALTER TABLE deployment ADD CONSTRAINT deployment_schema_version_check CHECK(schema_version={target_version})')
            _add_tables(db, ddl, target_version)
            expected = 'authority_expected_' + uuid4().hex
            db.execute(f'CREATE SCHEMA {expected}')
            db.execute(f'SET LOCAL search_path TO {expected},pg_catalog')
            db.execute(schema_ddl(ddl, target_version))
            if store._signature(db, schema) != store._signature(db, expected):
                raise SchemaError('authority_schema_migration_failed')
            db.execute(f'DROP SCHEMA {expected} CASCADE')
            db.execute(f'SET LOCAL search_path TO {schema},pg_catalog')
            store._append(audit, version, version + 1)
            tail = db.execute('SELECT event_id,prev_hash FROM audit_events ORDER BY seq DESC LIMIT 1').fetchone()
            if tail is None or (tail['event_id'], tail['prev_hash']) != (event_id, head):
                raise SchemaError('authority_schema_migration_failed')
    finally:
        store.close()
    return previous_version, target_version
