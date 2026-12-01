"""Opt-in local deployment exclusion, consumed by both real process factories.

Local clean receipts are NOT evidence of remote non-effect or external exclusion.
Backup/conversion must separately qualify the backend; this module never opens
serving after maintenance or changes an authority registry.
"""
import asyncio
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import threading
from uuid import UUID, uuid4
from weakref import WeakSet

from .migration_crypto import MaintenanceError, hex64, load_key, seal

CONFIG_ENV = 'HIVEMIND_MAINTENANCE_CONFIG'
# PROJECT_MESH §1: the Mesh private key never enters storage, even encrypted.
# Captures retain only its digest; backup requires separate operator custody.
MESH_PRIVATE_KEY_ENV = 'HIVEMIND_MESH_PRIVATE_KEY'
# Equal to live_mem.mesh.identity.MESH_PRIVATE_KEY_PREFIX (pinned by a test):
# any value carrying it is signing material, whatever variable holds it.
MESH_PRIVATE_KEY_PREFIX = 'ed25519-private:v1:'
# Variables the serving code itself writes while starting (not operator
# configuration): a first start would otherwise look like configuration drift.
# A guard test pins this list to every os.environ write in the serving code.
PROCESS_MANAGED_ENV = frozenset({'AWS_REQUEST_CHECKSUM_CALCULATION'})
BASE_FIELDS = {'version', 'deployment_id', 'directory', 'directory_device', 'directory_inode', 'storage', 'builds'}
# Version 2 adds private backup custody and the named backend adapter.
BACKUP_FIELDS = {'backup_key_file', 'backup_key_sha256', 'backend_adapter'}
S3_STORAGE = {'endpoint', 'bucket', 'root', 'region', 'signature_mode', 'credential_id_sha256'}
# A SQLite deployment (#1434) binds both roles' own databases: Core's object
# file and Graph's separate document file, each with its deployment UUID. Only
# version 1 installations: offline backup/conversion adapters stay S3-only.
SQLITE_STORAGE = {'backend', 'root', 'core_path', 'core_deployment_id', 'graph_path', 'graph_deployment_id'}
_FACTORY_OWNERS = WeakSet()


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def closed_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise MaintenanceError('maintenance_document')
        result[key] = value
    return result


def private(fd, *, directory=False):
    value = os.fstat(fd)
    expected = 0o700 if directory else 0o600
    if value.st_uid != os.getuid() or stat.S_IMODE(value.st_mode) != expected:
        raise MaintenanceError('maintenance_private')
    if not (stat.S_ISDIR(value.st_mode) if directory else stat.S_ISREG(value.st_mode)):
        raise MaintenanceError('maintenance_private')
    return value


def read(fd):
    private(fd)
    data = os.pread(fd, 65537, 0)
    if len(data) > 65536:
        raise MaintenanceError('maintenance_document')
    try:
        return json.loads(data, object_pairs_hook=closed_pairs)
    except (ValueError, UnicodeError):
        raise MaintenanceError('maintenance_document') from None


def operation_id(value):
    try:
        if type(value) is not str or str(UUID(value)) != value:
            raise ValueError
    except ValueError:
        raise MaintenanceError('maintenance_input') from None


