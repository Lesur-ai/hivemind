# -*- coding: utf-8 -*-
"""
Service Live — Gestion des notes en temps réel.

Ce service encapsule les opérations sur les notes live :
    - write_note  : écrire une note (append-only, zéro conflit)
    - read_notes  : lire les notes avec filtres
    - search_notes : rechercher du texte dans les notes

Les notes live sont le cœur de la collaboration multi-agents.
Chaque note = 1 fichier S3 unique → aucun conflit possible entre agents.

Architecture :
    tools/live.py → LiveService (ce fichier) → StorageService (S3)

Voir S3_DATA_MODEL.md pour le format des notes (front-matter YAML + contenu).
Voir MCP_TOOLS_SPEC.md pour les catégories et le format de retour.
"""

import asyncio
import base64
import re
import json
import uuid
from datetime import datetime, timezone
from typing import Optional

from . import analytics
from .core_catalog import catalog_mutation
from .analytics import records as analytics_records
from .storage import get_storage
from .reservation_guard import assert_space_not_reserved
from .live_note_format import (
    MAX_NOTE_BYTES,
    decode_live_note_string,
    normalize_note_tags,
    split_live_note_front_matter,
)


def _admission_record(*, authored_content=None, **fields):
    """Capture native observed names inside analytics' no-raise boundary.

    Native client_name is an identity UUID. The already labelled note carries
    the name from the exact authority snapshot used for the confirmed write;
    no directory read or content enters the analytics record.
    """
    if authored_content is not None:
        from .auth_authorship import read_author
        author = read_author(authored_content)
        fields["agent_display_name"] = author.agent if author else None
        fields["agent_id"] = author.agent_id if author else None
    else:
        fields["agent_display_name"] = fields.get("agent")
    return analytics_records.admission(**fields)


# ─────────────────────────────────────────────────────────────
# Constantes
# ─────────────────────────────────────────────────────────────

# VULN-07 fix : limites de taille pour les contenus
MAX_NOTE_CONTENT_SIZE = 100_000  # 100K caractères max par note
MAX_LIVE_READ_LIMIT = 500  # VULN-10 fix : taille max d'UNE page de live_read (#3749 : le curseur atteint le reste)
READ_BATCH = 50  # notes lues par lot pendant une page : seule la page demandée est lue

# Catégories de notes autorisées (cf. MCP_TOOLS_SPEC.md)
VALID_CATEGORIES = [
    "observation",  # Constat factuel ("Le build passe")
    "decision",  # Choix technique ("On part sur S3")
    "todo",  # Tâche à faire ("Implémenter le backup")
    "insight",  # Pattern découvert ("Le pattern X marche")
    "question",  # Question ouverte ("Supporter le CSV ?")
    "progress",  # Avancement ("Module auth : 80%")
    "issue",  # Problème, bug ("Timeout LLM > 60s")
]


