"""Verify retained import state, audit the running image and load authority."""
import json
import re
from dataclasses import dataclass
from uuid import UUID

from .import_v2 import verify_archive
from .loader import offload_read
from .protocol import Audit, AuthorityStore, canonical_utc


class StartupError(ValueError):
    """Fixed startup refusal without secret or backend details."""


@dataclass(frozen=True, repr=False)
class StartupState:
    snapshot: object
    probe: object | None


@dataclass(frozen=True, repr=False)
class AuthorityStartContext:
    loader: object
    image_digest: str
    storage_mode: str
    probe: object | None = None
    jobs: object | None = None
    audit_prefix: str = '_system/audit/'


def record_startup(store, *, deployment_id, image_digest, now, event_id, audit_prefix):
    audit = Audit(event_id, now, 'system', deployment_id, 'system', deployment_id,
                  'startup', 'deployment', deployment_id, 'success',
                  json.dumps({'image_digest': image_digest, 'reason': audit_prefix}, sort_keys=True, separators=(',', ':')))
    store.append_audit(audit)


async def start_authority(store: AuthorityStore, storage, loader, *, deployment_id: str,
                          image_digest: str, now: str, event_id: str, storage_mode: str, probe=None,
                          audit_prefix='_system/audit/', auth_mode='on', defer_audit=False, worker=False):
    """Run only after the backend has opened and enforced its schema guard."""
    if type(image_digest) is not str or not re.fullmatch(r'sha256:[0-9a-f]{64}', image_digest):
        raise StartupError('startup_image_digest')
    if storage_mode not in ('s3', 'sqlite') or (storage_mode == 's3' and probe is None):
        raise StartupError('startup_probe_required')
    from .export import StorageAuditSink
    try:
        StorageAuditSink(storage, prefix=audit_prefix)
    except ValueError:
        raise StartupError('startup_audit_prefix') from None
    try:
        if (type(deployment_id) is not str or str(UUID(deployment_id)) != deployment_id
                or type(event_id) is not str or str(UUID(event_id)) != event_id
                or type(now) is not str or not canonical_utc(now)
                or store.deployment_id != deployment_id):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise StartupError('startup_identity') from None
    # #3104: verification is linear in the audit chain and Core already holds
    # its lease here. On the event loop it would starve the lease heartbeat
    # and fail-stop Core once it outlasts the lease window.
    if not worker:
        await offload_read(store, store.verify_audit)
    if auth_mode not in ('on', 'off') or store.read(None, lambda q: q.auth_mode) != auth_mode:
        raise StartupError('auth_mode_mismatch')
    binding = store.read(None, lambda q: q.get('audit_bindings', ('current',)))
    expected_prefix = binding['prefix'] if binding is not None else '_system/audit/'
    if audit_prefix != expected_prefix:
        raise StartupError('startup_audit_prefix')
    await verify_archive(store, storage)
    if not defer_audit:
        record_startup(store, deployment_id=deployment_id, image_digest=image_digest, now=now,
                       event_id=event_id, audit_prefix=audit_prefix)
    snapshot = loader.load()
    capability = None if probe is None else await probe.establish()
    if storage_mode == 's3' and (type(getattr(capability, 'qualified', None)) is not bool
            or (capability.qualified and getattr(capability, 'reason', None) is not None)
            or (not capability.qualified and getattr(capability, 'reason', None) not in {
                'storage_qualification_binding', 'storage_readback_unqualified', 'storage_list_unqualified',
                'storage_replace_unqualified', 'storage_delete_readback_unqualified',
                'storage_qualification_pending'})):
        raise StartupError('startup_probe_invalid')
    return StartupState(snapshot, capability)
