"""DDL dialect parity and direct constraints; Postgres service is mandatory when DSN is set."""
import os
from pathlib import Path
import sqlite3

import pytest

DDL = Path(__file__).parents[1] / 'src/hivemind_authority/ddl'


@pytest.fixture(params=['sqlite', 'postgres'])
def db(request):
    if request.param == 'sqlite':
        assert sqlite3.sqlite_version_info >= (3, 45)
        connection = sqlite3.connect(':memory:')
        connection.executescript((DDL / 'sqlite.sql').read_text())
    else:
        dsn = os.environ.get('AUTHORITY_POSTGRES_DSN')
        if not dsn:
            pytest.skip('Postgres16 proof runs in the schedule/manual service-container job')
        import psycopg
        connection = psycopg.connect(dsn, autocommit=True)
        assert 160000 <= connection.info.server_version < 170000
        connection.execute('DROP SCHEMA IF EXISTS authority_ddl_test CASCADE')
        connection.execute('CREATE SCHEMA authority_ddl_test')
        connection.execute('SET search_path TO authority_ddl_test')
        connection.execute((DDL / 'postgres.sql').read_text())
    connection.execute('BEGIN')
    yield connection, request.param
    connection.rollback()
    connection.close()


def test_every_table_column_and_constraint_applies(db):
    c, dialect = db
    from typing import get_args
    from hivemind_authority.protocol import AUTHORITY_SCHEMA_VERSION, Table
    if dialect == 'sqlite':
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    else:
        tables = {r[0] for r in c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='authority_ddl_test'")}
    # Core's serving lease is operational state, not a generic transaction table.
    assert tables == set(get_args(Table)) | {'deployment', 'audit_events', 'core_lease'}
    c.execute("INSERT INTO deployment (singleton,deployment_id,schema_version,store_version) VALUES (1,'00000000-0000-0000-0000-000000000001',%d,0)"
              % AUTHORITY_SCHEMA_VERSION)
    c.execute("INSERT INTO tenants VALUES ('t1','one','active'),('t2','two','active')")
    c.execute("INSERT INTO users (user_id,status,email,email_normalized,created_at,updated_at,origin) VALUES ('u','active','u@example.org','u@example.org','2026-11-02T20:00:00Z','2026-11-02T20:00:00Z','oidc')")
    c.execute("INSERT INTO tenant_members (tenant_id,user_id,role) VALUES ('t1','u','member'),('t2','u','member')")
    c.execute("INSERT INTO groups (group_id,tenant_id,name) VALUES ('g1','t1','team')")
    c.execute("INSERT INTO legacy_imports VALUES ('1.6','" + 'a' * 64 + "','2026-11-02T20:00:00.000000Z',NULL,NULL)")
    assert c.execute("SELECT display_name FROM users WHERE user_id='u'").fetchone()[0] is None
    c.execute("UPDATE users SET display_name='Camille Durand' WHERE user_id='u'")
    # Duplicate tenant-local name, invalid member kind and wrong-tenant FK must all refuse.
    errors = ["UPDATE users SET display_name='u@example.org' WHERE user_id='u'", "INSERT INTO groups (group_id,tenant_id,name) VALUES ('g2','t1','team')",
              "INSERT INTO group_members VALUES ('t1','g1','agent','u')",
              "INSERT INTO group_members VALUES ('t2','g1','user','u')",
              "INSERT INTO spaces (space_id,tenant_id,kind,created_at,status_changed_at,status) VALUES ('bad1','t1','common','2026-11-02T20:00:00Z','2026-11-02T20:00:00Z','retired')",
              "INSERT INTO spaces (space_id,tenant_id,kind,created_at,status_changed_at,retired_at,status) VALUES ('bad2','t1','common','2026-11-02T20:00:00Z','2026-11-02T20:00:00Z','2026-11-02T20:01:00Z','preparing')",
              "INSERT INTO spaces (space_id,tenant_id,kind,created_at,status_changed_at,status) VALUES ('bad3','t1','common','2026-11-02T20:00:00Z','2026-11-02T20:00:00Z','unknown')",
              "INSERT INTO spaces (space_id,tenant_id,kind,created_at,status_changed_at,retired_at,status) VALUES ('bad4','t1','common','2026-11-02T20:00:00Z','2026-11-02T20:01:00Z','2026-11-02T20:02:00Z','retired')",
              "INSERT INTO legacy_imports VALUES ('2.0','" + 'a' * 64 + "','2026-11-02T20:00:00.000000Z',NULL,NULL)",
              "UPDATE legacy_imports SET source_sha256='short' WHERE import_id='1.6'",
              "UPDATE legacy_imports SET archived_at='2026-11-01T20:00:00.000000Z' WHERE import_id='1.6'"]
    for sql in errors:
        c.execute('SAVEPOINT invalid')
        with pytest.raises(Exception) as raised:
            c.execute(sql)
        assert ('constraint' in str(raised.value).lower() or 'foreign key' in str(raised.value).lower())
        c.execute('ROLLBACK TO SAVEPOINT invalid')
        c.execute('RELEASE SAVEPOINT invalid')
    c.execute("INSERT INTO groups (group_id,tenant_id,name) VALUES ('g2','t2','team') ON CONFLICT(group_id) DO UPDATE SET name=excluded.name")
    c.execute("INSERT INTO group_members VALUES ('t1','g1','user','u')")
    assert c.execute('SELECT count(*) FROM groups').fetchone()[0] == 2


def test_ddl_portability_and_same_columns():
    sqlite_text, postgres_text = [(DDL / f'{dialect}.sql').read_text() for dialect in ('sqlite', 'postgres')]
    assert ' JSON' not in sqlite_text.upper() + postgres_text.upper()
    assert 'WITHOUT ROWID' in sqlite_text and 'GENERATED BY DEFAULT AS IDENTITY' in postgres_text
    # Adapt only the documented dialect differences and deferred FK creation order.
    adapted = postgres_text.replace('seq BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY', 'seq INTEGER PRIMARY KEY')
    adapted = adapted.replace('paused_seq BIGINT', 'paused_seq INTEGER')
    adapted = adapted.replace('mid_file_threshold_bytes BIGINT', 'mid_file_threshold_bytes INTEGER')
    adapted = adapted.replace('singleton BIGINT', 'singleton INTEGER').replace('term BIGINT', 'term INTEGER')
    adapted = adapted.replace('revision BIGINT', 'revision INTEGER')
    adapted = adapted.replace('threshold BIGINT', 'threshold INTEGER')  # #3721, #3727: space_auto_consolidation
    import re
    def table_columns(text):
        return {name: re.findall(r'(?:^|[,\n])\s*(\w+)\s+(TEXT|INTEGER)', body)
                for name, body in re.findall(r'CREATE TABLE (\w+) \((.*?)\)\s*(?:STRICT[^;]*)?;', text, re.S)}
    assert table_columns(sqlite_text) == table_columns(adapted)


def test_pending_target_lookup_has_index(db):
    c, dialect = db
    if dialect == 'sqlite':
        rows = c.execute("EXPLAIN QUERY PLAN SELECT * FROM audit_events WHERE target_kind='object' AND target_id='x' AND at_utc>='2026'").fetchall()
    else:
        c.execute('SET LOCAL enable_seqscan = off')
        rows = c.execute("EXPLAIN SELECT * FROM audit_events WHERE target_kind='object' AND target_id='x' AND at_utc>='2026'").fetchall()
    assert 'audit_events_target_at_utc_idx' in str(rows)


def test_receipt_capacity_uses_space_index(db):
    from hivemind_authority.audit import receipt_audit_count
    c, dialect = db
    if dialect == 'postgres':
        c.execute('SET LOCAL enable_seqscan = off')
    plans = []
    class TracedDB:
        def execute(self, sql, args):
            if dialect == 'postgres':
                sql = sql.replace('?', '%s')
            prefix = 'EXPLAIN QUERY PLAN ' if dialect == 'sqlite' else 'EXPLAIN '
            plans.extend(c.execute(prefix + sql, args).fetchall())
            return c.execute(sql, args)
    assert receipt_audit_count(TracedDB(), None, 'team', '2026-11-03T12:00:00.000000Z',
                               incarnation='2026-11-03T12:00:00.000000Z') == (0, 0)
    assert 'audit_events_target_at_utc_idx' in str(plans)


def test_sql_boundary_grep():
    import subprocess
    result = subprocess.run(['git', 'grep', '-lE', r'sqlite3\.connect|psycopg', '--', 'src', 'services'], capture_output=True, text=True)
    assert result.returncode in (0, 1), result.stderr
    existing = {'src/hivemind_storage/sqlite.py', 'src/hivemind_inference/certification_budget.py',
                'services/graph-memory/src/mcp_memory/core/space_snapshot_records.py'}
    assert not {p for p in result.stdout.splitlines() if not p.startswith('src/hivemind_authority/')} - existing
