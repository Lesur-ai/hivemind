"""Bounded ordinary personal snapshots using the existing BackupService and store MID copies."""
from hivemind_inference.selective_maintenance import spawn_owned
from hivemind_authority.loader import offload_read
from hivemind_inference.space_archive import ArchiveError, require
import asyncio
from hashlib import sha256
import json
import logging

from .backup_ids import parse_backup_id
from .backup_incarnation import matches_metadata
from .control_errors import ControlError

logger = logging.getLogger(__name__)

LIMIT = 1024 * 1024
MAX_BACKUP_BYTES = 32 * LIMIT
MAX_BACKUP_OBJECTS = 512
MAX_PERSONAL_BACKUPS = 32
MAX_BACKUP_INVENTORY = 32768
REPLACES = '_rotation_replaces'
RETIRED_BY = '_rotation_retired_by'


class PersonalBackupCapacity(ControlError):
    """Retained snapshots require operator retention before another creation."""


def browser_personal_space(runtime, info, space_id, *, action='read'):
    """Resolve only a current browser owner's personal backup authority."""
    from .auth_policy import store_browser_identity, store_user_actions
    require(runtime is not None and runtime.state == 'ready' and runtime.native_route_ready,
            'backup_profile_unavailable')
    try:
        q = runtime.authority_reader()
    except Exception:
        raise ArchiveError('access_denied') from None
    try:
        identity = store_browser_identity(q, info, runtime.clock())
    except Exception:
        raise ArchiveError('backup_authority_refused') from None
    require(identity.tenant_id is not None, 'backup_authority_refused')
    scoped = q.scoped(identity.tenant_id)
    row = scoped.get('spaces', (space_id,))
    if row is None or row['kind'] != 'personal':
        return None
    require(row['owner_user_id'] == identity.principal_id and row['status'] == 'active'
            and row['retired_at'] is None and not row['mesh_bound'] and not row['mesh_transition_id']
            and {'read', action} <= store_user_actions(scoped, identity.principal_id, space_id),
            'backup_authority_refused')
    return row


def _matches_owner(meta, space, current=None):
    return (matches_metadata(meta, space, current)
            and meta.get('owner_user_id') == space['owner_user_id']
            and (current is None or current.get('owner_user_id') == space['owner_user_id']))


def _prove_browser_owner(runtime, info, expected, *, action='read'):
    current = browser_personal_space(runtime, info, expected['space_id'], action=action)
    incarnation = ('space_id', 'tenant_id', 'owner_user_id', 'created_at', 'status_changed_at')
    require(current is not None and all(current[key] == expected[key] for key in incarnation),
            'backup_authority_refused')


def _backup_payload_digest(prefix, hashes):
    manifest = sorted((key.removeprefix(prefix), digest.hex()) for key, digest in hashes.items())
    return sha256(json.dumps(manifest, separators=(',', ':')).encode()).hexdigest()


