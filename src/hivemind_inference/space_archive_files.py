"""Private file-backed complete archives. No extraction paths or target authority.

v1 remains readable. v2 stores LONG as bounded NDJSON records; object bytes and
archive bytes never have to fit in RAM. Metadata retains its existing bound.
"""
import asyncio
from contextlib import nullcontext
import gzip
import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import tarfile
import tempfile

from .space_archive import (ArchiveError, require, canonical, load_json, _header,
                            _key, _metadata, _manifest_header, MAX_MANIFEST, MAX_JSON)

FORMAT = 'hivemind-space/2'
CHUNK = 1024 * 1024
# USTAR's octal size field, not a RAM or whole-backup limit.
MAX_FILE = 8 * 1024**3 - 1
RESERVE = 1024**3
# #3762: a file-backed manifest is JSON like every other record (MAX_JSON). It lists
# every object, so it, not a member count, is what bounds how many members a
# supplied archive may declare (about 200 bytes per object). The in-memory
# compatibility codec keeps MAX_MANIFEST.
MAX_MANIFEST_FILE = MAX_JSON
MEMBER = re.compile(r'(?:manifest\.json|data/[0-9]{8}|long/(?:documents|mid_archive)\.(?:json|jsonl))')


async def file_io(function, *args, **kwargs):
    """Do not unlink staging while a cancelled worker still owns a file."""
    return await settled(asyncio.to_thread(function, *args, **kwargs))


async def settled(awaitable):
    worker = asyncio.ensure_future(awaitable)
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except BaseException:
                break
        if not worker.cancelled():
            worker.exception()
        raise


