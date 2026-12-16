# -*- coding: utf-8 -*-
"""
Service S3 — Couche d'abstraction stockage pour Live Memory.

Live Memory supporte deux modes de signature S3, contrôlés par la variable
``S3_SIGNATURE_MODE`` :

- ``dual`` (défaut) — Configuration HYBRIDE pour S3 Cloud Temple (Dell ECS) :
    * SigV2 (signature legacy) pour PUT/GET/DELETE/COPY (données)
    * SigV4 (signature moderne) pour HEAD/LIST (métadonnées)
  Voir CLOUD_TEMPLE_SERVICES.md pour les détails techniques.

- ``sigv4`` — SigV4 pour toutes les opérations. Compatible avec :
    * MinIO (SigV2 non supporté depuis toujours)
    * AWS S3 (SigV2 déprécié depuis 2018)
    * Tout provider S3-compatible moderne

Toutes les opérations sont wrappées dans ``run_in_executor`` car boto3
est synchrone — on ne veut pas bloquer l'event loop asyncio.

Usage :
    from .storage import get_storage
    storage = get_storage()

    await storage.put("spaces/my-space/_meta.json", '{"space_id": "my-space"}')
    content = await storage.get("spaces/my-space/_meta.json")
    objects = await storage.list_objects("spaces/my-space/live/")
    await storage.delete("spaces/my-space/live/old-note.md")
"""

import json
import re
import asyncio
from typing import Optional
from functools import partial
from dataclasses import dataclass
from datetime import datetime

import boto3
import threading
import sys

from .exact_io import ExactStorageIOError, LocalPutHandle, sanitized_work, _finish_local, _wait_exact_read
from botocore.config import Config
from botocore.exceptions import ClientError
from botocore.utils import determine_content_length

from ..config import display_proxy_url, get_settings, redact_proxy_secrets

import logging

logger = logging.getLogger("live_mem.storage")

_EMPTY_CONTINUE_HANDLER_ID = "hivemind-no-empty-s3-expect-continue"
# One snapshot attempt: its timestamp and fresh UUID4, then one suffix. The
# operational store (OP7 #1493) publishes numbered parts under its own prefix.
_SNAPSHOT_ATTEMPT = (r'\d{8}T\d{6}\.\d{6}Z-[0-9a-f]{8}-[0-9a-f]{4}'
                     r'-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}')
_SNAPSHOT_KEY = re.compile(r'_system/(?:authority/snapshots/' + _SNAPSHOT_ATTEMPT
                           + r'(\.sqlite|\.pgsnapshot|\.sql|\.manifest\.json)|operational/snapshots/'
                           + _SNAPSHOT_ATTEMPT + r'(\.part-\d{4}|\.manifest\.json))')
_SPACE_META_WRITE_LISTENERS = []


def register_space_meta_write_listener(listener) -> None:
    """Register a process-local cache invalidator for committed space metadata writes."""
    if callable(listener) and listener not in _SPACE_META_WRITE_LISTENERS:
        _SPACE_META_WRITE_LISTENERS.append(listener)


def _notify_space_meta_write(key: str) -> None:
    if type(key) is not str or not key.endswith('/_meta.json'):
        return
    for listener in tuple(_SPACE_META_WRITE_LISTENERS):
        try:
            listener(key)
        except Exception:
            logger.error("Space metadata cache invalidation failed")


def _notify_space_meta_write_when_settled(key: str, future) -> None:
    """Invalidate again when an owned exact mutation settles, including ambiguity."""
    if type(key) is not str or not key.endswith('/_meta.json'):
        return

    def settled(done):
        if not done.cancelled():
            done.exception()
        _notify_space_meta_write(key)

    future.add_done_callback(settled)


class StorageBackendUnsupportedError(RuntimeError):
    """A S3-only operator path was invoked with another declared backend."""


def require_s3_backend(settings):
    if getattr(settings, 'storage_backend', 's3') != 's3':
        raise StorageBackendUnsupportedError('storage_backend_unsupported')


# Consecutive empty truncated pages tolerated by an unbounded prefix listing.
_PREFIX_EMPTY_PAGE_LIMIT = 8


class StorageInventoryLimitError(RuntimeError):
    """A bounded LIST could not prove an exhaustive inventory."""


class StorageInventoryMetadataError(RuntimeError):
    """An object listing contains unusable inventory metadata."""


@dataclass(frozen=True, slots=True, repr=False)
class ExactObjectObservation:
    content: bytes
    etag: str


class _ExactNotModified:
    """The backend answered that a conditional read's ETag is still current."""
    __slots__ = ()

    def __repr__(self):
        return 'EXACT_NOT_MODIFIED'


EXACT_NOT_MODIFIED = _ExactNotModified()


@dataclass(frozen=True, slots=True, repr=False)
class ExactListedObject:
    key: str
    size: int


@dataclass(frozen=True, slots=True, repr=False)
class ExactListedVersion:
    key: str
    size: int
    etag: str
    modified: str


def inventory_object_size(
    obj: object,
    *,
    missing_as_zero: bool = False,
) -> int:
    """Return one validated non-negative object size.

    ``list_objects`` deliberately preserves an absent backend ``Size`` as
    ``None`` so callers that use it as a mutation or resource bound can fail
    closed.  Purely informational legacy payloads may retain their historical
    zero fallback by opting into ``missing_as_zero``.  Other malformed values
    (including ``bool``, strings, and negative integers) are never emitted or
    used in arithmetic.
    """

    if not isinstance(obj, dict):
        raise StorageInventoryMetadataError("object inventory entry is malformed")
    size = obj.get("Size")
    if size is None and missing_as_zero:
        return 0
    if type(size) is not int or size < 0:
        raise StorageInventoryMetadataError(
            "object inventory size metadata is invalid"
        )
    return size


def _redact_proxy_errors(func):
    """P12-3 R8 (#268) : frontière de redaction des erreurs S3 sortantes.

    Une ``ProxyConnectionError`` botocore embarque l'URL proxy BRUTE
    (potentiellement porteuse de credentials). ``e.args`` n'est réécrit que
    quand la redaction change le texte — type, traceback et attributs
    (``ClientError.response``) préservés, chemin nominal inchangé, exception
    toujours propagée (fail-closed). Tous les consommateurs aval de
    ``str(e)`` (outils MCP, consolidateur, sondes /health et system_health,
    logs) héritent du message assaini. Miroir du décorateur du service
    graph-memory embarqué.
    """
    import functools

    @functools.wraps(func)
    async def wrapper(*args, **kwargs):
        try:
            return await func(*args, **kwargs)
        except Exception as e:
            redacted = redact_proxy_secrets(str(e))
            if redacted != str(e):
                e.args = (redacted,)
            raise

    return wrapper


def _remove_expect_header_for_empty_s3_body(model, params, **kwargs) -> None:
    """Do not negotiate ``100-continue`` for a positively empty S3 body.

    Botocore adds ``Expect: 100-continue`` to every file-like S3 PUT/POST,
    including a zero-byte body.  Some S3-compatible servers can then leave a
    duplicate final response on the persistent connection; the next PUT waits
    for its read timeout despite the object having been stored.  Removing the
    unnecessary header before signing avoids that ambiguity while preserving
    Botocore's normal behavior for every non-empty or indeterminate body.

    This client-local handler mirrors Botocore's upstream empty-body predicate
    without enabling its process-global experimental environment flag.
    """

    body = params.get("body")
    if not hasattr(body, "read") or determine_content_length(body) != 0:
        return
    headers = params.get("headers")
    if isinstance(headers, dict):
        headers.pop("Expect", None)


def _register_empty_s3_continue_guard(client) -> None:
    """Run the empty-body guard after Botocore's generic S3 header handler."""

    client.meta.events.register_last(
        "before-call.s3",
        _remove_expect_header_for_empty_s3_body,
        unique_id=_EMPTY_CONTINUE_HANDLER_ID,
    )


class S3ConfigurationError(ValueError):
    """Required S3 setting is absent; raised before any client or request exists."""


