"""Installed private OIDC evidence; decryption never grants registry authority.

#1760 adds the store-mode, registry-free OIDC configuration: the
``AUTH_OIDC_CONNECTIONS_FILE`` loader, the ``env:``/``sealed:`` secret
resolver, startup validation against the authority store rows, and the
install/import provisioning of sealed secrets and ``secret_ref``.
"""
import base64
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat as stat_mode
from threading import RLock
import tomllib
from types import MappingProxyType

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from hivemind_identity.values import canonical_uuid
from hivemind_identity.directory_values import (
    SECRET_PURPOSES, SYMMETRIC, EnvSecretReference, SecretReference)
from hivemind_identity.resource_values import SoftwareSecretReference
from hivemind_inference.maintenance import private, read

MAX_PRIVATE_BYTES = 512 * 1024 * 1024
MAX_PLAINTEXT = 1024 * 1024
MAX_PROOF = 4 * MAX_PLAINTEXT
MAX_FRAME = 2 * MAX_PROOF
MAX_PRIVATE_NAMES = 4001


class SecretRefusal(RuntimeError):
    def __init__(self):
        super().__init__('oidc_private_state')


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


def no_symlinks(path):
    value = Path(path)
    if not value.is_absolute() or any(p.is_symlink() for p in (value, *value.parents)):
        raise SecretRefusal()
    return value


def serialized(call):
    def locked(self, *args):
        with self._mutex:
            return call(self, *args)
    return locked