class LiveService:
    """
    Service de gestion des notes live.

    Toutes les méthodes sont async et retournent un dict
    avec un champ "status" conforme à la convention MCP.
    """

    def __init__(self, *, read_storage=None):
        # Browser-owned personal reads bind to the prepared runtime's storage,
        # avoiding a stale legacy singleton during coordinated AUTH17 startup.
        self._read_storage = read_storage

    @catalog_mutation()
    async def write_note(
        self,
        space_id: str,
        category: str,
        content: str,
        tags: str = "",
    ) -> dict:
        """
        Écrit une note live (append-only, aucun conflit possible).

        Crée un fichier Markdown avec front-matter YAML + contenu.
        Le nom de fichier est unique : {timestamp}_{agent}_{category}_{uuid8}.md

        L'identité de l'agent est TOUJOURS le client_name du token
        d'authentification (v0.8.1 — Token = Agent). Pas de paramètre
        agent pour garantir la cohérence avec le consolidateur.

        Args:
            space_id: Espace cible
            category: Type de note (observation, decision, todo, etc.)
            content: Corps de la note (texte libre)
            tags: Tags séparés par des virgules (optionnel)

        Returns:
            {"status": "created", "filename": "...", ...}
        """
        # VULN-07 fix : valider la taille du contenu
        if len(content) > MAX_NOTE_CONTENT_SIZE:
            return {
                "status": "error",
                "message": (
                    f"Content too long ({len(content)} characters, "
                    f"maximum {MAX_NOTE_CONTENT_SIZE})"
                ),
            }

        # Valider la catégorie
        if category not in VALID_CATEGORIES:
            return {
                "status": "error",
                "message": (
                    f"Invalid category: '{category}'. "
                    f"Valid values: {', '.join(VALID_CATEGORIES)}"
                ),
            }

        try:
            tag_list = normalize_note_tags(tags)
        except ValueError as error:
            return {"status": "error", "message": str(error)}

        storage = get_storage()

        # Vérifier que l'espace existe
        if not await storage.exists(f"{space_id}/_meta.json"):
            return {
                "status": "not_found",
                "message": f"Space '{space_id}' not found",
            }

        # Agent = client_name du token (toujours, jamais de paramètre libre)
        from ..auth.context import get_current_agent_name

        agent = get_current_agent_name()
        if not isinstance(agent, str) or agent == "":
            return {
                "status": "error",
                "message": "A non-empty client_name identity is required to write a note",
            }

        # Construire le nom de fichier unique
        # Format : {YYYYMMDD}T{HHMMSS}_{agent}_{category}_{uuid8}.md
        now = datetime.now(timezone.utc)
        timestamp_str = now.strftime("%Y%m%dT%H%M%S")
        from ..auth.context import get_effective_token_info, get_local_caller
        info = get_effective_token_info()
        local_caller = get_local_caller()
        # Stable-authorship notes (AUTH17, LOCAL-2) carry a full unique note ID,
        # which also keeps them out of the legacy name-based GC selection.
        uuid8 = (str(uuid.uuid4()) if local_caller is not None
                 or (info is not None and info.get('type') == 'auth17') else uuid.uuid4().hex[:8])
        # Nettoyer le nom d'agent (garder uniquement alphanum + tirets)
        safe_agent = re.sub(r"[^a-zA-Z0-9_-]", "", agent) or "agent"
        filename = f"{timestamp_str}_{safe_agent}_{category}_{uuid8}.md"

        # Construire le front-matter YAML + contenu Markdown
        front_matter = (
            f"---\n"
            f'timestamp: "{now.isoformat()}"\n'
            f"agent: {json.dumps(agent, ensure_ascii=False)}\n"
            f'category: "{category}"\n'
            f"tags: {json.dumps(tag_list)}\n"
            f'space_id: "{space_id}"\n'
            f"---\n\n"
        )
        full_content = front_matter + content
        try:
            encoded_size = len(full_content.encode("utf-8"))
        except UnicodeError:
            return {"status": "error", "message": "The note must be valid UTF-8"}
        if encoded_size > MAX_NOTE_BYTES:
            return {"status": "error", "message": f"The encoded note exceeds {MAX_NOTE_BYTES} bytes"}

        # Re-prove the local route at the real mutation boundary.  The SHORT
        # engine's registry-resolved sink is deliberately inert: a caller may
        # retain that engine while Project Mesh source preparation changes the
        # space from DIRECT_LOCAL to UNSAFE/STAGED.  This durable check plus
        # route resolution fences both transition phases:
        #
        # * PREPARING is still structurally local but carries a reservation;
        # * COMPLETE no longer reserves: HEALTHY routes STAGED, while durable
        #   preparation provenance fences a lost/restored-empty Hivemind prefix.
        # There is deliberately no earlier reservation probe: it would repeat
        # the same durable preparation GET on every successful hot-path write
        # without protecting the actual mutation boundary.
        #
        # Lazy imports avoid live -> engines/write_sink/lifecycle import cycles.
        from .hivemind.lifecycle import WriteRoute, resolve_write_route
        from .reservation_guard import assert_direct_local_allowed
        from .write_sink import DirectLocalWriteFenced

        await assert_space_not_reserved(space_id)
        route = await resolve_write_route(storage, space_id)
        if route is not WriteRoute.DIRECT_LOCAL:
            raise DirectLocalWriteFenced(space_id)
        await assert_direct_local_allowed(space_id)

        # Écrire sur S3 — 1 seul PUT, aucun lock nécessaire.  Object storage
        # has no transaction spanning the route check and PUT; Project Mesh
        # source preparation therefore still requires operator quiescence.
        key = f"{space_id}/live/{filename}"
        from ..auth.context import get_effective_token_info
        from .auth_runtime import get_auth_runtime
        info = get_effective_token_info()
        if local_caller is not None:
            # LOCAL-2 (§4.4, §8): closed declared authorship written by the
            # server; the final check is the durable mode epoch and the common
            # status of the space, with no principal barrier or ticket.
            from .auth_authorship import label_local_note
            from .local_mode import LocalModeError, local_effect, prove_local_effect, space_unavailable
            from .store_effect_guard import MaintenanceRefusal
            full_content = label_local_note(full_content, local_caller.submission())

            async def write():
                await prove_local_effect(local_caller.mode_epoch, space_id, storage=storage)
                await storage.put(key, full_content)
            try:
                # #2962: the proof and the write are one effect behind the
                # maintenance pause a complete backup or restore holds.
                await local_effect(space_id, "short", write)
            except LocalModeError as error:
                if str(error) == "space_unavailable":
                    return space_unavailable()
                return {"status": "error", "code": str(error),
                        "message": "The note was not written: the local mode epoch could not be proved"}
            except MaintenanceRefusal as error:
                if str(error) == "space_unavailable":
                    return space_unavailable()
                return {"status": "error", "code": str(error),
                        "message": ("The note was not written: this space is paused for maintenance, "
                                    "such as a backup. Retry shortly." if str(error) == "maintenance_paused"
                                    else "The note was not written: the maintenance state could not be read.")}
        elif info is not None and info.get('type') == 'auth17':
            runtime = get_auth_runtime()
            if runtime is None:
                from .auth_policy import RuntimeRefusal
                raise RuntimeRefusal('auth_runtime_authority')
            identity = runtime.short.identity(info)
            full_content = runtime.short.label(identity, key, full_content)
            await runtime.short.commit(identity, space_id, key, full_content)
        else:
            await storage.put(key, full_content)

        # #2243: the space's roster keeps this agent even if a consolidation
        # takes the note before any roster read. In memory, never raises.
        from .space_agents import note_written
        note_written(space_id, key, full_content)

        analytics.emit(_admission_record, space=space_id, note_key=key,
                       admitted_at=datetime.now(timezone.utc),
                       size=len(full_content.encode("utf-8")), agent=agent, category=category,
                       agent_id=(info.get("agent_id") if isinstance(info, dict)
                                 and info.get("type") == "auth17" else None),
                       authored_content=(full_content if isinstance(info, dict)
                                         and info.get("type") == "auth17" else None))

        return {
            "status": "created",
            "space_id": space_id,
            "filename": filename,
            "category": category,
            "agent": agent,
            "size": len(full_content.encode("utf-8")),
            "timestamp": now.isoformat(),
        }

    async def read_notes(
        self,
        space_id: str,
        limit: int = 50,
        category: str = "",
        agent: str = "",
        since: str = "",
        cursor: str = "",
    ) -> dict:
        """
        Lit les notes live récentes avec filtres optionnels.

        Les notes sont retournées du plus récent au plus ancien, par pages :
        ``next_cursor`` (opaque) atteint la page suivante (#3749).

        Args:
            space_id: Espace cible
            limit: Nombre max de notes (défaut 50)
            category: Filtrer par catégorie (optionnel)
            agent: Filtrer par agent (optionnel)
            since: ISO datetime — notes après cette date (optionnel)
            cursor: ``next_cursor`` de la page précédente (optionnel)

        Returns:
            {"status": "ok", "notes": [...], "total": N, "has_more": bool, "next_cursor": str}
        """
        return await self._read_notes(space_id, limit, category, agent, since, cursor=cursor)

    async def read_agent_notes(self, space_id: str, agent_id: str, limit: int, offset: int = 0) -> dict:
        """Read or count current notes with stable authorship for the Portal."""
        return await self._read_notes(space_id, limit, agent_id=agent_id, offset=offset)

    async def _read_notes(self, space_id, limit, category='', agent='', since='', *, agent_id=None, offset=0, cursor=''):
        # VULN-10 fix : borner le limit ; #2476 (AUDIT-07-F3) : aussi par le
        # bas, une limite ou un offset négatif ne contourne plus le plafond.
        limit = min(max(limit, 0), MAX_LIVE_READ_LIMIT)
        offset = max(offset, 0)

        storage = self._read_storage if self._read_storage is not None else get_storage()
        if not await storage.exists(f"{space_id}/_meta.json"):
            return {
                "status": "not_found",
                "message": f"Space '{space_id}' not found",
            }

        # Gate Hivemind unique (fail-closed : corruption propage). Le skip du
        # sidecar live/_origin/ n'est légitime QUE sur un space Hivemind confirmé
        # (P5-7) — sinon un objet legacy sous ce préfixe serait perdu sur un space
        # non-Hivemind (régression byte-for-byte).
        is_hive = await _is_confirmed_hive(storage, space_id)

        if agent_id is None:
            # Outil MCP : une page, curseur opaque ; seules les notes de la page
            # sont lues (#3749). Le Portail (agent_id) garde son compte exact.
            after = decode_cursor(cursor) if cursor else None

            def accept(note):
                return not ((category and note["category"] != category)
                            or (agent and note["agent"] != agent)
                            or (since and note["timestamp"] < since))

            notes, more, last = await _note_page(storage, space_id, is_hive, accept, limit, after)
            await _enrich_provenance(storage, space_id, notes, is_hive=is_hive)
            return {
                "status": "ok",
                "space_id": space_id,
                "notes": notes,
                "total": len(notes),
                "has_more": more,
                "next_cursor": encode_cursor(*last) if more and last[0] else "",
            }

        # Lire toutes les notes live depuis S3
        all_notes = await storage.list_and_get(f"{space_id}/live/")

        # Parser et filtrer les notes
        parsed = []
        for item in all_notes:
            if is_hive and _is_origin_sidecar(item["key"], space_id):
                continue  # Sidecar de provenance (live/_origin/) → pas une note
            note = _parse_note(item["key"], item["content"])
            if note is None:
                continue  # Note mal formée → skip silencieux

            # Appliquer les filtres
            if category and note["category"] != category:
                continue
            if agent and note["agent"] != agent:
                continue
            if agent_id is not None and note.get("agent_id") != agent_id:
                continue
            if since and note["timestamp"] < since:
                continue

            parsed.append(note)

        # Count-only Portal reads do not return or enrich note bodies.
        if agent_id is None:
            parsed.sort(key=lambda n: n["timestamp"], reverse=True)
        elif limit:
            parsed.sort(key=lambda n: (n['timestamp'], n['filename']), reverse=True)

        # Appliquer la limite
        total = len(parsed)
        notes = parsed[offset:offset + limit]

        # Enrichissement provenance (Hivemind-only, byte-préservant — P5-7).
        if agent_id is None or limit:
            await _enrich_provenance(storage, space_id, notes, is_hive=is_hive)

        return {
            "status": "ok",
            "space_id": space_id,
            "notes": notes,
            "total": len(notes),
            "has_more": total > offset + limit,
            **({"matching_total": total} if agent_id is not None else {}),
        }

    async def search_notes(
        self,
        space_id: str,
        query: str,
        limit: int = 20,
        cursor: str = "",
    ) -> dict:
        """
        Recherche texte (case-insensitive) dans les notes live, par pages.

        Args:
            space_id: Espace cible
            query: Texte à chercher
            limit: Nombre max de résultats par page (défaut 20)
            cursor: ``next_cursor`` de la page précédente (optionnel)

        Returns:
            {"status": "ok", "notes": [...], "total": N, "has_more": bool, "next_cursor": str}
        """
        storage = get_storage()
        if not await storage.exists(f"{space_id}/_meta.json"):
            return {
                "status": "not_found",
                "message": f"Space '{space_id}' not found",
            }

        # Gate Hivemind unique (fail-closed) : skip du sidecar uniquement sur un
        # space Hivemind confirmé (cf. read_notes). Non-Hivemind = legacy
        # byte-for-byte, tous les objets live/* passent à _parse_note.
        is_hive = await _is_confirmed_hive(storage, space_id)
        after = decode_cursor(cursor) if cursor else None
        query_lower = query.lower()
        # #2476 (AUDIT-07-F3): one page answers at most the read cap; #3749: the
        # cursor reaches the rest.
        limit = min(max(limit, 0), MAX_LIVE_READ_LIMIT)
        notes, more, last = await _note_page(
            storage, space_id, is_hive, lambda note: query_lower in note["content"].lower(), limit, after)

        # Enrichissement provenance (Hivemind-only, byte-préservant — P5-7).
        await _enrich_provenance(storage, space_id, notes, is_hive=is_hive)

        return {
            "status": "ok",
            "space_id": space_id,
            "query": query,
            "notes": notes,
            "total": len(notes),
            "has_more": more,
            "next_cursor": encode_cursor(*last) if more and last[0] else "",
        }