def space(path, needed=0):
    require(type(needed) is int and needed >= 0)
    usage = shutil.disk_usage(path)
    require(usage.free >= needed + max(RESERVE, usage.total//20), 'backup_temporary_capacity')


class Workspace:
    def __init__(self):
        self._temporary = tempfile.TemporaryDirectory(prefix='hivemind-backup-')
        self.path = Path(self._temporary.name)
        os.chmod(self.path, 0o700)
        self.serial = 0

    def new(self):
        self.serial += 1
        path = self.path / str(self.serial)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        return path

    def close(self):
        self._temporary.cleanup()


def size(value):
    return value.stat().st_size if isinstance(value, Path) else len(value)


def chunks(value):
    if isinstance(value, Path):
        with value.open('rb') as source:
            while block := source.read(CHUNK):
                yield block
    else:
        for offset in range(0, len(value), CHUNK):
            yield value[offset:offset+CHUNK]


def digest(value):
    result = hashlib.sha256()
    for block in chunks(value):
        result.update(block)
    return result.hexdigest()


def small(value, limit=MAX_JSON):
    require(size(value) <= limit, 'backup_archive_capacity')
    return value.read_bytes() if isinstance(value, Path) else value


def record(member, value):
    require(0 <= size(value) <= MAX_FILE, 'backup_archive_capacity')
    return dict(member=member, size=size(value), sha256=digest(value))


def copy_stream(source, target, count, *, workspace):
    require(type(count) is int and 0 <= count <= 2**63-1, 'backup_archive_capacity')
    space(workspace, count)
    remaining = count
    with target.open('wb') as output:
        while remaining:
            block = source.read(min(CHUNK, remaining))
            require(type(block) is bytes and 0 < len(block) <= remaining, 'backup_archive_invalid')
            space(workspace, len(block))
            output.write(block)
            remaining -= len(block)
    require(size(target) == count)


class _CapacityWriter:
    """Recheck headroom during compression, including concurrent captures."""
    def __init__(self, output, directory):
        self.output, self.directory = output, directory

    def write(self, data):
        space(self.directory, len(data))
        return self.output.write(data)

    def tell(self):
        return self.output.tell()


def encode_files(header, objects, long, workspace):
    _header(header)
    require(set(long) == set(header['namespaces']) and header['space_id']+'/_meta.json' in objects)
    entries, rows, long_rows = {}, [], {}
    for index, (key, obj) in enumerate(sorted(objects.items())):
        _key(key, header); _metadata(obj['content_type'], obj['metadata'])
        member = f'data/{index:08d}'
        rows.append(dict(record(member, obj['content']), key=key,
                         content_type=obj['content_type'], metadata=obj['metadata']))
        entries[member] = obj['content']
    for role, path in sorted(long.items()):
        member = 'long/'+role+'.jsonl'
        long_rows[role] = record(member, path); entries[member] = path
    manifest = dict(header, format=FORMAT, objects=rows, long=long_rows)
    metadata = canonical(manifest)
    require(len(metadata) <= MAX_MANIFEST_FILE, 'backup_archive_capacity')
    path = workspace.new()
    # Worst-case gzip size is slightly above the uncompressed input.
    total = sum(size(value)+1024 for value in entries.values()) + len(metadata)+10240
    space(workspace.path, total + total//1000 + CHUNK)
    with path.open('wb') as output:
        with tarfile.open(fileobj=_CapacityWriter(output, workspace.path), mode='w:gz', format=tarfile.USTAR_FORMAT) as archive:
            for member, value in [('manifest.json', metadata), *entries.items()]:
                info = tarfile.TarInfo(member); info.size = size(value); info.mode = 0o600
                if isinstance(value, Path):
                    with value.open('rb') as source:
                        archive.addfile(info, source)
                else:
                    archive.addfile(info, io.BytesIO(value))
    return path


def _read_exact(source, count):
    # Only headers/padding/metadata call this, never an untrusted member body.
    require(count <= MAX_MANIFEST)
    data = source.read(count)
    require(len(data) == count)
    return data


def decode_files(path, workspace, *, expected_version, metadata_only=False):
    """Validate gzip, closed USTAR grammar and every hash before any writer."""
    try:
        entries = {}
        expected, preview = {'manifest.json'}, None  # the members the manifest declares, once read
        metadata_member = None
        # Discarding verified bodies must still bound decompression work by
        # physical capacity, not permit a tiny gzip bomb to consume unbounded CPU.
        remaining_budget = shutil.disk_usage(workspace.path).free + (size(path) if metadata_only else 0)
        with path.open('rb') as raw, gzip.GzipFile(fileobj=raw) as source:
            while True:
                block = _read_exact(source, 512)
                if block == b'\0'*512:
                    require(_read_exact(source, 512) == b'\0'*512)
                    # Consume to EOF: verifies gzip CRC/trailer and rejects data
                    # hidden behind tar end markers, without full decompression.
                    trailing = 1024
                    while tail := source.read(CHUNK):
                        trailing += len(tail)
                        require(trailing <= 1024 + tarfile.RECORDSIZE and not any(tail))
                    break
                info = tarfile.TarInfo.frombuf(block, 'utf-8', 'strict')
                require(info.type == tarfile.REGTYPE and not info.linkname and not info.pax_headers)
                require(MEMBER.fullmatch(info.name) and info.name not in entries)
                require(preview is None or info.name in expected, 'backup_archive_invalid')
                require(0 <= info.size <= MAX_FILE, 'backup_archive_capacity')
                if not entries:
                    require(info.name == 'manifest.json' and info.size <= MAX_MANIFEST_FILE)
                require(info.size <= remaining_budget, 'backup_temporary_capacity')
                remaining_budget -= info.size
                retain = not metadata_only or info.name in ('manifest.json',metadata_member) or info.name.endswith('.json')
                if metadata_only and retain and info.name != 'manifest.json':
                    require(info.size <= MAX_JSON, 'backup_archive_capacity')
                value = workspace.new() if retain else None
                if retain: space(workspace.path, info.size)
                hashed = hashlib.sha256(); remaining = info.size
                with value.open('wb') if value is not None else nullcontext() as output:
                    while remaining:
                        block = source.read(min(CHUNK,remaining))
                        require(type(block) is bytes and 0 < len(block) <= remaining)
                        hashed.update(block)
                        if output is not None:
                            space(workspace.path, len(block)); output.write(block)
                        remaining -= len(block)
                padding = (-info.size) % 512
                require(not any(_read_exact(source, padding)))
                entries[info.name] = (value,info.size,hashed.hexdigest())
                if info.name == 'manifest.json':
                    # The manifest comes first and names every member that follows:
                    # a supplied archive cannot carry another one however it
                    # compresses. Its rows are validated here, once, before any
                    # further member is read, so each declared member costs the
                    # manifest bytes it takes.
                    preview = load_json(small(value,MAX_MANIFEST_FILE),MAX_MANIFEST_FILE)
                    declared_header = _manifest_header(preview)
                    require(preview['format'] in ('hivemind-space/1', FORMAT)
                            and type(preview['objects']) is list and type(preview['long']) is dict
                            and set(preview['long']) == set(declared_header['namespaces']))
                    keys = set()
                    for index, row in enumerate(preview['objects']):
                        require(type(row) is dict and set(row) == {'key','member','size','sha256','content_type','metadata'}
                                and type(row['key']) is str and row['key'] not in keys
                                and row['member'] == f'data/{index:08d}')
                        keys.add(row['key']); expected.add(row['member'])
                    extension = '.json' if preview['format'] == 'hivemind-space/1' else '.jsonl'
                    for role, row in preview['long'].items():
                        require(type(row) is dict and set(row) == {'member','size','sha256'}
                                and row['member'] == 'long/'+role+extension)
                        expected.add(row['member'])
                if info.name == 'manifest.json' and metadata_only:
                    candidates=[row.get('member') for row in preview['objects'] if type(row) is dict and row.get('key') == preview['space_id']+'/_meta.json']
                    require(len(candidates) == 1 and type(candidates[0]) is str)
                    metadata_member = candidates[0]
        require('manifest.json' in entries)
        manifest = preview  # parsed and validated once, as the manifest was read
        header = _manifest_header(manifest)
        require(manifest['format'] in ('hivemind-space/1', FORMAT))
        require(header['product_version'] == expected_version, 'backup_version_mismatch')
        require(type(manifest['objects']) is list and type(manifest['long']) is dict
                and set(manifest['long']) == set(header['namespaces']))
        seen, objects, long = {'manifest.json'}, {}, {}
        def content(row):
            name = row['member']
            require(type(name) is str and name not in seen and name in entries)
            value, length, fingerprint = entries[name]
            require(type(row['size']) is int and row['size'] == length
                    and type(row['sha256']) is str and row['sha256'] == fingerprint)
            seen.add(name)
            return value
        for index, row in enumerate(manifest['objects']):
            require(type(row) is dict and set(row) == {'key','member','size','sha256','content_type','metadata'})
            _key(row['key'], header); _metadata(row['content_type'], row['metadata'])
            require(row['key'] not in objects and row['member'] == f'data/{index:08d}')
            objects[row['key']] = dict(content=content(row), content_type=row['content_type'], metadata=row['metadata'])
        for role, row in manifest['long'].items():
            extension = '.json' if manifest['format'] == 'hivemind-space/1' else '.jsonl'
            require(type(row) is dict and set(row) == {'member','size','sha256'}
                    and row['member'] == 'long/'+role+extension)
            value = content(row)
            long[role] = load_json(small(value)) if extension == '.json' else value
        require(seen == set(entries) and header['space_id']+'/_meta.json' in objects)
        return manifest, objects, long
    except ArchiveError:
        raise
    except OSError as error:
        raise ArchiveError('backup_temporary_capacity' if error.errno == 28 else 'backup_archive_invalid') from None
    except (ValueError, TypeError, KeyError, UnicodeError, EOFError, tarfile.TarError, RecursionError):
        raise ArchiveError('backup_archive_invalid') from None