class PersonalBackupStorage:
    """Only the source personal prefix and new matching backup copies are writable."""
    def __init__(self, runtime, identity, space, description, *, owner=None, info=None):
        self.runtime, self.identity, self.space = runtime, identity, space
        self.description = description
        self.total = 0
        self.sources = None
        self.store_mid = None
        self.owner, self.info = owner, info
        self.selected = identity.agent_id if owner is None else ''
        self.catalog = PersonalBackupReadStorage(runtime, info, owner) if owner is not None else None
        self.replaces = self.youngest = None
        self.copied = {}

    def authority(self):
        if self.owner is not None:
            _prove_browser_owner(self.runtime, self.info, self.owner, action='write')
            return
        if getattr(self.runtime, 'authority', None) is None:
            raise ControlError('control_authority')
        reader = self.runtime.authority_reader()
        self.runtime.mid._store_authorize(self.identity, self.space, self.identity.agent_id)
        actual = self.runtime.short_receipts._authorize(self.identity, self.space, 'write')
        scoped = reader.scoped(actual.tenant_id)
        agent = scoped.get('agents', (actual.principal_id,))
        space = scoped.get('spaces', (self.space,))
        if (agent is None or agent['kind'] != 'owned' or agent['owner_user_id'] is None
                or space is None or space['kind'] != 'personal'
                or space['owner_user_id'] != agent['owner_user_id']):
            raise ControlError('control_authority')

    async def exists(self, key):
        self.authority()
        if key != self.space+'/_meta.json':
            raise ControlError('control_input')
        body = await self.runtime.storage.read_exact_bytes(key, max_bytes=LIMIT)
        if self.owner is not None:
            require(body is not None and _matches_owner(json.loads(body), self.owner), 'backup_status_unverifiable')
        return body is not None

    async def list_objects(self, prefix):
        self.authority()
        if prefix == self.space+'/':
            # BackupService holds the per-space public-backup lock here, before
            # the first copy. The managed create-only profile retains its cap.
            if self.catalog is None:
                root = '_backups/'+self.space+'/'
                retained = await self.runtime.storage.list_exact_objects(root, max_objects=MAX_BACKUP_INVENTORY)
                if len({row.key[len(root):].split('/', 1)[0] for row in retained}) >= MAX_PERSONAL_BACKUPS:
                    raise PersonalBackupCapacity('control_capacity')
            else:
                await self.prepare_rotation()
            rows = await self.runtime.storage.list_exact_objects(prefix, max_objects=MAX_BACKUP_OBJECTS)
            if sum(row.size for row in rows) > MAX_BACKUP_BYTES or any(row.size > LIMIT for row in rows):
                raise ControlError('control_capacity')
            self.sources = {row.key for row in rows}
            if self.space+'/_meta.json' not in self.sources:
                raise ControlError('control_recovery_required')
            # The ordinary service copies in inventory order. A native backup
            # becomes discoverable only once all earlier copies have settled.
            return [dict(Key=r.key, Size=r.size) for r in sorted(rows,
                key=lambda r:(r.key == self.space+'/_meta.json', r.key))]
        if prefix.startswith('_backups/'+self.space+'/'):
            rows = await self.runtime.storage.list_exact_objects(prefix, max_objects=MAX_BACKUP_OBJECTS)
            return [dict(Key=r.key, Size=r.size) for r in rows]
        raise ControlError('control_input')

    async def copy_object(self, source, target):
        self.authority()
        if self.sources is None or source not in self.sources:
            raise ControlError('control_input')
        content = await self.runtime.storage.read_exact_bytes(source, max_bytes=LIMIT)
        if content is None:
            raise ControlError('control_recovery_required')
        source_content = content
        if source == self.space+'/_meta.json':
            self.runtime.mid.safe_metadata(content.decode('utf8'), self.space)
            if self.owner is not None:
                value = json.loads(content)
                require(_matches_owner(value, self.owner), 'backup_authority_refused')
                if self.replaces is not None:
                    value[REPLACES] = await self.verify_new(target, value)
                if self.description or self.replaces is not None or REPLACES in value or RETIRED_BY in value:
                    value.pop(RETIRED_BY, None)
                    if self.replaces is None:
                        value.pop(REPLACES, None)
                    if self.description:
                        value['backup_description'] = self.description
                    content = json.dumps(value, ensure_ascii=False, indent=2).encode()
            elif self.description:
                value = json.loads(content)
                value['backup_description'] = self.description
                content = json.dumps(value, ensure_ascii=False, indent=2).encode()
        self.total += len(content)
        if self.total > MAX_BACKUP_BYTES:
            raise ControlError('control_capacity')
        relative = source[len(self.space)+1:]
        if not target.endswith('/'+relative):
            raise ControlError('control_input')
        if self.store_mid is None:
            from .auth_mid import MidStorage
            self.store_mid = MidStorage(self.runtime.mid, self.identity, self.space, self.selected)
        await self.store_mid.copy_create_once(source, target, source_content, content,
                                             copy_proof=self.authority if self.owner is not None else None)
        if self.replaces is not None and source != self.space+'/_meta.json':
            self.copied[target] = sha256(content).digest()

    async def verify_new(self, marker, metadata):
        """Verify every payload before publishing the replacement's final marker."""
        prefix = marker.removesuffix('_meta.json')
        require(self.catalog.ordinary_prefix(prefix) and prefix[len(self.catalog.root):-1] > self.youngest,
                'backup_rotation_unverified')
        current = await self.catalog.current()
        require(self.catalog.same_incarnation(metadata, current), 'backup_rotation_unverified')
        rows = await self.runtime.storage.list_exact_objects(prefix, max_objects=MAX_BACKUP_OBJECTS)
        require({row.key for row in rows} == self.copied.keys(), 'backup_rotation_unverified')
        for key, expected in self.copied.items():
            content = await self.runtime.storage.read_exact_bytes(key, max_bytes=LIMIT)
            require(content is not None and sha256(content).digest() == expected, 'backup_rotation_unverified')
        return dict(oldest=self.replaces, sha256=_backup_payload_digest(prefix, self.copied))

    async def prepare_rotation(self):
        current, groups, points = await self.catalog.points()
        if len(groups) - len(points) >= MAX_PERSONAL_BACKUPS:
            raise PersonalBackupCapacity('control_capacity')
        if len(points) > MAX_PERSONAL_BACKUPS:
            # The new point's marker is published only after verification. Its
            # predecessor names the same oldest point after an interrupted run.
            require(len(points) == MAX_PERSONAL_BACKUPS + 1, 'backup_rotation_pending')
            await self.retire_oldest(current, points, min(points), max(points))
            points.pop(min(points))
        require(all(RETIRED_BY not in meta for meta, _ in points.values()), 'backup_rotation_pending')
        if len(points) == MAX_PERSONAL_BACKUPS:
            self.replaces, self.youngest = min(points), max(points)
            require(self.catalog.same_incarnation(points[self.replaces][0], current), 'backup_rotation_unverified')

    async def finalize_rotation(self, result):
        if self.replaces is None:
            return
        try:
            current, _, points = await self.catalog.points()
            newest = result['backup_id'].split('/', 1)[1]
            require(len(points) == MAX_PERSONAL_BACKUPS + 1 and min(points) == self.replaces and max(points) == newest,
                    'backup_rotation_unverified')
            await self.retire_oldest(current, points, self.replaces, newest)
        except Exception as error:
            # The replacement is already verified and published. Retirement
            # keeps its own audit and recovery rules if an effect is uncertain.
            result['rotation_pending'] = True
            logger.warning('Personal backup created with retirement pending (%s)', type(error).__name__)

    async def retire_oldest(self, current, points, oldest, newest):
        old, files = points[oldest]
        new, _ = points[newest]
        seal = new.get(REPLACES)
        require(self.catalog.same_incarnation(old, current) and self.catalog.same_incarnation(new, current)
                and type(seal) is dict and seal.get('oldest') == oldest and RETIRED_BY not in new
                and (RETIRED_BY not in old or old[RETIRED_BY] == newest), 'backup_rotation_unverified')
        require(getattr(self.runtime, 'storage_delete_qualified', False), 'backup_rotation_pending')
        successor = self.catalog.root + newest + '/'
        verified = await self.catalog.list_and_get(successor)
        expected_marker = successor + '_meta.json'
        require(any(row['key'] == expected_marker and json.loads(row['content']) == new for row in verified),
                'backup_rotation_unverified')
        prefix = self.catalog.root + oldest + '/'
        marker = prefix + '_meta.json'
        raw = self.runtime.storage
        effect = self.runtime.mid.retire_backup_object
        observed = await raw.read_exact_observation(marker, max_bytes=LIMIT)
        require(observed is not None and json.loads(observed.content) == old, 'backup_rotation_unverified')
        if RETIRED_BY not in old:
            marked = old | {RETIRED_BY: newest}
            content = json.dumps(marked, ensure_ascii=False, separators=(',', ':')).encode()
            await effect(self.identity, self.space, prefix, marker, observed, proof=self.authority, replacement=content)
            observed = await raw.read_exact_observation(marker, max_bytes=LIMIT)
            require(observed is not None and observed.content == content, 'backup_rotation_unverified')
        for key in sorted(row.key for row in files if row.key != marker):
            prior = await raw.read_exact_observation(key, max_bytes=LIMIT)
            require(prior is not None, 'backup_rotation_pending')
            await effect(self.identity, self.space, prefix, key, prior, proof=self.authority)
        remaining = await raw.list_exact_objects(prefix, max_objects=MAX_BACKUP_OBJECTS)
        require([row.key for row in remaining] == [marker], 'backup_rotation_pending')
        await effect(self.identity, self.space, prefix, marker, observed, proof=self.authority)