# ─────────────────────────────────────────────────────────────
# Lecture par pages (#3749)
# ─────────────────────────────────────────────────────────────


class LiveCursorError(ValueError):
    """The cursor is not one this server issued."""


_CURSOR_NAME = re.compile(r'[^\x00-\x1f\x7f\\]+')  # any stored key text; the size is bounded below
_CURSOR_NAME_MAX_BYTES = 1024  # the storage key ceiling (UTF-8 bytes)
_CURSOR_MAX = 2852  # base64 of the worst case: 1024 escaped quotes (2048 bytes) + fixed fields + a 64-char stamp
_CURSOR_STAMP = re.compile(r"[0-9A-Za-z:+.\- ]{0,64}")
_SECOND = 15  # len("YYYYMMDDTHHMMSS"): the creation second a note filename starts with


def encode_cursor(position: str, timestamp: str) -> str:
    """Opaque position: the last note returned (its key below ``<space>/live/`` and its timestamp)."""
    raw = json.dumps({"v": 1, "after": position, "ts": timestamp}, separators=(",", ":"), ensure_ascii=False).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[str, str]:
    """The ``(key, timestamp)`` a cursor stands after; anything else is refused."""
    try:
        if type(cursor) is not str or not 1 <= len(cursor) <= _CURSOR_MAX or not re.fullmatch(r"[A-Za-z0-9_-]+", cursor):
            raise ValueError
        value = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if (type(value) is not dict or set(value) != {"v", "after", "ts"} or value["v"] != 1
                or type(value["after"]) is not str or _CURSOR_NAME.fullmatch(value["after"]) is None
                or len(value["after"].encode()) > _CURSOR_NAME_MAX_BYTES
                or any(part in ("", ".", "..") for part in value["after"].split("/"))
                or type(value["ts"]) is not str or _CURSOR_STAMP.fullmatch(value["ts"]) is None):
            raise ValueError
    except (ValueError, TypeError):
        raise LiveCursorError("invalid_cursor") from None
    return value["after"], value["ts"]


