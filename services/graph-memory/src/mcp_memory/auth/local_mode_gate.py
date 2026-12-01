"""LOCAL-2 (Hivemind #756): mode-epoch gate of ingestion jobs submitted under ``off``.

Contract: DESIGN/hivemind/AUTH_LOCAL_NONE_V170.md §7.1 and §7.5. Graph reads
Core's durable mode record only to gate job execution: a job carrying the
closed ``hivemind_submission`` provenance (attached by an ``off`` Core) runs and
promotes only while the record still says ``off`` at the job's epoch. Graph
never writes the record and the record never authorizes anything else.

Hivemind #1433: with ``STORAGE_BACKEND=sqlite`` the record is Core-local; it is
observed through Core's machine listener (``core_authority``), never a bucket.
"""

from __future__ import annotations

import asyncio
from typing import Optional

from hivemind_identity import local_mode_values as values

SUBMISSION_KEY = "hivemind_submission"


# Hivemind #1433: the historical window of unmarked work. A local Graph fences
# every promotion with an explicit context instead of skipping unmarked work.
UNMARKED = {"auth_mode": "on", "mode_epoch": 0}


def local_fence(submission):
    """The context a promotion re-proves: its provenance; locally, unmarked is on/0."""
    if submission is not None:
        return submission
    from ..config import get_settings  # lazy
    from .core_authority import selected

    return dict(UNMARKED) if selected(get_settings()) else None


def window_fence(inner=None):
    """#1433: a synchronous local promotion re-proves the window its request pinned.

    Outside the local profile this is ``inner`` unchanged.
    """
    from ..config import get_settings  # lazy
    from .core_authority import selected

    if not selected(get_settings()):
        return inner
    from .native_reader import get_native_reader

    reader = get_native_reader()
    pinned = None if reader is None else reader.mode_context
    # No pinned window: ``refusal(None)`` denies at open, nothing is promoted.
    return ModeEpochTicket(None if pinned is None else dict(auth_mode=pinned[0], mode_epoch=pinned[1]), inner)


def request_fence(metadata, inner=None):
    """#1433: a synchronous promotion's fence: its provenance, else its pinned window."""
    submission = job_submission(metadata)
    if submission is None:
        return window_fence(inner)
    from ..config import get_settings  # lazy
    from .core_authority import selected

    return ModeEpochTicket(submission, inner) if selected(get_settings()) else inner


def job_submission(metadata) -> Optional[object]:
    """The provenance a job carries, ``None`` for a job submitted by an ``on`` Core."""
    if not isinstance(metadata, dict):
        return None
    submission, context = metadata.get(SUBMISSION_KEY), metadata.get('hivemind_mode')
    if submission is not None and context is not None:
        try:
            if values.job_mode(submission) != values.job_mode(context):
                return {}  # Invalid closed value, held before any job effect.
        except values.LocalModeValueError:
            return {}
    return submission if submission is not None else context


def _read_record() -> Optional[bytes]:
    return _read_mode_state(bundle=False)


def read_transport_bundle():
    """Exact mode observation and its immutable operation; no Core HTTP call."""
    return _read_mode_state(bundle=True)


def _read_mode_state(*, bundle):
    """Exact bounded read of Core's record; absence is ``None``, anything else raises."""
    import boto3  # lazy
    from botocore.config import Config  # lazy
    from botocore.exceptions import ClientError

    from ..config import get_settings, require_s3_backend  # lazy
    from ..core.egress import botocore_proxies  # lazy (import-light rule)
    from .s3_token_validator import S3TokenValidator

    settings = get_settings()
    require_s3_backend(settings)  # a local Graph never dials S3 (LS2); exact reads raise
    sig = "s3" if S3TokenValidator._default_signature_mode() == "dual" else "s3v4"
    proxies = botocore_proxies(getattr(settings, "proxy_url", None))
    client = boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        aws_access_key_id=settings.s3_access_key_id,
        aws_secret_access_key=settings.s3_secret_access_key,
        region_name=getattr(settings, "s3_region_name", "us-east-1"),
        config=Config(signature_version=sig, s3={"addressing_style": "path"},
                      retries={"total_max_attempts": 1, "mode": "standard"},
                      **({"proxies": proxies} if proxies else {})),
    )
    body = None
    try:
        try:
            obj = client.get_object(Bucket=settings.s3_bucket_name, Key=values.MODE_RECORD_KEY)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
                return None  # Exact absence; outages are never absence.
            raise
        body = obj["Body"]
        data = body.read(values.MAX_RECORD_BYTES + 1)
        if len(data) > values.MAX_RECORD_BYTES:
            raise ValueError("mode_record_corrupt")
        if bundle:
            record = values.parse_mode_record(data)
            result = dict(record=data, etag=obj.get('ETag'))
            if record.mode == 'off':
                for name, key in (('intent', values.intent_key(record.operation_id)),
                                  ('receipt', values.receipt_key(record.operation_id))):
                    body.close()
                    body = None
                    item = client.get_object(Bucket=settings.s3_bucket_name, Key=key)
                    body = item['Body']
                    content = body.read(values.MAX_OPERATION_BYTES + 1)
                    if len(content) > values.MAX_OPERATION_BYTES:
                        raise ValueError('mode_operation_corrupt')
                    result[name] = content
            return result
        return data
    finally:
        try:
            if body is not None:
                body.close()
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                close()


async def _current_record() -> Optional[bytes]:
    """Exact record bytes from the selected source; absence is ``None``."""
    from ..config import get_settings  # lazy
    from .core_authority import AuthorityUnavailable, selected

    if not selected(get_settings()):
        return await asyncio.to_thread(_read_record)
    from .native_reader import get_native_reader

    reader = get_native_reader()
    if reader is None:
        raise AuthorityUnavailable()
    return (await reader.observe("mode")).record


async def refusal(submission) -> Optional[str]:
    """``None`` when the job may proceed, else a fixed hold code.

    Re-read on every call: at job start and immediately before promotion.
    """
    try:
        if submission is None:
            return 'local_submission_invalid'
        expected = values.job_mode(submission)
    except values.LocalModeValueError:
        return "local_submission_invalid"
    from .core_authority import AuthorityUnavailable
    from .native_reader import get_native_reader
    reader = get_native_reader()
    if getattr(reader, 'store', False):
        # #1777: on a store the window is Core's answer; the mode record is never read.
        try:
            current = await reader.store_window()
        except AuthorityUnavailable as error:
            return "mode_changed" if str(error) == "mode_changed" else "mode_unverifiable"
        return None if current == expected else "mode_changed"
    try:
        raw = await _current_record()
        record = None if raw is None else values.parse_mode_record(raw)
    except asyncio.CancelledError:
        raise
    except AuthorityUnavailable as error:
        return "mode_changed" if str(error) == "mode_changed" else "mode_unverifiable"
    except Exception:
        return "mode_unverifiable"
    return None if values.record_mode(record) == expected else "mode_changed"


class ModeEpochTicket:
    """Final-commit gate: the promotion opens only at the submission's epoch.

    Wraps the bridged caller's Core ticket when there is one, so both gates
    hold; a refusal raises before the flip and the pipeline rolls back.
    """

    def __init__(self, submission, inner=None):
        self._submission = submission
        self._inner = inner

    async def open(self):
        from .native_reader import TicketDenied

        code = await refusal(self._submission)
        if code is not None:
            raise TicketDenied(code)
        if self._inner is not None:
            await self._inner.open()

    async def settled(self, outcome):
        if self._inner is not None:
            await self._inner.settled(outcome)

    async def fenced(self):
        if self._inner is not None:
            await self._inner.fenced()
