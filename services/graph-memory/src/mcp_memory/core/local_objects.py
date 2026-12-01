# -*- coding: utf-8 -*-
"""Graph-private object-call vocabulary over the shared SQLite object store (LS2).

StorageService historically speaks the S3 client vocabulary (``put_object``,
``get_object``, ...). Graph keeps that vocabulary so upload, reindex, archive,
backup and cleanup branches stay byte-for-byte the code S3 deployments run; this
module is the single boundary that maps neutral store errors onto the
``ClientError`` shapes those branches already distinguish. No S3 client,
credential, endpoint or network is involved, and no error carries a path, key or
payload (the primitive only raises fixed codes).

The method names are load-bearing: OwnedCalls classifies mutations by them.
"""
from io import BytesIO

from botocore.exceptions import ClientError
from hivemind_storage.sqlite import ConditionFailed, ObjectMissing, StoreError

_STATUS = {"NoSuchKey": 404, "PreconditionFailed": 412}


def _client_error(code, operation):
    # A fixed message: ``str(StoreError)`` is a code, but never echo more than it.
    return ClientError(
        {"Error": {"Code": code, "Message": "Local object store error"},
         "ResponseMetadata": {"HTTPStatusCode": _STATUS.get(code, 500)}},
        operation,
    )


def _translated(operation, call):
    try:
        return call()
    except ObjectMissing:
        raise _client_error("NoSuchKey", operation) from None
    except ConditionFailed:
        raise _client_error("PreconditionFailed", operation) from None
    except StoreError as error:
        # Absence stays NoSuchKey; every other store failure (busy, full,
        # read-only, corrupt, limit, ...) is a distinct non-absence code.
        raise _client_error(str(error), operation) from None


class LocalObjects:
    def __init__(self, store):
        self.store = store

    def close(self):
        # Calls own their connections; the service closes the store after its
        # owned calls drain.
        pass

    def put_object(self, *, Bucket, Key, Body, ContentType="application/octet-stream",
                   Metadata=None, IfNoneMatch=None):
        if type(Body) is not bytes:
            raise ValueError("local object body must be bytes")
        if IfNoneMatch not in (None, "*"):
            raise ValueError("unsupported create condition")
        revision = _translated("PutObject", lambda: self.store.put(
            Key, Body, content_type=ContentType, metadata=Metadata, absent=IfNoneMatch == "*"))
        return {"ETag": revision}

    def get_object(self, *, Bucket, Key):
        row = _translated("GetObject", lambda: self.store.get(Key))
        if row is None:
            raise _client_error("NoSuchKey", "GetObject")
        return {"Body": BytesIO(row.content), "ContentLength": len(row.content),
                "ETag": row.revision, "ContentType": row.content_type,
                "Metadata": dict(row.metadata), "LastModified": row.modified}

    def head_object(self, *, Bucket, Key):
        row = _translated("HeadObject", lambda: self.store.head(Key))
        if row is None:
            raise _client_error("NoSuchKey", "HeadObject")
        return {"ContentLength": row.size, "ETag": row.revision,
                "ContentType": row.content_type, "Metadata": dict(row.metadata),
                "LastModified": row.modified}

    def delete_object(self, *, Bucket, Key):
        # S3 DeleteObject succeeds on an absent key; the primitive's
        # unconditional delete has the same no-op contract.
        _translated("DeleteObject", lambda: self.store.delete(Key))
        return {}

    def list_objects_v2(self, *, Bucket, Prefix="", MaxKeys=1000, ContinuationToken=None):
        rows, cursor = _translated("ListObjectsV2", lambda: self.store.list_page(
            Prefix, limit=MaxKeys, cursor=ContinuationToken))
        return {"Contents": [{"Key": r.key, "Size": r.size, "LastModified": r.modified}
                             for r in rows],
                "KeyCount": len(rows), "IsTruncated": cursor is not None,
                **({"NextContinuationToken": cursor} if cursor is not None else {})}