async def list_keys(storage, prefix: str, page: int = 1000) -> list[str]:
    """Every key under ``prefix``, a page of metadata at a time (keys only are kept).

    The process storage lists with ``max_keys`` and ``start_after``; an adapter
    that offers just ``list_objects(prefix)`` raises ``TypeError`` on its first
    call and is listed whole.
    """
    keys, after = [], ""
    while True:
        try:
            rows = await storage.list_objects(prefix, max_keys=page, start_after=after)
        except TypeError:
            if keys or after:
                raise
            return [row["Key"] for row in await storage.list_objects(prefix)]
        keys.extend(row["Key"] for row in rows)
        if len(rows) < page:
            return keys
        if rows[-1]["Key"] <= after:
            raise ValueError("object listing did not advance")  # never loop on a listing that ignores start_after
        after = rows[-1]["Key"]


def _second(key: str) -> str:
    return key.rsplit("/", 1)[-1][:_SECOND]


async def _note_page(storage, space_id, is_hive, accept, limit, cursor) -> tuple[list[dict], bool, tuple[str, str]]:
    """One page of matching notes, newest first, reading only what it needs.

    The order is: creation second (the start of the filename) descending, then
    timestamp descending, then key ascending. For every note the product wrote
    (filename second = timestamp second) it is the order of a read of every
    note: timestamp descending, equal timestamps in ascending key order. Keys
    are read from the newest second down, one whole second at a time, until the
    matches already outnumber ``limit`` (older seconds cannot come before them);
    the page is then cut in that order. ``cursor`` is the ``(key, timestamp)`` of the last
    note of the previous page. Returns ``(notes, has_more, last)`` with ``last``
    the ``(key below live/, timestamp)`` of the last note returned.
    """
    prefix = f"{space_id}/live/"
    keys = sorted(
        (k for k in await list_keys(storage, prefix)
         if not k.endswith("/.keep") and not (is_hive and _is_origin_sidecar(k, space_id))),
        key=lambda k: (_second(k), k), reverse=True)  # the page order's primary key, so nested legacy keys follow it too
    after_key, after_stamp = cursor if cursor else ("", "")
    if cursor:
        keys = [k for k in keys if _second(k) <= _second(after_key)]

    def after_cursor(key, note):
        # Inside the cursor's own second only what follows it in the legacy order.
        if not cursor or _second(key) != _second(after_key):
            return True
        return note["timestamp"] < after_stamp or (note["timestamp"] == after_stamp and key[len(prefix):] > after_key)

    matched, boundary = [], False   # (key, note) in descending key order
    for start in range(0, len(keys), READ_BATCH):
        batch = keys[start:start + READ_BATCH]
        contents = await asyncio.gather(*(storage.get(k) for k in batch))
        for key, content in zip(batch, contents):
            # A whole second is read before the page is cut.
            if len(matched) > limit and matched and _second(key) != _second(matched[-1][0]):
                boundary = True
                break
            if content is None:
                continue
            note = _parse_note(key, content)
            if note is None or not accept(note) or not after_cursor(key, note):
                continue
            matched.append((key, note))
        if boundary:
            break
    matched.reverse()  # ascending key: the tie order of a whole-prefix read
    matched.sort(key=lambda pair: pair[1]["timestamp"], reverse=True)
    # The creation second leads, so the order is total and a cursor never skips a
    # note (stable: inside a second, timestamp descending then key ascending).
    matched.sort(key=lambda pair: _second(pair[0]), reverse=True)
    page = matched[:limit]
    last = (page[-1][0][len(prefix):], page[-1][1]["timestamp"]) if page else ("", "")
    return [note for _, note in page], len(matched) > limit, last