async def create_personal_backup(runtime, info, space, description, *, owner=None):
    if (getattr(runtime, 'authority', None) is None or type(description) is not str or len(description) > 500
            or not (runtime.state == 'ready' and runtime.native_route_ready)):
        raise ControlError('control_input')
    from .auth_policy import RequestIdentity
    from .auth_session_ticket import SessionIdentity
    try:
        identity = (SessionIdentity.of(info, 'write') if owner is not None else
                    RequestIdentity(*(info.get(k) for k in RequestIdentity.__dataclass_fields__)))
    except (AttributeError, TypeError, ValueError):
        raise ControlError('control_authority') from None
    storage = PersonalBackupStorage(runtime, identity, space, description, owner=owner, info=dict(info))
    storage.authority()
    from .backup import get_backup_service
    task = spawn_owned(get_backup_service().create(space, storage=storage,
        **({'finalize': storage.finalize_rotation} if owner is not None else {})), scope=space, kind='mutation')
    runtime.mid.tasks.add(task)
    def finished(owned):
        runtime.mid.tasks.discard(owned)
        if not owned.cancelled():
            owned.exception()
    task.add_done_callback(finished)
    try:
        result = await asyncio.shield(task)
        if owner is not None:
            await offload_read(runtime.authority, storage.authority)
            if result.get('status') == 'created':
                result['coverage'] = 'SHORT/MID'
        return result
    except PersonalBackupCapacity:
        return dict(status='error', error='personal_backup_capacity',
            message='Personal backup capacity reached; ask an operator to apply retention before creating another snapshot.')


