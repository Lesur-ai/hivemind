# -*- coding: utf-8 -*-
"""
Service Space — Gestion des espaces mémoire et des notes live.

Ce service encapsule toutes les opérations sur les espaces :
    - CRUD espaces (create, list, info, rules, summary, export, delete)
    - Notes live (write, read, search)

Chaque méthode traduit l'opération en appels S3 via StorageService.
Les outils MCP (tools/space.py, tools/live.py) délèguent ici.

Voir S3_DATA_MODEL.md pour l'arborescence S3 des espaces.
Voir MCP_TOOLS_SPEC.md pour les signatures et retours attendus.
"""

import asyncio
import base64
import hashlib
import hmac
import io
import json
import re
import secrets
import tarfile
import time
from collections import OrderedDict
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional

from . import analytics
from .core_catalog import catalog_mutation
from .storage import bank_relpath, get_storage, inventory_object_size
from .locks import get_lock_manager
from .models import SpaceMeta, mask_meta_secrets
from .memory_id import reserved_space_error
from .hivemind import hive_status_label, CorruptedStateError
from .reservation_guard import (
    assert_direct_local_allowed,
    assert_space_not_reserved,
)


# ─────────────────────────────────────────────────────────────
# Constantes
# ─────────────────────────────────────────────────────────────

# Regex de validation du space_id (alphanumérique + tirets/underscores)
SPACE_ID_REGEX = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
MAX_DISPLAY_NAME = 120


def normalize_display_name(value: str) -> str:
    """Human-facing metadata, never an identifier or storage key."""
    from unicodedata import normalize

    if type(value) is not str:
        raise ValueError("Enter a valid display name.")
    name = normalize("NFC", value.strip())
    if len(name) > MAX_DISPLAY_NAME or not name.isprintable():
        raise ValueError(f"Enter a display name of up to {MAX_DISPLAY_NAME} printable characters.")
    return name

# VULN-07 fix : limites de taille pour les contenus
MAX_RULES_SIZE = 50_000  # 50K caractères max pour les rules
MAX_DESCRIPTION_SIZE = 500  # 500 caractères max pour la description

# Ephemeral read cursors, never persisted or used as authorization.
_SPACE_CURSOR_KEY = secrets.token_bytes(32)
_SPACE_CURSOR_TTL = 3600


_CREATOR_EMPTY = {'kind': None, 'id': None, 'name': None}
_SYSTEM_CREATOR = {'kind': 'system', 'id': None, 'name': 'System'}


def _creator_reference(meta):
    value = meta.get('creator')
    if (type(value) is dict and value.get('kind') in ('user', 'agent') and type(value.get('id')) is str
            and 0 < len(value['id']) <= 128):
        return {'kind': value['kind'], 'id': value['id']}
    return None


def creator_request(meta):
    """#2810: ``(restored, archived reference)`` to resolve against the authority, or None.

    None for a personal space or unreadable metadata. Only a restored space
    offers its archived reference; any other space is read from its grant.
    """
    if type(meta) is not dict or meta.get('owner_user_id') is not None:
        return None
    restored = meta.get('catalog_restore_origin') is not None
    return restored, _creator_reference(meta) if restored else None


def personal_created_by() -> dict:
    """Personal spaces are provisioned by Hivemind for their owner."""
    return {'source': 'recorded', **_SYSTEM_CREATOR}


def created_by_view(meta, resolved=None) -> dict:
    """#2810: display the provisioning origin or creator with its provenance.

    ``resolved`` is the authority's answer for this space (``space_creators``).
    Sources, in order: a restored space (``restored``, with the archived creator
    only when valid here); the creation grant (``recorded``); local mode's
    declared name (``recorded``); the historical free label, shown as written
    (``legacy_owner``); then the identifiable tenant operator or System (``default``).
    Output only; nothing reads it for rights, search, sort or filter.
    """
    if type(meta) is not dict:
        return {}
    if meta.get('owner_user_id') is not None:
        return {'created_by': personal_created_by()}
    recorded = resolved if resolved and resolved.get('source') != 'default' else None
    if meta.get('catalog_restore_origin') is not None:
        return {'created_by': {'source': 'restored', **(recorded or _CREATOR_EMPTY)}}
    if recorded is not None:
        return {'created_by': {'source': 'recorded', **recorded}}
    local = meta.get('creator')
    if type(local) is dict and local.get('kind') == 'local' and type(local.get('name')) is str and local['name'].strip():
        return {'created_by': {'source': 'recorded', 'kind': 'local', 'id': None, 'name': local['name']}}
    legacy = meta.get('owner')
    if isinstance(legacy, str) and legacy.strip():
        return {'created_by': {'source': 'legacy_owner', 'kind': None, 'id': None, 'name': legacy}}
    return {'created_by': dict(resolved) if resolved else {'source': 'default', **_SYSTEM_CREATOR}}


async def resolved_created_by(meta) -> dict:
    """``created_by_view`` with one authority read for this space (#2810)."""
    from ..auth.context import read_authority
    from .auth_spaces import space_creators
    request = creator_request(meta)
    if request is None:
        return created_by_view(meta)
    space_id = meta.get('space_id')
    resolved = (await read_authority(space_creators, {space_id: request})).get(space_id) if type(space_id) is str else None
    return created_by_view(meta, resolved)


def _space_text(value) -> str:
    # Legacy restores can retain non-string metadata. Derive keys only; do
    # not rewrite the stored value or the legacy row representation.
    return value if isinstance(value, str) else ''


def _space_sort_key(entry: dict, sort: str) -> tuple:
    value = _space_text((entry.get('display_name') or entry['space_id']) if sort == 'name' else entry.get(sort))
    if sort in ('created_at', 'last_consolidation') and value:
        try:
            stamp = datetime.fromisoformat(value)
            value = stamp.replace(tzinfo=stamp.tzinfo or timezone.utc).astimezone(timezone.utc).isoformat()
        except (ValueError, TypeError, OverflowError):
            value = ''
    return (not bool(value), value, entry['space_id'])


def _compare_space_keys(left: tuple, right: tuple, order: str) -> int:
    # Missing values always last; ties follow the requested direction by ID.
    if left[0] != right[0]:
        return 1 if left[0] else -1
    result = (left[1:] > right[1:]) - (left[1:] < right[1:])
    return -result if order == 'desc' else result


def _encode_space_cursor(payload: dict) -> str:
    raw = json.dumps(payload, separators=(',', ':'), sort_keys=True).encode()
    mac = hmac.new(_SPACE_CURSOR_KEY, raw, hashlib.sha256).digest()[:16]
    return '.'.join(base64.urlsafe_b64encode(part).rstrip(b'=').decode() for part in (raw, mac))


def _space_key_digest(key: tuple) -> str:
    return hashlib.sha256(json.dumps(key, separators=(',', ':')).encode()).hexdigest()


def _decode_space_cursor(cursor: str, digest: str, now: float) -> dict:
    try:
        if type(cursor) is not str or len(cursor) > 2048:
            raise ValueError
        parts = cursor.split('.')
        raw, mac = [base64.b64decode(p + '=' * (-len(p) % 4), altchars=b'-_', validate=True) for p in parts]
        if not hmac.compare_digest(mac, hmac.new(_SPACE_CURSOR_KEY, raw, hashlib.sha256).digest()[:16]):
            raise ValueError
        payload = json.loads(raw)
        if (payload.get('v') != 1 or payload.get('d') != digest
                or type(payload.get('t')) not in (int, float)
                or not 0 <= now - payload['t'] <= _SPACE_CURSOR_TTL
                or type(payload.get('k')) is not str or len(payload['k']) != 64
                or type(payload.get('s')) is not str or not SPACE_ID_REGEX.fullmatch(payload['s'])
                or _encode_space_cursor(payload) != cursor):
            raise ValueError
        return payload
    except (ValueError, TypeError, KeyError):
        raise ValueError('cursor_invalid') from None


# ─────────────────────────────────────────────────────────────
# P2-4 — Label de statut unifié, fail-closed au niveau service
# ─────────────────────────────────────────────────────────────


async def _hive_status_label_failclosed(storage, space_id: str) -> str:
    """
    Calcule ``hive_status_label`` pour une surface de lecture SpaceService,
    fail-closed (P2-4, EPIC-P2, ADR-0008/ADR-0004).

    ``hive_status_label`` (read-only, 6 valeurs : not_a_space/local_only/
    hivemind_healthy/hivemind_blocked/unsafe/resync_required — espace distinct
    de la clé 4-valeurs ``hive_status`` de ``hive_status()``, #10) lève
    ``CorruptedStateError`` quand node.json/members.json/node_status.json sont
    corrompus. La décision de design P2-4 est de LIER cette corruption à
    ``"unsafe"`` ICI, au niveau service :

    - On ne dégrade JAMAIS une corruption en ``local_only``/``not_a_space``
      (ce serait un faux « pas un espace partagé » qui ré-ouvrirait le chemin
      d'écriture directe legacy et provoquerait un split-brain — invariant
      FAIL-CLOSED de Hivemind).
    - On ne laisse JAMAIS la surface de lecture crasher sur l'exception : elle
      reste utilisable, avec le label ``"unsafe"`` qui signale l'état non sûr.

    On n'attrape QUE ``CorruptedStateError`` (pas ``Exception``) pour que les
    vrais bugs continuent de remonter.
    """
    try:
        return await hive_status_label(storage, space_id)
    except CorruptedStateError:
        return "unsafe"


