"""AUTH0 comparison policies; email is mutable metadata, never an identity."""

from dataclasses import dataclass, field
import re
import unicodedata
import idna

from .values import IdentityValidationError, canonical_uuid

_DOT_ATOM = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*\Z")


@dataclass(frozen=True, slots=True)
class EmailPolicy:
    """Configured trust-domain comparison; v2 needs a provider guarantee."""

    trust_domain_id: str
    version: int = 1
    provider_guarantee: str | None = field(default=None, repr=False)

    def __post_init__(self):
        canonical_uuid(self.trust_domain_id)
        if type(self.version) is not int or self.version not in (1, 2):
            raise IdentityValidationError("email_policy_version")
        guarantee = self.provider_guarantee
        if self.version == 1:
            if guarantee is not None:
                raise IdentityValidationError("email_policy_guarantee")
        elif type(guarantee) is not str or not guarantee.strip() or len(guarantee) > 1024:
            raise IdentityValidationError("email_policy_guarantee")


@dataclass(frozen=True, slots=True)
class NormalizedEmail:
    """Comparison value: equality/hash use the key, display stays metadata."""

    display: str = field(repr=False, compare=False)
    key: tuple[str, int, str] = field(repr=False)

    def __post_init__(self):
        if type(self.key) is not tuple or len(self.key) != 3 or type(self.key[2]) is not str:
            raise IdentityValidationError("email_key_type")
        canonical_uuid(self.key[0])
        if type(self.key[1]) is not int or self.key[1] not in (1, 2):
            raise IdentityValidationError("email_policy_version")
        if _canonical_email(self.display, self.key[1]) != self.key[2]:
            raise IdentityValidationError("email_key_mismatch")


def normalize_email(display: object, policy: EmailPolicy) -> NormalizedEmail:
    """Pure comparison only: no first-link, collision resolution or adoption."""
    if type(policy) is not EmailPolicy:
        raise IdentityValidationError("email_policy_type")
    policy.__post_init__()
    canonical = _canonical_email(display, policy.version)
    return NormalizedEmail(display, (policy.trust_domain_id, policy.version, canonical))


def _canonical_email(display: object, version: int, fold: bool = True) -> str:
    if type(display) is not str or len(display) > 4096:
        raise IdentityValidationError("email_input_type_or_size")
    address = display.strip(" \t\r\n")
    if any(char.isspace() or unicodedata.category(char).startswith("C") for char in address):
        raise IdentityValidationError("email_whitespace_or_control")
    if address.count("@") != 1:
        raise IdentityValidationError("email_parts")
    local, domain = address.split("@")
    if not _DOT_ATOM.fullmatch(local) or len(local) > 64:
        raise IdentityValidationError("email_local")
    if not domain or domain.endswith("."):
        raise IdentityValidationError("email_domain")
    try:
        if any(not idna.uts46_remap(char, std3_rules=True, transitional=False) for char in domain):
            raise IdentityValidationError("email_domain_ignored_character")
        alabel = idna.encode(domain, uts46=True, transitional=False, std3_rules=True).decode("ascii").lower()
    except idna.IDNAError:
        raise IdentityValidationError("email_domain") from None
    # UTS46 maps Unicode separator variants to ASCII dots; trailing labels
    # must be refused after mapping as well as before it.
    if alabel.endswith(".") or any(not label for label in alabel.split(".")):
        raise IdentityValidationError("email_domain")
    # ADR-0038: addresses compare case-insensitively product-wide. The local
    # part is an ASCII dot-atom (checked above), so lower() is the only folding
    # applied; no Unicode case mapping, dot or plus rule. Both policy versions
    # therefore compare identically; the version field only keeps existing
    # values and their validation stable.
    canonical = (local.lower() if fold else local) + "@" + alabel
    if len(canonical) > 254:
        raise IdentityValidationError("email_length")
    return canonical


def fold_email_key(key: str) -> str:
    """Fold a persisted comparison key, including one written before ADR-0038.

    Stores may still hold keys whose local part kept its case (the former
    version-1 rule). Their domain is already a lowercase A-label, so folding the
    ASCII local part gives the current key. Never rewrites anything.
    """
    if type(key) is not str:
        raise IdentityValidationError("email_key_type")
    local, separator, domain = key.rpartition("@")
    if not separator:
        raise IdentityValidationError("email_parts")
    return local.lower() + "@" + domain


def same_email_key(stored: str, other: str) -> bool:
    """Compare two persisted or current keys under ADR-0038."""
    return fold_email_key(stored) == fold_email_key(other)


def rows_with_email(rows, key: str, field_name: str = "email_normalized") -> list:
    """Return every row whose persisted key matches ``key`` regardless of case.

    Callers that need one account must refuse when more than one row matches:
    two accounts that differ only by case (possible in stores written before
    ADR-0038) are ambiguous and fail closed; they are never merged or chosen.
    """
    folded = fold_email_key(key)
    return [row for row in rows if fold_email_key(row[field_name]) == folded]


def legacy_email_key(display: object) -> str:
    """The key the former case-preserving rule gave ``display``.

    Only used to keep accounts that already differ only by case reachable by
    their own stored spelling until an operator resolves them; never stored.
    """
    return _canonical_email(display, 1, fold=False)


def select_email_row(rows, key: str, display: str | None = None):
    """Select the one account a sign-in or lookup for ``key`` designates.

    A deleted account keeps reserving its address (conflict checks use
    ``rows_with_email``) but never makes a live account ambiguous: deleted rows
    are immutable, so they could not be repaired. Several live matches are
    accounts written before ADR-0038 that differ only by case: the one whose
    stored key is exactly ``display``'s former key is selected, as before the
    rule, so an operator can still sign in and resolve the collision; any other
    spelling raises ``email_ambiguous``. With no live match, a single deleted
    match is returned so callers keep refusing it.
    """
    matches = rows_with_email(rows, key)
    live = [row for row in matches if row["status"] != "deleted"]
    candidates = live or matches
    if len(candidates) > 1 and display is not None:
        exact = legacy_email_key(display)
        candidates = [row for row in live if row["email_normalized"] == exact] or candidates
    if len(candidates) > 1:
        raise IdentityValidationError("email_ambiguous")
    return candidates[0] if candidates else None
