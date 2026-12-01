"""Shared LS2 document-reference resolver, also used during explicit import."""
import re

VALID_MEMORY_ID = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$')

# Backend-neutral logical document reference (LS2, #1432). It names a key inside
# one memory's document namespace and nothing else: no bucket, endpoint, host
# path or deployment identity, so it survives a backend or installation change.
LOGICAL_DOCUMENT_PREFIX = "hivemind-doc:"


class DocumentReferenceResolver:
    """The only place a stored document reference becomes an authorized key.

    ``native_bucket`` is the S3 backend's own bucket: it keeps emitting and
    accepting ``s3://<bucket>/<key>``. ``legacy_s3_buckets`` is the explicit
    mapping seam for migrated data (LS5): a local backend resolves those legacy
    ``s3://`` references to the same key, and refuses every other bucket. No
    reference is ever fetched, decoded or followed as a URL.
    """

    __slots__ = ("_native_bucket", "_accepted_buckets")

    def __init__(self, *, native_bucket=None, legacy_s3_buckets=()):
        if native_bucket is not None and (type(native_bucket) is not str or not native_bucket):
            raise ValueError("Invalid native document bucket")
        legacy = frozenset(legacy_s3_buckets)
        if any(type(name) is not str or not name for name in legacy):
            raise ValueError("Invalid legacy document bucket")
        self._native_bucket = native_bucket
        self._accepted_buckets = legacy | ({native_bucket} if native_bucket else frozenset())

    def key(self, memory_id: str, reference: str) -> str:
        """Authorize an opaque reference or raw key within one memory's documents.

        Uploads preserve filename characters literally. Do not URL-decode keys or
        interpret '?' and '#' as URL delimiters: that would select another object.
        """
        if type(memory_id) is not str or not VALID_MEMORY_ID.fullmatch(memory_id):
            raise ValueError("Invalid document memory ID")
        if type(reference) is not str or not reference:
            raise ValueError("Invalid document reference")
        key = reference
        if reference.startswith("s3://"):
            referenced_bucket, separator, key = reference[5:].partition("/")
            if not separator or referenced_bucket not in self._accepted_buckets:
                raise ValueError("Document reference uses a different or invalid bucket")
        elif reference.startswith(LOGICAL_DOCUMENT_PREFIX):
            key = reference[len(LOGICAL_DOCUMENT_PREFIX):]
        prefix = f"{memory_id}/documents/"
        if (
            not key.startswith(prefix)
            or key == prefix
            or any(part in (".", "..") for part in key.split("/"))
        ):
            raise ValueError("Document reference is outside the memory document namespace")
        return key

    def reference(self, key: str) -> str:
        """The reference a backend persists for an object it just stored."""
        if self._native_bucket:
            return f"s3://{self._native_bucket}/{key}"
        return f"{LOGICAL_DOCUMENT_PREFIX}{key}"

    def logical_reference(self, memory_id: str, reference: str) -> str:
        """Map any accepted reference (including a mapped legacy s3://) to its logical form."""
        return f"{LOGICAL_DOCUMENT_PREFIX}{self.key(memory_id, reference)}"

    def aliases(self, memory_id: str, reference: str) -> list[str]:
        """Enumerate the stored references that resolve to this same object."""
        key = self.key(memory_id, reference)
        return [
            key,
            f"{LOGICAL_DOCUMENT_PREFIX}{key}",
            *(f"s3://{bucket}/{key}" for bucket in sorted(self._accepted_buckets)),
        ]