_REQUIRED_S3_SETTINGS = (
    ("s3_endpoint_url", "S3_ENDPOINT_URL"),
    ("s3_access_key_id", "S3_ACCESS_KEY_ID"),
    ("s3_secret_access_key", "S3_SECRET_ACCESS_KEY"),
    ("s3_bucket_name", "S3_BUCKET_NAME"),
)


def _require_s3_settings(settings) -> None:
    # #823: Hivemind bundles no object-storage server, so an empty setting can
    # only mean the operator has not pointed it at external S3 yet. Fail with
    # the fix instead of botocore's opaque "Invalid endpoint".
    missing = [env for attr, env in _REQUIRED_S3_SETTINGS
               if not str(getattr(settings, attr, "") or "").strip()]
    if missing:
        raise S3ConfigurationError(
            f"S3 storage is not configured: set {', '.join(missing)} to an external S3 "
            "service meeting docs/S3_DESTINATION_ADMISSION.md. "
            "Hivemind bundles no S3 server; see docs/DEPLOYMENT.md."
        )


def _is_marker(row):
    """A zero-byte key ending in ``/``: a directory marker some providers leave
    after a DELETE (QNAP Qobjects). Hivemind never writes such a key."""
    return type(row) is dict and row.get("Size") == 0 and str(row.get("Key", "")).endswith("/")


def _listed_page(call, *, encoding=True, drop_markers=True, **kwargs):
    """One ListObjectsV2 page with keys as Hivemind wrote them (#1827).

    On S3 (``encoding=True``) the request asks for URL encoding, so every key
    and common prefix is decoded here exactly once: botocore decodes only an
    ``EncodingType`` it inserted itself, and a provider that encodes without
    echoing it (QNAP Qobjects answers ``%3A`` for ``:``) is covered the same
    way. The local SQLite adapter neither takes nor needs it. Directory
    markers are dropped and logged unless the caller needs the physical rows
    for its pagination checks and skips them itself.
    """
    from urllib.parse import unquote
    if not encoding:
        unquote = lambda value: value
        page = call(**kwargs)
    else:
        page = call(EncodingType="url", **kwargs)
    if type(page) is not dict:
        return page
    rows = page.get("Contents")
    if type(rows) is list:
        kept = []
        for row in rows:
            if type(row) is dict and type(row.get("Key")) is str:
                row = dict(row, Key=unquote(row["Key"]))
            if drop_markers and _is_marker(row):
                logger.info("storage_listing marker_ignored key=%s", row["Key"])
                continue
            kept.append(row)
        page["Contents"] = kept
    prefixes = page.get("CommonPrefixes")
    if type(prefixes) is list:
        page["CommonPrefixes"] = [dict(cp, Prefix=unquote(cp["Prefix"])) if type(cp) is dict and type(cp.get("Prefix")) is str else cp
                                  for cp in prefixes]
    return page

