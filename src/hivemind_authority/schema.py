"""Read-only schema preflight; never create or silently repair an authority DB."""
from contextlib import closing
from dataclasses import dataclass
from functools import partial
from pathlib import Path
import os
import re
import sqlite3
import stat
from uuid import UUID, uuid4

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
    move: object = None  # rows a step moves, inside its transaction, recorded in its audit event (#3721, #3727)


_ADDITIONS = {
    2: ('CREATE TABLE claude_tenant_trust (', 'CREATE TABLE legacy_imports ('),
    3: ('CREATE TABLE claude_verified_emails (', 'CREATE TABLE claude_provisioned_users ('),
    4: ('CREATE TABLE claude_provisioned_users (', 'CREATE TABLE claude_tenant_domains ('),
    5: ('CREATE TABLE claude_tenant_domains (', 'CREATE TABLE oauth_dcr_profiles ('),
    6: ('CREATE TABLE oauth_dcr_profiles (', 'CREATE TABLE space_auto_consolidation ('),
    7: ('CREATE TABLE space_auto_consolidation (', 'CREATE TABLE publications ('),  # #3727 (#3721): space automatic consolidation setting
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
    # Opening the stopped store already proved the chain. Bind the capture and first write to that tip.
    tip = store._migration_tip
    path = write_snapshot(store, directory, _migration_tip=tip)
    image = read_snapshot(path)
    if (image.deployment_id, image.schema_version, image.store_version, image.format) != (
            store.deployment_id, store.schema_version, tip[0], store.dialect):
        raise SchemaError('authority_schema_conflict')
    return path, tip


_CONSENT_ROWS = ('SELECT c.tenant_id,c.space_id,c.space_incarnation,c.threshold,c.granted_at,c.revoked_at,'
                 's.status,s.retired_at,s.created_at FROM {0}consolidation_consents c '
                 'LEFT JOIN {0}spaces s ON s.tenant_id=c.tenant_id AND s.space_id=c.space_id '
                 'ORDER BY c.tenant_id,c.space_id,c.space_incarnation')


def consent_setting(row):
    """Migration 6 to 7 (#3727, the step of #3721): the space setting one 1.7 consent leaves, or ``None``.

    The per-space value is a plain setting, present or absent (Guillaume, 2026-12-15). An active
    consent with an explicit value (``0`` or ``N``) for the space's active incarnation becomes the
    setting; every other row (an inherited threshold, any revoked row whatever its cause, a stale
    or retired incarnation) leaves no setting, so the space follows the instance configuration.
    No audit history is read.
    """
    if (row['revoked_at'] is None and row['threshold'] is not None and row['status'] == 'active'
            and row['retired_at'] is None and row['created_at'] == row['space_incarnation']):
        return row['threshold']
    return None


def consent_report(rows):
    """The read-only preflight report of step 7: consents converted to a setting, and dropped."""
    converted = sum(consent_setting(row) is not None for row in rows)
    return dict(automatic_consolidation=dict(converted=converted, dropped=len(rows) - converted))


def _move_consents(store, db):
    """Migration 6 to 7 (#3727, the step of #3721): each 1.7 consent becomes a space setting or none, then is deleted.

    The setting is keyed by tenant and space and names the incarnation it applies to. Every insert
    and delete enters the transaction's row set, so that the ``authority.migrate`` event carries it
    and the chain replays it. Returns the number of settings written, recorded as ``count``.
    """
    from .audit import digest
    from .sqlite import DDL, reference
    rows = [dict(row) for row in db.execute(_CONSENT_ROWS.format(''))]
    consents = [dict(row) for row in db.execute('SELECT * FROM consolidation_consents ORDER BY tenant_id,space_id,space_incarnation')]
    store._columns, store._keys = reference(schema_ddl(DDL, _CONSENT_STEP))[1]
    pending = store._pending
    written = {}
    for row in rows:
        threshold = consent_setting(row)
        if threshold is None:
            continue
        key = (row['tenant_id'], row['space_id'])
        if key in written:  # one incarnation is active, so at most one row converts
            raise SchemaError('authority_schema_migration_failed')
        written[key] = (row['space_incarnation'], threshold, row['granted_at'])
    for row in consents:
        pending[('consolidation_consents', (row['tenant_id'], row['space_id'], row['space_incarnation']))] = digest(row)
        db.execute('DELETE FROM consolidation_consents WHERE tenant_id=? AND space_id=? AND space_incarnation=?',
                   (row['tenant_id'], row['space_id'], row['space_incarnation']))
    for (tenant, space), (incarnation, threshold, at) in sorted(written.items()):
        pending[('space_auto_consolidation', (tenant, space))] = digest(None)
        db.execute('INSERT INTO space_auto_consolidation (tenant_id,space_id,space_incarnation,threshold,updated_at) '
                   'VALUES (?,?,?,?,?)', (tenant, space, incarnation, threshold, at))
    if (db.execute('SELECT 1 FROM consolidation_consents LIMIT 1').fetchone() is not None
            or db.execute('SELECT count(*) FROM space_auto_consolidation').fetchone()[0] != len(written)):
        raise SchemaError('authority_schema_migration_failed')
    return len(written)


_CONSENT_STEP = 7
_MOVES = {_CONSENT_STEP: _move_consents}


def _steps(start, target):
    if type(target) is not int or target not in _ADDITIONS:
        raise SchemaError('authority_schema_input')
    steps = range(start + 1, target + 1)
    if not steps or any(v not in _ADDITIONS for v in steps):
        raise SchemaError('authority_schema_migration_required')
    return steps


def _migration_audit(audit, moved):
    """The ``authority.migrate`` event of a step; a step that writes rows records their number."""
    import json
    from dataclasses import replace
    from .audit import validate_audit
    if type(moved) is not int:
        return audit
    detail = json.loads(audit.detail) | {'count': moved}
    audit = replace(audit, detail=json.dumps(detail, sort_keys=True, separators=(',', ':')))
    validate_audit(audit)
    return audit


SQLITE_MIGRATIONS = {
    (target - 1, target): SQLiteMigration(partial(_open_legacy_sqlite, version=target - 1),
        partial(_apply_sqlite, version=target), partial(_verify_sqlite, version=target), _migration_snapshot,
        _MOVES.get(target))
    for target in _ADDITIONS
}


def preflight_sqlite(path, target_version):
    """Report the consent conversion if the requested upgrade includes it."""
    if not Path(path).is_absolute():
        raise SchemaError('authority_schema_input')
    if _CONSENT_STEP not in _steps(_sqlite_info(path).schema_version, target_version):
        return {}
    try:
        uri = Path(path).absolute().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN')
            consents = [dict(row) for row in db.execute(_CONSENT_ROWS.format(''))]
            db.rollback()
    except sqlite3.Error:
        raise SchemaError('authority_schema_unavailable') from None
    return consent_report(consents)


def preflight_postgres(dsn, schema, target_version, *, connect=None):
    """Report the consent conversion if the requested upgrade includes it."""
    info = _postgres_info(dsn, schema, connect=connect)
    if _CONSENT_STEP not in _steps(info.schema_version, target_version):
        return {}
    try:
        if connect is None:
            from psycopg import connect
        with connect(dsn, connect_timeout=5) as db:
            db.execute('SET TRANSACTION READ ONLY')
            cursor = db.execute(_CONSENT_ROWS.format(f'"{schema}".').replace('?', '%s'))
            names = [column.name for column in cursor.description]
            consents = [dict(zip(names, row)) for row in cursor.fetchall()]
    except Exception:
        raise SchemaError('authority_schema_unavailable') from None
    return consent_report(consents)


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


def _postgres_info(dsn, schema, *, connect=None):
    """Read an existing Postgres schema without creating or changing it."""
    if (type(schema) is not str or not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', schema)
            or schema.startswith('pg_') or schema == 'information_schema'):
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
    return SchemaInfo(deployment, version)


def inspect_postgres(dsn, schema, *, supported_version, connect=None):
    if type(supported_version) is not int or supported_version < 1:
        raise SchemaError('authority_schema_input')
    info = _postgres_info(dsn, schema, connect=connect)
    if info.schema_version > supported_version:
        raise SchemaError('authority_schema_newer')
    if info.schema_version < supported_version:
        raise SchemaError('authority_schema_migration_required')
    return info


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


def _apply_postgres(store, db, version):
    from importlib.resources import files
    ddl = files('hivemind_authority').joinpath('ddl/postgres.sql').read_text()
    db.execute('ALTER TABLE deployment DROP CONSTRAINT deployment_schema_version_check')
    db.execute('UPDATE deployment SET schema_version=? WHERE singleton=1', (version,))
    db.execute(f'ALTER TABLE deployment ADD CONSTRAINT deployment_schema_version_check CHECK(schema_version={version})')
    _add_tables(db, ddl, version)
    expected = 'authority_expected_' + uuid4().hex
    db.execute(f'CREATE SCHEMA {expected}')
    db.execute(f'SET LOCAL search_path TO {expected},pg_catalog')
    db.execute(schema_ddl(ddl, version))
    if store._signature(db, store.schema) != store._signature(db, expected):
        raise SchemaError('authority_schema_migration_failed')
    db.execute(f'DROP SCHEMA {expected} CASCADE')
    db.execute(f'SET LOCAL search_path TO {store.schema},pg_catalog')


def _step_audit(deployment, version, at, event_id):
    import json
    from .audit import validate_audit
    from .protocol import Audit
    audit = Audit(event_id, at, 'system', deployment, 'system', deployment,
                  'authority.migrate', 'deployment', deployment, 'success',
                  json.dumps({'from_version': version - 1, 'to_version': version}, separators=(',', ':')))
    validate_audit(audit)
    return audit


def _apply_step(store, version, audit, tip, *, sqlite, final):
    from .sqlite import DDL, reference
    if sqlite:
        migration = SQLITE_MIGRATIONS[version - 1, version]
    with store._session(True) as db:
        if store._audit_tip() != tip:
            raise SchemaError('authority_schema_conflict')
        before, head = tip
        if sqlite:
            migration.apply(db)
            move = migration.move
        else:
            _apply_postgres(store, db, version)
            move = _MOVES.get(version)
        if move is not None:
            audit = _migration_audit(audit, move(store, db))
        if sqlite and migration.verify(db) is not True:
            raise SchemaError('authority_schema_migration_failed')
        db.execute('UPDATE deployment SET store_version=? WHERE singleton=1', (before + 1,))
        store.schema_version = version
        if store.store_version != before + 1:
            raise SchemaError('authority_schema_migration_failed')
        store._append(audit, before, before + 1)
        tail = db.execute('SELECT event_id,prev_hash,hash FROM audit_events ORDER BY seq DESC LIMIT 1').fetchone()
        if tail is None or (tail[0], tail[1]) != (audit.event_id, head):
            raise SchemaError('authority_schema_migration_failed')
        if final:
            store._schema, (store._columns, store._keys) = reference(schema_ddl(DDL, version))
            if store._verify_current(full=True) != tail[2]:
                raise SchemaError('authority_schema_migration_failed')
            if sqlite and (db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok'
                           or db.execute('PRAGMA foreign_key_check').fetchone()):
                raise SchemaError('authority_schema_migration_failed')
        return before + 1, tail[2]


class MigrationFailure(SchemaError):
    """Only the committed schema and the name of the verified rollback image may reach the CLI."""


def _migrate(info, target, *, at, event_id, snapshot_directory, path=None, postgres=None):
    if not Path(snapshot_directory).is_absolute():
        raise SchemaError('authority_schema_input')
    start = info.schema_version
    steps = _steps(start, target)
    audits = {v: _step_audit(info.deployment_id, v, at, event_id if v == start + 1 else str(uuid4())) for v in steps}
    if path is not None:
        for v in steps:
            entry = SQLITE_MIGRATIONS.get((v - 1, v))
            if type(entry) is not SQLiteMigration or not all(callable(value) for value in (
                    entry.open_store, entry.apply, entry.verify, entry.snapshot)):
                raise SchemaError('authority_schema_migration_required')
        preflight_sqlite(path, target)
        first = SQLITE_MIGRATIONS[start, start + 1]
        snapshot = first.snapshot
        store = first.open_store(path, info.deployment_id)
    else:
        from .postgres import PostgresAuthority
        dsn, schema = postgres
        preflight_postgres(dsn, schema, target)
        snapshot = _migration_snapshot
        store = PostgresAuthority(dsn, info.deployment_id, schema=schema, _migration_version=start)
    with closing(store):
        backup, tip = snapshot(store, Path(snapshot_directory))
        try:
            for v in steps:
                tip = _apply_step(store, v, audits[v], tip, sqlite=path is not None, final=v == target)
        except Exception as error:
            if len(steps) == 1:
                raise
            # Re-read after rollback, including a lost acknowledgement of COMMIT.
            try:
                current = _sqlite_info(path) if path is not None else _postgres_info(*postgres)
                version = current.schema_version if current.deployment_id == info.deployment_id else 'unknown'
            except SchemaError:
                version = 'unknown'
            raise MigrationFailure(f'authority_schema_migration_failed schema_version={version} snapshot={backup.name}') from error
    return start, target


def migrate_sqlite(path, target_version, *, at, event_id, snapshot_directory):
    """Upgrade a stopped SQLite authority through every registered step up to the target."""
    if not Path(path).is_absolute():
        raise SchemaError('authority_schema_input')
    return _migrate(_sqlite_info(path), target_version, path=path, at=at, event_id=event_id,
                    snapshot_directory=snapshot_directory)


def migrate_postgres(dsn, schema, target_version, *, at, event_id, snapshot_directory):
    """Upgrade a stopped PostgreSQL authority through every registered step up to the target."""
    return _migrate(_postgres_info(dsn, schema), target_version, postgres=(dsn, schema), at=at, event_id=event_id,
                    snapshot_directory=snapshot_directory)