class PrivateOidcStore:
    def __init__(self, install_file, deployment_id):
        self.fd = self.lock = None
        self._mutex = RLock()
        self._verified = {}
        try:
            fd = os.open(no_symlinks(install_file), os.O_RDONLY | os.O_NOFOLLOW)
            try:
                config = read(fd)
            finally:
                os.close(fd)
            if (type(config) is not dict or set(config) != {'version','deployment_id','store_id',
                    'directory','directory_device','directory_inode','key_file'}
                    or type(config['version']) is not int or config['version'] != 1
                    or config['deployment_id'] != deployment_id):
                raise SecretRefusal()
            canonical_uuid(deployment_id);canonical_uuid(config['store_id'])
            self.directory = no_symlinks(config['directory'])
            self.fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stat = private(self.fd, directory=True)
            if (type(config['directory_device']) is not int or type(config['directory_inode']) is not int
                    or (stat.st_dev,stat.st_ino) != (config['directory_device'],config['directory_inode'])):
                raise SecretRefusal()
            key_fd = os.open(no_symlinks(config['key_file']), os.O_RDONLY | os.O_NOFOLLOW)
            try:
                private(key_fd);key = os.pread(key_fd, 33, 0)
                if len(key) != 32:
                    raise SecretRefusal()
                self.cipher = AESGCM(key)
            finally:
                os.close(key_fd)
            self.lock = os.open('owner.lock', os.O_RDWR | os.O_NOFOLLOW, dir_fd=self.fd)
            private(self.lock);fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.deployment_id,self.store_id = deployment_id,config['store_id']
            self._inventory()
        except Exception:
            self.close()
            raise SecretRefusal() from None

    def close(self):
        failed = False
        for field in ('lock','fd'):
            fd = getattr(self,field,None)
            if fd is not None:
                setattr(self,field,None)
                try:
                    os.close(fd)
                except OSError:
                    failed = True
        if failed:
            raise SecretRefusal()

    def _file(self,name):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.fd)
        try:
            private(fd);data = os.pread(fd, MAX_FRAME+1, 0)
            if len(data)>MAX_FRAME:
                raise SecretRefusal()
            return data
        finally:
            os.close(fd)

    @serialized
    def _inventory(self):
        no_symlinks(self.directory)
        if (self.fd is None or self.lock is None
                or not os.path.samestat(private(self.fd,directory=True),self.directory.stat())
                or not os.path.samestat(private(self.lock),
                    os.stat('owner.lock',dir_fd=self.fd,follow_symlinks=False))):
            raise SecretRefusal()
        names = os.listdir(self.fd);total = 0;cleaned = 0;seen = set()
        if len(names)>MAX_PRIVATE_NAMES:
            raise SecretRefusal()
        for name in names:
            if name == 'owner.lock':
                continue
            if re.fullmatch(r'[0-9a-f-]{36}\.staging', name):
                self._file(name)
                os.unlink(name, dir_fd=self.fd);os.fsync(self.fd)
                cleaned += 1
                continue
            if not re.fullmatch(r'[0-9a-f-]{36}\.[0-9a-f-]{36}\.(sealed|pending)',name):
                raise SecretRefusal()
            # #1592: an unchanged, already authenticated frame is not decrypted
            # again on every access. Any write, rename, link or mode change
            # moves its ctime, so the full check reruns for a changed file.
            stat = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            identity = (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            if self._verified.get(name) == identity:
                total += stat.st_size
                seen.add(name)
                continue
            frame = self._file(name)
            from hivemind_identity.strict_json import _decode_registry_document
            value = _decode_registry_document(frame)
            if type(value) is not dict:
                raise SecretRefusal()
            cls = SecretReference if value.get('purpose') in SECRET_PURPOSES else SoftwareSecretReference
            ref = cls('encrypted_storage',self.store_id,*name.split('.')[:2],value.get('purpose'))
            binding = self._binding(ref,value.get('operation_id'))
            self._decode(frame,binding)
            total += len(frame)
            if len(frame) == stat.st_size:
                self._verified[name] = identity
            seen.add(name)
        # Forget removed names; an identity is only ever reused after a recheck.
        for name in tuple(self._verified):
            if name not in seen:
                del self._verified[name]
        if total > MAX_PRIVATE_BYTES:
            raise SecretRefusal()
        return total,len(names)-cleaned

    def _binding(self, ref, operation_id):
        if type(ref) not in (SecretReference,SoftwareSecretReference):
            raise SecretRefusal()
        ref.__post_init__();canonical_uuid(operation_id)
        if ref.store_kind != 'encrypted_storage' or ref.store_id != self.store_id:
            raise SecretRefusal()
        return dict(version=1,deployment_id=self.deployment_id,store_id=ref.store_id,
                    secret_id=ref.secret_id,secret_version_id=ref.secret_version_id,
                    purpose=ref.purpose,operation_id=operation_id)

    def _decode(self,frame,binding):
        from hivemind_identity.strict_json import _decode_registry_document
        value = _decode_registry_document(frame)
        if type(value) is not dict or set(value) != set(binding)|{'nonce','ciphertext','plaintext_sha256'}:
            raise SecretRefusal()
        if any(value[k]!=v or type(value[k]) is not type(v) for k,v in binding.items()):
            raise SecretRefusal()
        nonce = base64.b64decode(value['nonce'],validate=True)
        ciphertext = base64.b64decode(value['ciphertext'],validate=True)
        if len(nonce)!=12:
            raise SecretRefusal()
        content = self.cipher.decrypt(nonce,ciphertext,encoded(binding))
        limit = MAX_PROOF if binding['purpose']=='oidc_admission_proof' else MAX_PLAINTEXT
        if len(content)>limit or hashlib.sha256(content).hexdigest()!=value['plaintext_sha256']:
            raise SecretRefusal()
        return content

    @serialized
    def publish(self,ref,operation_id,content):
        """Only called after the current authority has admitted the flow."""
        try:
            total,count = self._inventory();binding = self._binding(ref,operation_id)
            limit = MAX_PROOF if binding['purpose']=='oidc_admission_proof' else MAX_PLAINTEXT
            if type(content) is not bytes or not 0<len(content)<=limit:
                raise SecretRefusal()
            name = ref.secret_id+'.'+ref.secret_version_id
            existing = {}
            for suffix in ('sealed','pending'):
                try:
                    frame = self._file(name+'.'+suffix)
                except FileNotFoundError:
                    continue
                if self._decode(frame,binding)!=content:
                    raise SecretRefusal()
                existing[suffix]=frame
            if len(existing)==2 and existing['sealed']!=existing['pending']:
                raise SecretRefusal()
            frame = next(iter(existing.values()),None)
            if frame is None:
                nonce = secrets.token_bytes(12)
                frame = encoded(dict(binding,nonce=base64.b64encode(nonce).decode(),
                    ciphertext=base64.b64encode(self.cipher.encrypt(nonce,content,encoded(binding))).decode(),
                    plaintext_sha256=hashlib.sha256(content).hexdigest()))
            # Reserve the crash state with both pending and sealed names.
            # A full but valid store still permits reads and exact pending replay.
            growth = 0 if 'sealed' in existing else 2-len(existing)
            if (count+growth>MAX_PRIVATE_NAMES or total+growth*len(frame)>MAX_PRIVATE_BYTES
                    or len(frame)>MAX_FRAME):
                raise SecretRefusal()
            if not existing:
                from uuid import uuid4
                staging = str(uuid4())+'.staging'
                fd = os.open(staging,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=self.fd)
                try:
                    with os.fdopen(fd,'wb',closefd=False) as file:
                        file.write(frame);file.flush();os.fsync(fd)
                finally:
                    os.close(fd)
                os.link(staging,name+'.pending',src_dir_fd=self.fd,dst_dir_fd=self.fd,follow_symlinks=False)
                os.fsync(self.fd)
                os.unlink(staging,dir_fd=self.fd);os.fsync(self.fd)
            if 'sealed' not in existing:
                os.link(name+'.pending',name+'.sealed',src_dir_fd=self.fd,dst_dir_fd=self.fd,follow_symlinks=False)
                os.fsync(self.fd)
            if 'sealed' not in existing or 'pending' in existing:
                os.unlink(name+'.pending',dir_fd=self.fd);os.fsync(self.fd)
            return frame
        except Exception:
            raise SecretRefusal() from None

    @serialized
    def retire(self,ref,operation_id):
        """Exact caller-authorized frame; never remove an unknown or corrupt file."""
        self._inventory();binding=self._binding(ref,operation_id)
        names=[ref.secret_id+'.'+ref.secret_version_id+'.'+suffix for suffix in ('sealed','pending')]
        present=[]
        for name in names:
            try:frame=self._file(name)
            except FileNotFoundError:continue
            self._decode(frame,binding);present.append(name)
        for name in present:
            os.unlink(name,dir_fd=self.fd);os.fsync(self.fd)

    @serialized
    def retire_exact(self, ref):
        """Retire caller-authorized versions using their authenticated binding."""
        self._inventory()
        for suffix in ('sealed', 'pending'):
            try:
                frame = self._file(ref.secret_id + '.' + ref.secret_version_id + '.' + suffix)
            except FileNotFoundError:
                continue
            from hivemind_identity.strict_json import _decode_registry_document
            operation = _decode_registry_document(frame).get('operation_id')
            self._decode(frame, self._binding(ref, operation))
            self.retire(ref, operation)
            return

    @serialized
    def exists(self,ref):
        self._inventory();self._binding(ref,str(ref.secret_id))
        return any(os.path.exists(self.directory / (ref.secret_id+'.'+ref.secret_version_id+'.'+suffix))
                   for suffix in ('sealed','pending'))

    @serialized
    def resolve(self,ref,operation_id):
        try:
            self._inventory();binding = self._binding(ref,operation_id)
            return self._decode(self._file(ref.secret_id+'.'+ref.secret_version_id+'.sealed'),binding)
        except Exception:
            raise SecretRefusal() from None

    @serialized
    def resolve_exact(self, ref):
        """The one committed frame of an exact version; never a guess."""
        try:
            self._inventory()
            name = ref.secret_id + '.' + ref.secret_version_id
            try:
                os.stat(name + '.pending', dir_fd=self.fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise AmbiguousSecret()
            from hivemind_identity.strict_json import _decode_registry_document
            frame = self._file(name + '.sealed')
            value = _decode_registry_document(frame)
            if type(value) is not dict:
                raise SecretRefusal()
            return self._decode(frame, self._binding(ref, value.get('operation_id')))
        except AmbiguousSecret:
            raise
        except Exception:
            raise SecretRefusal() from None


# ─── #1760 store-mode OIDC configuration ─────────────────────────────────────

MAX_CONNECTIONS_FILE = 1024 * 1024
MAX_CONNECTIONS = 128
_UUID = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
_ENV_REF = re.compile(r'env:([A-Za-z_][A-Za-z0-9_]{0,127})')
_SEALED_REF = re.compile(f'sealed:({_UUID})/({_UUID})/({_UUID})')


class OidcConfigurationRefusal(RuntimeError):
    """Fixed refusal code, plus the canonical connection ID when one applies.

    Never carries a secret, an environment variable name, a path or a parser
    message: callers log it as is.
    """

    def __init__(self, code, connection_id=None):
        self.code, self.connection_id = code, connection_id
        super().__init__(code if connection_id is None else code + ': ' + connection_id)


class AmbiguousSecret(SecretRefusal):
    """A sealed version has an unsettled `.pending` frame next to it."""


@dataclass(frozen=True, slots=True, repr=False)
class ResolvedOidcSecrets:
    """Secret material resolved once at startup; reconfiguration is a restart."""
    authentication_secret: str | None
    id_token_symmetric_secret: str | None

    def __repr__(self):
        return 'ResolvedOidcSecrets(<redacted>)'


@dataclass(frozen=True, slots=True, repr=False)
class OidcRuntime:
    """Deployment-owned OIDC configuration and resolved secrets."""
    connections: MappingProxyType
    secrets: MappingProxyType
    pending_user_connections: MappingProxyType
    pending_domain_connections: MappingProxyType

    def __repr__(self):
        return 'OidcRuntime(<%d connections>)' % len(self.connections)


def pending_connection_for(user_id, email_normalized, user_connections, domain_connections):
    """The one connection allowed to first-link a pending installed or imported account.

    Its own ``pending_user_connections`` entry when it has one, even if the
    domain rule names another connection; otherwise the
    ``pending_domain_connections`` entry for its address's domain (#3702);
    otherwise ``None``. A domain key is unique, so never two connections.
    """
    if user_connections is not None and user_id in user_connections:
        return user_connections[user_id]
    if domain_connections is None or type(email_normalized) is not str:
        return None
    return domain_connections.get(email_normalized.rpartition('@')[2])


def parse_secret_ref(text, purpose):
    """``env:<NAME>`` or ``sealed:<store_id>/<secret_id>/<version_id>``."""
    try:
        if type(text) is str:
            if match := _ENV_REF.fullmatch(text):
                return EnvSecretReference('env', match[1], purpose)
            if match := _SEALED_REF.fullmatch(text):
                return SecretReference('encrypted_storage', *match.groups(), purpose)
    except Exception:
        pass
    raise OidcConfigurationRefusal('oidc_secret_ref')


PUBLIC_CLIENT_REF = 'none'


def client_secret_ref(text, method):
    """The row ``secret_ref`` of a client: literal ``none`` exactly for a
    public client (``token_endpoint_auth_method = "none"``), else a reference."""
    if (method == 'none') != (text == PUBLIC_CLIENT_REF):
        raise OidcConfigurationRefusal('oidc_secret_ref')
    if method == 'none':
        return None
    return parse_secret_ref(text, 'oidc_client_private_key' if method == 'private_key_jwt' else 'oidc_client_secret')


def format_secret_ref(reference):
    if type(reference) is EnvSecretReference:
        return 'env:' + reference.env_name
    if type(reference) is SecretReference and reference.store_kind == 'encrypted_storage':
        return 'sealed:%s/%s/%s' % (reference.store_id, reference.secret_id, reference.secret_version_id)
    raise OidcConfigurationRefusal('oidc_secret_ref')


class StandaloneOidcStore(PrivateOidcStore):
    """Registry-free sealed store: the directory, key file and identity are
    given explicitly instead of read from the ledger installation record.

    Opening takes the exclusive owner lock and authenticates every frame, like
    the installed store. ``create=True`` makes a fresh store and never adopts
    an existing directory or key.
    """

    def __init__(self, directory, key_file, deployment_id, store_id, *, create=False):
        self.fd = self.lock = None
        self._mutex = RLock()
        self._verified = {}
        try:
            canonical_uuid(deployment_id)
            canonical_uuid(store_id)
            self.directory = no_symlinks(directory)
            key_path = no_symlinks(key_file)
            if create:
                os.mkdir(self.directory, 0o700)
                _write_new(key_path, secrets.token_bytes(32))
            self.fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            private(self.fd, directory=True)
            if create:
                os.close(os.open('owner.lock', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o600, dir_fd=self.fd))
                os.fsync(self.fd)
            key_fd = os.open(key_path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                private(key_fd)
                key = os.pread(key_fd, 33, 0)
                if len(key) != 32:
                    raise SecretRefusal()
                self.cipher = AESGCM(key)
            finally:
                os.close(key_fd)
            self.lock = os.open('owner.lock', os.O_RDWR | os.O_NOFOLLOW, dir_fd=self.fd)
            private(self.lock)
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.deployment_id, self.store_id = deployment_id, store_id
            self._inventory()
        except Exception:
            try:
                self.close()
            finally:
                raise SecretRefusal() from None


def _write_new(path, content):
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        try:
            os.write(fd, content)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(parent)
    finally:
        os.close(parent)


def _bound(sealed_store, deployment_id):
    """A sealed store is used only for the authority store's own deployment."""
    if sealed_store is None or deployment_id is None or sealed_store.deployment_id != deployment_id:
        raise OidcConfigurationRefusal('oidc_sealed_store')
    return sealed_store


def _resolve(reference, environ, sealed_store, deployment_id):
    if type(reference) is not EnvSecretReference:
        _bound(sealed_store, deployment_id)
    try:
        if type(reference) is EnvSecretReference:
            value = (os.environ if environ is None else environ).get(reference.env_name)
        else:
            value = sealed_store.resolve_exact(reference).decode('utf-8')
    except AmbiguousSecret:
        raise OidcConfigurationRefusal('oidc_secret_ambiguous') from None
    except Exception:
        raise OidcConfigurationRefusal('oidc_secret_unresolvable') from None
    if type(value) is not str or not value or len(value.encode('utf-8')) > MAX_PLAINTEXT:
        raise OidcConfigurationRefusal('oidc_secret_unresolvable')
    return value


def resolve_secret_ref(ref, *, purpose='oidc_client_secret', environ=None, sealed_store=None,
                       deployment_id=None) -> str:
    """Resolve one ``secret_ref``; refusals never contain the value or name.

    A ``sealed:`` reference needs the authority ``deployment_id`` the store
    must be bound to.
    """
    return _resolve(parse_secret_ref(ref, purpose), environ, sealed_store, deployment_id)


def load_oidc_connections_file(path):
    """Read and shape-check ``AUTH_OIDC_CONNECTIONS_FILE`` (TOML, version 1)."""
    try:
        fd = os.open(no_symlinks(path), os.O_RDONLY | os.O_NOFOLLOW)
        try:
            status = os.fstat(fd)
            # Not secret, but it decides endpoints and trust: no foreign writer.
            if not stat_mode.S_ISREG(status.st_mode) or status.st_mode & 0o022:
                raise ValueError
            data = os.pread(fd, MAX_CONNECTIONS_FILE + 1, 0)
        finally:
            os.close(fd)
        if len(data) > MAX_CONNECTIONS_FILE:
            raise ValueError
        document = tomllib.loads(data.decode('utf-8'))
    except Exception:
        raise OidcConfigurationRefusal('oidc_config_file') from None
    connections = document.get('connections', {})
    pending = document.get('pending_user_connections', {})
    domains = document.get('pending_domain_connections', {})
    sealed = document.get('sealed_store')
    if (set(document) - {'version', 'sealed_store', 'connections', 'pending_user_connections',
                         'pending_domain_connections'}
            or type(document.get('version')) is not int or document['version'] != 1
            or type(connections) is not dict or len(connections) > MAX_CONNECTIONS
            or type(pending) is not dict or type(domains) is not dict
            or sealed is not None and (type(sealed) is not dict or set(sealed) != {'directory', 'key_file'}
                                       or any(type(v) is not str for v in sealed.values()))):
        raise OidcConfigurationRefusal('oidc_config_invalid')
    try:
        for connection_id in connections:
            canonical_uuid(connection_id)
        for user_id, connection_id in pending.items():
            canonical_uuid(user_id)
            if canonical_uuid(connection_id) not in connections:
                raise ValueError
        # #3702: a key is validated like an allowed e-mail domain (lowercase
        # A-label only, so no second spelling of one domain); a value like a
        # per-account entry's.
        from hivemind_identity._directory_validation import domain
        for name, connection_id in domains.items():
            domain(name)
            if canonical_uuid(connection_id) not in connections:
                raise ValueError
    except ValueError:
        raise OidcConfigurationRefusal('oidc_config_invalid') from None
    return dict(document, connections=connections, pending_user_connections=pending,
                pending_domain_connections=domains)


def _configured(connection_id, raw, row):
    """One TOML table plus its store row -> configuration and secret references."""
    from hivemind_identity.directory_config import parse_standalone_oidc_connection
    if row is None:
        raise OidcConfigurationRefusal('oidc_row_missing', connection_id)
    if row['status'] != 'active':
        raise OidcConfigurationRefusal('oidc_row_disabled', connection_id)
    client = raw.get('client') if type(raw) is dict else None
    if type(client) is not dict:
        raise OidcConfigurationRefusal('oidc_config_invalid', connection_id)
    method = client.get('token_endpoint_auth_method')
    algorithms = client.get('id_token_signing_algorithms')
    try:
        authentication = client_secret_ref(row['secret_ref'], method)
        if 'id_token_symmetric_secret' in client:
            symmetric = parse_secret_ref(client['id_token_symmetric_secret'], 'oidc_id_token_symmetric')
        elif type(algorithms) is list and any(a in SYMMETRIC for a in algorithms):
            symmetric = authentication  # HS* signed with the client secret (OIDC Core 10.1).
        else:
            symmetric = None
    except OidcConfigurationRefusal as refusal:
        raise OidcConfigurationRefusal(refusal.code, connection_id) from None
    raw = dict(raw, client={k: v for k, v in client.items() if k != 'id_token_symmetric_secret'})
    try:
        connection = parse_standalone_oidc_connection(connection_id, raw, authentication, symmetric)
    except Exception:
        raise OidcConfigurationRefusal('oidc_config_invalid', connection_id) from None
    if connection.issuer != row['issuer'] or connection.client.client_id != row['client_id']:
        raise OidcConfigurationRefusal('oidc_row_mismatch', connection_id)
    return connection, authentication, symmetric


def build_oidc_runtime(store, path, *, environ=None, sealed_store=None):
    """Build the immutable store-mode OIDC runtime once, at startup.

    Every configured connection must match an active store row (issuer,
    client_id) and resolve its secrets; otherwise startup is refused. An
    active row without configuration stays listed as unavailable.
    """
    empty = MappingProxyType({})
    if path is None:
        return OidcRuntime(empty, empty, empty, empty)
    document = load_oidc_connections_file(path)
    deployment_id, rows = store.read(None, lambda q: (
        q.deployment()['deployment_id'], {row['connection_id']: dict(row) for row in q.scan('oidc_connections')}))
    planned = {}
    for cid, raw in document['connections'].items():
        row = rows.get(cid)
        if row is not None and row['status'] == 'disabled':
            import logging
            logging.getLogger(__name__).warning('oidc_row_disabled: %s', cid)
            continue
        planned[cid] = _configured(cid, raw, row)
    sealed = {r.store_id for _, a, s in planned.values() for r in (a, s) if type(r) is SecretReference}
    opened = None
    if sealed and sealed_store is None:
        if len(sealed) != 1:
            raise OidcConfigurationRefusal('oidc_secret_ambiguous')
        location = document.get('sealed_store')
        if location is None:
            raise OidcConfigurationRefusal('oidc_sealed_store')
        try:
            opened = sealed_store = StandaloneOidcStore(
                location['directory'], location['key_file'], deployment_id, sealed.pop())
        except SecretRefusal:
            raise OidcConfigurationRefusal('oidc_sealed_store') from None
    try:
        connections, resolved = {}, {}
        for cid, (connection, authentication, symmetric) in planned.items():
            try:
                values = [None if ref is None else _resolve(ref, environ, sealed_store, deployment_id)
                          for ref in (authentication, symmetric)]
            except OidcConfigurationRefusal as refusal:
                raise OidcConfigurationRefusal(refusal.code, cid) from None
            connections[cid], resolved[cid] = connection, ResolvedOidcSecrets(*values)
    finally:
        if opened is not None:
            opened.close()
    return OidcRuntime(MappingProxyType(connections), MappingProxyType(resolved),
                      MappingProxyType(document['pending_user_connections']),
                      MappingProxyType(document['pending_domain_connections']))


def seal_oidc_secret(sealed_store, secret_ref, value, *, purpose, deployment_id, operation_id=None):
    """Publish one exact sealed version, create-once; an exact replay is a no-op."""
    reference = parse_secret_ref(secret_ref, purpose)
    if type(reference) is not SecretReference or type(value) is not str or not value:
        raise OidcConfigurationRefusal('oidc_secret_ref')
    _bound(sealed_store, deployment_id)
    content = value.encode('utf-8')
    try:
        sealed_store.publish(reference, operation_id or reference.secret_version_id, content)
        if sealed_store.resolve_exact(reference) != content:
            raise SecretRefusal()
    except AmbiguousSecret:
        raise OidcConfigurationRefusal('oidc_secret_ambiguous') from None
    except Exception:
        raise OidcConfigurationRefusal('oidc_secret_unresolvable') from None
    return format_secret_ref(reference)


def provision_oidc_connection(tx, sealed_store, *, connection_id, issuer, client_id, allowed_email_domains,
                              secret_ref, secret=None, purpose='oidc_client_secret', operation_id=None,
                              activate_disabled=False):
    """Installer/importer entry point, inside the caller's audited transaction.

    A ``sealed:`` reference is published first when ``secret`` is given, or
    must already resolve; an ``env:`` reference never stores a value; the
    literal ``none`` declares a public client without secret. Then the
    ``oidc_connections`` row is written with its canonical ``secret_ref``. An
    existing row keeps its status and may only change its secret reference.
    """
    from hivemind_identity._directory_validation import https, text
    try:
        canonical_uuid(connection_id)
        https(issuer, query=False)
        text(client_id, 512)
        if purpose not in ('oidc_client_secret', 'oidc_client_private_key') or isinstance(allowed_email_domains, str):
            raise ValueError
        domains = json.dumps(sorted(set(allowed_email_domains)), ensure_ascii=True, separators=(',', ':'))
    except Exception:
        raise OidcConfigurationRefusal('oidc_provision_input') from None
    try:
        reference = None if secret_ref == PUBLIC_CLIENT_REF else parse_secret_ref(secret_ref, purpose)
    except OidcConfigurationRefusal as refusal:
        raise OidcConfigurationRefusal(refusal.code, connection_id) from None
    existing = tx.get('oidc_connections', (connection_id,))
    if existing is not None and (existing['issuer'] != issuer or existing['client_id'] != client_id
                                 or existing['allowed_email_domains'] != domains):
        raise OidcConfigurationRefusal('oidc_row_mismatch', connection_id)
    if activate_disabled:
        audit = tx.store._transaction_audit
        if (existing is None or existing['status'] != 'disabled'
                or not existing['secret_ref'].startswith('sealed:') or type(reference) is not SecretReference
                or existing['secret_ref'] == secret_ref or audit is None or audit.action != 'oidc_provision'):
            raise OidcConfigurationRefusal('oidc_provision_input', connection_id)
        if parse_secret_ref(existing['secret_ref'], purpose).store_id == reference.store_id:
            raise OidcConfigurationRefusal('oidc_provision_input', connection_id)
    if type(reference) is not SecretReference:
        if secret is not None:
            raise OidcConfigurationRefusal('oidc_secret_ref', connection_id)
    else:
        deployment_id = tx.deployment()['deployment_id']
        try:
            if secret is not None:
                seal_oidc_secret(sealed_store, secret_ref, secret, purpose=purpose,
                                 deployment_id=deployment_id, operation_id=operation_id)
            else:
                _resolve(reference, None, sealed_store, deployment_id)
        except OidcConfigurationRefusal as refusal:
            raise OidcConfigurationRefusal(refusal.code, connection_id) from None
    value = PUBLIC_CLIENT_REF if reference is None else format_secret_ref(reference)
    tx.put('oidc_connections', dict(connection_id=connection_id, issuer=issuer, client_id=client_id,
                                    secret_ref=value, allowed_email_domains=domains,
                                    status='active' if existing is None or activate_disabled else existing['status']))
    return value
