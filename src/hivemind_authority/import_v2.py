"""Strict, secret-safe 1.6 token source parsing for the authority importer."""
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import asyncio
import json
import re
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from hivemind_identity.email import EmailPolicy, normalize_email
from hivemind_identity.values import IdentityValidationError

from .protocol import Audit, AuthorityStore, canonical_utc, normalize_instant


class ImportError(ValueError):
    """Stable operator-facing refusal; never includes source values."""


@dataclass(frozen=True, repr=False)
class LegacyToken:
    secret_hash: str = field(repr=False)
    name: str
    email: str
    permissions: tuple[str, ...]
    space_ids: tuple[str, ...]
    not_after: str | None
    revoked: bool


_HASH = re.compile(r'sha256:[0-9a-f]{64}\Z')
_SPACE = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z')
_FIELDS = {'hash', 'name', 'email', 'permissions', 'space_ids', 'created_at',
           'expires_at', 'last_used_at', 'revoked'}
_PERMISSIONS = {'read', 'write', 'manage', 'admin'}


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ImportError('import_source')
        result[key] = value
    return result


def _timestamp(value):
    if value is None or value == '':
        return None
    if type(value) is not str or not value:
        raise ImportError('import_source')
    try:
        date = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return date.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    except (ValueError, OverflowError):
        raise ImportError('import_source') from None


def parse_source(data: bytes) -> tuple[LegacyToken, ...]:
    """Decode only the v2 format. Reject ambiguity before any mutation.

    An invalid expiry is refused rather than treated as unlimited. The legacy
    registry treats it as expired; an operator must repair the source explicitly.
    """
    if type(data) is not bytes or len(data) > 32 * 1024 * 1024:
        raise ImportError('import_source')
    try:
        root = json.loads(data.decode('utf-8'), object_pairs_hook=_pairs)
    except (UnicodeError, ValueError, RecursionError):
        raise ImportError('import_source') from None
    if (type(root) is not dict or set(root) != {'version', 'tokens'}
            or type(root['version']) is not int or root['version'] != 2
            or type(root['tokens']) is not list):
        raise ImportError('import_source')
    result, seen = [], set()
    for row in root['tokens']:
        if (type(row) is not dict or not {'hash', 'permissions', 'space_ids'} <= row.keys()
                or not row.keys() <= _FIELDS):
            raise ImportError('import_source')
        digest, permissions, spaces = row['hash'], row['permissions'], row['space_ids']
        if (type(digest) is not str or not _HASH.fullmatch(digest) or digest in seen
                or type(permissions) is not list or any(type(p) is not str or p not in _PERMISSIONS for p in permissions)
                or len(set(permissions)) != len(permissions)
                or type(spaces) is not list or any(type(s) is not str or not _SPACE.fullmatch(s) for s in spaces)
                or len(set(spaces)) != len(spaces) or ('admin' in permissions and spaces)
                or type(row.get('revoked', False)) is not bool):
            raise ImportError('import_source')
        for key in ('name', 'email', 'created_at'):
            value = row.get(key, '')
            if type(value) is not str or len(value) > 4096:
                raise ImportError('import_source')
            try:
                value.encode('utf-8')
            except UnicodeError:
                raise ImportError('import_source') from None
        last_used = row.get('last_used_at')
        if last_used is not None and type(last_used) is not str:
            raise ImportError('import_source')
        seen.add(digest)
        result.append(LegacyToken(digest, row.get('name', ''), row.get('email', ''),
                                  tuple(permissions), tuple(spaces), _timestamp(row.get('expires_at')),
                                  row.get('revoked', False)))
    return tuple(result)


@dataclass(frozen=True, repr=False)
class ImportPlan:
    source_sha256: str
    review_sha256: str
    deployment_id: str
    tenant_id: str
    imported_at: str
    rows: dict[str, list[dict]] = field(repr=False)
    report: dict


def _review_digest(source_sha256, deployment_id, tenant_id, imported_at, rows, report):
    content = dict(source_sha256=source_sha256, deployment_id=deployment_id, tenant_id=tenant_id,
                   imported_at=imported_at, rows=rows, report={k: v for k, v in report.items() if k != 'review_sha256'})
    try:
        return sha256(json.dumps(content, sort_keys=True, separators=(',', ':'),
                                 ensure_ascii=False, allow_nan=False).encode('utf-8')).hexdigest()
    except (ValueError, TypeError, UnicodeError):
        raise ImportError('import_review_mismatch') from None