# ─────────────────────────────────────────────────────────────
# Helpers internes
# ─────────────────────────────────────────────────────────────


def _is_origin_sidecar(key: str, space_id: str) -> bool:
    """True si ``key`` est un sidecar de provenance ``live/_origin/...`` (P5-7) —
    PAS une note. ``list_and_get(.../live/)`` ramène tout le sous-arbre, sidecars
    inclus ; on les exclut avant le parsing de note.

    ATTENTION : ce skip n'est légitime QUE sur un space Hivemind confirmé. Sur un
    space NON-Hivemind, ``live/_origin/`` n'est pas un sidecar P5-7 mais un objet
    legacy ordinaire ; le sauter ferait perdre des notes (régression
    byte-for-byte). L'appelant DOIT donc gater cet appel derrière
    ``is_hivemind_space`` confirmé (cf. ``read_notes`` / ``search_notes``)."""
    return key.startswith(f"{space_id}/live/_origin/")


async def _is_confirmed_hive(storage, space_id: str) -> bool:
    """Gate Hivemind unique pour les chemins de lecture (P5-7). Réutilise le
    résolveur fail-closed du lifecycle : sur corruption critique, la
    ``CorruptedStateError`` PROPAGE (jamais lue comme « non-Hivemind »). C'est la
    MÊME autorité que ``_enrich_provenance`` consomme — on ne décide « est-ce un
    space Hivemind ? » qu'à un seul endroit logique.

    Le skip du sidecar ``live/_origin/`` (cf. ``_is_origin_sidecar``) est
    conditionné à ce verdict : un space NON-Hivemind voit TOUS ses objets
    ``live/*`` passer à ``_parse_note`` comme avant P5-7 (byte-for-byte)."""
    # Import paresseux : éviter un cycle live (core/) <-> hivemind (core/hivemind/).
    from .hivemind.lifecycle import is_hivemind_space

    return await is_hivemind_space(storage, space_id)


