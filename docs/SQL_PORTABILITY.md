# Authority SQL portability

SQL for the authority repository lives in `src/hivemind_authority/` only.
Use bound parameters, explicit columns, transactions, PK/FK/UNIQUE/CHECK and
`INSERT ... ON CONFLICT (primary_key) DO UPDATE SET ...`; never REPLACE.
Authority values use TEXT or INTEGER: UUID text keys, fixed-width UTC ISO microsecond text,
integer booleans (0/1), no JSON/JSONB columns or JSON expressions/indexes.
Audit detail/row_changes/checkpoint projection and job payload are text data, not queryable authority.
All backends validate times with protocol.canonical_utc before SQL comparisons.
Audit seq is assigned explicitly under the writer transaction, never by IDENTITY.
LF-separated text collections are encoded/validated by the action layer.

Dialect-only: SQLite PRAGMA, STRICT/WITHOUT ROWID and snapshot VACUUM INTO;
PostgreSQL generated IDENTITY sequence, deferred FK ALTER ordering and pg_dump.
SQLite uses `?`, PostgreSQL `%s`; only the backend adapts placeholders.
No SQL authorization logic in callers; transaction callbacks read current rights.
Polymorphic grant links and immutable revisions require repository guards.

CI runs both DDLs on SQLite≥3.45 and PostgreSQL16 with a service container in
the schedule/manual qualification lane; ordinary PR admission is unchanged.
Its grep rule rejects `sqlite3.connect|psycopg` outside the authority package,
except the pre-existing object/inference/Graph stores explicitly listed there.