class PersonalBackupReadStorage:
    """A bounded view of the active owner's ordinary points."""

    def __init__(self, runtime, info, space):
        self.runtime, self.info, self.space = runtime, dict(info), space
        self.sid = space['space_id']
        self.root = f'_backups/{self.sid}/'

    def prove(self):
        _prove_browser_owner(self.runtime, self.info, self.space)

    def ordinary_stamp(self, stamp):
        return len(stamp) == 19 and not parse_backup_id(f'{self.sid}/{stamp}')[2]

    def ordinary_prefix(self, prefix):
        return (prefix.startswith(self.root) and prefix.endswith('/')
                and self.ordinary_stamp(prefix[len(self.root):-1]))

    async def get_json(self, key):
        require(key == f'{self.sid}/_meta.json' or
                key.endswith('/_meta.json') and self.ordinary_prefix(key[:-len('_meta.json')]),
                'backup_status_unverifiable')
        await offload_read(self.runtime.authority, self.prove)
        body = await self.runtime.storage.read_exact_bytes(key, max_bytes=LIMIT)
        return json.loads(body) if body is not None else None

    async def current(self):
        meta = await self.get_json(f'{self.sid}/_meta.json')
        require(_matches_owner(meta, self.space), 'backup_status_unverifiable')
        return meta

    def same_incarnation(self, meta, current):
        incarnation = current.get('catalog_incarnation')
        return (type(incarnation) is str and bool(incarnation) and
                _matches_owner(meta, self.space, current) and meta.get('catalog_incarnation') == incarnation)

    async def points(self):
        current = await self.current()
        inventory = await self.runtime.storage.list_exact_objects(self.root, max_objects=MAX_BACKUP_INVENTORY)
        groups = {}
        for obj in inventory:
            require(obj.key.startswith(self.root), 'backup_status_unverifiable')
            stamp, separator, relative = obj.key[len(self.root):].partition('/')
            require(separator and relative, 'backup_status_unverifiable')
            if self.ordinary_stamp(stamp):
                groups.setdefault(stamp, []).append(obj)
        # Count incomplete and foreign ordinary points independently of the
        # rolling window. A single verified replacement may be in flight.
        require(len(groups) <= 2 * MAX_PERSONAL_BACKUPS + 1, 'backup_archive_capacity')
        points = {}
        for stamp, files in groups.items():
            marker = self.root + stamp + '/_meta.json'
            if not any(file.key == marker for file in files):
                continue
            meta = await self.get_json(marker)
            if _matches_owner(meta, self.space, current):
                require(len(files) <= MAX_BACKUP_OBJECTS and all(file.size <= LIMIT for file in files)
                        and (RETIRED_BY in meta or sum(file.size for file in files) <= MAX_BACKUP_BYTES),
                        'backup_archive_capacity')
                points[stamp] = (meta, files)
        return current, groups, points

    async def inventory(self, prefix):
        """#2537: the eligibility and bounds of ``list_and_get``, reading no payload."""
        require(self.ordinary_prefix(prefix), 'backup_status_unverifiable')
        current = await self.current()
        marker = prefix + '_meta.json'
        meta = await self.get_json(marker)
        if not _matches_owner(meta, self.space, current) or RETIRED_BY in meta:
            return []
        rows = await self.runtime.storage.list_exact_objects(prefix, max_objects=MAX_BACKUP_OBJECTS)
        require(any(row.key == marker for row in rows) and sum(row.size for row in rows) <= MAX_BACKUP_BYTES,
                'backup_archive_capacity')
        for row in rows:
            require(row.key.startswith(prefix) and self.runtime.mid.backup_key_space(row.key) == self.sid,
                    'backup_status_unverifiable')
        return [dict(key=row.key, size=row.size) for row in rows]

    async def list_and_get(self, prefix, *, exclude_keep=False):
        require(self.ordinary_prefix(prefix), 'backup_status_unverifiable')
        current = await self.current()
        marker = prefix + '_meta.json'
        meta = await self.get_json(marker)
        if not _matches_owner(meta, self.space, current) or RETIRED_BY in meta:
            return []
        rows = await self.runtime.storage.list_exact_objects(prefix, max_objects=MAX_BACKUP_OBJECTS)
        require(any(row.key == marker for row in rows) and sum(row.size for row in rows) <= MAX_BACKUP_BYTES,
                'backup_archive_capacity')
        files, used = [], 0
        for row in rows:
            require(row.key.startswith(prefix) and self.runtime.mid.backup_key_space(row.key) == self.sid,
                    'backup_status_unverifiable')
            await offload_read(self.runtime.authority, self.prove)
            body = await self.runtime.storage.read_exact_bytes(row.key, max_bytes=LIMIT)
            require(body is not None, 'backup_status_unverifiable')
            used += len(body)
            require(used <= MAX_BACKUP_BYTES, 'backup_archive_capacity')
            if row.key == marker:
                require(json.loads(body) == meta, 'backup_status_unverifiable')
            files.append(dict(key=row.key, size=len(body), content=body))
        # A retirement marker always precedes deletion. An overlapping reader
        # must never return the subset left by a partially finished retirement.
        require(await self.get_json(marker) == meta, 'backup_status_unverifiable')
        if REPLACES in meta:
            seal = meta[REPLACES]
            hashes = {row['key']: sha256(row['content']).digest() for row in files if row['key'] != marker}
            require(type(seal) is dict and seal.get('sha256') == _backup_payload_digest(prefix, hashes),
                    'backup_rotation_unverified')
        return files