def _parse_note(key: str, raw_content: str) -> Optional[dict]:
    """
    Parse une note live depuis son contenu brut (front-matter YAML + body).

    Le front-matter est parsé sans librairie YAML externe (format simple).

    Args:
        key: Clé S3 complète (ex: "my-space/live/20260220T180000_cline_obs_a1b2.md")
        raw_content: Contenu brut du fichier (front-matter + body)

    Returns:
        Dict {filename, timestamp, agent, category, tags, content}
        ou None si le format est invalide
    """
    filename = key.split("/")[-1]

    # Séparer front-matter YAML et corps Markdown
    if raw_content.startswith("---"):
        parsed = split_live_note_front_matter(raw_content)
        if parsed is None:
            return None  # Front-matter mal formé
        front_matter_str, body = parsed
    else:
        # Pas de front-matter → corps brut
        body = raw_content.strip()
        front_matter_str = ""

    # Parser le front-matter (YAML simple, ligne par ligne)
    fm = {}
    for line in front_matter_str.split("\n"):
        if ":" in line:
            k, v = line.split(":", 1)
            fm[k.strip()] = decode_live_note_string(v)

    # Parser les tags (format JSON dans le YAML : tags: ["tag1", "tag2"])
    tags = []
    tags_raw = fm.get("tags", "")
    if tags_raw.startswith("["):
        try:
            tags = json.loads(tags_raw)
        except json.JSONDecodeError:
            tags = []

    from .auth_authorship import read_any_author
    from dataclasses import asdict
    # Declared (LOCAL-2) and AUTH17 provenance are both exposed as read-only
    # fields; the display ``agent`` below stays the front-matter label.
    author = read_any_author(raw_content)
    return {
        **(asdict(author) if author is not None else {}),
        "filename": filename,
        "timestamp": fm.get("timestamp", ""),
        "agent": fm.get("agent", ""),
        "category": fm.get("category", ""),
        "tags": tags,
        "content": body,
    }