def prepare(data: bytes, *, deployment_id: str, tenant_id: str,
            spaces: tuple[str, ...], now: str, internal_secret: str | None = None,
            auth_mode: str = 'on', instance_id: str | None = None, mesh_spaces: tuple[str, ...] = (),
            space_created_at: dict[str, str] | None = None, orphan_spaces: tuple[str, ...] = ()) -> ImportPlan:
    """Produce a dry-run report and rows without touching the store or source."""
    try:
        namespace = UUID(deployment_id)
        if str(namespace) != deployment_id or str(UUID(tenant_id)) != tenant_id:
            raise ValueError
        from hivemind_identity.values import canonical_uuid
        instance_id = str(uuid4()) if instance_id is None else canonical_uuid(instance_id)
        if instance_id == deployment_id:
            raise ValueError
        if not canonical_utc(now) or type(now) is not str or auth_mode not in ('on', 'off'):
            raise ValueError
        if (type(spaces) is not tuple or len(set(spaces)) != len(spaces)
                or any(type(s) is not str or not _SPACE.fullmatch(s) for s in spaces)):
            raise ValueError
        if type(mesh_spaces) is not tuple or len(set(mesh_spaces)) != len(mesh_spaces) or not set(mesh_spaces) <= set(spaces):
            raise ValueError
        if (type(orphan_spaces) is not tuple or tuple(sorted(set(orphan_spaces))) != orphan_spaces
                or any(type(s) is not str or not _SPACE.fullmatch(s) for s in orphan_spaces)
                or set(orphan_spaces) & set(spaces)):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ImportError('import_input') from None
    try:
        space_created_at = dict.fromkeys(spaces, now) if space_created_at is None else space_created_at
        if type(space_created_at) is not dict or set(space_created_at) != set(spaces):
            raise ValueError
        incarnations = {s: normalize_instant(space_created_at[s]) for s in spaces}
        if any(value > now for value in incarnations.values()):
            raise ValueError
    except (ValueError, TypeError, OverflowError):
        raise ImportError('import_space') from None
    tokens = parse_source(data)
    if auth_mode == 'off' and mesh_spaces:
        raise ImportError('import_mesh_off_unsafe')
    try:
        if internal_secret is not None and (type(internal_secret) is not str or not internal_secret):
            raise ValueError
        internal_hash = None if internal_secret is None else 'sha256:' + sha256(internal_secret.encode()).hexdigest()
    except (ValueError, UnicodeError):
        raise ImportError('import_internal_credential') from None
    space_set = set(spaces)
    dropped = []  # Stale 1.6 references: a grant on an absent space grants nothing.
    def identifier(kind, value):
        return str(uuid5(namespace, kind + '\x1f' + value))
    rows = {name: [] for name in ('tenants', 'users', 'tenant_members', 'spaces', 'agents',
                                   'credentials', 'grants', 'operator_grants', 'agent_operator_grants')}
    rows['tenants'].append(dict(tenant_id=tenant_id, name='Default', status='active'))
    rows['spaces'].extend(dict(space_id=s, tenant_id=tenant_id, owner_user_id=None, kind='common',
                               created_at=incarnations[s], retired_at=None, status='active', status_changed_at=now,
                               mesh_bound=int(s in mesh_spaces)) for s in sorted(spaces))
    users, user_grants, operators, imported_operators, admin_grants = {}, {}, {}, [], []
    levels = {'read': 1, 'write': 2, 'manage': 3}
    # ADR-0038 (#2977): addresses compare case-insensitively, so tokens whose
    # emails differ only by case share one key and one user. Spellings are
    # collected up front for the report; an invalid email still fails at its
    # own token below, preserving the refusal order.
    policy = EmailPolicy(str(uuid5(NAMESPACE_URL, 'hivemind-import-v2')))
    keys, spellings = [], {}
    for token in tokens:
        try:
            key = normalize_email(token.email, policy).key[2] if token.email else None
        except IdentityValidationError:
            key = None
        keys.append(key)
        if key is not None:
            spellings.setdefault(key, set()).add(token.email.strip(' \t\r\n'))
    for token, key in zip(tokens, keys):
        is_internal = internal_hash is not None and token.secret_hash == internal_hash
        if is_internal and (token.email or set(token.permissions) != {'read', 'write'}):
            raise ImportError('import_internal_credential')
        user_id = None
        inactive = token.revoked or (token.not_after is not None and token.not_after <= now)
        if token.email:
            if key is None:
                raise ImportError('import_email')
            # The display email is the first token's spelling (source order).
            email = key
            user_id = identifier('user', email)
            if email not in users:
                users[email] = user_id
                rows['users'].append(dict(user_id=user_id, status='pending', origin='import_1_6', email=token.email,
                                          email_normalized=email, created_at=now, updated_at=now))
                rows['tenant_members'].append(dict(tenant_id=tenant_id, user_id=user_id, role='member'))
        agent_id = identifier('agent', token.secret_hash)
        rows['agents'].append(dict(agent_id=agent_id, tenant_id=tenant_id,
                                   name=token.name or 'Imported agent', revision=1, kind='owned' if user_id else 'system',
                                   status='active', owner_user_id=user_id))
        rows['credentials'].append(dict(credential_id=identifier('credential', token.secret_hash), tenant_id=tenant_id,
                                        kind='internal' if is_internal else 'agent', principal_kind='agent', principal_id=agent_id,
                                        secret_hash=token.secret_hash, not_after=token.not_after,
                                        revoked_at=now if token.revoked else None))
        if is_internal:
            rows['agent_operator_grants'].append(dict(agent_id=agent_id, origin='install', created_by=None, revoked_at=None))
        if 'admin' in token.permissions:
            if user_id:
                operators[user_id] = operators.get(user_id, False) or not inactive
            else:
                rows['agent_operator_grants'].append(dict(agent_id=agent_id, origin='import_1_6',
                                                          created_by=None, revoked_at=now if inactive else None))
                imported_operators.append(dict(agent_id=agent_id, name=token.name or 'Imported agent'))
        if 'admin' not in token.permissions or user_id:
            level = 3 if 'admin' in token.permissions else max((levels[p] for p in token.permissions if p in levels), default=0)
            level_name = next((name for name, value in levels.items() if value == level), None)
            dropped.extend(dict(agent_id=agent_id, name=token.name or 'Imported agent', space=space, level=level_name)
                           for space in token.space_ids if space not in space_set)
            grant_spaces = sorted(spaces) if 'admin' in token.permissions else [s for s in token.space_ids if s in space_set]
            owner_count = 0
            if level:
                for space in grant_spaces:
                    rows['grants'].append(dict(grant_id=identifier('grant', 'agent\x1f' + agent_id + '\x1f' + space),
                                               tenant_id=tenant_id, subject_kind='agent', subject_id=agent_id,
                                               scope_kind='space', scope_id=space, level=level_name,
                                               created_by=None, revoked_at=now if inactive else None))
                    if user_id:
                        owner_count += (user_id, space) not in user_grants
                        active_level, inactive_level = user_grants.get((user_id, space), (0, 0))
                        user_grants[user_id, space] = (active_level, max(inactive_level, level)) if inactive else (max(active_level, level), inactive_level)
            if 'admin' in token.permissions:
                admin_grants.append(dict(agent_id=agent_id, name=token.name or 'Imported agent',
                                         agent_grants=len(grant_spaces), owner_grants=owner_count))
    for (user_id, space), (active_level, inactive_level) in sorted(user_grants.items()):
        level = active_level or inactive_level
        rows['grants'].append(dict(grant_id=identifier('grant', 'user\x1f' + user_id + '\x1f' + space),
                                   tenant_id=tenant_id, subject_kind='user', subject_id=user_id,
                                   scope_kind='space', scope_id=space,
                                   level=next(name for name, value in levels.items() if value == level),
                                   created_by=None, revoked_at=None if active_level else now))
    rows['operator_grants'].extend(dict(user_id=user_id, created_by=None, revoked_at=None if active else now)
                                   for user_id, active in sorted(operators.items()))
    source_sha = sha256(data).hexdigest()
    # Listed for the operator before apply; part of the review digest.
    merged = [dict(email=key, variants=sorted(values)) for key, values in sorted(spellings.items()) if len(values) > 1]
    report = dict(auth_mode=auth_mode, instance_id=instance_id, mesh_spaces=sorted(mesh_spaces), orphan_spaces=list(orphan_spaces), space_created_at=space_created_at, pending_users=sorted(users), imported_operators=imported_operators, admin_grants=admin_grants,
                  tokens=len(tokens), spaces=len(spaces), dropped_space_references=dropped, merged_email_variants=merged)
    review_sha = _review_digest(source_sha, deployment_id, tenant_id, now, rows, report)
    report['review_sha256'] = review_sha
    return ImportPlan(source_sha, review_sha, deployment_id, tenant_id, now, rows, report)


