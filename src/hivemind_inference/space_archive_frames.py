"""Closed framing of one LONG namespace's objects between Core and Graph (#2914).

On the SQLite profile Graph keeps a LONG namespace (originals, retained text,
per-memory configuration) in its own database, which Core never opens. Graph
streams it to Core for a complete archive and receives it back on restore.

Grammar (both directions): one canonical JSON line per object with exactly
``key``, ``size``, ``sha256``, ``content_type`` and ``metadata``, followed by
exactly ``size`` raw bytes; then one ``{"end": <count>}`` line and nothing else.
Every key stays inside ``<memory>/``; nothing is ever followed as a path or URL.
"""
import hashlib
import re

from .space_archive import canonical, load_json, require, MAX_MEMBERS
from .space_archive_files import CHUNK

LINE = 65536
# Graph's object store limit: one framed object is held in memory once.
MAX_OBJECT = 64 * 1024 * 1024
FIELDS = frozenset({'key', 'size', 'sha256', 'content_type', 'metadata'})
_MEMORY = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$')
_SHA = re.compile('[0-9a-f]{64}')


def namespace_key(memory_id, key):
    require(type(memory_id) is str and _MEMORY.fullmatch(memory_id))
    require(type(key) is str and key.startswith(memory_id+'/') and key != memory_id+'/'
            and len(key.encode()) <= 1024 and '\\' not in key
            and not any(part in ('', '.', '..') for part in key[len(memory_id)+1:].split('/')),
            'backup_namespace_refused')
    return key


def row(memory_id, value):
    require(type(value) is dict and set(value) == FIELDS)
    namespace_key(memory_id, value['key'])
    require(type(value['size']) is int and 0 <= value['size'], 'backup_archive_invalid')
    require(value['size'] <= MAX_OBJECT, 'backup_archive_capacity')
    require(type(value['sha256']) is str and _SHA.fullmatch(value['sha256'])
            and type(value['content_type']) is str and 1 <= len(value['content_type']) <= 256
            and all(c.isascii() and c.isprintable() for c in value['content_type']))
    metadata = value['metadata']
    require(type(metadata) is dict and len(metadata) <= 32 and all(
        type(k) is str and re.fullmatch('[a-zA-Z0-9_-]{1,128}', k) and type(v) is str
        and len(v.encode()) <= 1024 and all(c.isascii() and c.isprintable() for c in v)
        for k, v in metadata.items()))
    return value


def admissible(memory_id, key, size, content_type, metadata):
    """Prove, before any target effect, that ``frame`` will accept this object.

    Same checks as ``frame`` (namespace, size limit, content type, metadata,
    header line length) without reading the content (#2950 round 1 F1).
    """
    header = row(memory_id, dict(key=key, size=size, sha256='0'*64,
                                 content_type=content_type, metadata=dict(metadata)))
    require(len(canonical(header)+b'\n') <= LINE)


def frame(memory_id, key, content, content_type, metadata):
    """One framed object: its validated header line, then its exact bytes."""
    header = row(memory_id, dict(key=key, size=len(content), sha256=hashlib.sha256(content).hexdigest(),
                                 content_type=content_type, metadata=dict(metadata)))
    line = canonical(header)+b'\n'
    require(len(line) <= LINE)
    return line+content


def end(count):
    return canonical(dict(end=count))+b'\n'


def read_frames(path, memory_id, *, sink=None):
    """Validate a complete framing; ``sink(row, bytes)`` only after its hash matched.

    Callers run one pass without ``sink`` before any target effect, so a damaged
    or foreign stream refuses with nothing written.
    """
    count, seen = 0, set()
    with path.open('rb') as source:
        while True:
            raw = source.readline(LINE+1)
            require(len(raw) <= LINE and raw.endswith(b'\n'))
            value = load_json(raw, LINE)
            if type(value) is dict and set(value) == {'end'}:
                require(type(value['end']) is int and value['end'] == count and not source.read(1))
                return count
            header = row(memory_id, value)
            require(header['key'] not in seen)
            seen.add(header['key'])
            count += 1
            require(count <= MAX_MEMBERS, 'backup_archive_capacity')
            hashed, remaining = hashlib.sha256(), header['size']
            content = bytearray() if sink is not None else None
            while remaining:
                block = source.read(min(CHUNK, remaining))
                require(block)
                hashed.update(block); remaining -= len(block)
                if content is not None:
                    content.extend(block)
            require(hashed.hexdigest() == header['sha256'], 'backup_object_invalid')
            if sink is not None:
                sink(header, bytes(content))