class Installation:
    def __init__(self, path):
        if any(parent.is_symlink() for parent in Path(path).absolute().parents):
            raise MaintenanceError('maintenance_private')
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            self.config = read(fd)
        finally:
            os.close(fd)
        c = self.config
        if type(c) is not dict or type(c.get('version')) is not int or c['version'] not in (1, 2):
            raise MaintenanceError('maintenance_config')
        if set(c) != (BASE_FIELDS | BACKUP_FIELDS if c['version'] == 2 else BASE_FIELDS):
            raise MaintenanceError('maintenance_config')
        if c['version'] == 2:
            key, adapter = c['backup_key_file'], c['backend_adapter']
            if (type(key) is not str or not key.startswith('/') or len(key.encode()) > 1024
                    or not hex64(c['backup_key_sha256']) or type(adapter) is not str
                    or not 1 <= len(adapter) <= 128 or not adapter.isascii() or not adapter.isprintable()):
                raise MaintenanceError('maintenance_config')
        if str(UUID(c['deployment_id'])) != c['deployment_id'] or set(c['builds']) != {'core', 'graph'}:
            raise MaintenanceError('maintenance_config')
        if type(c['storage']) is not dict or set(c['storage']) not in (S3_STORAGE, SQLITE_STORAGE):
            raise MaintenanceError('maintenance_config')
        if any(type(v) is not str or not v or len(v.encode()) > 1024 for v in c['storage'].values()):
            raise MaintenanceError('maintenance_config')
        shas = list(c['builds'].values())
        if set(c['storage']) == S3_STORAGE:
            shas.append(c['storage']['credential_id_sha256'])
        else:
            s = c['storage']
            try:
                ids = [str(UUID(s[k])) == s[k] for k in ('core_deployment_id', 'graph_deployment_id')]
            except ValueError:
                raise MaintenanceError('maintenance_config') from None
            if (not all(ids) or c['version'] != 1 or s['backend'] != 'sqlite' or s['core_path'] == s['graph_path']
                    or s['core_deployment_id'] == s['graph_deployment_id']
                    or not all(os.path.isabs(s[k]) and os.path.normpath(s[k]) == s[k] for k in ('core_path', 'graph_path'))):
                raise MaintenanceError('maintenance_config')
        for sha in shas:
            if type(sha) is not str or len(sha) != 64 or any(v not in '0123456789abcdef' for v in sha):
                raise MaintenanceError('maintenance_config')
        self.binding = digest(encoded(c))
        self.version = c['version']
        self.path = Path(c['directory'])
        if any(parent.is_symlink() for parent in self.path.absolute().parents):
            raise MaintenanceError('maintenance_private')
        self.fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            value = private(self.fd, directory=True)
        except BaseException:
            self.close()
            raise
        if (value.st_dev, value.st_ino) != (c['directory_device'], c['directory_inode']):
            self.close()
            raise MaintenanceError('maintenance_binding')

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def file(self, name):
        if self.fd is None:
            raise MaintenanceError('maintenance_closed')
        fd = os.open(name, os.O_RDWR | os.O_NOFOLLOW, dir_fd=self.fd)
        try:
            private(fd)
            current = os.stat(self.path, follow_symlinks=False)
            if (current.st_dev, current.st_ino) != (self.config['directory_device'], self.config['directory_inode']):
                raise MaintenanceError('maintenance_binding')
        except BaseException:
            os.close(fd)
            raise
        return fd

    def document(self, name):
        fd = self.file(name)
        try:
            value = read(fd)
        finally:
            os.close(fd)
        if type(value) is not dict or value.get('binding') != self.binding:
            raise MaintenanceError('maintenance_binding')
        expected = {'status', 'preparation_id', 'binding'} if name == 'state.json' else {'role', 'owner', 'status', 'binding'}
        if name != 'state.json' and self.version == 2:
            expected = expected | {'configuration'}
        if set(value) != expected:
            raise MaintenanceError('maintenance_document')
        if 'configuration' in value:
            capture = value['configuration']
            if (capture is None) != (value['status'] != 'clean') or (capture is not None and (type(capture) is not dict
                    or set(capture) != {'plaintext_sha256', 'ciphertext_sha256'} or not all(map(hex64, capture.values())))):
                raise MaintenanceError('maintenance_private_source')
        if name == 'state.json':
            if value['status'] not in ('serving', 'maintenance') or (value['status'] == 'serving' and value['preparation_id'] is not None):
                raise MaintenanceError('maintenance_document')
        elif value['role'] not in ('core', 'graph') or value['status'] not in ('unused', 'active', 'clean'):
            raise MaintenanceError('maintenance_document')
        identifier = value.get('preparation_id') if name == 'state.json' else value['owner']
        if identifier is not None and (type(identifier) is not str or str(UUID(identifier)) != identifier):
            raise MaintenanceError('maintenance_document')
        if name != 'state.json' and (value['role']+'.json' != name or ((value['owner'] is None) != (value['status'] == 'unused'))):
            raise MaintenanceError('maintenance_document')
        return value

    def write(self, name, value):
        self._replace(name, value, durable=True)

    def write_work(self, value):
        # Live counters are visible atomically to both roles. Their crash
        # boundary is the durable active/clean role receipt, not a disk flush
        # for every reader. Controller state never uses this path.
        self._replace('work.json', value, durable=False)

    def _replace(self, name, value, *, durable):
        if self.fd is None:
            raise MaintenanceError('maintenance_closed')
        temporary = str(uuid4())+'.tmp'
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=self.fd)
        try:
            data = encoded(dict(value, binding=self.binding))
            with os.fdopen(fd, 'wb', closefd=False) as stream:
                stream.write(data)
                stream.flush()
                if durable:
                    os.fsync(fd)
                    if hasattr(fcntl, 'F_FULLFSYNC'):
                        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
            os.rename(temporary, name, src_dir_fd=self.fd, dst_dir_fd=self.fd)
            if durable:
                os.fsync(self.fd)
        finally:
            os.close(fd)

    def initialize(self):
        if self.fd is None:
            raise MaintenanceError('maintenance_closed')
        # Private authorized installation only; serving factories never initialize.
        for name in ('deployment.lock', 'control.lock', 'core.lock', 'graph.lock'):
            fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW,
                         0o600, dir_fd=self.fd)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        for role in ('core', 'graph'):
            self.write(role+'.json', self.role_record(role, None, 'unused'))
        self.write('state.json', dict(status='serving', preparation_id=None))
        self.write('admission.json', dict(version=1, controllers={}, active={}))
        self.write('work.json', dict(version=1, controllers={}, active={}))

    def role_record(self, role, owner, status, configuration=None):
        record = dict(role=role, owner=owner, status=status)
        if self.version == 2:
            record['configuration'] = configuration
        return record

    def capture_name(self, role, owner):
        return f'{role}-{owner}.settings.enc'

    def capture_aad(self, role, owner):
        return encoded(dict(kind='owner-settings', binding=self.binding, role=role, owner=owner))

    def capture(self, role, owner, payload):
        """Encrypt the actual closing factory settings; the receipt keeps digests only."""
        key = load_key(self.config['backup_key_file'], self.config['backup_key_sha256'])
        plaintext = encoded(payload)
        blob = seal(key, plaintext, self.capture_aad(role, owner))
        from .migration_crypto import write_new
        if self.fd is None:
            raise MaintenanceError('maintenance_closed')
        write_new(self.fd, self.capture_name(role, owner), blob)
        return dict(plaintext_sha256=digest(plaintext), ciphertext_sha256=digest(blob))

    def mode(self):
        """The serving mode recorded by the last verified reopen; absent means legacy."""
        try:
            fd = self.file('mode.json')
        except FileNotFoundError:
            return None
        try:
            value = read(fd)
        finally:
            os.close(fd)
        if (type(value) is not dict or value.get('binding') != self.binding
                or set(value) not in ({'mode', 'preparation_id', 'installation_sha256', 'binding'},
                                     {'mode', 'preparation_id', 'installation_sha256', 'binding', 'build_update_sha256'})
                or value['mode'] not in ('legacy', 'native')
                or (value['mode'] == 'native') != hex64(value['installation_sha256'])
                or (value['mode'] == 'legacy' and value['installation_sha256'] is not None)):
            raise MaintenanceError('maintenance_document')
        operation_id(value['preparation_id'])
        if 'build_update_sha256' in value:
            # Native build-update records were written only by the retired
            # native_build_update command (#1731); never trust one unverified.
            raise MaintenanceError('maintenance_document')
        return value

    def builds(self):
        self.mode()
        return dict(self.config['builds'])

    def stopped_maintenance(self, preparation_id):
        """Refuse an unsafe native-update stop before closing serving durably.

        Both applications must already have stopped cleanly. Holding their
        deployment lease through the shutdown request prevents a restart race.
        """
        fd = self.file('deployment.lock')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if any(self.document(role + '.json')['status'] != 'clean' for role in ('core', 'graph')):
                raise MaintenanceError('maintenance_unclean')
            from .selective_maintenance import SelectiveMaintenance
            if SelectiveMaintenance(self).status()['unknown']:
                raise MaintenanceError('maintenance_unclean')
            return self.maintenance(preparation_id)
        except BlockingIOError:
            raise MaintenanceError('maintenance_pending') from None
        finally:
            os.close(fd)

    def maintenance(self, preparation_id):
        operation_id(preparation_id)
        lock = self.file('control.lock')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state = self.document('state.json')
            if state['status'] != 'serving' and state.get('preparation_id') != preparation_id:
                raise MaintenanceError('maintenance_conflict')
            if state['status'] == 'serving':
                try:
                    acquired = self.file('maintenance-acquired-'+preparation_id+'.json')
                except FileNotFoundError:
                    pass
                else:
                    os.close(acquired)
                    raise MaintenanceError('maintenance_conflict')
            self.write('state.json', dict(status='maintenance', preparation_id=preparation_id))
        finally:
            os.close(lock)
        return MaintenanceSession(self, preparation_id)


