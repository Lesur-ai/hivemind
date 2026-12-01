"""Closed complete-space tar format. Bytes only; no authority or target effects.

Object names are manifest data, never tar/extraction paths. This is separate
from legacy/native authority backups and grants no recovery permissions.
"""
import gzip
import hashlib
import io
import json
import re
import tarfile
from datetime import datetime
from uuid import UUID

FORMAT = 'hivemind-space/1'
MAX_ARCHIVE = 64 * 1024 * 1024
MAX_EXPANDED = 512 * 1024 * 1024
MAX_MEMBER = 128 * 1024 * 1024
MAX_MEMBERS = 10_000
MAX_MANIFEST = 8 * 1024 * 1024
MAX_JSON = 64 * 1024 * 1024
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
_MEMBER = re.compile(r'(?:manifest\.json|data/[0-9]{8}|long/(?:documents|mid_archive)\.json)')
_HEADER = {'space_id', 'product_version', 'captured_at', 'deployment_id', 'namespaces'}
_MID_POLICY = {'mid_file_threshold_bytes', 'mid_archive_enabled'}


class ArchiveError(ValueError):
    pass


def require(condition, code='backup_archive_invalid'):
    if not condition:
        raise ArchiveError(code)


def canonical(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(',', ':')).encode()


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def _pairs(pairs):
    value = {}
    for key, item in pairs:
        require(key not in value)
        value[key] = item
    return value


def _constant(_value):
    raise ArchiveError('backup_archive_invalid')


