"""Closed references to stored artifacts, credentials and retained targets.

Plain validated values shared by the authority store adapters; they carry no
rights and perform no I/O.
"""
from dataclasses import dataclass

from .authority_values import space_id
from .values import canonical_uuid, choice
from .resource_values import digest

TARGET_KINDS = ("user", "agent", "service_account", "group", "project", "space", "deployment",
                "oidc_connection", "scim_connection", "oauth_client", "session", "oauth_grant", "credential", "provisioner")


def target(kind, identifier, kinds=TARGET_KINDS):
    choice(kind, kinds)
    if kind == "space":
        space_id(identifier)
    else:
        canonical_uuid(identifier)


@dataclass(frozen=True, slots=True, repr=False)
class ArtifactReferenceValue:
    artifact_id: str
    artifact_sha256: str

    def __post_init__(self):
        canonical_uuid(self.artifact_id)
        digest(self.artifact_sha256)


@dataclass(frozen=True, slots=True, repr=False)
class CredentialReferenceValue:
    kind: str
    credential_id: str

    def __post_init__(self):
        choice(self.kind, ("token", "provisioner", "session"))
        canonical_uuid(self.credential_id)


@dataclass(frozen=True, slots=True, repr=False)
class RetainedTargetValue:
    resolution: str
    kind: str
    target_id: str

    def __post_init__(self):
        choice(self.resolution, ("retained",))
        target(self.kind, self.target_id)
