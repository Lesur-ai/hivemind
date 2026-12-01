"""Private AES-GCM sealing and fsynced files for the D2 migration namespace.

Errors carry fixed codes only: never key bytes, plaintext or backend detail.
Key custody stays outside the backups this key protects.
"""
import hashlib
import hmac
import os
import stat
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_BYTES = 32
NONCE_BYTES = 12


class MaintenanceError(RuntimeError):
    """Fixed closed code; shared by maintenance, backup and conversion.

    `reason` is an optional token from the raising adapter's own closed vocabulary.
    `str(error)` stays the code, so existing matching is unchanged.
    """

    def __init__(self, code, reason=None):
        super().__init__(code)
        self.reason = reason


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def hex64(value):
    return type(value) is str and len(value) == 64 and all(c in '0123456789abcdef' for c in value)


def _private(fd, directory=False):
    value = os.fstat(fd)
    expected = 0o700 if directory else 0o600
    kind = stat.S_ISDIR(value.st_mode) if directory else stat.S_ISREG(value.st_mode)
    if value.st_uid != os.getuid() or stat.S_IMODE(value.st_mode) != expected or not kind:
        raise MaintenanceError('maintenance_private')


def load_key(path, expected_sha256):
    if not hex64(expected_sha256):
        raise MaintenanceError('maintenance_backup_key')
    from pathlib import Path
    if any(parent.is_symlink() for parent in Path(path).absolute().parents):
        raise MaintenanceError('maintenance_private')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        raise MaintenanceError('maintenance_backup_key') from None
    try:
        _private(fd)
        key = os.pread(fd, KEY_BYTES + 1, 0)
    finally:
        os.close(fd)
    if len(key) != KEY_BYTES or not hmac.compare_digest(sha256(key), expected_sha256):
        raise MaintenanceError('maintenance_backup_key')
    return key


def seal(key, plaintext, aad):
    nonce = os.urandom(NONCE_BYTES)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def write_new(dir_fd, name, data):
    """Create exactly once; an existing file must already hold identical bytes."""
    temporary = str(uuid4()) + '.tmp'
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    try:
        with os.fdopen(fd, 'wb', closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.link(temporary, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd, follow_symlinks=False)
    except FileExistsError:
        if read_private(dir_fd, name, len(data) + 1) != data:
            raise MaintenanceError('maintenance_spool_conflict') from None
    finally:
        os.unlink(temporary, dir_fd=dir_fd)
        os.fsync(dir_fd)


def read_private(dir_fd, name, max_bytes):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    try:
        _private(fd)
        data = os.pread(fd, max_bytes + 1, 0)
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        raise MaintenanceError('maintenance_spool_bound')
    return data
