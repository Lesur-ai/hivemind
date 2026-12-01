"""LONG namespace objects of a complete archive on Graph's own SQLite store (#2914).

On the S3 profile Core reads and writes a LONG namespace (originals, retained
text, per-memory configuration) directly in the shared bucket. On the SQLite
profile those objects live only in Graph's document database, which Core must
never open. Graph therefore lists, streams and restores them itself, through
the same internal archive endpoint, proofs and maintenance scope as its records,
in the closed framing of ``hivemind_inference.space_archive_frames``.
"""
import hashlib

from hivemind_inference.space_archive import ArchiveError, require, MAX_MEMBERS
from hivemind_inference.space_archive_files import space
from hivemind_inference.space_archive_frames import end, frame, namespace_key, read_frames


def local_store(storage):
    """Graph's own SQLite object store; any other backend keeps the S3 contract."""
    from .storage import SQLiteStorageService
    require(isinstance(storage, SQLiteStorageService), 'backup_profile_unavailable')
    return storage._store


def inventory(store, memory_id):
    """Every object under ``<memory>/`` with the revision and digest it was listed at."""
    rows, after = [], ''
    while True:
        page, more = store.inventory_page(memory_id+'/', after=after, limit=1000)
        for row in page:
            namespace_key(memory_id, row.key)
            rows.append(row)
            require(len(rows) <= MAX_MEMBERS, 'backup_archive_capacity')
        if not more:
            return rows
        require(page, 'backup_long_inconsistent')
        after = page[-1].key


def require_empty(store, memory_id):
    """A restore destination namespace must hold no object at all."""
    require(not store.inventory_page(memory_id+'/', limit=1)[0], 'backup_restore_target')


def export_objects(store, memory_id, path):
    """Write the framed namespace; every read is bound to its listed revision and digest."""
    rows = inventory(store, memory_id)
    with path.open('wb') as output:
        for row in rows:
            value = store.get(row.key)
            require(value is not None and value.revision == row.revision
                    and hashlib.sha256(value.content).hexdigest() == row.digest, 'backup_object_changed')
            data = frame(memory_id, row.key, value.content, value.content_type, value.metadata)
            space(path.parent, len(data))
            output.write(data)
        output.write(end(len(rows)))
    return len(rows)


def restore_objects(store, memory_id, path):
    """Validate everything first, then create each object once and read it back."""
    read_frames(path, memory_id)
    require_empty(store, memory_id)
    def write(row, content):
        from hivemind_storage.sqlite import ConditionFailed
        try:
            store.put(row['key'], content, content_type=row['content_type'],
                      metadata=row['metadata'], absent=True)
        except ConditionFailed:
            raise ArchiveError('backup_restore_target') from None
        stored = store.get(row['key'])
        require(stored is not None and stored.content_type == row['content_type']
                and dict(stored.metadata) == row['metadata']
                and hashlib.sha256(stored.content).hexdigest() == row['sha256'], 'backup_restore_readback_failed')
    return read_frames(path, memory_id, sink=write)