def _reviewed_rows(plan, reviewed_sha256):
    if type(plan) is not ImportPlan or reviewed_sha256 != plan.review_sha256:
        raise ImportError('import_review_mismatch')
    try:
        # Snapshot mutable inputs before verification, so subsequent mutation
        # cannot change the rows between review verification and transaction.
        rows = json.loads(json.dumps(plan.rows, ensure_ascii=False, allow_nan=False))
        report = json.loads(json.dumps(plan.report, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError, UnicodeError):
        raise ImportError('import_review_mismatch') from None
    if (type(report) is not dict or report.get('review_sha256') != plan.review_sha256
            or _review_digest(plan.source_sha256, plan.deployment_id, plan.tenant_id,
                              plan.imported_at, rows, report) != plan.review_sha256):
        raise ImportError('import_review_mismatch')
    return rows, report


def apply(store: AuthorityStore, plan: ImportPlan, reviewed_sha256: str, audit: Audit) -> bool:
    """Commit a reviewed dry-run once; never overwrite later authority edits."""
    rows, report = _reviewed_rows(plan, reviewed_sha256)
    if (type(audit) is not Audit or audit.action != 'import_v2' or audit.target_kind != 'deployment'
            or audit.target_id != plan.deployment_id):
        raise ImportError('import_audit')
    snapshot = store.snapshot()
    if snapshot.deployment_id != plan.deployment_id:
        raise ImportError('import_target_not_empty')
    receipt = store.read(None, lambda q: q.get('legacy_imports', ('1.6',)))
    if receipt is not None:
        if receipt['source_sha256'] != plan.source_sha256:
            raise ImportError('import_source_changed')
        if store.read(None, lambda q: q.instance_id) != report['instance_id']:
            raise ImportError('import_review_mismatch')
        return False
    if snapshot.store_version != 0:
        raise ImportError('import_target_not_empty')

    def command(tx):
        if tx.get('legacy_imports', ('1.6',)) is not None:
            raise ImportError('import_conflict')
        tx.set_instance_id(report['instance_id'])
        tx.set_auth_mode(report['auth_mode'])
        for table in ('tenants', 'users', 'operator_grants'):
            for row in rows[table]:
                tx.put(table, row)
        tx.set_default_tenant(plan.tenant_id)
        tenant = tx.scoped(plan.tenant_id)
        for table in ('tenant_members', 'spaces', 'agents', 'credentials', 'grants'):
            for row in rows[table]:
                tenant.put(table, row)
        for row in rows['agent_operator_grants']:
            tx.put('agent_operator_grants', row)
        tx.put('legacy_imports', dict(import_id='1.6', source_sha256=plan.source_sha256,
                                      imported_at=plan.imported_at, archived_at=None, activated_at=None))
    try:
        detail = json.loads(audit.detail)
        if type(detail) is dict:
            detail['imported_operator'] = any(grant['origin'] == 'import_1_6' for grant in rows['agent_operator_grants'])
            detail['dropped_space_references'] = len(report['dropped_space_references'])
            audit = replace(audit, detail=json.dumps(detail, sort_keys=True, separators=(',', ':'),
                                                     ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError):
        pass  # The repository rejects malformed audit metadata atomically.
    store.transact(None, 0, audit, command)
    return True


def pending_users(store: AuthorityStore, now: str) -> list[str]:
    """List all pending accounts at least 90 days old, without deleting them."""
    if type(now) is not str or not canonical_utc(now):
        raise ImportError('import_input')
    try:
        cutoff = (datetime.fromisoformat(now) - timedelta(days=90)).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    except (ValueError, OverflowError):
        raise ImportError('import_input') from None
    return store.read(None, lambda q: sorted(row['email_normalized'] for row in q.scan('users')
                                             if row['status'] == 'pending' and row['created_at'] <= cutoff))


async def verify_archive(store: AuthorityStore, storage) -> None:
    """Fail startup closed after a committed import until its archive is durable."""
    receipt = store.read(None, lambda q: q.get('legacy_imports', ('1.6',)))
    if receipt is None:
        return
    if receipt['archived_at'] is None or receipt['activated_at'] is None:
        raise ImportError('import_archive_incomplete')
    data = await storage.read_exact_bytes('_system/archive/tokens-1.6.json', max_bytes=32 * 1024 * 1024)
    if data is None or sha256(data).hexdigest() != receipt['source_sha256']:
        raise ImportError('import_archive_incomplete')


async def _await_submission(handle):
    """Drain the submitted operation before propagating caller cancellation."""
    task = asyncio.create_task(handle.wait_local())
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            break
    if cancelled:
        if not task.cancelled():
            task.exception()
        raise asyncio.CancelledError
    return task.result()


async def archive(store: AuthorityStore, storage) -> None:
    """Verify the pre-commit archive without rereading the legacy source."""
    receipt = store.read(None, lambda q: q.get('legacy_imports', ('1.6',)))
    if receipt is None:
        raise ImportError('import_not_committed')
    archive_key = '_system/archive/tokens-1.6.json'
    limit = 32 * 1024 * 1024
    expected = receipt['source_sha256']
    existing = await storage.read_exact_bytes(archive_key, max_bytes=limit)
    if type(existing) is not bytes or sha256(existing).hexdigest() != expected:
        raise ImportError('import_archive_conflict')


async def apply_held(store: AuthorityStore, storage, exclusion, plan: ImportPlan | None,
                     reviewed_sha256: str | None, audit: Audit, *, archive_now: str | None = None,
                     probe=None, resume: bool = False) -> bool:
    """Import only while both source services hold the verified cutover barrier."""
    if type(resume) is not bool:
        raise ImportError('import_input')
    async def held():
        try:
            if await exclusion.verify() is not True:
                raise ValueError
        except Exception:
            raise ImportError('import_cutover_unheld') from None
    if plan is not None and type(plan) is ImportPlan and plan.deployment_id != store.deployment_id:
        raise ImportError('import_target_not_empty')
    receipt = store.read(None, lambda q: q.get('legacy_imports', ('1.6',)))
    if receipt is not None and plan is not None:
        if type(plan) is not ImportPlan or plan.source_sha256 != receipt['source_sha256']:
            raise ImportError('import_source_changed')
        _, reviewed = _reviewed_rows(plan, reviewed_sha256)
        if store.read(None, lambda q: q.instance_id) != reviewed['instance_id']:
            raise ImportError('import_review_mismatch')
    async def verify_reservation():
        if plan is not None:
            if type(audit) is not Audit:
                raise ImportError('import_audit')
            expected = json.dumps(dict(deployment_id=plan.deployment_id, run_id=audit.event_id,
                report_sha256=plan.review_sha256, started_at=audit.at_utc), sort_keys=True, separators=(',', ':')).encode()
            if await storage.read_exact_bytes('_system/archive/tokens-1.6.importing', max_bytes=4096) != expected:
                raise ImportError('import_reservation_mismatch')
    if receipt is not None and receipt['activated_at'] is not None:
        if plan is not None and (type(plan) is not ImportPlan or plan.source_sha256 != receipt['source_sha256']):
            raise ImportError('import_source_changed')
        await verify_reservation()
        await verify_archive(store, storage)
        return False
    await held()
    if (type(audit) is not Audit or audit.action != 'import_v2' or audit.target_kind != 'deployment'
            or audit.target_id != store.deployment_id):
        raise ImportError('import_audit')
    from .audit import validate_audit
    try:
        validate_audit(audit)
    except Exception:
        raise ImportError('import_audit') from None
    if receipt is not None:
        if plan is not None and (type(plan) is not ImportPlan or plan.source_sha256 != receipt['source_sha256']):
            raise ImportError('import_source_changed')
        await verify_reservation()
        applied = False
    else:
        if type(plan) is not ImportPlan:
            raise ImportError('import_review_required')
        _reviewed_rows(plan, reviewed_sha256)
        completed = store.read(None, lambda q: q.get('legacy_imports', ('1.6',)))
        if completed is not None:
            if completed['source_sha256'] != plan.source_sha256:
                raise ImportError('import_source_changed')
            if completed['activated_at'] is None:
                raise ImportError('import_conflict')
            await verify_reservation()
            await verify_archive(store, storage)
            return False
        if store.store_version != 0:
            raise ImportError('import_target_not_empty')
        limit = 32 * 1024 * 1024
        archive_key, source_key = '_system/archive/tokens-1.6.json', '_system/tokens.json'
        archived = await storage.read_exact_bytes(archive_key, max_bytes=limit)
        if archived is not None and not resume:
            raise ImportError('import_already_done')
        from live_mem.core.storage_probe import ProbeResult, StorageProbe
        if type(probe) is not StorageProbe or probe.storage is not storage:
            raise ImportError('import_storage_unqualified')
        try:
            qualified = await probe.establish()
        except asyncio.CancelledError:
            await probe.drain()
            raise
        if (type(qualified) is not ProbeResult or not
                ((qualified.qualified is True and qualified.reason is None) or
                 (qualified.qualified is False and qualified.reason in
                  ('storage_delete_readback_unqualified',)))):
            refusal = ImportError('import_storage_unqualified')
            refusal.diagnostic = getattr(qualified, 'reason', None)  # the witness code, for the operator
            raise refusal
        reservation = json.dumps(dict(deployment_id=plan.deployment_id, run_id=audit.event_id,
                                      report_sha256=plan.review_sha256, started_at=audit.at_utc),
                                 sort_keys=True, separators=(',', ':')).encode()
        reservation_key = '_system/archive/tokens-1.6.importing'
        if resume:
            if await storage.read_exact_bytes(reservation_key, max_bytes=4096) != reservation:
                raise ImportError('import_reservation_mismatch')
        else:
            try:
                handle = storage.begin_conditional_put(reservation_key, reservation,
                    max_bytes=4096, content_type='application/json', if_none_match='*')
                await _await_submission(handle)
            except Exception as error:
                if str(error) == 'exact_io_condition_failed':
                    raise ImportError('import_already_done') from None
                raise ImportError('import_reservation_uncertain') from None
        source = None
        if archived is None:
            source = await storage.read_exact_observation(source_key, max_bytes=limit)
            if (source is None or type(source.content) is not bytes or type(source.etag) is not str
                    or sha256(source.content).hexdigest() != plan.source_sha256):
                raise ImportError('import_source_changed')
            await held()
            try:
                handle = storage.begin_conditional_put(archive_key, source.content, max_bytes=limit,
                                                       content_type='application/json', if_none_match='*')
                await _await_submission(handle)
            except Exception as error:
                if str(error) == 'exact_io_condition_failed':
                    raise ImportError('import_already_done') from None
                raise ImportError('import_archive_uncertain') from None
            archived = await storage.read_exact_bytes(archive_key, max_bytes=limit)
        if type(archived) is not bytes or sha256(archived).hexdigest() != plan.source_sha256:
            raise ImportError('import_archive_readback')
        await held()
        if source is not None and await storage.read_exact_attributes(source_key, if_match=source.etag) is None:
            raise ImportError('import_source_changed')
        applied = apply(store, plan, reviewed_sha256, audit)
        await held()
    await archive(store, storage)
    await held()
    receipt = store.read(None, lambda q: q.get('legacy_imports', ('1.6',)))
    if receipt['archived_at'] is None:
        at = (archive_now if archive_now is not None else
              datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z'))
        if type(at) is not str or not canonical_utc(at) or at < receipt['imported_at']:
            raise ImportError('import_input')
        try:
            archive_event_id = str(uuid5(UUID(audit.event_id), 'archive'))
        except (ValueError, TypeError, AttributeError):
            raise ImportError('import_audit') from None
        completion = replace(audit, event_id=archive_event_id, at_utc=at,
                             action='import_archive', detail='{}')
        version = store.store_version
        def finish(tx):
            current = tx.get('legacy_imports', ('1.6',))
            if current is None or dict(current) != dict(receipt):
                raise ImportError('import_conflict')
            tx.put('legacy_imports', dict(current) | {'archived_at': at})
        store.transact(None, version, completion, finish)
    await held()
    receipt = store.read(None, lambda q: q.get('legacy_imports', ('1.6',)))
    if receipt['activated_at'] is None:
        at = (archive_now if archive_now is not None else
              datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z'))
        if type(at) is not str or not canonical_utc(at) or at < receipt['archived_at']:
            raise ImportError('import_input')
        try:
            activation_id = str(uuid5(UUID(audit.event_id), 'activate'))
        except (ValueError, TypeError, AttributeError):
            raise ImportError('import_audit') from None
        activation = replace(audit, event_id=activation_id, at_utc=at, action='import_activate', detail='{}')
        def activate(tx):
            current = tx.get('legacy_imports', ('1.6',))
            if current is None or dict(current) != dict(receipt):
                raise ImportError('import_conflict')
            tx.put('legacy_imports', dict(current) | {'activated_at': at})
        store.transact(None, store.store_version, activation, activate)
    return applied