# Bounded catalog read snapshots, never protocol or authorization authority.
_SPACE_LIST_STATUSES = ('running', 'queued', 'failed', 'partial', 'completed',
            'no_recent_history', 'unavailable')
_SPACE_NUMERIC_SORTS = ('short', 'mid', 'long')
_SPACE_SNAPSHOT_TTL = 60
_SPACE_LIST_TIMEOUT = 10
_SPACE_MAX_SNAPSHOTS = 16
_SPACE_SNAPSHOTS_PER_CALLER = 4
_SPACE_SNAPSHOT_MAX_ROWS = 10_000
_SPACE_SNAPSHOT_MAX_BYTES = 16 * 1024 * 1024


def _space_listing_error(code):
    messages = {
        'cursor_invalid': 'The cursor is invalid or no longer applies',
        'invalid_argument': 'Invalid space list pagination arguments',
        'listing_timeout': 'Space listing exceeded its read budget; retry from the first page',
        'listing_capacity_exceeded': 'Space listing exceeds snapshot capacity; narrow the query',
        'listing_unavailable': 'Space counts could not be read; retry from the first page',
    }
    return dict(status='error', code=code, message=messages[code])


def _space_listing_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()


def _space_listing_status(lane):
    """Classify only the permitted lane projection, never hidden job results."""
    if not isinstance(lane, dict):
        return 'unavailable'
    running = lane.get('running_job')
    if running:
        return 'running' if running.get('status') == 'running' else 'unavailable'
    queued = lane.get('queued_count')
    if type(queued) is int and queued > 0:
        return 'queued'
    active_ids = set(lane.get('queued_job_ids', []))
    terminal = [job for job in lane.get('latest_jobs', []) if isinstance(job, dict)
                and job.get('status') in ('succeeded', 'failed') and job.get('job_id') not in active_ids]
    if terminal:
        from datetime import datetime
        def finished(job):
            try:
                value = datetime.fromisoformat(job['finished_at'])
                from datetime import timezone
                return value.replace(tzinfo=value.tzinfo or timezone.utc).timestamp()
            except (KeyError, ValueError, TypeError, OverflowError):
                return float('-inf')
        # Queue summaries are newest-first. Hidden jobs have no dates; never
        # rank them behind an older visible job merely because its date exists.
        latest = terminal[0] if any(job.get('redacted') for job in terminal) else max(terminal, key=finished)
        if latest.get('redacted'):
            return 'unavailable'  # A hidden partial result must not become Completed.
        result = latest.get('result') or {}
        done, total = result.get('batches_completed'), result.get('batches_total')
        if (result.get('status') == 'partial' or result.get('partial') is True
                or (type(done) is int and type(total) is int and done < total)):
            return 'partial'
        return 'completed' if latest['status'] == 'succeeded' else 'failed'
    if lane.get('lane_state') == 'failed':
        return 'failed'
    return 'no_recent_history' if lane.get('lane_state') == 'idle' and queued == 0 else 'unavailable'


def _space_listing_key(row, sort):
    if sort not in _SPACE_NUMERIC_SORTS:
        return _space_sort_key(row, sort)
    if sort == 'long':
        observed = row.get('long', {})
        value = observed.get('documents') if (observed.get('state') == 'known'
            and observed.get('freshness', 'fresh') == 'fresh') else None
    else:
        value = row.get('live_notes_count' if sort == 'short' else 'bank_files_count')
    known = type(value) is int and 0 <= value <= 2**53 - 1
    return (not known, value if known else 0, row['space_id'])


class _SpaceListingSnapshots:
    def __init__(self):
        self.entries = OrderedDict()
        self.readers = asyncio.Semaphore(2)
        self.graph_readers = asyncio.Semaphore(2)

    def prune(self):
        now = time.monotonic()
        for ident, snapshot in list(self.entries.items()):
            if not 0 <= now - snapshot['started'] < _SPACE_SNAPSHOT_TTL:
                del self.entries[ident]

    def add(self, snapshot):
        self.prune()
        self.entries[snapshot['id']] = snapshot
        own = [ident for ident, item in self.entries.items() if item['caller'] == snapshot['caller']]
        for ident in own[:-_SPACE_SNAPSHOTS_PER_CALLER]:
            del self.entries[ident]
        while (len(self.entries) > _SPACE_MAX_SNAPSHOTS
               or sum(s['bytes'] for s in self.entries.values()) > _SPACE_SNAPSHOT_MAX_BYTES
               or sum(len(s['rows']) for s in self.entries.values()) > _SPACE_SNAPSHOT_MAX_ROWS):
            self.entries.popitem(last=False)


