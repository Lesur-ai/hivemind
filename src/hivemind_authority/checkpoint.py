"""Verification checkpoint: where a verification pass may start, never what it accepts (#3433).

After a full verification Core records the chain state it proved (head
sequence, hash, store version and row-hash projection) and, after a full export
verification, the export prefix it proved. Start, snapshot, export and prune
then replay only the audit rows added since. The file is a local cache beside
the store, not authority state: a missing, unreadable, foreign, inconsistent
or expired checkpoint makes the pass verify in full, exactly as before.

Owner decision of 2026-12-04 (#3433): an alteration below the checkpoint is
detected by the next full verification instead of the next start. A full
verification runs daily in a separate process; a checkpoint whose full
verification started 23 hours ago or more is never used, so with the hourly
export the detection delay is at most 24 hours.
"""
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
import stat
import tempfile

from .protocol import canonical_utc

FORMAT = 1
MAX_AGE = timedelta(hours=23)
REFRESH_AGE = timedelta(hours=20)
FUTURE_SKEW = timedelta(minutes=5)
_HEX = re.compile('[a-f0-9]{64}')
_log = logging.getLogger(__name__)


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def _digest(value):
    from hashlib import sha256
    return sha256(_encode(value)).hexdigest()


def utc(value):
    return value.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def now(store):
    value = getattr(store, '_verification_clock', None)
    value = value() if callable(value) else datetime.now(timezone.utc)
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('verification_clock')
    return value.astimezone(timezone.utc)


def path(store):
    value = getattr(store, '_checkpoint_path', None)
    return value if isinstance(value, Path) else None


def identity(store):
    return 'sqlite' if store.dialect == 'sqlite' else 'postgres:' + store.schema


def _int(value, low=0):
    return type(value) is int and value >= low


def _fresh(at, current):
    """True only for a canonical time with 0 <= age < MAX_AGE (small future skew tolerated)."""
    if type(at) is not str or not at or not canonical_utc(at):
        return False
    when = datetime.fromisoformat(at)
    return current - MAX_AGE < when <= current + FUTURE_SKEW


def _valid_chain(part):
    return (type(part) is dict and set(part) == {'seq', 'hash', 'version', 'rows', 'anchor_seq', 'verified_at'}
            and _int(part['seq'], 1) and type(part['hash']) is str and _HEX.fullmatch(part['hash'])
            and _int(part['version']) and type(part['rows']) is list and _int(part['anchor_seq'])
            and part['anchor_seq'] <= part['seq']
            and type(part['verified_at']) is str and part['verified_at'] and canonical_utc(part['verified_at']))


def _valid_exports(part):
    return (type(part) is dict and set(part) == {'prefix', 'tip', 'keys', 'keys_sha256', 'verified_at'}
            and type(part['prefix']) is str and part['prefix'] and _int(part['tip']) and _int(part['keys'])
            and type(part['keys_sha256']) is str and _HEX.fullmatch(part['keys_sha256'])
            and type(part['verified_at']) is str and part['verified_at'] and canonical_utc(part['verified_at']))


def _seal(store, chain, exports):
    body = dict(format=FORMAT, deployment_id=store.deployment_id, store=identity(store), chain=chain, exports=exports)
    return body | {'digest': _digest(['verification-checkpoint', body])}


def load(store):
    """Return the structurally valid record for this store, or None. Never raises."""
    target = path(store)
    if target is None:
        return None
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        _log.warning('authority audit checkpoint unreadable; verifying in full')
        return None
    try:
        with os.fdopen(fd, 'rb') as handle:
            # Only a regular file: never wait on a FIFO or read a device.
            data = handle.read(64 * 1024 * 1024 + 1) if stat.S_ISREG(os.fstat(handle.fileno()).st_mode) else None
    except OSError:
        data = None
    try:
        if data is None or len(data) > 64 * 1024 * 1024:
            raise ValueError
        record = json.loads(data)
        if (type(record) is not dict or _encode(record) != data
                or set(record) != {'format', 'deployment_id', 'store', 'chain', 'exports', 'digest'}
                or record['format'] != FORMAT or record['deployment_id'] != store.deployment_id
                or record['store'] != identity(store)
                or record['chain'] is not None and not _valid_chain(record['chain'])
                or record['exports'] is not None and not _valid_exports(record['exports'])
                or _seal(store, record['chain'], record['exports']) != record):
            raise ValueError
        return record
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        _log.warning('authority audit checkpoint invalid; verifying in full')
        return None


