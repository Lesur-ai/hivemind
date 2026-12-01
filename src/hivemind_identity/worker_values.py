"""Closed references to the worker that owns a memory effect (Core, Graph or Mesh).

Relocated unchanged from the retired ``fence_values`` (#1731).
"""
from dataclasses import dataclass

from .values import canonical_uuid, choice
from .resource_values import digest
from ._directory_validation import text


@dataclass(frozen=True, slots=True, repr=False)
class CoreWorkerValue:
    kind: str
    instance_id: str

    def __post_init__(self):
        choice(self.kind, ("core",))
        canonical_uuid(self.instance_id)


@dataclass(frozen=True, slots=True, repr=False)
class GraphWorkerValue:
    kind: str
    worker_instance_id: str
    channel_session_id: str

    def __post_init__(self):
        choice(self.kind, ("graph",))
        canonical_uuid(self.worker_instance_id)
        canonical_uuid(self.channel_session_id)


@dataclass(frozen=True, slots=True, repr=False)
class MeshWorkerValue:
    kind: str
    peer_id: str
    manifest_sha256: str

    def __post_init__(self):
        choice(self.kind, ("mesh",))
        text(self.peer_id, 128)
        digest(self.manifest_sha256)