async def list_personal_backups(runtime, info, space):
    storage = PersonalBackupReadStorage(runtime, info, space)
    _, _, points = await storage.points()
    rows = []
    for stamp, (meta, files) in sorted(points.items(), reverse=True):
        if RETIRED_BY in meta:
            continue
        used = sum(file.size for file in files)
        rows.append(dict(backup_id=storage.sid + '/' + stamp, space_id=storage.sid, timestamp=stamp, state='legacy',
                         coverage='SHORT/MID', kind='personal', files_count=len(files), total_size=used,
                         description=meta.get('backup_description', ''),
                         browser_actions=dict(download=True, restore=False, delete=False)))
    await offload_read(runtime.authority, storage.prove)
    return dict(status='ok', backups=rows, total=len(rows))


async def download_personal_backup(runtime, info, space, backup_id):
    from .backup import get_backup_service
    from .complete_backup import TRANSFER
    sid, stamp, error = parse_backup_id(backup_id)
    require(not error and sid == space['space_id'] and len(stamp) == 19, 'backup_authority_refused')
    storage = PersonalBackupReadStorage(runtime, info, space)
    result = await get_backup_service().download(backup_id, storage=storage, space=space)
    await offload_read(runtime.authority, storage.prove)
    if (transfer := TRANSFER.get()) is not None:
        transfer['prove'] = storage.prove
    return result