# ─────────────────────────────────────────────────────────────
# Provenance Hivemind (P5-7) — enrichissement additif, byte-préservant
# ─────────────────────────────────────────────────────────────


async def _enrich_provenance(
    storage, space_id: str, notes: list[dict], *, is_hive: bool | None = None
) -> None:
    """
    Enrichit IN-PLACE chaque note avec ``note_id`` + ``provenance`` — UNIQUEMENT
    sur un space Hivemind (HIVEMIND.md §5.2). Additif et byte-préservant : ne
    touche JAMAIS le ``.md`` ni le front-matter (la provenance vient du sidecar
    ``live/_origin/{note_id}.json``).

    Gate fail-closed : sur un space NON-Hivemind, court-circuit total — aucun
    ``note_id``, aucune clé ``provenance`` -> sortie byte-identique au legacy. La
    corruption (``CorruptedStateError`` du contexte hive ou d'un sidecar) PROPAGE
    (jamais lue comme « non partagé »).

    ``is_hive`` : verdict Hivemind DÉJÀ résolu par l'appelant (read_notes /
    search_notes) via le MÊME résolveur fail-closed — passé pour ne décider du
    statut Hivemind qu'une seule fois par appel. ``None`` -> on (re)résout ici
    (compat appel direct), avec la même sémantique fail-closed.
    """
    # Imports paresseux : éviter un cycle live (core/) <-> hivemind (core/hivemind/).
    from .hivemind.lifecycle import is_hivemind_space, resolve_hive_context
    from .hivemind.note_replication import (
        NoteReplicationRuntime,
        note_id_from_filename,
        provenance_label,
    )
    from .hivemind.state import HivemindStateStore

    if is_hive is None:
        is_hive = await is_hivemind_space(storage, space_id)
    if not is_hive:
        return  # Non-Hivemind : sortie legacy byte-identique (aucune mutation).

    ctx = await resolve_hive_context(storage, space_id)
    local_node_id = ctx.node.node_id if ctx.node is not None else ""

    store = HivemindStateStore(storage=storage, space_id=space_id)
    runtime = NoteReplicationRuntime(store, storage, space_id)

    for note in notes:
        note_id = note_id_from_filename(note["filename"])
        note["note_id"] = note_id
        origin = await runtime.read_origin(note_id)  # CorruptedStateError propage
        if origin is not None:
            is_local = origin.origin_node_id == local_node_id
            note["provenance"] = {
                "origin_agent": origin.origin_agent,
                "origin_node_id": origin.origin_node_id,
                "is_local": is_local,
                "label": provenance_label(
                    origin_agent=origin.origin_agent,
                    is_local=is_local,
                    peer_alias=origin.origin_node_id,
                ),
            }
        else:
            # Pas de sidecar = note d'origine LOCALE (jamais répliquée).
            note["provenance"] = {
                "origin_agent": note["agent"],
                "origin_node_id": local_node_id,
                "is_local": True,
                "label": provenance_label(
                    origin_agent=note["agent"],
                    is_local=True,
                    peer_alias=local_node_id,
                ),
            }


# ─────────────────────────────────────────────────────────────
# Singleton
# ─────────────────────────────────────────────────────────────

_live_service: LiveService | None = None


def get_live_service() -> LiveService:
    """Retourne le singleton LiveService."""
    global _live_service
    if _live_service is None:
        _live_service = LiveService()
    return _live_service
