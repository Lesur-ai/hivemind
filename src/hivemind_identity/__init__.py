"""Inactive shared identity values, not an auth store or runtime permission gate."""

from .email import EmailPolicy, NormalizedEmail, normalize_email
from .directory_values import OidcConnectionConfiguration
from .values import (
    AgentIdentity, IdentitySet, IdentityValidationError, MemberReference,
    ServiceAccountIdentity, UserIdentity, parse_identity_set,
)

__all__ = (
    "AgentIdentity", "EmailPolicy", "IdentitySet", "IdentityValidationError",
    "MemberReference", "NormalizedEmail", "ServiceAccountIdentity", "UserIdentity",
    "normalize_email", "parse_identity_set",
    "OidcConnectionConfiguration",
)