class StorageService:
    """
    Service S3 supportant deux modes de signature : ``dual`` (Dell ECS
    Cloud Temple, SigV2+SigV4) et ``sigv4`` (MinIO / AWS / autres).

    En mode ``sigv4``, ``_client_data`` et ``_client_meta`` pointent
    vers le même client SigV4. En mode ``dual``, ce sont deux clients
    distincts (SigV2 pour les données, SigV4 pour les métadonnées).

    Attributes:
        bucket: Nom du bucket S3
        signature_mode: 'dual' ou 'sigv4'
        _client_data: Client boto3 pour PUT/GET/DELETE/COPY
        _client_meta: Client boto3 pour HEAD/LIST
    """

    # #1827: ListObjectsV2 URL-encoding negotiation; the SQLite adapter has none.
    _LISTING_ENCODING = True

    def __init__(self, settings=None):
        # An explicit settings object targets another bucket (D2 restore proof only).
        settings = settings if settings is not None else get_settings()
        require_s3_backend(settings)
        _require_s3_settings(settings)

        self.bucket = settings.s3_bucket_name
        self._endpoint = settings.s3_endpoint_url
        self.signature_mode = settings.s3_signature_mode

        # LM2-15 fix : configuration optionnelle du chiffrement at-rest S3.
        # Appliqué à chaque put_object via _sse_kwargs(). None par défaut
        # pour ne pas casser les déploiements Dell ECS (qui ne supportent
        # pas tous SSE-S3) et MinIO sans config KMS.
        self._sse = (settings.s3_sse or "").strip() or None
        self._sse_kms_key_id = (settings.s3_sse_kms_key_id or "").strip() or None
        if self._sse:
            logger.info(
                "StorageService: S3 Server-Side Encryption enabled (%s%s)",
                self._sse,
                f", kms_key={self._sse_kms_key_id}" if self._sse_kms_key_id else "",
            )

        # ── Proxy HTTP sortant (optionnel) ────────────────────
        # Utilise PROXY_URL (variable custom) plutôt que HTTP_PROXY/HTTPS_PROXY
        # pour éviter d'affecter toutes les libs Python qui lisent les vars d'env OS.
        proxy_url = settings.proxy_url
        # Format botocore/requests : {"http": url, "https": url}
        _proxies: dict[str, str] | None = (
            {"http": proxy_url, "https": proxy_url} if proxy_url else None
        )

        # ── Client SigV4 — toujours instancié ─────────────────
        # Utilisé pour HEAD/LIST en mode "dual", et pour TOUT en mode "sigv4".
        # payload_signing_enabled=False : optimisation réseau (pas de
        # hash du body), supporté par Dell ECS, MinIO et AWS S3.
        config_v4 = Config(
            region_name=settings.s3_region_name,
            signature_version="s3v4",
            s3={
                "addressing_style": "path",
                "payload_signing_enabled": False,
            },
            retries={"max_attempts": 3, "mode": "adaptive"},
            **({"proxies": _proxies} if _proxies else {}),
        )
        client_v4 = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            aws_access_key_id=settings.s3_access_key_id,
            aws_secret_access_key=settings.s3_secret_access_key,
            config=config_v4,
        )
        _register_empty_s3_continue_guard(client_v4)

        if self.signature_mode == "dual":
            # ── Client SigV2 — pour PUT/GET/DELETE/COPY (données) ─
            # Dell ECS exige SigV2 pour les opérations de données,
            # sinon on obtient XAmzContentSHA256Mismatch.
            config_v2 = Config(
                region_name=settings.s3_region_name,
                signature_version="s3",  # SigV2 legacy
                s3={"addressing_style": "path"},  # Path-style obligatoire CT
                retries={"max_attempts": 3, "mode": "adaptive"},
                **({"proxies": _proxies} if _proxies else {}),
            )
            self._client_data = boto3.client(
                "s3",
                endpoint_url=settings.s3_endpoint_url,
                aws_access_key_id=settings.s3_access_key_id,
                aws_secret_access_key=settings.s3_secret_access_key,
                config=config_v2,
            )
            _register_empty_s3_continue_guard(self._client_data)
            self._client_meta = client_v4
        else:
            # Mode "sigv4" — un seul client pour toutes les opérations.
            self._client_data = client_v4
            self._client_meta = client_v4

        # A separate, lazy single-attempt client leaves every legacy path intact.
        data_config = config_v2 if self.signature_mode == "dual" else config_v4
        self._exact_config = data_config.merge(Config(
            retries={"total_max_attempts": 1, "mode": "standard"},
            connect_timeout=5, read_timeout=30,
        ))
        self._exact_client_kwargs = dict(
            endpoint_url=settings.s3_endpoint_url,
            aws_access_key_id=settings.s3_access_key_id,
            aws_secret_access_key=settings.s3_secret_access_key,
            config=self._exact_config,
        )
        self._exact_meta_kwargs = {**self._exact_client_kwargs, "config": config_v4.merge(Config(
            retries={"total_max_attempts": 1, "mode": "standard"},
            connect_timeout=5, read_timeout=30,
        ))}
        self._initialize_exact_io()

        logger.info(
            "StorageService initialized — bucket=%s endpoint=%s signature_mode=%s",
            self.bucket,
            self._endpoint,
            self.signature_mode,
        )
        if proxy_url:
            # P12-3 R2 (#268) : PROXY_URL est potentiellement porteuse de
            # credentials — ne logguer que l'origine scheme://host:port.
            logger.info(
                "StorageService: S3 requests via proxy %s",
                display_proxy_url(proxy_url),
            )

    def _initialize_exact_io(self):
        """Backend-independent exact-I/O ownership state."""
        self._exact_client = None
        self._exact_meta_client = None
        self._exact_client_lock = threading.Lock()
        self._exact_pending = set()
        # Snapshot keys this process submitted: None while unsettled or failed,
        # (size, sha256) once verified. A key is never submitted twice.
        self._snapshot_keys = {}
        self._exact_closing = False
        self._exact_close_task = None


    # ─────────────────────────────────────────────────────────────
    # Helpers async — wrappent les appels synchrones boto3
    # ─────────────────────────────────────────────────────────────

    async def _run(self, func, *args, **kwargs):
        """Exécute une fonction synchrone dans un thread executor."""
        from hivemind_inference.owned_calls import OwnedCalls
        if not hasattr(self, '_legacy_calls'):
            self._legacy_calls = OwnedCalls(role='core')
        return await self._legacy_calls.call(func, *args, **kwargs)

    async def close_legacy_io(self):
        from hivemind_inference.owned_calls import OwnedCalls
        if not hasattr(self, '_legacy_calls'):
            self._legacy_calls = OwnedCalls(role='core')
        await self._legacy_calls.close((self._client_data, self._client_meta))

    @staticmethod
    def _exact_inputs(key, max_bytes):
        if type(max_bytes) is not int or not 1 <= max_bytes <= 32 * 1024 * 1024:
            raise ExactStorageIOError("exact_io_bound")
        if type(key) is not str or not key or any(ord(c) < 32 or ord(c) == 127 for c in key):
            raise ExactStorageIOError("exact_io_key")
        try:
            encoded = key.encode("utf-8")
        except UnicodeError:
            encoded = None
        if encoded is None or len(encoded) > 1024:
            raise ExactStorageIOError("exact_io_key")

    def _owned_exact_client(self, *, metadata=False):
        # Construction happens in the producer's redaction boundary.
        separate = metadata and self.signature_mode == "dual"
        attribute = "_exact_meta_client" if separate else "_exact_client"
        with self._exact_client_lock:
            client = getattr(self, attribute)
            if client is None:
                kwargs = self._exact_meta_kwargs if separate else self._exact_client_kwargs
                client = boto3.client("s3", **kwargs)
                try:
                    _register_empty_s3_continue_guard(client)
                except Exception:
                    client.close()
                    raise
                setattr(self, attribute, client)
            return client

    def _submit_exact(self, work, *, mutation_key=None, settled_by_owner=False):
        if self._exact_closing:
            raise ExactStorageIOError("exact_io_closed")
        from hivemind_inference.selective_maintenance import effect_context, run_effect, object_scope
        call = partial(sanitized_work, work)
        if mutation_key is not None:
            context = effect_context('core')
            call = partial(context.run, run_effect, 'core', object_scope(mutation_key), call,
                           settled_by_owner=settled_by_owner)
        future = asyncio.get_running_loop().run_in_executor(None, call)
        self._exact_pending.add(future)
        def complete(done):
            self._exact_pending.discard(done)
            if not done.cancelled():
                done.exception()  # No unobserved raw/backend exception diagnostic.
        future.add_done_callback(complete)
        return future

    @staticmethod
    def _exact_etag(value):
        if type(value) is not str or not 1 <= len(value) <= 512 or any(not 32 <= ord(c) <= 126 for c in value):
            raise ExactStorageIOError("exact_io_etag")
        return value

    def _read_exact(self, key, max_bytes, observation=False, if_none_match=None):
        request = dict(Bucket=self.bucket, Key=key)
        if if_none_match is not None:
            request["IfNoneMatch"] = if_none_match
        try:
            response = self._owned_exact_client().get_object(**request)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code in {"NoSuchKey", "404"}:
                return None
            # Only an explicit 304 to our own condition says "unchanged"; any
            # other refusal stays a backend failure.
            if if_none_match is not None and (code in {"304", "NotModified"} or
                    exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 304):
                return EXACT_NOT_MODIFIED
            raise
        if not isinstance(response, dict):
            raise ExactStorageIOError("exact_io_body")
        body = response.get("Body")
        if body is None or not callable(getattr(body, "close", None)):
            raise ExactStorageIOError("exact_io_body")
        try:
            etag = self._exact_etag(response.get("ETag")) if observation else None
            if not callable(getattr(body, "read", None)):
                raise ExactStorageIOError("exact_io_body")
            length = response.get("ContentLength")
            if "ContentLength" in response and (type(length) is not int or length < 0):
                raise ExactStorageIOError("exact_io_length")
            if length is not None and length > max_bytes:
                raise ExactStorageIOError("exact_io_limit")
            result = bytearray()
            while True:
                amount = min(65536, max_bytes - len(result) + 1)
                chunk = body.read(amount)
                if type(chunk) is not bytes or len(chunk) > amount:
                    raise ExactStorageIOError("exact_io_chunk")
                if not chunk:
                    break
                result.extend(chunk)
                if len(result) > max_bytes:
                    raise ExactStorageIOError("exact_io_limit")
            if length is not None and len(result) != length:
                raise ExactStorageIOError("exact_io_length")
            content = bytes(result)
            return ExactObjectObservation(content, etag) if observation else content
        finally:
            failed = sys.exc_info()[0] is not None
            try:
                body.close()
            except Exception:
                if not failed:
                    raise

    async def _wait_exact_read(self,future):
        return await _wait_exact_read(future)

    async def read_exact_bytes(self, key, *, max_bytes):
        """Read exact bounded bytes; only this worker owns and closes the Body."""
        self._exact_inputs(key, max_bytes)
        future = self._submit_exact(partial(self._read_exact, key, max_bytes))
        return await self._wait_exact_read(future)

    async def allocate_fresh_bucket(self, allocation_id, *, region, prefix='hivemind-'):
        """Allocate only the offline installer's new UUID target, never adopt one.

        This is not exclusion for migration. Uncertain SDK outcomes are terminal
        to the caller, which must retain its pre-submission private intent.
        #1827: no duplicate-create probe (QNAP Qobjects and AWS us-east-1 accept
        one). Novelty rests on the fresh UUID4 name, known absence before the
        single create, and the caller's empty inventory and exact claim checks.
        """
        await self.allocate_portable_bucket(allocation_id, region=region, prefix=prefix)

    async def allocate_portable_bucket(self, allocation_id, *, region, prefix='hivemind-'):
        """One CreateBucket, never a duplicate-create novelty probe or reset."""
        from uuid import UUID
        import re
        try:
            value = UUID(allocation_id)
            if (str(value) != allocation_id or value.version != 4
                    or type(prefix) is not str or not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,29}-', prefix)
                    or self.bucket != prefix + value.hex
                    or type(region) is not str or not region):
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise ExactStorageIOError('fresh_install_target') from None
        def allocate():
            client = self._owned_exact_client(metadata=True)
            try:
                client.head_bucket(Bucket=self.bucket)
            except ClientError as exc:
                if exc.response.get('ResponseMetadata', {}).get('HTTPStatusCode') != 404:
                    raise ExactStorageIOError('fresh_install_bucket_unknown') from None
            else:
                raise ExactStorageIOError('fresh_install_bucket_exists')
            kwargs = dict(Bucket=self.bucket)
            if region != 'us-east-1':
                kwargs['CreateBucketConfiguration'] = dict(LocationConstraint=region)
            client.create_bucket(**kwargs)
        await self._wait_exact_read(self._submit_exact(allocate))

    async def check_incomplete_uploads(self):
        from .s3_destination import check_incomplete_uploads
        return await self._wait_exact_read(self._submit_exact(lambda: check_incomplete_uploads(
            self._owned_exact_client(metadata=True), self.bucket)))

    async def read_exact_observation(self, key, *, max_bytes):
        """Same-response bytes/ETag; neither denotes remote quiescence."""
        self._exact_inputs(key, max_bytes)
        return await self._wait_exact_read(self._submit_exact(partial(self._read_exact, key, max_bytes, True)))

    async def read_exact_observation_if_changed(self, key, *, max_bytes, etag):
        """Conditional same-response observation against one known ETag (#1704).

        ``EXACT_NOT_MODIFIED`` only when the backend reports ``etag`` is still
        the key's current ETag; otherwise exactly ``read_exact_observation``. A
        backend ignoring ``If-None-Match`` simply returns the full observation.
        """
        self._exact_inputs(key, max_bytes)
        etag = self._exact_etag(etag)
        return await self._wait_exact_read(self._submit_exact(partial(self._read_exact, key, max_bytes, True, etag)))

    def begin_exact_put(self, key, content, *, max_bytes, content_type):
        """Start one local call; neither success nor error settles remote effects."""
        return self._begin_exact_put(key, content, max_bytes, content_type, {})

    def begin_conditional_put(self, key, content, *, max_bytes, content_type,
                              if_match=None, if_none_match=None):
        """One explicit predecessor condition; backend qualification is external."""
        if (if_match is None) == (if_none_match is None):
            raise ExactStorageIOError("exact_io_condition")
        if if_match is not None:
            try:
                condition = {"IfMatch": self._exact_etag(if_match)}
            except ExactStorageIOError:
                raise ExactStorageIOError("exact_io_condition") from None
        else:
            if type(if_none_match) is not str or if_none_match != "*":
                raise ExactStorageIOError("exact_io_condition")
            condition = {"IfNoneMatch": "*"}
        return self._begin_exact_put(key, content, max_bytes, content_type, condition)

    def _begin_exact_put(self, key, content, max_bytes, content_type, condition):
        self._exact_inputs(key, max_bytes)
        if type(content) is not bytes or len(content) > max_bytes:
            raise ExactStorageIOError("exact_io_bytes")
        if type(content_type) is not str or content_type not in {"application/json", "application/octet-stream", "application/x-ndjson", "text/plain; charset=utf-8"}:
            raise ExactStorageIOError("exact_io_content_type")
        logical = key
        def put():
            try:
                client = self._owned_exact_client()
                from .job_fence import run_worker_effect
                run_worker_effect(lambda: client.put_object(
                    Bucket=self.bucket, Key=key, Body=content,
                    ContentType=content_type, **self._sse_kwargs(), **condition,
                ), logical, content, 'put')
            except ClientError as exc:
                if condition and exc.response.get("Error", {}).get("Code") in {"PreconditionFailed", "412"}:
                    raise ExactStorageIOError("exact_io_condition_failed") from None
                raise
        _notify_space_meta_write(logical)
        handle = LocalPutHandle(self, self._submit_exact(put, mutation_key=key), submitted_key=key)
        _notify_space_meta_write_when_settled(logical, handle._future)
        return handle

    def begin_conditional_delete(self, key, *, if_match):
        """Owned local conditional call; qualification and settlement remain external."""
        self._exact_inputs(key, 1)
        condition = self._exact_etag(if_match)
        logical = key
        def delete():
            try:
                client = self._owned_exact_client()
                from .job_fence import run_worker_effect
                run_worker_effect(lambda: client.delete_object(Bucket=self.bucket, Key=key, IfMatch=condition),
                                  logical, None, 'delete')
            except ClientError as exc:
                if exc.response.get('Error', {}).get('Code') in {'PreconditionFailed', '412'}:
                    raise ExactStorageIOError('exact_io_condition_failed') from None
                raise
        _notify_space_meta_write(logical)
        handle = LocalPutHandle(self, self._submit_exact(delete, mutation_key=key), submitted_key=key)
        _notify_space_meta_write_when_settled(logical, handle._future)
        return handle

    async def read_exact_attributes(self, key, *, if_match):
        """Attributes of the observed revision, for explicit migration capture."""
        self._exact_inputs(key, 1)
        self._exact_etag(if_match)
        def read():
            try:
                response = self._owned_exact_client(metadata=True).head_object(
                    Bucket=self.bucket, Key=key, IfMatch=if_match)
            except ClientError as error:
                if error.response.get('Error', {}).get('Code') in ('NoSuchKey', '404', '412', 'PreconditionFailed'):
                    return None
                raise
            if response.get('ETag') != if_match:
                return None
            metadata = response.get('Metadata', {})
            content_type = response.get('ContentType', 'application/octet-stream')
            if (type(metadata) is not dict or type(content_type) is not str
                    or any(type(k) is not str or type(v) is not str for k, v in metadata.items())):
                raise ExactStorageIOError('exact_io_backend')
            return dict(content_type=content_type, metadata=metadata)
        return await self._wait_exact_read(self._submit_exact(read))

    async def list_exact_page(self, prefix, *, start_after, max_keys):
        """One physical page in S3 key order, resumable across processes.

        ``StartAfter`` is used instead of a continuation token so a crashed
        caller can resume from its last durable key. Keys must strictly
        increase; the ETag and LastModified are change detectors only, never
        content checksums. Returns ``(rows, truncated)``.
        """
        if prefix != "":
            self._exact_inputs(prefix, 1)
        if start_after != "":
            self._exact_inputs(start_after, 1)
        if type(max_keys) is not int or not 1 <= max_keys <= 1000:
            raise ExactStorageIOError("exact_io_inventory")
        def page():
            # A truncated page may hold only directory markers (#1827, review
            # F3). Callers resume from their last returned key, so such pages
            # are consumed here, bounded, until logical rows or the end.
            previous = start_after
            for _ in range(64):
                kwargs = dict(Bucket=self.bucket, Prefix=prefix, MaxKeys=max_keys)
                if previous:
                    kwargs["StartAfter"] = previous
                response = _listed_page(self._owned_exact_client(metadata=True).list_objects_v2,
                                        encoding=self._LISTING_ENCODING, drop_markers=False, **kwargs)
                if type(response) is not dict or type(response.get("IsTruncated")) is not bool:
                    raise ExactStorageIOError("exact_io_inventory")
                rows = response.get("Contents", [])
                if type(rows) is not list or len(rows) > max_keys or (response["IsTruncated"] and not rows):
                    raise ExactStorageIOError("exact_io_inventory")
                result = []
                for row in rows:
                    if type(row) is not dict:
                        raise ExactStorageIOError("exact_io_inventory")
                    key, size, modified = row.get("Key"), row.get("Size"), row.get("LastModified")
                    if (type(key) is not str or not key.startswith(prefix)
                            or key.encode("utf-8") <= previous.encode("utf-8")
                            or type(size) is not int or not 0 <= size <= 2**63 - 1):
                        raise ExactStorageIOError("exact_io_inventory")
                    try:
                        self._exact_inputs(key, 1)
                    except ExactStorageIOError:
                        raise ExactStorageIOError("exact_io_inventory") from None
                    previous = key  # the physical order advances over markers too
                    if _is_marker(row):
                        logger.info("storage_listing marker_ignored key=%s", key)
                        continue
                    if not hasattr(modified, "isoformat"):
                        raise ExactStorageIOError("exact_io_inventory")
                    try:
                        etag = self._exact_etag(row.get("ETag"))
                    except ExactStorageIOError:
                        raise ExactStorageIOError("exact_io_inventory") from None
                    result.append(ExactListedVersion(key, size, etag, modified.isoformat()))
                if result or not response["IsTruncated"]:
                    return tuple(result), response["IsTruncated"]
            raise ExactStorageIOError("exact_io_inventory")
        return await self._wait_exact_read(self._submit_exact(page))

    async def read_exact_range(self, key, *, offset, length, if_match):
        """Exactly ``length`` bytes at ``offset`` of the object version ``if_match``.

        A replaced object refuses with ``exact_io_condition_failed`` so slices
        of one logical read can never mix two versions. Missing returns None.
        """
        self._exact_inputs(key, length)
        if type(offset) is not int or offset < 0:
            raise ExactStorageIOError("exact_io_bound")
        condition = self._exact_etag(if_match)
        def read():
            try:
                response = self._owned_exact_client().get_object(
                    Bucket=self.bucket, Key=key, Range=f"bytes={offset}-{offset + length - 1}", IfMatch=condition)
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code")
                if code in {"NoSuchKey", "404"}:
                    return None
                if code in {"PreconditionFailed", "412"}:
                    raise ExactStorageIOError("exact_io_condition_failed") from None
                raise
            if not isinstance(response, dict) or response.get("Body") is None:
                raise ExactStorageIOError("exact_io_body")
            body = response["Body"]
            try:
                result = bytearray()
                while len(result) <= length:
                    chunk = body.read(min(65536, length - len(result) + 1))
                    if type(chunk) is not bytes:
                        raise ExactStorageIOError("exact_io_chunk")
                    if not chunk:
                        break
                    result.extend(chunk)
                if len(result) != length:
                    raise ExactStorageIOError("exact_io_length")
                return bytes(result)
            finally:
                body.close()
        return await self._wait_exact_read(self._submit_exact(read))

    async def read_authority_snapshot(self, key, *, size, sha256, max_bytes):
        """Read one snapshot revision, bounded and checked against its manifest digest."""
        import re
        if (type(key) is not str or not re.fullmatch(r'_system/authority/snapshots/[A-Za-z0-9._-]+', key)
                or type(size) is not int or type(max_bytes) is not int
                or not 0 < size <= min(max_bytes, self._snapshot_max_bytes)
                or max_bytes > 5 * 1024**4
                or type(sha256) is not str or not re.fullmatch(r'[0-9a-f]{64}', sha256)):
            raise ExactStorageIOError('exact_io_bound')
        self._exact_inputs(key, 1)
        data, digest = await self._read_snapshot_payload(key, size)
        if digest != sha256:
            raise ExactStorageIOError('exact_io_backend')
        return bytes(data)

    async def _read_snapshot_payload(self, key, size):
        import hashlib
        def observe():
            head = self._owned_exact_client(metadata=True).head_object(Bucket=self.bucket, Key=key)
            if type(head.get('ContentLength')) is not int or head['ContentLength'] != size:
                raise ExactStorageIOError('exact_io_length')
            return self._exact_etag(head.get('ETag'))
        etag = await self._wait_exact_read(self._submit_exact(observe))
        chunks, digest = bytearray(), hashlib.sha256()
        for offset in range(0, size, 8 * 1024**2):
            part = await self.read_exact_range(key, offset=offset,
                length=min(8 * 1024**2, size - offset), if_match=etag)
            if part is None:
                raise ExactStorageIOError('exact_io_body')
            chunks.extend(part)
            digest.update(part)
        return chunks, digest.hexdigest()

    async def publish_authority_snapshot(self, key, data):
        """Publish one object of a snapshot attempt and verify its complete readback.

        The key names its attempt (timestamp and fresh UUID4) and is claimed
        before any I/O: this process never submits it twice, whatever the
        outcome, so a late completion can only land on its own attempt's key.
        No S3 condition is required. A manifest may list only objects this
        process verified for the same attempt, so it can never precede them.
        """
        import hashlib
        match = _SNAPSHOT_KEY.fullmatch(key) if type(key) is str else None
        if match is None or type(data) is not bytes or not 0 < len(data) <= self._snapshot_max_bytes:
            raise ExactStorageIOError('exact_io_bytes')
        if key in self._snapshot_keys:
            raise ExactStorageIOError('exact_io_key')
        manifest = (match[1] or match[2]) == '.manifest.json'
        if manifest:
            base = key.removesuffix('.manifest.json') + '.'
            try:
                rows = json.loads(data)['objects']
                if type(rows) is not list or not rows or any(
                        type(row) is not dict or type(row.get('key')) is not str
                        or not row['key'].startswith(base) or type(row.get('size')) is not int
                        or self._snapshot_keys.get(row['key']) != (row['size'], row.get('sha256'))
                        for row in rows):
                    raise ValueError
            except (ValueError, TypeError, KeyError, UnicodeError):
                raise ExactStorageIOError('exact_io_bytes') from None
        self._exact_inputs(key, 1)
        self._snapshot_keys[key] = None
        expected = hashlib.sha256(data).hexdigest()
        content_type = 'application/json' if manifest else 'application/octet-stream'
        future = self._submit_exact(partial(self._publish_snapshot_object, key, data, expected, content_type),
                                    mutation_key=key)
        try:
            result = await asyncio.shield(future)
        except asyncio.CancelledError:
            await _finish_local((future,))
            raise
        if result != expected:
            raise ExactStorageIOError('exact_io_backend')
        self._snapshot_keys[key] = (len(data), expected)
        return result

    _snapshot_max_bytes = 5 * 1024**4

    def _publish_snapshot_object(self, key, data, expected, content_type):
        import hashlib
        try:
            self._owned_exact_client(metadata=True).head_object(Bucket=self.bucket, Key=key)
        except ClientError as error:
            if error.response.get('Error', {}).get('Code') not in ('404', 'NoSuchKey', 'NotFound'):
                raise
        else:
            # Never reassigned: an object already at this key is refused, never replaced.
            raise ExactStorageIOError('exact_io_condition_failed')
        client = self._owned_exact_client()
        part_size = max(8 * 1024**2, (len(data) + 9999) // 10000)
        upload = None
        verified = False
        try:
            response = client.create_multipart_upload(Bucket=self.bucket, Key=key,
                ContentType=content_type, **self._sse_kwargs())
            upload = response['UploadId']
            if type(upload) is not str or not upload:
                upload = None
                raise ExactStorageIOError('exact_io_backend')
            parts = []
            for number, offset in enumerate(range(0, len(data), part_size), 1):
                response = client.upload_part(Bucket=self.bucket, Key=key, UploadId=upload,
                    PartNumber=number, Body=data[offset:offset + part_size])
                etag = self._exact_etag(response.get('ETag'))
                parts.append(dict(PartNumber=number, ETag=etag))
            response = client.complete_multipart_upload(Bucket=self.bucket, Key=key, UploadId=upload,
                MultipartUpload=dict(Parts=parts))
            etag = self._exact_etag(response.get('ETag'))
            head = self._owned_exact_client(metadata=True).head_object(Bucket=self.bucket, Key=key, IfMatch=etag)
            if (head.get('ETag') != etag or type(head.get('ContentLength')) is not int
                    or head['ContentLength'] != len(data)):
                raise ExactStorageIOError('exact_io_backend')
            digest = hashlib.sha256()
            for offset in range(0, len(data), 8 * 1024**2):
                size = min(8 * 1024**2, len(data) - offset)
                end = offset + size - 1
                response = client.get_object(Bucket=self.bucket, Key=key, IfMatch=etag,
                                             Range=f'bytes={offset}-{end}')
                body = response.get('Body')
                if body is None:
                    raise ExactStorageIOError('exact_io_body')
                try:
                    if (response.get('ETag') != etag or response.get('ContentRange') !=
                            f'bytes {offset}-{end}/{len(data)}'):
                        raise ExactStorageIOError('exact_io_backend')
                    count = 0
                    while True:
                        chunk = body.read(min(65536, size - count + 1))
                        if type(chunk) is not bytes:
                            raise ExactStorageIOError('exact_io_chunk')
                        if not chunk:
                            break
                        count += len(chunk)
                        if count > size:
                            raise ExactStorageIOError('exact_io_length')
                        digest.update(chunk)
                    if count != size:
                        raise ExactStorageIOError('exact_io_length')
                finally:
                    body.close()
            if digest.hexdigest() != expected:
                raise ExactStorageIOError('exact_io_backend')
            verified = True
            return expected
        finally:
            # Any failure, including an uncertain completion, tries to abort
            # this attempt's own upload. Objects are never deleted here: an
            # unverified object stays, unmanifested, under its attempt's key.
            if upload is not None and not verified:
                try:
                    client.abort_multipart_upload(Bucket=self.bucket, Key=key, UploadId=upload)
                except Exception:
                    pass

    async def list_exact_objects(self, prefix, *, max_objects):
        """Complete bounded critical listing; legacy list_objects is unchanged."""
        return await self._list_exact_objects_physical(prefix,max_objects=max_objects)

    async def _list_exact_objects_physical(self, prefix, *, max_objects):
        if prefix != "":
            # The empty prefix is the complete-bucket inventory (D2 backup/restore).
            self._exact_inputs(prefix, 1)
        if type(max_objects) is not int or not 1 <= max_objects <= 100000:
            raise ExactStorageIOError("exact_io_inventory")
        def listing():
            result, keys, cursors = [], set(), set()
            cursor = None
            client = self._owned_exact_client(metadata=True)
            while True:
                capacity = min(1000, max_objects - len(result) + 1)
                kwargs = dict(Bucket=self.bucket, Prefix=prefix, MaxKeys=capacity)
                if cursor is not None:
                    kwargs["ContinuationToken"] = cursor
                page = _listed_page(client.list_objects_v2, encoding=self._LISTING_ENCODING, drop_markers=False, **kwargs)
                if type(page) is not dict or type(page.get("IsTruncated")) is not bool:
                    raise ExactStorageIOError("exact_io_inventory")
                rows = page.get("Contents", [])
                if type(rows) is not list or len(rows) > capacity or (page["IsTruncated"] and not rows):
                    raise ExactStorageIOError("exact_io_inventory")
                for row in rows:
                    if type(row) is not dict:
                        raise ExactStorageIOError("exact_io_inventory")
                    if _is_marker(row):
                        logger.info("storage_listing marker_ignored key=%s", row["Key"])
                        continue
                    key, size = row.get("Key"), row.get("Size")
                    if (type(key) is not str or not key.startswith(prefix) or key in keys
                            or type(size) is not int or not 0 <= size <= 2**63 - 1):
                        raise ExactStorageIOError("exact_io_inventory")
                    try:
                        self._exact_inputs(key, 1)
                    except ExactStorageIOError:
                        raise ExactStorageIOError("exact_io_inventory") from None
                    keys.add(key)
                    result.append(ExactListedObject(key, size))
                    if len(result) > max_objects:
                        raise ExactStorageIOError("exact_io_inventory_capacity")
                if not page["IsTruncated"]:
                    return tuple(result)
                cursor = page.get("NextContinuationToken")
                if type(cursor) is not str or not cursor or len(cursor) > 4096 or cursor in cursors:
                    raise ExactStorageIOError("exact_io_inventory")
                cursors.add(cursor)
        return await self._wait_exact_read(self._submit_exact(listing))

    async def close_exact_io(self):
        """Close only owned resources after local work; never certify quiescence."""
        if self._exact_close_task is None:
            self._exact_closing = True
            async def close():
                await _finish_local(self._exact_pending)
                closed, failure = set(), None
                for client in (self._exact_client, self._exact_meta_client):
                    if client is not None and id(client) not in closed:
                        try:
                            await asyncio.get_running_loop().run_in_executor(
                                None, partial(sanitized_work, client.close),
                            )
                        except ExactStorageIOError as error:
                            failure = error
                        closed.add(id(client))
                if failure is not None:
                    raise failure
            self._exact_close_task = asyncio.create_task(close())
        await asyncio.shield(self._exact_close_task)

    # ─────────────────────────────────────────────────────────────
    # PUT — Écriture (data client)
    # ─────────────────────────────────────────────────────────────

    def _sse_kwargs(self) -> dict:
        """
        LM2-15 fix : kwargs S3 pour le chiffrement at-rest.

        Retourne ``{}`` quand SSE est désactivé pour rester compatible
        avec les déploiements Dell ECS qui ne supportent pas SSE-S3.
        Ajoute ``SSEKMSKeyId`` uniquement si SSE-KMS est activé.
        """
        if not self._sse:
            return {}
        kwargs = {"ServerSideEncryption": self._sse}
        if self._sse == "aws:kms" and self._sse_kms_key_id:
            kwargs["SSEKMSKeyId"] = self._sse_kms_key_id
        return kwargs

    @_redact_proxy_errors
    async def put(
        self, key: str, content: str, content_type: str = "text/plain; charset=utf-8"
    ) -> None:
        """
        Écrit un objet sur S3.

        Args:
            key: Clé S3 (ex: "spaces/my-space/_meta.json")
            content: Contenu texte à écrire
            content_type: Type MIME (défaut: text/plain)
        """
        from .job_fence import reject_untracked_worker_effect
        reject_untracked_worker_effect()
        _notify_space_meta_write(key)
        try:
            await self._run(
                self._client_data.put_object,
                Bucket=self.bucket,
                Key=key,
                Body=content.encode("utf-8"),
                ContentType=content_type,
                **self._sse_kwargs(),
            )
        finally:
            _notify_space_meta_write(key)

    @_redact_proxy_errors
    async def put_create_once(self, key: str, content: str, *, content_type: str = "application/json") -> bool:
        """Conditional immutable creation; never falls back to overwrite."""
        from .job_fence import reject_untracked_worker_effect
        reject_untracked_worker_effect()
        handle = self.begin_conditional_put(key, content.encode("utf8"),
            max_bytes=1024 * 1024, content_type=content_type, if_none_match="*")
        try:
            await handle.wait_local()
        except ExactStorageIOError as error:
            if str(error) == "exact_io_condition_failed":
                return False
            raise
        return True

    @_redact_proxy_errors
    async def put_json(self, key: str, data: dict) -> None:
        """
        Écrit un objet JSON sur S3.

        Args:
            key: Clé S3
            data: Dictionnaire à sérialiser en JSON
        """
        content = json.dumps(data, indent=2, ensure_ascii=False)
        await self.put(key, content, content_type="application/json")

    # ─────────────────────────────────────────────────────────────
    # GET — Lecture (data client)
    # ─────────────────────────────────────────────────────────────

    async def get(self, key: str) -> Optional[str]:
        """Return the object's text, or None for a missing key."""
        result = await self.get_with_last_modified(key)
        return None if result is None else result[0]

    @_redact_proxy_errors
    async def get_with_last_modified(self, key: str) -> tuple[str, datetime | None] | None:
        """Read text and optional modification time from a single object GET."""
        try:
            def read_and_close():
                response = self._client_data.get_object(Bucket=self.bucket, Key=key)
                try:
                    content = response['Body'].read().decode('utf-8')
                    modified = response.get('LastModified')
                    return content, modified if isinstance(modified, datetime) else None
                finally:
                    response['Body'].close()
            return await self._run(read_and_close)
        except ClientError as e:
            if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None
            raise

    @_redact_proxy_errors
    async def get_json(self, key: str) -> Optional[dict]:
        """
        Lit un objet JSON depuis S3.

        Args:
            key: Clé S3

        Returns:
            Dictionnaire désérialisé, ou None si l'objet n'existe pas
        """
        content = await self.get(key)
        if content is None:
            return None
        return json.loads(content)

    # ─────────────────────────────────────────────────────────────
    # DELETE — Suppression (data client)
    # ─────────────────────────────────────────────────────────────

    @_redact_proxy_errors
    async def delete(self, key: str) -> None:
        """
        Supprime un objet sur S3.

        Args:
            key: Clé S3
        """
        from .job_fence import reject_untracked_worker_effect
        reject_untracked_worker_effect()
        _notify_space_meta_write(key)
        try:
            await self._run(
                self._client_data.delete_object,
                Bucket=self.bucket,
                Key=key,
            )
        finally:
            _notify_space_meta_write(key)

    @_redact_proxy_errors
    async def delete_many(self, keys: list[str]) -> int:
        """
        Supprime plusieurs objets un par un.

        Note : Dell ECS ne supporte pas delete_objects (batch) avec SigV2.
        On utilise des suppressions individuelles qui fonctionnent sur
        tous les providers (Dell ECS, MinIO, AWS).

        Args:
            keys: Liste des clés S3 à supprimer

        Returns:
            Nombre d'objets supprimés
        """
        if not keys:
            return 0

        deleted = 0
        for key in keys:
            try:
                await self.delete(key)
                deleted += 1
            except Exception as e:
                # VULN-13 fix : logger les erreurs au lieu de les ignorer
                logger.warning("delete_many: failed to delete '%s': %s", key, e)

        return deleted

    # ─────────────────────────────────────────────────────────────
    # LIST — Listage (meta client)
    # ─────────────────────────────────────────────────────────────

    @_redact_proxy_errors
    async def list_objects(self, prefix: str, max_keys: int = 0, *, max_pages: int | None = None, start_after: str = "") -> list[dict]:
        """
        Liste les objets sous un préfixe S3, avec pagination automatique.

        Args:
            prefix: Préfixe S3 (ex: "spaces/my-space/live/")
            max_keys: Nombre max d'objets à retourner (0 = tous)
            max_pages: Optional hard page bound; incomplete listings raise.
            start_after: Exclusive lexical lower bound for a bounded ordered scan.

        Returns:
            Liste de dicts avec 'Key', 'Size', 'LastModified' pour chaque objet
        """
        all_objects = []
        continuation_token = None
        # A bounded inventory must also bound backend round-trips. A malformed
        # or hostile S3-compatible service can otherwise return an endless
        # sequence of empty truncated pages with fresh continuation tokens.
        page_budget: int | None = max_keys + 1 if max_keys > 0 else None
        if max_pages is not None:
            if type(max_pages) is not int or max_pages < 1:
                raise ValueError("max_pages must be a positive integer")
            page_budget = min(page_budget, max_pages) if page_budget is not None else max_pages
        seen_tokens: set[str] = set()

        while True:
            if page_budget is not None:
                if page_budget <= 0:
                    raise StorageInventoryLimitError(
                        "bounded object inventory did not converge"
                    )
                page_budget -= 1
            page_size = 1000
            if max_keys > 0:
                remaining = max_keys - len(all_objects)
                if remaining <= 0:
                    return all_objects[:max_keys]
                page_size = min(page_size, remaining)
            params = {
                "Bucket": self.bucket,
                "Prefix": prefix,
                "MaxKeys": page_size,
            }
            if continuation_token:
                params["ContinuationToken"] = continuation_token
            elif start_after:
                params["StartAfter"] = start_after

            response = await self._run(
                lambda **kw: _listed_page(self._client_meta.list_objects_v2, encoding=self._LISTING_ENCODING, **kw),
                **params,
            )

            contents = response.get("Contents", [])
            for obj in contents:
                all_objects.append(
                    {
                        "Key": obj["Key"],
                        # Preserve absent/malformed metadata for bounded callers
                        # to reject; silently normalizing it to zero would defeat
                        # every pre-GET object-size proof.
                        "Size": obj.get("Size"),
                        "LastModified": obj.get("LastModified", ""),
                    }
                )

                # Limite atteinte ?
                if max_keys > 0 and len(all_objects) >= max_keys:
                    return all_objects[:max_keys]

            # Pagination : continuer si tronqué
            if not response.get("IsTruncated", False):
                break
            next_token = response.get("NextContinuationToken")
            if (
                type(next_token) is not str
                or not next_token
                or next_token == continuation_token
                or next_token in seen_tokens
            ):
                raise StorageInventoryLimitError(
                    "object inventory pagination did not advance"
                )
            seen_tokens.add(next_token)
            continuation_token = next_token

        return all_objects

    @_redact_proxy_errors
    async def list_prefixes(
        self,
        prefix: str,
        delimiter: str = "/",
        max_prefixes: int = 0,
    ) -> list[str]:
        """
        Liste les "dossiers" (préfixes communs) sous un préfixe S3.

        Utile pour lister les espaces (chaque espace = un préfixe top-level).

        Args:
            prefix: Préfixe S3 (ex: "" pour la racine)
            delimiter: Délimiteur (défaut: '/')
            max_prefixes: Nombre max de préfixes (0 = tous)

        Returns:
            Liste des préfixes communs (ex: ["space-alpha/", "space-beta/"])
        """
        all_prefixes = []
        continuation_token = None
        raw_remaining = max_prefixes
        # Unbounded (max_prefixes=0) listings are not capped by size: a healthy
        # inventory of any size is walked in pages of at most 1000 keys. They
        # are protected by progress instead: every truncated page must carry a
        # fresh token, repeated prefixes and a run of empty truncated pages are
        # refused, so a stalled or hostile backend cannot loop forever.
        seen_tokens: set[str] = set()
        seen_prefixes: set[str] = set()
        empty_run = 0

        while True:
            page_size = 1000
            if max_prefixes > 0:
                if raw_remaining <= 0:
                    raise StorageInventoryLimitError(
                        "bounded prefix inventory was truncated"
                    )
                page_size = min(page_size, raw_remaining)
            params = {
                "Bucket": self.bucket,
                "Prefix": prefix,
                "Delimiter": delimiter,
                "MaxKeys": page_size,
            }
            if continuation_token:
                params["ContinuationToken"] = continuation_token

            response = await self._run(
                lambda **kw: _listed_page(self._client_meta.list_objects_v2, encoding=self._LISTING_ENCODING, **kw),
                **params,
            )

            common_prefixes = response.get("CommonPrefixes", [])
            if max_prefixes > 0:
                key_count = response.get("KeyCount")
                consumed = (
                    key_count
                    if type(key_count) is int and key_count >= 0
                    else len(response.get("Contents", [])) + len(common_prefixes)
                )
                # A truncated page consumes at least one unit even when a
                # malformed backend reports KeyCount=0 and no entries. This
                # closes an otherwise unbounded empty-page pagination loop.
                raw_remaining -= max(1, consumed)
            for cp in common_prefixes:
                if max_prefixes <= 0:
                    if cp["Prefix"] in seen_prefixes:
                        raise StorageInventoryLimitError(
                            "prefix inventory pagination repeated a prefix"
                        )
                    seen_prefixes.add(cp["Prefix"])
                all_prefixes.append(cp["Prefix"])
                if max_prefixes > 0 and len(all_prefixes) >= max_prefixes:
                    return all_prefixes[:max_prefixes]

            if not response.get("IsTruncated", False):
                break
            if max_prefixes > 0 and raw_remaining <= 0:
                raise StorageInventoryLimitError(
                    "bounded prefix inventory was truncated"
                )
            if max_prefixes <= 0:
                key_count = response.get("KeyCount")
                if (
                    not common_prefixes
                    and not response.get("Contents")
                    and (type(key_count) is not int or key_count <= 0)
                ):
                    empty_run += 1
                    if empty_run > _PREFIX_EMPTY_PAGE_LIMIT:
                        raise StorageInventoryLimitError(
                            "prefix inventory pagination returned only empty pages"
                        )
                else:
                    empty_run = 0
            next_token = response.get("NextContinuationToken")
            if (
                type(next_token) is not str
                or not next_token
                or next_token == continuation_token
                or (max_prefixes <= 0 and next_token in seen_tokens)
            ):
                raise StorageInventoryLimitError(
                    "prefix inventory pagination did not advance"
                )
            seen_tokens.add(next_token)
            continuation_token = next_token

        return all_prefixes

    # ─────────────────────────────────────────────────────────────
    # HEAD — Existence (meta client)
    # ─────────────────────────────────────────────────────────────

    @_redact_proxy_errors
    async def exists(self, key: str) -> bool:
        """
        Vérifie si un objet existe sur S3.

        Args:
            key: Clé S3

        Returns:
            True si l'objet existe, False sinon
        """
        try:
            await self._run(
                self._client_meta.head_object,
                Bucket=self.bucket,
                Key=key,
            )
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey"):
                return False
            raise

    # ─────────────────────────────────────────────────────────────
    # Opérations composées
    # ─────────────────────────────────────────────────────────────

    @_redact_proxy_errors
    async def list_and_get(
        self, prefix: str, exclude_keep: bool = True, *, nested: list | None = None
    ) -> list[dict]:
        """
        Liste et lit tous les objets sous un préfixe.

        Utile pour charger toutes les notes live ou tous les fichiers bank.

        Args:
            prefix: Préfixe S3
            exclude_keep: Exclure les fichiers sentinelles .keep (défaut: True)
            nested: Si fourni, les clés imbriquées sous ``prefix`` ne sont
                jamais lues ; elles y sont ajoutées (#1408).

        Returns:
            Liste de dicts {'key': str, 'content': str, 'size': int, 'last_modified': str}
        """
        objects = await self.list_objects(prefix)
        results = []

        for obj in objects:
            key = obj["Key"]

            # Exclure les sentinelles
            if exclude_keep and key.endswith(".keep"):
                continue
            if nested is not None and "/" in key[len(prefix):]:
                nested.append(key)
                continue

            size = inventory_object_size(obj, missing_as_zero=True)
            content = await self.get(key)
            if content is not None:
                results.append(
                    {
                        "key": key,
                        "content": content,
                        "size": size,
                        "last_modified": str(obj.get("LastModified", "")),
                    }
                )

        return results

    @_redact_proxy_errors
    async def copy_object(self, source_key: str, dest_key: str) -> None:
        """
        Copie un objet S3 d'une clé à une autre (même bucket).

        Utile pour les backups.

        Args:
            source_key: Clé source
            dest_key: Clé destination
        """
        from .job_fence import reject_untracked_worker_effect
        reject_untracked_worker_effect()
        copy_source = {"Bucket": self.bucket, "Key": source_key}
        _notify_space_meta_write(dest_key)
        try:
            await self._run(
                self._client_data.copy_object,
                CopySource=copy_source,
                Bucket=self.bucket,
                Key=dest_key,
                **self._sse_kwargs(),
            )
        finally:
            _notify_space_meta_write(dest_key)

    # ─────────────────────────────────────────────────────────────
    # Test de connexion
    # ─────────────────────────────────────────────────────────────

    @_redact_proxy_errors
    async def test_connection(self) -> dict:
        """
        Teste la connexion au bucket S3.

        Utilise HEAD bucket (meta client) pour vérifier l'accès.

        Returns:
            {"status": "ok", "bucket": "...", "latency_ms": ...} ou erreur
        """
        import time

        t0 = time.monotonic()
        try:
            await self._run(
                self._client_meta.head_bucket,
                Bucket=self.bucket,
            )
            latency = round((time.monotonic() - t0) * 1000, 1)
            return {
                "status": "ok",
                "bucket": self.bucket,
                "latency_ms": latency,
            }
        except ClientError as e:
            latency = round((time.monotonic() - t0) * 1000, 1)
            return {
                "status": "error",
                "bucket": self.bucket,
                # P12-3 R8 : chemin RÉCUPÉRÉ (jamais re-levé) forwardé
                # verbatim par /health (public) et system_health — redaction
                # locale obligatoire.
                "message": redact_proxy_secrets(str(e)),
                "latency_ms": latency,
            }
        except Exception as e:
            return {
                "status": "error",
                "bucket": self.bucket,
                "message": redact_proxy_secrets(str(e)),
            }


# =============================================================================
# Utilitaires pour les chemins bank
# =============================================================================


def bank_relpath(s3_key: str, space_id: str) -> str:
    """
    Extrait le chemin relatif d'un fichier bank depuis sa clé S3 complète.

    La bank supporte les sous-dossiers (v0.9.0). Le "filename" d'un fichier
    bank est son chemin relatif depuis {space_id}/bank/, pas juste le basename.

    Exemples :
        bank_relpath("presales/bank/acheteur.md", "presales")
            → "acheteur.md"
        bank_relpath("presales/bank/personaProfiles/acheteur.md", "presales")
            → "personaProfiles/acheteur.md"
        bank_relpath("presales/bank/1.MEMORY_BANK/foo.md", "presales")
            → "1.MEMORY_BANK/foo.md"

    Args:
        s3_key: Clé S3 complète du fichier
        space_id: Identifiant de l'espace

    Returns:
        Chemin relatif depuis le dossier bank/
    """
    prefix = f"{space_id}/bank/"
    if s3_key.startswith(prefix):
        relpath = s3_key[len(prefix) :]
        if relpath:
            return relpath
    # Fallback : juste le dernier segment (rétrocompat)
    return s3_key.split("/")[-1]


class SQLiteStorageService(StorageService):
    """Existing Core service and guards backed by shared local transactions."""

    _LISTING_ENCODING = False

    def __init__(self, settings=None):
        from hivemind_storage.sqlite import SQLiteObjectStore
        from .sqlite_objects import SQLiteObjects
        settings = settings if settings is not None else get_settings()
        self._store = SQLiteObjectStore(settings.sqlite_path,
            deployment_id=settings.sqlite_deployment_id, create=settings.sqlite_create,
            busy_timeout_ms=settings.sqlite_busy_timeout_ms)
        self.bucket = 'local-core'
        self._endpoint = 'sqlite'
        self.signature_mode = 'sqlite'
        self._sse = self._sse_kms_key_id = None
        self._client_data = self._client_meta = SQLiteObjects(self._store)
        self._initialize_exact_io()
        self._store_close_task = None

    def _owned_exact_client(self, *, metadata=False):
        return self._client_data

    @property
    def _snapshot_max_bytes(self):
        from hivemind_storage.sqlite import MAX_OBJECT_BYTES
        return MAX_OBJECT_BYTES

    async def _read_snapshot_payload(self, key, size):
        import hashlib
        def read():
            # The store checks length and fetches the BLOB in one read transaction.
            # The manifest provides an independent digest of the expected bytes.
            data = self._read_exact(key, size)
            if data is None:
                raise ExactStorageIOError('exact_io_body')
            if len(data) != size:
                raise ExactStorageIOError('exact_io_length')
            return data, hashlib.sha256(data).hexdigest()
        return await self._wait_exact_read(self._submit_exact(read))

    def _publish_snapshot_object(self, key, data, expected, content_type):
        """Atomically create and verify a local snapshot object without S3 multipart."""
        import hashlib
        from hivemind_storage.sqlite import MAX_OBJECT_BYTES
        revision = self._store.put(key, data, content_type=content_type, absent=True)
        observed = self._store.get(key, max_bytes=MAX_OBJECT_BYTES)
        if (observed is None or observed.revision != revision
                or hashlib.sha256(observed.content).hexdigest() != expected):
            raise ExactStorageIOError('exact_io_backend')
        return expected

    def _read_exact(self, key, max_bytes, observation=False, if_none_match=None):
        from hivemind_storage.sqlite import StoreError
        try:
            value = self._store.get(key, max_bytes=max_bytes)
        except StoreError as error:
            if str(error) == 'store_limit':
                raise ExactStorageIOError('exact_io_limit') from None
            raise
        if value is None:
            return None
        # Every local put draws a new opaque revision: equal means unchanged.
        if if_none_match is not None and value.revision == if_none_match:
            return EXACT_NOT_MODIFIED
        return ExactObjectObservation(value.content, value.revision) if observation else value.content

    async def close_legacy_io(self):
        # Seal/drain both lanes before closing the shared store, also for CLI
        # callers that historically close only their legacy storage lane.
        await self.close_exact_io()
        try:
            await super().close_legacy_io()
        finally:
            if self._store_close_task is None:
                self._store_close_task = asyncio.create_task(asyncio.to_thread(self._store.close))
            await asyncio.shield(self._store_close_task)

    async def allocate_fresh_bucket(self, allocation_id, *, region):
        raise ExactStorageIOError('fresh_install_target')


# =============================================================================
# Singleton
# =============================================================================

_storage: StorageService | None = None


def get_storage() -> StorageService:
    """Retourne le singleton StorageService."""
    global _storage
    if _storage is None:
        settings = get_settings()
        _storage = (SQLiteStorageService(settings) if settings.storage_backend == "sqlite"
                    else StorageService(settings))
    return _storage
