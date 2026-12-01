"""Closed JSON form of a remote (Graph or Mesh) worker reference.

Relocated unchanged from the retired ``auth_local_commit_proof`` (#1731): a Core
worker is never remote, and any malformed reference is a fixed ``local_binding``
refusal.
"""
from hivemind_identity.values import canonical_uuid
from hivemind_identity.resource_values import digest

from .control_errors import LocalCommitError


def closed(value, names):
    if type(value) is not dict or set(value) != set(names.split()):
        raise LocalCommitError('local_binding')


def _remote_worker(raw):
    if type(raw) is not dict:
        raise LocalCommitError('local_binding')
    if raw.get('kind') == 'graph':
        closed(raw, 'kind worker_instance_id channel_session_id')
        canonical_uuid(raw['worker_instance_id'])
        canonical_uuid(raw['channel_session_id'])
    else:
        closed(raw, 'kind peer_id manifest_sha256')
        if raw['kind'] != 'mesh' or type(raw['peer_id']) is not str or not 1 <= len(raw['peer_id']) <= 128:
            raise LocalCommitError('local_binding')
        digest(raw['manifest_sha256'])


def worker_value(raw):
    """Closed Graph/Mesh worker reference from its JSON form; a core worker is never remote."""
    from hivemind_identity.worker_values import GraphWorkerValue, MeshWorkerValue
    try:
        _remote_worker(raw)
        return (GraphWorkerValue if raw['kind'] == 'graph' else MeshWorkerValue)(**raw)
    except Exception:
        raise LocalCommitError('local_binding') from None