def load_json(data, limit=MAX_JSON):
    require(type(data) is bytes and len(data) <= limit, 'backup_archive_capacity')
    try:
        return json.loads(data, object_pairs_hook=_pairs, parse_constant=_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise ArchiveError('backup_archive_invalid') from None


def _header(header):
    require(type(header) is dict and _HEADER <= header.keys() <= _HEADER | {'mid_policy'})
    require(type(header['space_id']) is str and _ID.fullmatch(header['space_id']))
    require(type(header['product_version']) is str and 1 <= len(header['product_version']) <= 64)
    require(type(header['deployment_id']) is str and str(UUID(header['deployment_id'])) == header['deployment_id'])
    created = datetime.fromisoformat(header['captured_at'])
    require(created.tzinfo is not None)
    namespaces = header['namespaces']
    require(type(namespaces) is dict and set(namespaces) <= {'documents', 'mid_archive'})
    require(all(type(v) is str and _ID.fullmatch(v) for v in namespaces.values()))
    require(len(set(namespaces.values())) == len(namespaces))
    if 'mid_policy' in header:
        policy = header['mid_policy']
        require(type(policy) is dict and policy.keys() == _MID_POLICY)
        threshold, archive = policy['mid_file_threshold_bytes'], policy['mid_archive_enabled']
        require(threshold is None or type(threshold) is int and 1 <= threshold <= 2**53 - 1)
        require(archive is None or type(archive) is bool)


def _manifest_header(manifest):
    layout = {'format', 'objects', 'long'}
    require(type(manifest) is dict and layout <= manifest.keys())
    header = {key: value for key, value in manifest.items() if key not in layout}
    _header(header)
    return header


def _key(key, header):
    require(type(key) is str and 1 <= len(key.encode()) <= 1024 and '\\' not in key)
    prefixes = [header['space_id'], *header['namespaces'].values()]
    require(any(key.startswith(prefix+'/') and key != prefix+'/' for prefix in prefixes))
    require(not any(p in ('.', '..', '') for p in key.rstrip('/').split('/')))


def _metadata(content_type, metadata):
    require(type(content_type) is str and 1 <= len(content_type) <= 256
            and all(c.isascii() and c.isprintable() for c in content_type))
    require(type(metadata) is dict and len(metadata) <= 32)
    require(all(type(k) is str and re.fullmatch('[a-zA-Z0-9_-]{1,128}', k)
                and type(v) is str and len(v.encode()) <= 1024
                and all(c.isascii() and c.isprintable() for c in v) for k, v in metadata.items()))


def _record(member, data):
    require(type(data) is bytes and len(data) <= MAX_MEMBER, 'backup_archive_capacity')
    return dict(member=member, size=len(data), sha256=sha256(data))


def encode_archive(header, objects, long):
    """Construct one bounded archive after the caller proves a frozen capture."""
    try:
        _header(header)
        require(type(objects) is dict and type(long) is dict and set(long) == set(header['namespaces']))
        require(1 + len(objects) + len(long) <= MAX_MEMBERS, 'backup_archive_capacity')
        require(header['space_id']+'/_meta.json' in objects)
        entries, object_rows, long_rows = {}, [], {}
        for index, (key, obj) in enumerate(sorted(objects.items())):
            _key(key, header)
            require(type(obj) is dict and set(obj) == {'content', 'content_type', 'metadata'})
            _metadata(obj['content_type'], obj['metadata'])
            member = f'data/{index:08d}'
            row = dict(_record(member, obj['content']), key=key,
                       content_type=obj['content_type'], metadata=obj['metadata'])
            object_rows.append(row); entries[member] = obj['content']
        for role, value in sorted(long.items()):
            data = canonical(value)
            require(len(data) <= MAX_JSON, 'backup_archive_capacity')
            member = 'long/'+role+'.json'
            long_rows[role] = _record(member, data); entries[member] = data
        manifest = dict(header, format=FORMAT, objects=object_rows, long=long_rows)
        data = canonical(manifest)
        require(len(data) <= MAX_MANIFEST, 'backup_archive_capacity')
        entries = {'manifest.json': data, **entries}
        expanded = sum(512 + ((len(data)+511)//512)*512 for data in entries.values()) + 10240
        require(expanded <= MAX_EXPANDED, 'backup_archive_capacity')
        output = io.BytesIO()
        # Fixed, short ASCII member names need neither PAX nor GNU extensions.
        with tarfile.open(fileobj=output, mode='w:gz', format=tarfile.USTAR_FORMAT) as archive:
            for member, data in entries.items():
                info = tarfile.TarInfo(member); info.size = len(data); info.mode = 0o600
                archive.addfile(info, io.BytesIO(data))
        blob = output.getvalue()
        require(len(blob) <= MAX_ARCHIVE, 'backup_archive_capacity')
        return blob
    except ArchiveError:
        raise
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        raise ArchiveError('backup_archive_invalid') from None


def _members(blob):
    require(type(blob) is bytes and 0 < len(blob) <= MAX_ARCHIVE, 'backup_archive_capacity')
    with gzip.GzipFile(fileobj=io.BytesIO(blob)) as compressed:
        raw = compressed.read(MAX_EXPANDED+1)
    require(len(raw) <= MAX_EXPANDED, 'backup_archive_capacity')
    require(len(raw) % 512 == 0)
    entries, offset = {}, 0
    while offset < len(raw):
        block = raw[offset:offset+512]
        if block == b'\0'*512:
            require(len(raw)-offset >= 1024 and not any(raw[offset:]))
            return entries
        info = tarfile.TarInfo.frombuf(block, 'utf-8', 'strict')
        # Reject extension headers BEFORE tarfile can consume/allocate their
        # bodies. Never call extract/extractall and never accept a link/sparse.
        require(info.type == tarfile.REGTYPE and not info.linkname and not info.pax_headers)
        require(_MEMBER.fullmatch(info.name) and info.name not in entries)
        require(0 <= info.size <= MAX_MEMBER, 'backup_archive_capacity')
        require(len(entries) < MAX_MEMBERS, 'backup_archive_capacity')
        start, end = offset+512, offset+512+info.size
        following = start + ((info.size+511)//512)*512
        require(following <= len(raw) and not any(raw[end:following]))
        entries[info.name] = raw[start:end]
        offset = following
    raise ArchiveError('backup_archive_invalid')


def decode_archive(blob, *, expected_version):
    """Validate the WHOLE archive before returning any content to a writer."""
    try:
        entries = _members(blob)
        require('manifest.json' in entries)
        manifest = load_json(entries['manifest.json'], MAX_MANIFEST)
        header = _manifest_header(manifest)
        require(manifest['format'] == FORMAT)
        require(manifest['product_version'] == expected_version, 'backup_version_mismatch')
        require(type(manifest['objects']) is list and type(manifest['long']) is dict)
        require(set(manifest['long']) == set(header['namespaces']))
        seen, objects, long = {'manifest.json'}, {}, {}
        def content(row):
            require(type(row['member']) is str and row['member'] not in seen and row['member'] in entries)
            data = entries[row['member']]
            require(type(row['size']) is int and row['size'] == len(data)
                    and type(row['sha256']) is str and row['sha256'] == sha256(data))
            seen.add(row['member'])
            return data
        for index, row in enumerate(manifest['objects']):
            require(type(row) is dict and set(row) == {'key','member','size','sha256','content_type','metadata'})
            _key(row['key'], header)
            require(row['key'] not in objects and row['member'] == f'data/{index:08d}')
            _metadata(row['content_type'], row['metadata'])
            objects[row['key']] = dict(content=content(row), content_type=row['content_type'], metadata=row['metadata'])
        for role, row in manifest['long'].items():
            require(type(row) is dict and set(row) == {'member', 'size', 'sha256'}
                    and row['member'] == 'long/'+role+'.json')
            long[role] = load_json(content(row))
            require(type(long[role]) is dict)
        require(seen == set(entries) and header['space_id']+'/_meta.json' in objects)
        return manifest, objects, long
    except ArchiveError:
        raise
    except (ValueError, TypeError, KeyError, UnicodeError, OSError, EOFError, tarfile.TarError, RecursionError):
        raise ArchiveError('backup_archive_invalid') from None