def _write(store, chain=None, exports=None, *, keep_chain=True, keep_exports=True):
    target = path(store)
    if target is None:
        return False
    current = load(store) or {'chain': None, 'exports': None}
    record = _seal(store, chain if chain is not None or not keep_chain else current['chain'],
                   exports if exports is not None or not keep_exports else current['exports'])
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix='.' + target.name + '.', dir=target.parent)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, _encode(record))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temporary, target)
        temporary = None
        return True
    except OSError:
        _log.warning('authority audit checkpoint not recorded; next pass verifies in full')
        return False
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def chain_state(store, record, anchor_seq, anchor_hash, *, current=None):
    """Return the recorded (hash, version, seq, expected) when the live store still matches it.

    Must run in the read session of the verification it shortens. Any
    mismatch returns None, so the caller replays from the prune anchor.
    """
    part = None if record is None else record['chain']
    if part is None:
        return None
    current = now(store) if current is None else current
    if not _fresh(part['verified_at'], current):
        _log.warning('authority audit checkpoint expired; verifying in full')
        return None
    seq = part['seq']
    if not part['anchor_seq'] <= anchor_seq <= seq:
        return None
    try:
        expected = store._projection(part['rows'])
    except ValueError:
        return None
    from .audit import digest
    if seq == anchor_seq:
        if anchor_hash != part['hash']:
            return None
    else:
        row = store._db.execute('SELECT * FROM audit_events WHERE seq=?', (seq,)).fetchone()
        if row is None:
            return None
        row = dict(row)
        if row['hash'] != part['hash'] or digest(list(row.values())[:-1]) != row['hash']:
            return None
    return part['hash'], part['version'], seq, expected


def record_chain(store, state, anchor_seq, verified_at):
    """Record the state a full replay from the prune anchor just proved."""
    head, version, seq, expected = state
    if path(store) is None or seq < 1:
        return False
    from .audit import encode
    rows = [[t, list(k), h] for (t, k), h in sorted(expected.items(), key=lambda item: encode(item[0]))]
    return _write(store, chain=dict(seq=seq, hash=head, version=version, rows=rows, anchor_seq=anchor_seq,
                                    verified_at=utc(verified_at)))


def keys_digest(keys):
    keys = sorted(keys)
    return len(keys), _digest(keys)


def exports_state(store, record, prefix, *, current=None):
    part = None if record is None else record['exports']
    if part is None or part['prefix'] != prefix:
        return None
    current = now(store) if current is None else current
    if not _fresh(part['verified_at'], current):
        _log.warning('authority audit export checkpoint expired; verifying exports in full')
        return None
    return part


def record_exports(store, prefix, tip, keys, verified_at):
    count, sha = keys_digest(keys)
    return _write(store, exports=dict(prefix=prefix, tip=tip, keys=count, keys_sha256=sha,
                                      verified_at=utc(verified_at)))


def discard(store):
    """Remove the checkpoint so every pass verifies in full; True when none remains."""
    target = path(store)
    if target is None:
        return True
    try:
        os.unlink(target)
    except FileNotFoundError:
        pass
    except OSError:
        _log.warning('authority audit checkpoint not removed')
        return False
    return True


def age(store):
    """Age of the oldest checkpoint part, or None when a part is missing or unusable."""
    record = load(store)
    if record is None or record['chain'] is None or record['exports'] is None:
        return None
    current = now(store)
    ages = []
    for part in (record['chain'], record['exports']):
        if not _fresh(part['verified_at'], current):
            return None
        ages.append(current - datetime.fromisoformat(part['verified_at']))
    return max(ages)
