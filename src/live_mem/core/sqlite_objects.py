"""Private compatibility for the existing Core object-call vocabulary.

Only this boundary maps neutral store errors to the legacy ClientError contract;
no S3 client, credentials, network or caller business logic is involved.
"""
from io import BytesIO

from botocore.exceptions import ClientError
from hivemind_storage.sqlite import ConditionFailed, ObjectMissing


def _error(code, operation):
    return ClientError({'Error': {'Code': code}, 'ResponseMetadata': {
        'HTTPStatusCode': 412 if code == 'PreconditionFailed' else 404}}, operation)


class SQLiteObjects:
    def __init__(self, store):
        self.store = store

    def close(self):
        # Calls own their connections. Service closes admission after both lanes.
        pass

    def put_object(self, *, Bucket, Key, Body, ContentType='application/octet-stream',
                   Metadata=None, IfMatch=None, IfNoneMatch=None):
        if IfNoneMatch not in (None, '*'):
            raise ValueError('store_condition')
        try:
            revision = self.store.put(Key, Body, content_type=ContentType,
                metadata=Metadata, revision=IfMatch, absent=IfNoneMatch == '*')
        except ConditionFailed:
            raise _error('PreconditionFailed', 'PutObject') from None
        return {'ETag': revision}

    def upload_file(self, *, Filename, Bucket, Key, ExtraArgs=None, Config=None):
        """The file-body upload of a complete archive (#2914); one bounded object."""
        from pathlib import Path
        from hivemind_storage.sqlite import MAX_OBJECT_BYTES, StoreError
        extra = dict(ExtraArgs or {})
        if set(extra) - {'ContentType', 'Metadata'}:
            raise ValueError('store_condition')
        with Path(Filename).open('rb') as source:
            content = source.read(MAX_OBJECT_BYTES + 1)
        if len(content) > MAX_OBJECT_BYTES:
            raise StoreError('store_limit')
        self.store.put(Key, content, content_type=extra.get('ContentType', 'application/octet-stream'),
                       metadata=extra.get('Metadata'))

    def get_object(self, *, Bucket, Key):
        row = self.store.get(Key)
        if row is None:
            raise _error('NoSuchKey', 'GetObject')
        return {'Body': BytesIO(row.content), 'ContentLength': len(row.content),
            'ETag': row.revision, 'ContentType': row.content_type,
            'Metadata': dict(row.metadata), 'LastModified': row.modified}

    def head_object(self, *, Bucket, Key):
        row = self.store.head(Key)
        if row is None:
            raise _error('NoSuchKey', 'HeadObject')
        return {'ContentLength': row.size, 'ETag': row.revision,
            'ContentType': row.content_type, 'Metadata': dict(row.metadata),
            'LastModified': row.modified}

    def delete_object(self, *, Bucket, Key, IfMatch=None):
        try:
            self.store.delete(Key, revision=IfMatch)
        except ConditionFailed:
            raise _error('PreconditionFailed', 'DeleteObject') from None
        return {}

    def copy_object(self, *, Bucket, Key, CopySource):
        if CopySource['Bucket'] != Bucket:
            raise ValueError('store_source')
        try:
            revision = self.store.copy(CopySource['Key'], Key)
        except ObjectMissing:
            raise _error('NoSuchKey', 'CopyObject') from None
        return {'CopyObjectResult': {'ETag': revision}}

    def list_objects_v2(self, *, Bucket, Prefix='', MaxKeys=1000,
                        ContinuationToken=None, StartAfter='', Delimiter=''):
        rows, cursor = self.store.list_page(Prefix, limit=MaxKeys,
            cursor=ContinuationToken, after=StartAfter, delimiter=Delimiter)
        return {'Contents': [{'Key': r.key, 'Size': r.size, 'LastModified': r.modified, 'ETag': r.revision}
                            for r in rows if not r.is_prefix],
                'CommonPrefixes': [{'Prefix': r.key} for r in rows if r.is_prefix],
                'KeyCount': len(rows), 'IsTruncated': cursor is not None,
                **({'NextContinuationToken': cursor} if cursor is not None else {})}

    def head_bucket(self, *, Bucket):
        self.store.list_page(limit=1)
        return {}