class SpaceService:
    """
    Service de gestion des espaces mémoire et des notes live.

    Toutes les méthodes sont async et retournent un dict
    avec un champ "status" conforme à la convention MCP.
    """

    # ─────────────────────────────────────────────────────────
    # SPACES — CRUD
    # ─────────────────────────────────────────────────────────

    @catalog_mutation(lifecycle=True)
    async def create(
        self,
        space_id: str,
        description: str,
        rules: str = "",
        *,
        display_name: str = "",
        actor_token_hash: str = "",
        bootstrap_admin: bool = False,
        ontology: str = "auto",
        ontology_yaml: str | None = None,
        local: bool = False,
        mid_policy: dict | None = None,
        _native=None,
        _prepare_only=False,
        _creator: dict | None = None,
    ) -> dict:
        """
        Crée un nouvel espace mémoire avec ses rules.

        ``local`` (LOCAL-2) is the ``off`` profile: no stored manager is
        authorized and no creator grant is written; the registry is only read
        for the ABA scope barrier below.

        ``_meta.json`` est le commit marker et est toujours écrit EN DERNIER,
        après rules/keeps et, pour un manager S3, son grant durable.
        Le registre de scopes est lu sous ``lifecycle → tokens`` même pour
        le bootstrap afin de bloquer toute réactivation ABA d'anciens grants.

        Args:
            space_id: Identifiant unique (alphanum + tirets, max 64 chars)
            description: Description courte de l'espace
            rules: Contenu Markdown des rules (structure de la bank)

        Returns:
            {"status": "created", "space_id": ..., ...} ou erreur
        """
        # Valider le space_id
        if not SPACE_ID_REGEX.match(space_id):
            return {
                "status": "error",
                "message": (
                    f"Invalid space_id: '{space_id}'. Expected 1-64 "
                    "alphanumeric characters, hyphens, or underscores."
                ),
            }

        namespace_error = reserved_space_error(space_id)
        if namespace_error is not None:
            return namespace_error
        try:
            display_name = normalize_display_name(display_name)
        except ValueError as error:
            return dict(status="error", code="space_display_name_invalid", message=str(error))

        requested_rules = rules
        # Resolve defaults in the shared service before any durable mutation.
        # The clone and Docker /app both ship this path; custom paths remain
        # authoritative and are never silently replaced after a read failure.
        from .bank_template import STANDARD_BANK, STANDARD_RULES_SHA256

        if not rules.strip():
            from ..config import get_settings

            standard_path = Path("RULES/live-mem.standard.memory.bank.md")
            rules_path = Path(get_settings().default_rules_file or standard_path)
            if not rules_path.is_file():
                return {
                    "status": "error",
                    "message": f"Default rules file not found: {rules_path}",
                }
            rules = rules_path.read_text(encoding="utf-8")
            if not rules.strip():
                return {"status": "error", "message": "Default rules file is empty"}
        # The bank template follows rule content, however the rules arrived:
        # explicit standard rules (DEPLOYMENT.md walkthrough, CLI --rules-file)
        # get the same verified seed as the default. Custom content, even at
        # the shipped path, keeps the empty bank (public #158, #2797).
        initial_bank = None
        if hashlib.sha256(rules.encode("utf-8")).hexdigest() == STANDARD_RULES_SHA256:
            initial_bank = STANDARD_BANK

        # VULN-07 fix : valider les tailles des champs
        if len(rules) > MAX_RULES_SIZE:
            return {
                "status": "error",
                "message": f"Rules are too long ({len(rules)} characters, maximum {MAX_RULES_SIZE})",
            }
        if description and len(description) > MAX_DESCRIPTION_SIZE:
            return {
                "status": "error",
                "message": f"Description is too long ({len(description)} characters, maximum {MAX_DESCRIPTION_SIZE})",
            }

        from .ontology_setup import prepare_ontology_setup
        try:
            ontology_setup = await prepare_ontology_setup(ontology, ontology_yaml)
        except ValueError as exc:
            return {"status": "error", "message": str(exc)}

        if _prepare_only:
            return dict(status="prepared")

        if _native is not None:
            from .auth_spaces import _StorePermit, _LocalStorePermit
            if type(_native) not in (_StorePermit, _LocalStorePermit):
                raise RuntimeError("invalid native lifecycle permit")
            _native.check('create', space_id)
            try:
                return await self._create_locked(_native.storage, space_id=space_id,
                    description=description, rules=rules, display_name=display_name, token_service=None,
                    token_store=_native.token_store, initial_bank=initial_bank, ontology_setup=ontology_setup,
                    common_binding_id=getattr(_native.action, 'binding_id', None),
                    store_incarnation=getattr(_native, 'incarnation', None),
                    preparation_marker=(getattr(_native, 'marker_key', None), getattr(_native, 'marker_content', None)),
                    creator=_creator)
            finally:
                analytics.space_changed(space_id)

        if local:
            from .local_mode import current_mode_state, space_unavailable
            state = current_mode_state()
            if state is not None and state.store_bound:
                from ..auth.context import get_local_caller
                from .auth_runtime import get_auth_runtime
                runtime, caller = get_auth_runtime(), get_local_caller()
                if runtime is None or not getattr(runtime, '_store_only', False) or caller is None:
                    return space_unavailable()
                return await runtime.native.spaces.create_local(caller, space_id=space_id, description=description,
                    rules=requested_rules, display_name=display_name, ontology=ontology, ontology_yaml=ontology_yaml,
                    mid_policy=mid_policy)

        storage = get_storage()
        locks = get_lock_manager()

        # Le verrou de cycle de vie est toujours pris avant le verrou tokens.
        # ``delete`` utilise le même verrou, empêchant la suppression d'un
        # préfixe pendant sa préparation ou son commit.
        async with locks.space_lifecycle(space_id):
            from .tokens import get_token_service

            token_service = get_token_service()
            async with locks.tokens:
                # Toujours charger l'autorité de scopes, bootstrap compris :
                # elle porte l'historique nécessaire pour bloquer une
                # suppression→recréation ABA qui réactiverait d'anciens grants.
                store = await token_service._load_store()
                actor = None
                # #2810: a stored token or the bootstrap key names no person, so
                # the legacy path records no creator; local mode records the
                # declared caller.
                creator = None
                if local:
                    from .local_mode import local_mode_active
                    if not local_mode_active():
                        raise RuntimeError("local space creation outside local mode")
                    from ..auth.context import get_local_caller
                    from .auth_spaces import local_creator
                    creator = local_creator(get_local_caller())
                elif not bootstrap_admin:
                    actor = token_service._authorize_stored_manager(
                        store, actor_token_hash
                    )
                    if actor is None:
                        return {
                            "status": "error",
                            "message": "An active S3 manage or admin token is required",
                        }
                try:
                    return await self._create_locked(
                        storage,
                        space_id=space_id,
                        description=description,
                        rules=rules,
                        display_name=display_name,
                        token_service=token_service,
                        token_store=store,
                        actor=actor,
                        initial_bank=initial_bank,
                        ontology_setup=ontology_setup,
                        creator=creator,
                    )
                finally:
                    # #697: the analytics read inventory and cache follow the
                    # new space at the next read (non-raising, no I/O).
                    analytics.space_changed(space_id)

    @staticmethod
    async def inspect_committed_state(
        storage, space_id: str
    ) -> tuple[str, str]:
        """Classify the product commit prefix without erasing availability.

        The returned state is one of ``committed``, ``absent``, ``unsafe`` or
        ``unavailable``.  Product callers intentionally retain their historic
        broad fail-closed projection through :meth:`classify_committed_state`,
        while Mesh readiness needs to show a transient storage failure as a
        non-actionable per-source ``unavailable`` result.  Keeping the object
        contract here prevents the two callers from drifting on what makes a
        product space committed.
        """
        meta_key = f"{space_id}/_meta.json"
        try:
            if not await storage.exists(meta_key):
                return ("absent", "")
        except Exception:
            return ("unavailable", "Could not determine whether the commit marker exists.")

        try:
            existing_meta = await storage.get_json(meta_key)
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
            return ("unsafe", "The commit marker exists but is corrupt or unreadable.")
        except Exception:
            return ("unavailable", "The commit marker exists but is unreadable.")
        try:
            parsed_meta = SpaceMeta(**(existing_meta or {}))
        except Exception:
            return ("unsafe", "The commit marker exists but is corrupt or unreadable.")
        if parsed_meta.space_id != space_id:
            return (
                "unsafe",
                "The commit marker exists but belongs to another space_id.",
            )

        required = {
            f"{space_id}/_rules.md": None,
            f"{space_id}/live/.keep": "",
            f"{space_id}/bank/.keep": "",
        }
        for key, exact_content in required.items():
            try:
                content = await storage.get(key)
            except UnicodeDecodeError:
                return (
                    "unsafe",
                    "The space is marked committed but a required object is corrupt.",
                )
            except Exception:
                return (
                    "unavailable",
                    "The space is marked committed but a required object is unreadable.",
                )
            if content is None:
                return (
                    "unsafe",
                    "The space is marked committed but a required object is missing.",
                )
            if exact_content is not None and content != exact_content:
                return (
                    "unsafe",
                    "The space is marked committed but a required sentinel is invalid.",
                )
        return ("committed", "")

    @staticmethod
    async def classify_committed_state(storage, space_id: str) -> tuple[str, str]:
        """Return the historic broad fail-closed product classification.

        ``space_create`` and token invitation callers predate the Mesh
        readiness taxonomy and deliberately expose neither backend details nor
        an actionable retry state.  They therefore map the shared detailed
        ``unavailable`` result to their existing safe ``unsafe`` result.
        """

        state, reason = await SpaceService.inspect_committed_state(storage, space_id)
        if state == "unavailable":
            return ("unsafe", reason)
        return (state, reason)

    @staticmethod
    def _partial_create(
        space_id: str,
        message: str,
        *,
        retry_safe: bool = False,
        recovery_action: str = "",
    ) -> dict:
        """Retour explicite et actionnable pour une création non committée."""
        if not recovery_action:
            if retry_safe:
                recovery_action = (
                    "Retry space_create with exactly the same space_id, description "
                    "and rules; recovery is additive and does not overwrite "
                    "existing objects."
                )
            else:
                recovery_action = (
                    "Do not attempt automatic recovery. An admin must inspect the exact "
                    f"'{space_id}/' prefix and remove it only after confirming that it "
                    "contains no state that must be preserved."
                )
        return {
            "status": "partial",
            "space_id": space_id,
            "recovery_required": True,
            "message": message,
            "recovery": {
                "retry_safe": retry_safe,
                "action": recovery_action,
            },
        }

    async def _create_locked(
        self,
        storage,
        *,
        space_id: str,
        description: str,
        rules: str,
        token_service,
        token_store,
        display_name: str = "",
        actor=None,
        initial_bank: dict[str, str] | None = None,
        ontology_setup=None,
        common_binding_id=None,
        store_incarnation=None,
        preparation_marker=(None, None),
        creator: dict | None = None,
    ) -> dict:
        """Prépare puis commit un espace sous ses verrous de cycle de vie.

        Un préfixe sans ``_meta.json`` n'est repris que s'il contient un
        sous-ensemble exact de rules/keeps et des éventuels fichiers MID initiaux
        avec les octets attendus. Aucun rollback destructif n'est tenté : une
        ambiguïté devient ``partial/recovery_required``. Un préfixe absent
        avec un grant historique n'est jamais recréé. Une préparation exacte
        ne peut reprendre qu'avec zéro référence persistée dans ``space_ids`` :
        les scopes admin, révoqués ou expirés comptent aussi, car une transition
        de permissions peut les rendre actifs plus tard. Même le grant du
        manager acteur exige un nettoyage admin explicite avant le retry.
        """
        await assert_space_not_reserved(space_id)
        meta_key = f"{space_id}/_meta.json"
        expected_objects = {
            f"{space_id}/_rules.md": rules,
            f"{space_id}/live/.keep": "",
            f"{space_id}/bank/.keep": "",
        }
        expected_objects.update({
            f"{space_id}/bank/{filename}": content
            for filename, content in (initial_bank or {}).items()
        })
        if preparation_marker[0] is not None:
            expected_objects[preparation_marker[0]] = preparation_marker[1]

        committed_state, committed_reason = await self.classify_committed_state(
            storage, space_id
        )
        if committed_state == "unsafe":
            return self._partial_create(space_id, committed_reason)
        if committed_state == "committed":
            return {
                "status": "already_exists",
                "message": f"Space '{space_id}' already exists",
            }

        now = store_incarnation or datetime.now(timezone.utc).isoformat()
        meta = SpaceMeta(
            space_id=space_id,
            display_name=display_name,
            description=description,
            # #2810: the creator reference is recorded once in its own local
            # key; the historical free label is no longer written.
            creator=creator,
            created_at=now,
            catalog_incarnation=secrets.token_hex(16),
            ontology_setup=ontology_setup,
        ).model_dump()
        if common_binding_id is not None:
            meta["common_binding_id"] = common_binding_id
        # Publication readers cap metadata at 64 KiB. Bound the initial JSON
        # before prefix writes/grants, leaving 16 KiB for later local fields.
        if len(json.dumps(meta, indent=2, ensure_ascii=False).encode("utf-8")) > 48 * 1024:
            return {"status": "error", "message": "Space metadata exceeds 48 KiB; shorten the private ontology."}

        # A committed source remains idempotently ``already_exists`` above.
        # Once absent, however, its fingerprint-neutral preparation evidence is
        # irreversible: recreating the id as a local space would downgrade the
        # old shared authority. Check before any prefix write or scope grant.
        await assert_direct_local_allowed(space_id)

        try:
            existing = await storage.list_objects(f"{space_id}/")
        except Exception:
            return self._partial_create(
                space_id,
                "Could not classify the existing prefix; no mutation was performed.",
            )
        existing_keys = {str(obj.get("Key", "")) for obj in existing}
        unexpected = existing_keys - set(expected_objects)
        if unexpected:
            # Inclut explicitement tout ``_hivemind/`` : un état de coordination
            # sans commit marker ne doit jamais être assimilé à un space vierge.
            return self._partial_create(
                space_id,
                "The uncommitted prefix contains unexpected or Hivemind state.",
            )

        for key in existing_keys:
            try:
                content = await storage.get(key)
            except Exception:
                return self._partial_create(
                    space_id,
                    "The uncommitted prefix is unreadable; recovery refused.",
                )
            if content != expected_objects[key]:
                return self._partial_create(
                    space_id,
                    "The uncommitted prefix conflicts with the request.",
                )

        # ABA delete→recreate : une suppression ancienne/interrompue ou un
        # pre-grant futur peut laisser un scope sur un préfixe absent. Sans
        # cette barrière, recréer le même identifiant réactiverait en silence
        # tous ces droits. Toute référence persistée compte, y compris sur un
        # token révoqué/expiré : un
        # downgrade, une réactivation ou une correction d'expiration pourrait
        # la rendre effective plus tard.
        scoped_tokens = [
            token
            for token in token_store.tokens
            if space_id in token.space_ids
        ]
        if scoped_tokens:
            if existing_keys:
                message = (
                    "Recovery refused: the compatible preparation still has at "
                    "least one persisted scope reference."
                )
                recovery_action = (
                    f"An admin must explicitly remove '{space_id}' from the space_ids "
                    "of every reported token, including admin, revoked, and expired "
                    "tokens, then retry exactly the same creation. No automatic rollback."
                )
            else:
                message = (
                    "Creation refused: the absent prefix still has persisted scope references."
                )
                recovery_action = (
                    "This ambiguous state may be an intentional pre-grant or residue "
                    f"from a known deletion. For a known deletion of '{space_id}', an "
                    "authorized manager or admin calls space_delete(confirm=True, "
                    "recover_access_grants=True). For an intentional pre-grant, an admin "
                    "explicitly updates or removes the space_ids of every affected token. "
                    "Then retry exactly the same creation."
                )
            return self._partial_create(
                space_id,
                message,
                recovery_action=recovery_action,
            )

        post_grant_recovery = (
            f"An admin must first inspect '{meta_key}'. If the marker is absent "
            f"or uncommitted, explicitly remove '{space_id}' from the space_ids "
            "of every token, then retry exactly the same creation. No automatic rollback."
        )

        # Reprise additive : seuls les objets préparatoires absents sont écrits.
        # Un échec ambigu est reprobed ; si l'objet exact n'est pas observable,
        # le commit s'arrête sans rollback.
        for key, content in expected_objects.items():
            if key in existing_keys:
                continue
            try:
                await storage.put(key, content)
            except Exception:
                try:
                    confirmed = await storage.get(key)
                except Exception:
                    confirmed = None
                if confirmed != content:
                    return self._partial_create(
                        space_id,
                        "S3 preparation is incomplete; recovery is required.",
                        retry_safe=True,
                    )

        # Verify the seed before granting access or writing the commit marker.
        for filename, content in (initial_bank or {}).items():
            try:
                confirmed = await storage.get(f"{space_id}/bank/{filename}")
            except Exception:
                confirmed = None
            if confirmed != content:
                return self._partial_create(
                    space_id,
                    "The initial MID bank is not verified; the space is uncommitted.",
                    retry_safe=True,
                )

        grant_added = False
        if actor is not None and "admin" not in set(actor.permissions or []):
            if space_id not in actor.space_ids:
                actor.space_ids.append(space_id)
                try:
                    await token_service._save_store(token_store)
                except Exception:
                    # Timeout après PUT possible : confirmer l'unique grant
                    # additif depuis S3 avant de poursuivre vers le marker.
                    try:
                        persisted = await token_service._load_store()
                        confirmed_actor = token_service._find_exact_token(
                            persisted, actor.hash
                        )
                    except Exception:
                        return self._partial_create(
                            space_id,
                            "The manager grant is unreadable after an ambiguous PUT; "
                            "the space is uncommitted.",
                            recovery_action=post_grant_recovery,
                        )
                    if confirmed_actor is None:
                        return self._partial_create(
                            space_id,
                            "The actor token disappeared during creation; the space is uncommitted.",
                            recovery_action=post_grant_recovery,
                        )
                    if space_id not in confirmed_actor.space_ids:
                        return self._partial_create(
                            space_id,
                            "The manager grant was not confirmed; the space is uncommitted.",
                            retry_safe=True,
                        )
                grant_added = True

            # Même après un PUT sans exception, CREATED exige une observation
            # durable du grant nouvellement posé dans cet appel.
            try:
                persisted = await token_service._load_store()
                confirmed_actor = token_service._find_exact_token(
                    persisted, actor.hash
                )
            except Exception:
                confirmed_actor = None
            if confirmed_actor is None or space_id not in confirmed_actor.space_ids:
                return self._partial_create(
                    space_id,
                    "The manager grant is not observable; the space is uncommitted.",
                    recovery_action=post_grant_recovery,
                )

        try:
            await storage.put_json(meta_key, meta)
        except Exception:
            # Reprobe d'un PUT ambigu : _meta exact suffit à confirmer le commit.
            pass

        try:
            committed_meta = await storage.get_json(meta_key)
        except Exception:
            return self._partial_create(
                space_id,
                "The _meta.json commit marker is unreadable after an ambiguous PUT.",
                recovery_action=post_grant_recovery if grant_added else "",
            )
        if committed_meta is None:
            return self._partial_create(
                space_id,
                "The _meta.json commit marker is absent; recovery is required.",
                retry_safe=not grant_added,
                recovery_action=post_grant_recovery if grant_added else "",
            )
        if committed_meta != meta:
            return self._partial_create(
                space_id,
                "The _meta.json commit marker conflicts with the request; automatic recovery refused.",
                recovery_action=post_grant_recovery if grant_added else "",
            )

        if grant_added:
            token_service._invalidate_in_fresh_store([actor.hash])

        if actor is not None:
            token_service._emit_delegated_access_audit(
                "space_create",
                caller=actor.name,
                details={
                    "actor_token_hash": actor.hash,
                    "space_id": space_id,
                    "auto_grant": grant_added,
                },
            )

        response = {
            "status": "created",
            "space_id": space_id,
            "description": description,
            "rules_size": len(rules.encode("utf-8")),
            "created_at": now,
        }
        if grant_added:
            response["token_auto_updated"] = True
        return response

    @catalog_mutation(lifecycle=True)
    async def update(
        self,
        space_id: str,
        description: Optional[str] = None,
        display_name: Optional[str] = None,
    ) -> dict:
        """
        Met à jour les métadonnées d'un espace existant.

        Seuls les champs fournis (non-None) sont modifiés.
        Les rules restent immuables.

        Opérations S3 : GET _meta.json + PUT _meta.json

        Args:
            space_id: Identifiant de l'espace
            description: Nouvelle description (None = pas de changement)

        Returns:
            {"status": "ok", "space_id": ..., "updated_fields": [...]}
        """
        if display_name is not None:
            try:
                display_name = normalize_display_name(display_name)
            except ValueError as error:
                return dict(status="error", code="space_display_name_invalid", message=str(error))
        # #2476 (AUDIT-07-F3): an update keeps the bound creation applies.
        if description is not None and len(description) > MAX_DESCRIPTION_SIZE:
            return {
                "status": "error",
                "message": f"Description is too long ({len(description)} characters, maximum {MAX_DESCRIPTION_SIZE})",
            }
        await assert_space_not_reserved(space_id)
        storage = get_storage()

        # Lire les métadonnées existantes
        meta = await storage.get_json(f"{space_id}/_meta.json")
        if meta is None:
            return {
                "status": "not_found",
                "message": f"Space '{space_id}' not found",
            }

        # The exact value this update is built from (bound by a ticketed sink).
        original = json.loads(json.dumps(meta))

        # Appliquer les modifications
        updated_fields = []
        if description is not None:
            meta["description"] = description
            updated_fields.append("description")
        if display_name is not None:
            if display_name:
                meta["display_name"] = display_name
            else:
                meta.pop("display_name", None)
            updated_fields.append("display_name")

        if not updated_fields:
            return {
                "status": "ok",
                "space_id": space_id,
                "message": "No fields to update",
                "updated_fields": [],
            }

        # P5-8 (#16) ROUTE-FIRST: ``_meta.json`` carries SHARED metadata
        # (``description`` is in core/models.SHARED_META_FIELDS), so
        # ADR-0007 puts the shared portion of ``_meta.json`` BEHIND the WriteSink
        # boundary. Route the durable write through the per-space sink exactly like
        # ``update_rules`` (#16 sibling), NEVER a direct ``storage.put_json`` for a
        # Hivemind space (that would be a single-writer bypass of the all-ACK
        # commit path). Non-Hivemind -> DirectLocalWriteSink: byte-identical legacy
        # ``put_json`` (same json.dumps(indent=2, ensure_ascii=False) +
        # application/json shape) + no-op commit. Hivemind hive ->
        # StagedHivemindWriteSink: ``_meta.json`` is OUTSIDE ``{space}/bank/``,
        # which the current CommitRuntime.apply_commit (promote-only-under-bank/)
        # cannot express, so commit() FAILS CLOSED (StagedWriteNotImplemented) — no
        # direct write, single-writer guarantee held, non-bank ``_meta.json``
        # staging deferred (same deferral as ``_rules.md``). UNSAFE/RESYNC ->
        # RegistryRefused; corrupt -> CorruptedStateError: both raise before any
        # write. All surface via tools/space.py::space_update's try/except
        # safe_error.
        from .engines import get_engine_registry

        sink = await get_engine_registry().resolve_sink(space_id)
        expect = getattr(sink, "expect", None)
        if expect is not None:
            # #1259: a ticketed managed sink replaces only the exact metadata this
            # update was built from; a concurrent change is an explicit conflict.
            from .auth_mid import MidWriteConflict
            from .control_errors import ControlError

            expect(f"{space_id}/_meta.json", original)
            try:
                await sink.put_json(f"{space_id}/_meta.json", meta)
            except MidWriteConflict:
                return {
                    "status": "error",
                    "code": "conflict",
                    "message": f"Space '{space_id}' metadata changed concurrently; read it again and retry",
                }
            except ControlError as error:
                # #3424: the store validates the whole metadata delta before any write.
                # Its input refusal is answered in words; every other refusal propagates.
                if str(error) != "control_input":
                    raise
                return {
                    "status": "error",
                    "code": "space_update_refused",
                    "message": "Nothing was changed: the store refused this change to the space settings.",
                }
        else:
            await sink.put_json(f"{space_id}/_meta.json", meta)
        await sink.commit(reason="space_update")

        return {
            "status": "ok",
            "space_id": space_id,
            "updated_fields": updated_fields,
            **({"display_name": meta.get("display_name", "")} if display_name is not None else {}),
            "description": meta.get("description", ""),
        }

    @catalog_mutation()
    async def update_rules(self, space_id: str, rules: str) -> dict:
        """
        Met à jour les rules d'un espace existant (admin only).

        ⚠️ Les rules sont normalement immuables. Cet outil permet de les
        mettre à jour sans devoir supprimer/recréer l'espace.

        Opérations S3 : GET _meta.json (vérif existence) + PUT _rules.md

        Args:
            space_id: Identifiant de l'espace
            rules: Nouveau contenu Markdown des rules

        Returns:
            {"status": "ok", "space_id": ..., "rules_size": N}
        """
        await assert_space_not_reserved(space_id)
        # Valider la taille
        if len(rules) > MAX_RULES_SIZE:
            return {
                "status": "error",
                "message": f"Rules are too long ({len(rules)} characters, maximum {MAX_RULES_SIZE})",
            }

        if not rules.strip():
            return {
                "status": "error",
                "message": "Rules content cannot be empty",
            }

        storage = get_storage()

        # Vérifier que l'espace existe
        if not await storage.exists(f"{space_id}/_meta.json"):
            return {
                "status": "not_found",
                "message": f"Space '{space_id}' not found",
            }

        # P5-8 (#16) ROUTE-FIRST: resolve the per-space WriteSink BEFORE the
        # durable _rules.md write. Non-Hivemind -> DirectLocalWriteSink
        # (byte-identical legacy put with NO explicit content_type, so the
        # StorageService default applies) + no-op commit. On a Hivemind hive ->
        # StagedHivemindWriteSink: _rules.md is OUTSIDE {space}/bank/, which the
        # current CommitRuntime.apply_commit (promote-only-under-bank/) cannot
        # express, so commit() FAILS CLOSED (StagedWriteNotImplemented) — no
        # direct write, single-writer guarantee held, _rules.md staging deferred
        # to the #9 follow-up. UNSAFE/RESYNC -> RegistryRefused; corrupt ->
        # CorruptedStateError: both raise before any write. All surface via
        # tools/space.py::space_update_rules' existing try/except safe_error.
        from .engines import get_engine_registry

        sink = await get_engine_registry().resolve_sink(space_id)
        await sink.put(f"{space_id}/_rules.md", rules)
        await sink.commit(reason="update_rules")

        return {
            "status": "ok",
            "space_id": space_id,
            "rules_size": len(rules.encode("utf-8")),
            "message": f"Rules updated ({len(rules.encode('utf-8'))} bytes)",
        }

    async def list_spaces(
        self, allowed_space_ids: Optional[list[str]] = None, include_counts: bool = True,
        *, metadata_concurrency: int = 1,
    ) -> dict:
        """Compatibility serialization of the same authorized catalog query."""
        from .space_query import query
        return await query(self, allowed_space_ids=allowed_space_ids,
                           include_counts=include_counts, compatibility=True)

    async def page_spaces(
        self, allowed_space_ids: Optional[list[str]] = None, include_counts: bool = True,
        *, limit: int = 50, cursor: str = '', query: str = '',
        sort: str = 'name', order: str = 'asc', audience: dict | None = None,
        include_long: bool = False, statuses: list[str] | None = None, match_none: bool = False,
    ) -> dict:
        """Versioned authorized catalog observations, with no request rebuild."""
        from .space_query import query as catalog_query
        return await catalog_query(self, allowed_space_ids=allowed_space_ids,
            include_counts=include_counts, limit=limit, cursor=cursor, query=query,
            sort=sort, order=order, audience=audience,
            include_long=include_long, statuses=statuses, match_none=match_none)

    async def get_info(self, space_id: str, agents_cursor: str = '') -> dict:
        """
        Informations détaillées sur un espace.

        Opérations S3 : GET _meta.json + LIST live/* + LIST bank/*

        Args:
            space_id: Identifiant de l'espace

        Returns:
            {"status": "ok", "space_id": ..., "live": {...}, "bank": {...}}
        """
        storage = get_storage()
        # #2243: taken before the metadata, so a delete or restore during this
        # read never lets it take the agents of the next incarnation.
        from .space_agents import decode_cursor, lifecycle, space_agents
        read_from = lifecycle(space_id)
        after = decode_cursor(agents_cursor) if agents_cursor else None  # #3780: a refused cursor raises

        # Lire les métadonnées
        meta = await storage.get_json(f"{space_id}/_meta.json")
        if meta is None:
            return {
                "status": "not_found",
                "message": f"Space '{space_id}' not found",
            }

        # Stats des notes live
        live_objects = await storage.list_objects(f"{space_id}/live/")
        live_files = [o for o in live_objects if not o["Key"].endswith(".keep")]

        # Stats des fichiers bank
        bank_objects = await storage.list_objects(f"{space_id}/bank/")
        bank_files = [o for o in bank_objects if not o["Key"].endswith(".keep")]

        # Vérifier l'existence de la synthèse
        synthesis_exists = await storage.exists(f"{space_id}/_synthesis.md")

        from .consolidation_queue import get_consolidation_queue

        consolidation_queue = await get_consolidation_queue().get_space_summary(
            space_id
        )
        from .mid_automation import get_auto_consolidation_service
        automatic_consolidation = await get_auto_consolidation_service().status(
            space_id, lane=consolidation_queue)
        # #2159: the agents that wrote here, from the SHORT keys listed above
        # and the analytics history. Never raises; persons are added per caller
        # by the space_info tool.
        agents = await space_agents(storage, space_id, live_objects, consolidation_queue,
                                    incarnation=meta.get("created_at"),
                                    catalog=meta.get("catalog_incarnation"), read_from=read_from,
                                    after=after)

        # P2-4 : label de statut unifié, fail-closed (corruption -> "unsafe").
        # Ajouté EN DERNIER et UNIQUEMENT sur le chemin succès (status==ok) :
        # le not_found early return ci-dessus garde sa forme 2-clés inchangée.
        hive_label = await _hive_status_label_failclosed(storage, space_id)
        from .models import backup_origin_view
        from .backup import can_view_restore_authorizer
        origin = meta.get('catalog_restore_origin')
        if origin is not None:
            origin = backup_origin_view(origin, include_authorizer=can_view_restore_authorizer(space_id))

        return {
            "status": "ok",
            "space_id": space_id,
            **({"display_name": meta["display_name"]} if meta.get("display_name") else {}),
            "description": meta.get("description", ""),
            **(await resolved_created_by(meta)),
            "created_at": meta.get("created_at", ""),
            **({'catalog_restore_origin': origin} if origin is not None else {}),
            "live": {
                "notes_count": len(live_files),
                "total_size": sum(
                    inventory_object_size(o, missing_as_zero=True)
                    for o in live_files
                ),
            },
            "bank": {
                "files_count": len(bank_files),
                "total_size": sum(
                    inventory_object_size(o, missing_as_zero=True)
                    for o in bank_files
                ),
                "files": [bank_relpath(o["Key"], space_id) for o in bank_files],
            },
            "last_consolidation": meta.get("last_consolidation"),
            "consolidation_count": meta.get("consolidation_count", 0),
            "total_notes_processed": meta.get("total_notes_processed", 0),
            "consolidation_queue": consolidation_queue,
            "automatic_consolidation": automatic_consolidation,
            "agents": agents,
            "synthesis_exists": synthesis_exists,
            "hive_status_label": hive_label,
        }

    async def get_rules(self, space_id: str) -> dict:
        """
        Lit les rules immuables de l'espace.

        Args:
            space_id: Identifiant de l'espace

        Returns:
            {"status": "ok", "rules": "..."} ou not_found
        """
        storage = get_storage()
        rules = await storage.get(f"{space_id}/_rules.md")
        if rules is None:
            return {
                "status": "not_found",
                "message": f"Space '{space_id}' not found",
            }

        return {"status": "ok", "space_id": space_id, "rules": rules}

    async def get_summary(self, space_id: str, *, synthesis_only: bool = False) -> dict:
        """
        Synthèse complète : info + rules + bank. L'outil de démarrage des agents.

        Args:
            space_id: Identifiant de l'espace

        Returns:
            Dict combinant info, rules et contenu bank complet
        """
        storage = get_storage()

        if synthesis_only:
            # Portal projection: no whole-bank bootstrap, enumeration or fallback.
            # 64 KiB also fits the 512 KiB transport under worst-case JSON escaping.
            if not await storage.exists(f"{space_id}/_meta.json"):
                return {"status": "not_found", "message": f"Space '{space_id}' not found"}
            try:
                raw = await storage.read_exact_bytes(f"{space_id}/_synthesis.md", max_bytes=65536)
                if raw is not None and (type(raw) is not bytes or len(raw) > 65536):
                    raise ValueError("synthesis bound")
                synthesis = raw.decode("utf-8") if raw is not None else None
            except Exception:
                return {"status": "unavailable", "space_id": space_id,
                        "message": "Synthesis could not be read within the bounded budget."}
            return {"status": "ok", "space_id": space_id, "synthesis_only": True,
                    "synthesis": synthesis}

        # Lire meta + rules
        meta = await storage.get_json(f"{space_id}/_meta.json")
        if meta is None:
            return {
                "status": "not_found",
                "message": f"Space '{space_id}' not found",
            }

        rules = await storage.get(f"{space_id}/_rules.md") or ""

        # Lire tous les fichiers bank
        bank_data = await storage.list_and_get(f"{space_id}/bank/")
        bank_files = [
            {
                "filename": bank_relpath(item["key"], space_id),
                "content": item["content"],
                "size": item["size"],
            }
            for item in bank_data
        ]

        # Lire la synthèse si elle existe
        synthesis = await storage.get(f"{space_id}/_synthesis.md")

        # P2-4 : label de statut unifié, fail-closed (corruption -> "unsafe").
        # Ajouté EN DERNIER et UNIQUEMENT sur le chemin succès (status==ok).
        hive_label = await _hive_status_label_failclosed(storage, space_id)

        return {
            "status": "ok",
            "space_id": space_id,
            "description": meta.get("description", ""),
            **(await resolved_created_by(meta)),
            "rules": rules,
            "bank_files": bank_files,
            "bank_file_count": len(bank_files),
            "synthesis": synthesis,
            "hive_status_label": hive_label,
        }

    async def export_space(self, space_id: str) -> dict:
        """
        Exporte un espace complet en archive tar.gz (base64).

        LM2-03 fix : le ``_meta.json`` inclus dans l'archive est masqué
        (token Graph Memory remplacé par ``<prefix>...``) avant ajout
        au tar. L'archive téléchargée n'expose donc plus le secret.

        Args:
            space_id: Identifiant de l'espace

        Returns:
            {"status": "ok", "archive_base64": "...", "files_count": N}
        """
        import json as _json

        namespace_error = reserved_space_error(space_id)
        if namespace_error is not None:
            return namespace_error
        storage = get_storage()

        # Vérifier l'existence
        if not await storage.exists(f"{space_id}/_meta.json"):
            return {
                "status": "not_found",
                "message": f"Space '{space_id}' not found",
            }

        # Lire tous les fichiers de l'espace
        all_objects = await storage.list_and_get(f"{space_id}/", exclude_keep=False)

        # Créer l'archive tar.gz en mémoire
        buf = io.BytesIO()
        meta_key = f"{space_id}/_meta.json"
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for obj in all_objects:
                # Nom relatif dans l'archive (sans le space_id/ prefix)
                arcname = obj["key"][len(space_id) + 1 :]
                content = obj["content"]

                # LM2-03 fix : masquer les secrets dans _meta.json avant export
                if obj["key"] == meta_key:
                    try:
                        meta_raw = _json.loads(content)
                        meta_masked = mask_meta_secrets(meta_raw)
                        content = _json.dumps(
                            meta_masked, indent=2, ensure_ascii=False
                        )
                    except (_json.JSONDecodeError, TypeError):
                        # RA-4 fix : fail-CLOSED, aligné sur backup_download.
                        # Un _meta.json illisible partait sinon EN CLAIR dans
                        # l'archive (token graph_memory compris) — best-effort
                        # fail-OPEN. On remplace le contenu non parsable par "{}"
                        # pour qu'aucun secret ne puisse jamais s'exporter.
                        content = "{}"

                data = content.encode("utf-8")
                info = tarfile.TarInfo(name=arcname)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))

        archive_bytes = buf.getvalue()

        # P2-4 : label de statut unifié, fail-closed (corruption -> "unsafe").
        # Ajouté EN DERNIER et UNIQUEMENT sur le chemin succès (status==ok).
        hive_label = await _hive_status_label_failclosed(storage, space_id)

        return {
            "status": "ok",
            "space_id": space_id,
            "archive_base64": base64.b64encode(archive_bytes).decode("ascii"),
            "archive_size": len(archive_bytes),
            "files_count": len(all_objects),
            "hive_status_label": hive_label,
        }

    @catalog_mutation(lifecycle=True)
    async def delete(
        self,
        space_id: str,
        unsafe_recovery: bool = False,
        recover_access_grants: bool = False,
        *,
        actor_token_hash: str = "",
        bootstrap_admin: bool = False,
        local_label: str | None = None,
    ) -> dict:
        """Supprime un espace et ses grants sous l'ordre lifecycle → tokens.

        ``local_label`` (LOCAL-2) is the ``off`` profile: no stored manager is
        authorized; the existing confirmations, locks and sink still apply and
        the audit names the declared caller, never an administrator.

        Le check d'autorisation du handler MCP est seulement un early deny.
        Puisque la suppression réécrit désormais ``tokens.json``, le caller
        stocké est revalidé sous le verrou tokens avant la première mutation du
        préfixe. Le verrou reste tenu jusqu'à la confirmation que tous les
        ``space_ids`` correspondants ont disparu.
        """
        namespace_error = reserved_space_error(space_id)
        if namespace_error is not None:
            return namespace_error
        if local_label is not None:
            from .local_mode import current_mode_state, space_unavailable
            state = current_mode_state()
            if state is not None and state.store_bound:
                # #2223: the store is the only identity authority; the retired
                # registry is never read. Symmetric with ``create(local=True)``.
                from ..auth.context import get_local_caller
                from .auth_runtime import get_auth_runtime
                runtime, caller = get_auth_runtime(), get_local_caller()
                if (runtime is None or not getattr(runtime, '_store_only', False) or caller is None
                        or caller.declared_agent != local_label):
                    return space_unavailable()
                try:
                    return await runtime.native.spaces.delete_local(
                        caller, space_id=space_id, unsafe_recovery=unsafe_recovery)
                finally:
                    analytics.space_changed(space_id)
        locks = get_lock_manager()
        async with locks.space_lifecycle(space_id):
            from .tokens import get_token_service

            token_service = get_token_service()
            async with locks.tokens:
                token_store = await token_service._load_store()
                actor = None
                if local_label is not None:
                    from .local_mode import local_mode_active
                    if not local_mode_active():
                        raise RuntimeError("local space deletion outside local mode")
                elif not bootstrap_admin:
                    actor = token_service._authorize_stored_manager(
                        token_store,
                        actor_token_hash,
                        space_id=space_id,
                    )
                    if actor is None:
                        return {
                            "status": "error",
                            "message": (
                                "An active S3 manage or admin token authorized "
                                "for this space is required"
                            ),
                        }
                try:
                    return await self._delete_locked(
                        space_id,
                        unsafe_recovery=unsafe_recovery,
                        recover_access_grants=recover_access_grants,
                        token_service=token_service,
                        token_store=token_store,
                        actor=actor,
                        bootstrap_admin=bootstrap_admin,
                        local_label=local_label,
                    )
                finally:
                    # #697: drop cached analytics reads and the inventory once
                    # the deletion settled, whatever its outcome.
                    analytics.space_changed(space_id)

    async def _delete_locked(
        self,
        space_id: str,
        unsafe_recovery: bool = False,
        recover_access_grants: bool = False,
        *,
        token_service,
        token_store,
        actor=None,
        bootstrap_admin: bool = False,
        local_label: str | None = None,
        _native=None,
    ) -> dict:
        """
        Supprime un espace et TOUTES ses données (irréversible).

        HM-10 fix : garde Hivemind refus-par-défaut, symétrique de
        ``BackupService.restore`` (P2-5 / ADR-0014). ``delete`` supprime tout le
        préfixe ``{space}/`` — y compris le sous-arbre ``_hivemind/`` (membership,
        lease, term, commits, tombstones, watermarks). Détruire cet état
        unilatéralement (hors chorégraphie de commit) fait basculer les autres
        pairs du mesh en ``unsafe``/``resync_required``. On REFUSE donc par défaut
        la suppression d'un espace Hivemind partagé/unsafe, sauf
        ``unsafe_recovery=True``. FAIL-CLOSED : état non classable → refus.

        Args:
            space_id: Identifiant de l'espace
            unsafe_recovery: autorise la suppression d'un space Hivemind
                partagé/unsafe (refus par défaut ; voir ADR-0014)
            recover_access_grants: autorise explicitement le nettoyage des
                scopes d'un identifiant dont le préfixe est déjà vide. Sans ce
                flag, l'absence ambiguë conserve les pré-grants intentionnels.

        Le commit marker ``_meta.json`` est supprimé EN DERNIER. Chaque objet
        est reprobed après DELETE ; une suppression non confirmée retourne un
        ``partial/recovery_required`` honnête et le marker reste en place tant
        qu'un payload subsiste. Après disparition confirmée du marker, chaque
        référence ``space_ids`` est retirée du registre tokens. Toute réécriture
        exige une relecture validée prouvant zéro référence ; une ambiguïté
        conserve la barrière ABA et retourne ``partial``.

        Returns:
            ``{"status": "deleted", "files_deleted": N}`` si chaque clé est
            confirmée absente, ``{"status": "grants_cleaned"}`` pour une
            récupération explicite sans préfixe, sinon un retour ``partial``
            avec les clés non confirmées et une action de reprise explicite.
        """
        if not bootstrap_admin and actor is None and local_label is None and _native is None:
            return {
                "status": "error",
                "message": (
                    "Stored manager identity is required before deletion"
                ),
            }

        await assert_space_not_reserved(space_id)
        storage = _native.storage if _native is not None else get_storage()
        meta_key = f"{space_id}/_meta.json"
        from .tokens import TOKENS_KEY

        caller = ("native_user:" + _native.action.user_id if _native is not None else "bootstrap_admin" if bootstrap_admin
                  else f"local_declared:{local_label}" if local_label is not None else actor.name)
        actor_hash = None if actor is None else actor.hash

        def partial_delete(
            message: str,
            *,
            files_total: int,
            files_deleted: int,
            failed_keys: list[str],
            marker_preserved: bool | None,
        ) -> dict:
            if marker_preserved is True:
                action = (
                    "Retry space_delete with the same space_id: the commit marker "
                    "is preserved and only remaining objects will be deleted. Do "
                    "not recreate the space in the meantime."
                )
            elif marker_preserved is False:
                action = (
                    f"An admin must inspect the exact '{space_id}/' prefix; the commit "
                    "marker is absent. Do not recreate this identifier or delete any "
                    "residue without confirming its origin."
                )
            else:
                action = (
                    "Retry space_delete with the same space_id. If the marker is already "
                    "absent, verify that the prefix is empty before considering deletion complete."
                )
            return {
                "status": "partial",
                "space_id": space_id,
                "recovery_required": True,
                "catalog_state": "unverified",
                "message": message,
                "files_total": files_total,
                "files_deleted": files_deleted,
                "failed_keys": sorted(set(failed_keys)),
                "marker_preserved": marker_preserved,
                "recovery": {
                    "retry_safe": marker_preserved is not False,
                    "action": action,
                },
            }

        async def delete_and_confirm(key: str) -> bool | None:
            """True=absent confirmé, False=encore présent, None=illisible."""
            try:
                await storage.delete(key)
            except Exception:
                # Timeout après DELETE possible : seule la reprobe décide.
                pass
            try:
                return not await storage.exists(key)
            except Exception:
                return None

        async def finish_access_cleanup(
            *,
            files_total: int,
            files_deleted: int,
            recovered: bool = False,
        ) -> dict:
            """Retire et confirme tous les grants après commit de suppression.

            Le caller tient déjà ``space_lifecycle(space_id)`` puis
            ``tokens``. Aucun autre mutateur supporté ne peut donc intercaler
            une réécriture du registre dans cette fenêtre.
            """
            if _native is not None:
                # Native grant cleanup belongs to the following B1 finalization,
                # after the prefix is confirmed empty, never the legacy writer.
                return dict(status='deleted', space_id=space_id, files_deleted=files_deleted,
                            files_total=files_total)
            scoped_tokens = [
                token
                for token in token_store.tokens
                if space_id in token.space_ids
            ]
            changed_hashes = sorted(token.hash for token in scoped_tokens)
            if not scoped_tokens:
                return {
                    "status": "deleted",
                    "space_id": space_id,
                    "files_deleted": files_deleted,
                    "files_total": files_total,
                    "access_grants_removed": 0,
                }

            for token in scoped_tokens:
                token.space_ids = [
                    scoped
                    for scoped in token.space_ids
                    if scoped != space_id
                ]

            try:
                await token_service._save_store(token_store)
            except Exception:
                # Timeout post-PUT possible : seule la relecture validée
                # ci-dessous décide si la révocation est committée.
                pass

            try:
                persisted = await token_service._load_store()
            except Exception:
                # Le PUT peut avoir committé malgré une erreur ou une relecture
                # impossible. Invalider fail-closed les anciennes projections
                # empêche alors un cache local de conserver un grant peut-être
                # révoqué. La requête suivante reconstruira l'autorité depuis
                # le registre durable.
                if changed_hashes:
                    token_service._invalidate_in_fresh_store(changed_hashes)
                token_service._emit_delegated_access_audit(
                    "space_delete_grants_unconfirmed",
                    caller=caller,
                    details={
                        "actor_token_hash": actor_hash,
                        "space_id": space_id,
                        "target_token_hashes": changed_hashes,
                        "recovered": recovered,
                        "confirmation": "unreadable",
                    },
                )
                return {
                    "status": "partial",
                    "space_id": space_id,
                    "recovery_required": True,
                    "message": (
                        "Space data was deleted, but access revocation could not be confirmed."
                    ),
                    "files_total": files_total,
                    "files_deleted": files_deleted,
                    "failed_keys": [TOKENS_KEY],
                    "marker_preserved": False,
                    "access_grants_pending": None,
                    "recovery": {
                        "retry_safe": None,
                        "action": (
                            "An admin must inspect the state, then retry space_delete "
                            f"for '{space_id}' with recover_access_grants=True. Do not "
                            "recreate this identifier until _system/tokens.json has "
                            "been confirmed to contain no references."
                        ),
                    },
                }

            pending = [
                token
                for token in persisted.tokens
                if space_id in token.space_ids
            ]
            if pending:
                if bootstrap_admin or local_label is not None:
                    actor_can_retry = True
                else:
                    actor_can_retry = (
                        token_service._authorize_stored_manager(
                            persisted, actor.hash, space_id=space_id
                        )
                        is not None
                    )
                if actor_can_retry:
                    action = (
                        "Retry space_delete with the same space_id and "
                        "recover_access_grants=True: the prefix is already empty and "
                        "only the remaining access revocations will be retried."
                    )
                else:
                    action = (
                        "The caller no longer has authority to retry. An admin must "
                        "retry space_delete with recover_access_grants=True to complete "
                        "access revocation."
                    )
                return {
                    "status": "partial",
                    "space_id": space_id,
                    "recovery_required": True,
                    "message": (
                        "Space data was deleted, but access revocation is incomplete."
                    ),
                    "files_total": files_total,
                    "files_deleted": files_deleted,
                    "failed_keys": [TOKENS_KEY],
                    "marker_preserved": False,
                    "access_grants_pending": len(pending),
                    "recovery": {
                        "retry_safe": actor_can_retry,
                        "action": action,
                    },
                }

            token_service._invalidate_in_fresh_store(changed_hashes)
            token_service._emit_delegated_access_audit(
                "space_delete_grants",
                caller=caller,
                details={
                    "actor_token_hash": actor_hash,
                    "space_id": space_id,
                    "grants_removed": len(changed_hashes),
                    "target_token_hashes": changed_hashes,
                    "recovered": recovered,
                },
            )

            result = {
                "status": "grants_cleaned" if recovered else "deleted",
                "space_id": space_id,
                "files_deleted": files_deleted,
                "files_total": files_total,
                "access_grants_removed": len(changed_hashes),
            }
            if recovered:
                result["recovered"] = True
            return result

        # Vérifier l'existence
        try:
            marker_exists = await storage.exists(meta_key)
        except Exception:
            return partial_delete(
                "Could not confirm whether the commit marker exists.",
                files_total=0,
                files_deleted=0,
                failed_keys=[meta_key],
                marker_preserved=None,
            )
        if not marker_exists:
            try:
                residual = await storage.list_objects(f"{space_id}/")
            except Exception:
                return partial_delete(
                    "The commit marker is absent, but the prefix could not be verified.",
                    files_total=0,
                    files_deleted=0,
                    failed_keys=[meta_key],
                    marker_preserved=False,
                )
            residual_keys = [str(item.get("Key", "")) for item in residual]
            if residual_keys:
                return partial_delete(
                    "The commit marker is absent and residual objects remain; "
                    "automatic cleanup was refused.",
                    files_total=len(residual_keys),
                    files_deleted=0,
                    failed_keys=residual_keys,
                    marker_preserved=False,
                )
            if any(
                space_id in token.space_ids
                for token in token_store.tokens
            ):
                if not recover_access_grants:
                    return {
                        "status": "not_found",
                        "space_id": space_id,
                        "message": (
                            f"Space '{space_id}' was not found. Existing access "
                            "grants are preserved because they may be intentional "
                            "pre-grants. To resume a known earlier deletion, retry with "
                            "recover_access_grants=True."
                        ),
                    }
                return await finish_access_cleanup(
                    files_total=0,
                    files_deleted=0,
                    recovered=True,
                )
            return {
                "status": "not_found",
                "space_id": space_id,
                "message": f"Space '{space_id}' not found",
            }

        # ── Garde Hivemind refus-par-défaut (HM-10, symétrique de restore) ──
        try:
            label = await hive_status_label(storage, space_id)
        except CorruptedStateError:
            return {
                "status": "error",
                "message": (
                    f"Deletion refused: Hivemind coordination state for '{space_id}' "
                    "is corrupt or unreadable. Fail-closed: deletion is refused "
                    "regardless of unsafe_recovery because the target cannot be "
                    "classified safely. See ADR-0014."
                ),
            }

        if (
            label in ("hivemind_healthy", "hivemind_blocked", "unsafe", "resync_required")
            and not unsafe_recovery
        ):
            return {
                "status": "error",
                "message": (
                    f"Deletion refused: '{space_id}' is a shared or unsafe Hivemind "
                    f"space (label='{label}'). Deletion would erase Project Mesh "
                    "coordination state and move other peers to resync/unsafe. Pass "
                    "unsafe_recovery=True for an EXPLICIT unsafe deletion. See ADR-0014."
                ),
            }

        if not unsafe_recovery and label in ("local_only", "not_a_space"):
            try:
                await assert_direct_local_allowed(space_id)
            except Exception:
                return {
                    "status": "error",
                    "message": (
                        f"Deletion refused: '{space_id}' has irreversible Project "
                        "Mesh source provenance. Pass unsafe_recovery=True only for "
                        "an explicit destructive recovery."
                    ),
                }

        # Lister puis dédupliquer tous les objets observés. Le marker est
        # ajouté explicitement si LIST ne le renvoie pas malgré le HEAD initial.
        try:
            all_objects = await storage.list_objects(f"{space_id}/")
        except Exception:
            return partial_delete(
                "Could not list the objects to delete.",
                files_total=1,
                files_deleted=0,
                failed_keys=[],
                marker_preserved=True,
            )
        all_keys = list(
            dict.fromkeys(
                [str(item.get("Key", "")) for item in all_objects] + [meta_key]
            )
        )
        transition_key = f'{space_id}/_catalog_transition.json'
        payload_keys = [key for key in all_keys if key and key not in (meta_key, transition_key)]
        files_total = len(payload_keys) + 1
        files_deleted = 0
        failed_payload: list[str] = []

        # Persist local lifecycle evidence before removing payload. A crash
        # can otherwise leave an intact marker/rules/keeps after deleting just
        # one note; a rescan must not certify that interrupted deletion.
        try:
            await storage.put_json(transition_key, {'version': 1, 'operation': 'delete'})
        except Exception:
            return partial_delete(
                'Could not record the deletion boundary; payload was preserved.',
                files_total=files_total, files_deleted=0, failed_keys=[],
                marker_preserved=True,
            )

        # #694 (§6.6): hide this space's analytics history before the first
        # deletion. In memory at once, durable close in the background; it
        # never blocks or changes the deletion.
        analytics.close_generation(space_id)

        # Phase 1 : payload. Le marker n'est JAMAIS touché si une seule clé
        # reste présente ou illisible.
        for key in payload_keys:
            confirmed_absent = await delete_and_confirm(key)
            if confirmed_absent is True:
                files_deleted += 1
            else:
                failed_payload.append(key)
        if failed_payload:
            return partial_delete(
                "Payload deletion is incomplete; the commit marker was preserved.",
                files_total=files_total,
                files_deleted=files_deleted,
                failed_keys=failed_payload,
                marker_preserved=True,
            )

        # Re-LIST avant le marker : capte un objet non présent dans le snapshot
        # initial ou apparu concurremment. Il sera traité lors d'un retry.
        try:
            remaining = await storage.list_objects(f"{space_id}/")
        except Exception:
            return partial_delete(
                "The payload was deleted, but the final prefix could not be confirmed; "
                "the commit marker was preserved.",
                files_total=files_total,
                files_deleted=files_deleted,
                failed_keys=[],
                marker_preserved=True,
            )
        remaining_payload = [
            str(item.get("Key", ""))
            for item in remaining
            if str(item.get("Key", "")) not in ("", meta_key, transition_key)
        ]
        if remaining_payload:
            return partial_delete(
                "Payload objects remain; the commit marker was preserved.",
                files_total=max(files_total, files_deleted + len(remaining_payload) + 1),
                files_deleted=files_deleted,
                failed_keys=remaining_payload,
                marker_preserved=True,
            )

        # All original payload, including rules and keeps, is now absent. It
        # is safe to retire the local intent: even a crash before marker DELETE
        # leaves an incomplete canonical space which cannot be reverified.
        if await delete_and_confirm(transition_key) is not True:
            return partial_delete(
                'The deletion boundary could not be retired; marker preserved.',
                files_total=files_total, files_deleted=files_deleted,
                failed_keys=[transition_key], marker_preserved=True,
            )

        # Phase 2 : publication de la suppression en retirant le marker EN
        # DERNIER. Timeout post-DELETE confirmé absent = succès ; toute
        # observation présente/illisible reste partial.
        marker_absent = await delete_and_confirm(meta_key)
        if marker_absent is not True:
            return partial_delete(
                "The payload was deleted, but commit-marker deletion was not confirmed.",
                files_total=files_total,
                files_deleted=files_deleted,
                failed_keys=[meta_key],
                marker_preserved=True if marker_absent is False else None,
            )
        files_deleted += 1

        return await finish_access_cleanup(
            files_total=files_total,
            files_deleted=files_deleted,
        )


# ─────────────────────────────────────────────────────────────
# Singleton
# ─────────────────────────────────────────────────────────────

_space_service: SpaceService | None = None


def get_space_service() -> SpaceService:
    """Retourne le singleton SpaceService."""
    global _space_service
    if _space_service is None:
        _space_service = SpaceService()
    return _space_service