class MaintenanceSession:
    def __init__(self, installation, preparation_id):
        self.installation, self.preparation_id = installation, preparation_id
        self.fd = None
        self.owns_installation = False

    def acquire(self):
        if self.fd is not None:
            return
        fd = self.installation.file('deployment.lock')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state = self.installation.document('state.json')
            rows = [self.installation.document(role+'.json') for role in ('core', 'graph')]
            if state['status'] != 'maintenance' or state['preparation_id'] != self.preparation_id:
                raise MaintenanceError('maintenance_conflict')
            if any(row['role'] != role or row['status'] != 'clean' or not row['owner']
                   for role, row in zip(('core', 'graph'), rows)) or rows[0]['owner'] == rows[1]['owner']:
                raise MaintenanceError('maintenance_unclean')
            from .selective_maintenance import SelectiveMaintenance
            if SelectiveMaintenance(self.installation).status()['unknown']:
                raise MaintenanceError('maintenance_unclean')
            # No offline consumer may act before this durable acquisition
            # receipt. Its presence keeps selective recovery from abandoning a
            # conversion/history/native operation after an operator CLI crash.
            name = 'maintenance-acquired-'+self.preparation_id+'.json'
            receipt = dict(version=1, preparation_id=self.preparation_id, binding=self.installation.binding)
            try:
                acquired = self.installation.file(name)
            except FileNotFoundError:
                pass
            else:
                try:
                    if read(acquired) != receipt:
                        raise MaintenanceError('maintenance_document')
                finally:
                    os.close(acquired)
            # Retry of a replaced-but-unflushed receipt must obtain positive
            # durability before this lease can authorize the first effect.
            self.installation.write(name, receipt)
        except BlockingIOError:
            os.close(fd)
            raise MaintenanceError('maintenance_pending') from None
        except BaseException:
            os.close(fd)
            raise
        self.fd = fd

    def reopen(self, mode, installation_sha256=None):
        """Serving again after a verified decision; requires this exclusive lease."""
        if self.fd is None:
            raise MaintenanceError('maintenance_closed')
        if mode not in ('legacy', 'native') or (mode == 'native') != hex64(installation_sha256):
            raise MaintenanceError('maintenance_input')
        lock = self.installation.file('control.lock')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state = self.installation.document('state.json')
            rows = [self.installation.document(role+'.json') for role in ('core', 'graph')]
            if state['status'] != 'maintenance' or state['preparation_id'] != self.preparation_id:
                raise MaintenanceError('maintenance_conflict')
            if any(row['status'] == 'active' for row in rows):
                raise MaintenanceError('maintenance_unclean')
            # The mode record precedes serving: a crash in between stays in maintenance.
            previous = self.installation.mode()
            value = dict(mode=mode, preparation_id=self.preparation_id, installation_sha256=installation_sha256)
            if (previous and 'build_update_sha256' in previous and mode == 'native'
                    and previous['installation_sha256'] == installation_sha256):
                # Keep the update record's operation ID: it binds the exact
                # target builds, independently of this later maintenance action.
                value = dict(previous)
            self.installation.write('mode.json', value)
            self.installation.write('state.json', dict(status='serving', preparation_id=None))
        except BlockingIOError:
            raise MaintenanceError('maintenance_pending') from None
        finally:
            os.close(lock)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        if self.owns_installation:
            self.installation.close()


class ServingOwner:
    def __init__(self, installation, role, window, *, owns_installation=False, settings=None, private=None,
                 consumed=None, on_claim=None):
        self.installation, self.role, self.window = installation, role, window
        # `consumed` returns public facts about configuration the factory already
        # consumed (Core: Mesh identity fingerprint) and refuses when the current
        # configuration no longer matches them.
        self.settings, self.private, self.consumed = settings, private, consumed
        # Runs only after this owner successfully claimed the window (Core binds
        # its registered-bearer latch there), never for a refused contender.
        self.on_claim = on_claim
        self.owns_installation = owns_installation
        self.owner_id = str(uuid4())
        self.leases = []
        self.tasks = set()
        self.sealed = False
        self.unclean_owner = None
        self.snapshot = None
        self._root_lock = threading.RLock()
        self._root_claim = None
        self._root_gate = None
        self._root_factory = None
        self.startup_ticket = None
        self.startup_task = None

    def claim(self):
        with self._root_lock:
            if self._root_claim is not None:
                raise MaintenanceError('maintenance_conflict')
            return self._claim()

    def _claim(self):
        # A failed claim may be retried after explicit operator adjudication.
        # Re-read the durable role; never reuse the previous uncertain alias.
        self.unclean_owner = None
        control, claimed = None, False
        try:
            self.window.claim()
            claimed = True
            control = self.installation.file('control.lock')
            fcntl.flock(control, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state = self.installation.document('state.json')
            if state['status'] != 'serving':
                raise MaintenanceError('maintenance_closed')
            for name, mode in ((self.role+'.lock', fcntl.LOCK_EX), ('deployment.lock', fcntl.LOCK_SH)):
                fd = self.installation.file(name)
                self.leases.append(fd)
                fcntl.flock(fd, mode | fcntl.LOCK_NB)
            previous = self.installation.document(self.role+'.json')
            if previous['status'] == 'active':
                # Legacy serving may continue; inherited remote uncertainty never clears.
                self.unclean_owner = previous['owner']
                from .selective_maintenance import SelectiveMaintenance
                SelectiveMaintenance(self.installation)._inherit_owner_locked(self.role, previous['owner'])
            else:
                from .selective_maintenance import SelectiveMaintenance
                SelectiveMaintenance(self.installation)._load_locked(repair_work=True)
                if self.installation.version == 2:
                    # The configuration this serving window consumes at startup.
                    self.snapshot = (environment_snapshot(), self.private_snapshot(), self.consumed_snapshot())
                if self._root_factory is not None:
                    from .selective_maintenance import SelectiveMaintenance
                    self.startup_ticket = SelectiveMaintenance(self.installation)._start_owner_locked(self.role, self.owner_id)
                    try:
                        self.startup_task = asyncio.current_task()
                    except RuntimeError:
                        self.startup_task = None
                self.installation.write(self.role+'.json', self.installation.role_record(self.role, self.owner_id, 'active'))
            if self.on_claim is not None:
                self.on_claim()
            facts = tuple((fd, private(fd).st_dev, private(fd).st_ino) for fd in self.leases)
            self._root_claim = (os.getpid(), threading.get_ident(), object(), facts)
            self._root_gate = None
            self.sealed = False
        except BaseException:
            for fd in self.leases:
                os.close(fd)
            self.leases.clear()
            if claimed:
                self.window.release()
            if self.owns_installation:
                self.installation.close()
            raise
        finally:
            if control is not None:
                os.close(control)

    def release(self):
        with self._root_lock:
            if self._root_claim is not None and self._root_claim[:2] != (os.getpid(), threading.get_ident()):
                raise MaintenanceError('maintenance_binding')
            if self._root_gate is not None:
                self.sealed = True
                self._root_gate._release_ready()
            self._release()
            self._root_claim = None

    def _release(self):
        if self.startup_ticket is not None and not self.startup_ticket.closed:
            self.startup_ticket.gate.finish(self.startup_ticket)
        from .selective_maintenance import SelectiveMaintenance
        if self.unclean_owner is None:
            SelectiveMaintenance(self.installation).assert_settled(self.role, self.owner_id)
        previous = self.installation.document(self.role+'.json')
        if previous['owner'] != (self.unclean_owner or self.owner_id) or previous['status'] != 'active':
            raise MaintenanceError('maintenance_conflict')
        if self.unclean_owner is None:
            configuration = None
            if self.installation.version == 2:
                # Captured after drain/cleanup, immediately before the positive receipt;
                # any failure leaves this owner active (unclean), never certified.
                configuration = self.installation.capture(self.role, self.owner_id, self.capture_payload())
            self.installation.write(self.role+'.json', self.installation.role_record(
                self.role, self.owner_id, 'clean', configuration))
        for fd in self.leases:
            os.close(fd)
        self.leases.clear()
        self.window.release()
        if self.owns_installation:
            self.installation.close()

    def ready(self):
        """Only the real factory's final startup hook retires its startup work."""
        if self.startup_ticket is not None and not self.startup_ticket.closed:
            self.startup_ticket.gate.finish(self.startup_ticket)
        self.startup_task = None

    def private_snapshot(self):
        try:
            extra = self.private() if self.private is not None else {}
        except MaintenanceError:
            raise
        except Exception:
            raise MaintenanceError('maintenance_private_source') from None
        if type(extra) is not dict or any(type(k) is not str or (v is not None and type(v) is not str) for k, v in extra.items()):
            raise MaintenanceError('maintenance_private_source')
        return extra

    def consumed_snapshot(self):
        if self.consumed is None:
            return {}
        try:
            facts = self.consumed()
        except MaintenanceError:
            raise
        except Exception:
            raise MaintenanceError('maintenance_private_source') from None
        if type(facts) is not dict or any(type(k) is not str or (v is not None and type(v) is not str) for k, v in facts.items()):
            raise MaintenanceError('maintenance_private_source')
        return facts

    def capture_payload(self):
        if self.settings is None:
            raise MaintenanceError('maintenance_private_source')
        if self.snapshot is None:
            raise MaintenanceError('maintenance_private_source')
        # Configuration edited, removed or rotated during the window is not what
        # this process consumed: never certify it.
        (environment, mesh_sha256, aliases, mesh_key), started, consumed = self.snapshot
        current = self.private_snapshot()
        # A value absent at claim may be created by first startup (the embedded
        # bearer, which the factory itself verifies against what it registered);
        # any value present at claim must be unchanged at release.
        if (environment_snapshot() != self.snapshot[0] or set(current) != set(started)
                or any(value is not None and current[key] != value for key, value in started.items())
                or self.consumed_snapshot() != consumed):
            raise MaintenanceError('maintenance_configuration_changed')
        extra = current
        try:
            settings = self.settings.model_dump(mode='json')
        except Exception:
            raise MaintenanceError('maintenance_private_source') from None
        payload = dict(role=self.role, owner=self.owner_id, settings=settings, private=extra, environment=dict(environment),
                       mesh_private_key_sha256=mesh_sha256, mesh_key_aliases=list(aliases), consumed=consumed)
        # No Mesh signing material anywhere in the complete payload: the configured
        # key, or any key in the strict format (a previous key in Settings, rules...).
        serialized = encoded(payload)
        if (mesh_key and mesh_key.encode() in serialized) or MESH_PRIVATE_KEY_PREFIX.encode() in serialized:
            raise MaintenanceError('maintenance_mesh_custody')
        return payload

    async def drain(self):
        with self._root_lock:
            # Seal ingress first. Accepted HTTP and background orchestrators may
            # still need Root; AuthRuntime closes that gate after their drain.
            self.sealed = True
            tasks = tuple(self.tasks)
        await asyncio.gather(*(asyncio.shield(t) for t in tasks), return_exceptions=True)

    def ingress(self, app):
        async def guarded(scope, receive, send):
            if scope['type'] == 'lifespan':
                return await app(scope, receive, send)
            if self.sealed or self.installation.document('state.json')['status'] != 'serving':
                if scope['type'] != 'http':
                    raise MaintenanceError('maintenance_closed')
                await send(dict(type='http.response.start', status=503, headers=[]))
                return await send(dict(type='http.response.body', body=b'maintenance_closed'))
            task = asyncio.current_task()
            self.tasks.add(task)
            response_started = False
            async def observed_send(message):
                nonlocal response_started
                if message['type'] == 'http.response.start':
                    response_started = True
                await send(message)
            try:
                return await app(scope, receive, observed_send)
            except MaintenanceError:
                if response_started or scope['type'] != 'http':
                    raise
                await send(dict(type='http.response.start', status=503,
                                headers=[(b'content-type', b'text/plain')]))
                return await send(dict(type='http.response.body', body=b'maintenance_paused'))
            finally:
                self.tasks.discard(task)
        return guarded


def environment_snapshot():
    """Effective .env/process configuration with Mesh signing material removed.

    PROJECT_MESH §1: the private key never enters storage. Every variable whose
    value carries it (aliases, interpolation) is excluded; only names remain.
    """
    from .config import merged_environment
    try:
        environment = dict(merged_environment('.env'))
    except Exception:
        raise MaintenanceError('maintenance_private_source') from None
    if any(type(k) is not str or type(v) is not str for k, v in environment.items()):
        raise MaintenanceError('maintenance_private_source')
    for name in PROCESS_MANAGED_ENV:
        environment.pop(name, None)
    mesh_key = environment.pop(MESH_PRIVATE_KEY_ENV, '')
    aliases = tuple(sorted(k for k, v in environment.items()
                           if MESH_PRIVATE_KEY_PREFIX in v or (mesh_key and mesh_key in v)))
    for name in aliases:
        environment.pop(name)
    return (tuple(sorted(environment.items())), digest(mesh_key.encode()) if mesh_key else None, aliases, mesh_key)


def storage_matches(storage, settings, role):
    """Whether `role`'s settings are the installation's bound storage.

    S3 keeps exact equality of the shared bucket binding. A SQLite binding is
    compared per role: each service sees only its own database settings, and a
    role on another backend (mixed deployment) never matches.
    """
    if set(storage) != SQLITE_STORAGE:
        return getattr(settings, 'storage_backend', 's3') == 's3' and storage == storage_binding(settings)
    if role == 'core':
        backend, path, deployment = (getattr(settings, name, None) for name in (
            'storage_backend', 'sqlite_path', 'sqlite_deployment_id'))
    elif role == 'graph':
        backend, path, deployment = (getattr(settings, name, None) for name in (
            'graph_storage_backend', 'graph_sqlite_path', 'graph_sqlite_deployment_id'))
        # Graph locates Core's authority through Core's backend selection (LS3).
        if getattr(settings, 'storage_backend', None) != 'sqlite':
            return False
    else:
        return False
    if backend != 'sqlite' or type(path) is not str or not os.path.isabs(path):
        return False
    return (os.path.normpath(path), deployment) == (storage[role+'_path'], storage[role+'_deployment_id'])


def storage_binding(settings):
    return dict(endpoint=settings.s3_endpoint_url, bucket=settings.s3_bucket_name,
        root=settings.hivemind_tokens_s3_key if hasattr(settings, 'hivemind_tokens_s3_key') else '_system/tokens.json',
        region=settings.s3_region_name, signature_mode=getattr(settings, 's3_signature_mode', os.getenv('S3_SIGNATURE_MODE', 'dual')),
        credential_id_sha256=digest(settings.s3_access_key_id.encode()))


def build_binding(*paths):
    from . import migration_crypto, owned_calls, selective_maintenance, space_archive
    return digest(b''.join(Path(path).read_bytes() for path in
        (*paths, __file__, owned_calls.__file__, migration_crypto.__file__, selective_maintenance.__file__, space_archive.__file__)))


def factory_owner(window, role, settings, *paths, private=None, consumed=None, on_claim=None):
    path = os.getenv(CONFIG_ENV)
    if not path:
        return None
    native = any(getattr(settings, key, None) for key in ('auth_runtime_install_file',
            'hivemind_auth_core_url', 'hivemind_auth_deployment_id', 'hivemind_auth_transport_token'))
    installation = Installation(path)
    try:
        # Native factories serve only after a verified native reopen bound to the
        # exact runtime installation; legacy factories never serve a native mode.
        mode = installation.mode()
        if native != (mode is not None and mode['mode'] == 'native'):
            raise MaintenanceError('maintenance_native_unqualified')
        if native and getattr(settings, 'auth_runtime_install_file', None):
            with open(settings.auth_runtime_install_file, 'rb') as stream:
                if digest(stream.read(65537)) != mode['installation_sha256']:
                    raise MaintenanceError('maintenance_native_unqualified')
        if not storage_matches(installation.config['storage'], settings, role) or installation.builds()[role] != build_binding(*paths):
            raise MaintenanceError('maintenance_binding')
        owner = ServingOwner(installation, role, window, owns_installation=True, settings=settings, private=private,
                             consumed=consumed, on_claim=on_claim)
        owner._root_factory = (path, tuple(paths), mode['installation_sha256'] if native else None)
        _FACTORY_OWNERS.add(owner)
        return owner
    except BaseException:
        installation.close()
        raise
