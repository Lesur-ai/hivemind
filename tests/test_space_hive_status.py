# -*- coding: utf-8 -*-
"""
Tests P2-4 (issue #36) — câblage du label de statut unifié sur les surfaces
de LECTURE de ``SpaceService`` (get_summary, export_space, get_info),
fail-closed (CorruptedStateError -> "unsafe" lié AU NIVEAU SERVICE).

Invariants vérifiés :
- chacune des 3 surfaces de succès retourne un champ ADDITIF
  ``hive_status_label`` reflétant ``hive_status_label()`` (espace 6-valeurs,
  distinct de la clé 4-valeurs ``hive_status`` de #10) ;
- espace non-Hivemind -> ``"local_only"`` ET tous les autres champs sont
  byte/forme-identiques à la baseline pré-P2 (golden) ;
- hive sain seedé -> ``"hivemind_healthy"`` ;
- corruption de node/members/node_status.json -> la surface NE LÈVE PAS, reste
  ``status=="ok"`` et remonte ``"unsafe"`` (NI ``local_only`` NI ``not_a_space``)
  — c'est le test fail-closed load-bearing ;
- ``graph_memory.token`` n'apparaît jamais dans space_summary/space_export ;
- le chemin d'écriture ``update()`` persiste TOUJOURS le document _meta.json
  complet (jamais une projection lossy).

Fichier distinct (mirroir de tests/test_hive_status_label.py) pour garder les
branches Vague-2 disjointes. On patche ``live_mem.core.space.get_storage`` (le
service lie get_storage localement) pour retourner une FakeStorage in-memory.
"""

import json

import pytest

from live_mem.core import space as space_module
from live_mem.core.hivemind import (
    HiveNodeStatus,
    HivemindStateStore,
    Member,
    MemberStatus,
    MembershipView,
    NodeHealth,
    NodeIdentity,
    generate_peer_keypair,
)
from tests.test_hivemind_state import FakeStorage as _BaseFakeStorage

SPACE = "p2-4-space"
NODE_ID = "nodep24000000000000000000000000aa"
GM_TOKEN = "SECRET-graph-token-abcdef-0123456789-do-not-leak"


# ─────────────────────────────────────────────────────────────
# FakeStorage étendu — la FakeStorage partagée (tests/test_hivemind_state.py)
# couvre l'API HivemindStateStore (put/put_json/get/get_json/delete/
# list_objects/exists) mais PAS list_and_get / list_prefixes, que
# get_summary / export_space appellent. On sous-classe ICI (jamais muter la
# fixture partagée) en restant fidèle à la sémantique de StorageService :
# list_and_get retourne des dicts {'key','content','size','last_modified'}
# (casse minuscule), exclude_keep défaut True (cf. src/.../storage.py:418).
# ─────────────────────────────────────────────────────────────


class FakeStorage(_BaseFakeStorage):
    async def list_and_get(self, prefix: str, exclude_keep: bool = True) -> list[dict]:
        objects = await self.list_objects(prefix)
        results: list[dict] = []
        for obj in objects:
            key = obj["Key"]
            if exclude_keep and key.endswith(".keep"):
                continue
            content = await self.get(key)
            if content is not None:
                results.append(
                    {
                        "key": key,
                        "content": content,
                        "size": obj["Size"],
                        "last_modified": str(obj.get("LastModified", "")),
                    }
                )
        return results

    async def list_prefixes(self, prefix: str, delimiter: str = "/") -> list[str]:
        prefixes: set[str] = set()
        plen = len(prefix)
        for key in self.objects:
            if not key.startswith(prefix):
                continue
            rest = key[plen:]
            if delimiter in rest:
                prefixes.add(prefix + rest.split(delimiter, 1)[0] + delimiter)
        return sorted(prefixes)


# ─────────────────────────────────────────────────────────────
# Helpers de seed
# ─────────────────────────────────────────────────────────────


async def _seed_meta(storage: FakeStorage, space_id: str = SPACE, *, graph_memory=None) -> None:
    """Seed un _meta.json valide (+ rules/bank) pour que les surfaces soient ok."""
    meta = {
        "space_id": space_id,
        "description": "desc-baseline",
        "owner": "owner-baseline",
        "created_at": "2026-01-01T00:00:00+00:00",
        "last_consolidation": None,
        "consolidation_count": 0,
        "total_notes_processed": 0,
        "version": 1,
    }
    if graph_memory is not None:
        meta["graph_memory"] = graph_memory
    await storage.put(f"{space_id}/_meta.json", json.dumps(meta, indent=2, ensure_ascii=False))
    await storage.put(f"{space_id}/_rules.md", "# Rules\n")
    await storage.put(f"{space_id}/live/.keep", "")
    await storage.put(f"{space_id}/bank/.keep", "")
    await storage.put(f"{space_id}/bank/activeContext.md", "ctx body")


async def _seed_healthy_hive(storage: FakeStorage, space_id: str = SPACE) -> HivemindStateStore:
    """node.json + >=1 membre ACTIVE + _meta.json présent => hivemind_healthy."""
    store = HivemindStateStore(storage=storage, space_id=space_id)  # type: ignore[arg-type]
    keys = generate_peer_keypair()
    await store.set_node_identity(NodeIdentity(node_id=NODE_ID, public_key=keys.public_key))
    await store.set_membership(
        MembershipView(
            epoch=1,
            members=[
                Member(
                    node_id=NODE_ID,
                    public_key=keys.public_key,
                    status=MemberStatus.ACTIVE.value,
                )
            ],
        )
    )
    return store


@pytest.fixture
def patched_storage(monkeypatch) -> FakeStorage:
    """FakeStorage in-memory injectée via le get_storage local de space.py."""
    storage = FakeStorage()
    monkeypatch.setattr(space_module, "get_storage", lambda: storage)
    return storage


@pytest.fixture
def stub_consolidation_queue(monkeypatch):
    """
    get_info fait un import paresseux
    ``from .consolidation_queue import get_consolidation_queue`` puis
    ``await get_consolidation_queue().get_space_summary(space_id)``.

    Le binding local résout l'attribut SUR LE MODULE consolidation_queue au
    moment de l'appel : on patche donc
    ``live_mem.core.consolidation_queue.get_consolidation_queue`` (pas
    ``space.get_consolidation_queue`` — qui n'existe pas) pour rester offline.
    """
    from live_mem.core import consolidation_queue as cq_module

    class _StubQueue:
        async def get_space_summary(self, space_id: str) -> dict:
            return {"pending": 0, "spaces": []}

    monkeypatch.setattr(cq_module, "get_consolidation_queue", lambda: _StubQueue())

    # #626: get_info also reports the automatic trigger state for the lane it
    # just read. Its policy logic has its own tests; stay offline here and
    # record the exact call so the golden proves the pass-through.
    from live_mem.core import mid_automation

    class _StubAutomation:
        def __init__(self):
            self.calls = []

        async def status(self, space_id, *, lane=None):
            self.calls.append((space_id, lane))
            return dict(AUTOMATIC_STATUS)

    automation = _StubAutomation()
    monkeypatch.setattr(mid_automation, "get_auto_consolidation_service", lambda: automation)
    _StubQueue.automation = automation
    return _StubQueue


AUTOMATIC_STATUS = {"state": "waiting", "reason": "eligibility_not_checked",
                    "threshold": 50, "source": "global", "pending_job": None}


# ─────────────────────────────────────────────────────────────
# 1) Chaque surface retourne hive_status_label
# ─────────────────────────────────────────────────────────────


async def test_space_summary_includes_hive_status_label(patched_storage):
    await _seed_meta(patched_storage)
    await _seed_healthy_hive(patched_storage)
    resp = await space_module.SpaceService().get_summary(SPACE)
    assert resp["status"] == "ok"
    assert resp["hive_status_label"] == "hivemind_healthy"


async def test_space_export_includes_hive_status_label(patched_storage):
    await _seed_meta(patched_storage)
    await _seed_healthy_hive(patched_storage)
    resp = await space_module.SpaceService().export_space(SPACE)
    assert resp["status"] == "ok"
    assert resp["hive_status_label"] == "hivemind_healthy"


async def test_space_info_includes_hive_status_label(patched_storage, stub_consolidation_queue, monkeypatch):
    await _seed_meta(patched_storage)
    await _seed_healthy_hive(patched_storage)
    meta = await patched_storage.get_json(f'{SPACE}/_meta.json')
    meta['total_notes_processed'] = 269
    meta['catalog_restore_origin'] = dict(source='backup', backup_ref='space/backup-point',
        authorized_at='2026-10-30T00:00:00Z', token='SECRET',
        authorized_by=dict(kind='credential', name='restore-operator', token='SECRET'))
    await patched_storage.put_json(f'{SPACE}/_meta.json', meta)
    from tests.test_core_catalog import token_authorizer
    await token_authorizer(monkeypatch, patched_storage, 'reader', permissions=['read'], space_ids=[SPACE])
    resp = await space_module.SpaceService().get_info(SPACE)
    assert resp["status"] == "ok"
    assert resp["hive_status_label"] == "hivemind_healthy"
    assert resp['total_notes_processed'] == 269
    assert resp['catalog_restore_origin']['source'] == 'backup'
    assert resp['catalog_restore_origin']['backup_ref'] == 'space/backup-point'
    assert 'authorized_by' not in resp['catalog_restore_origin']
    assert 'SECRET' not in json.dumps(resp)
    await token_authorizer(monkeypatch, patched_storage, 'manager', permissions=['manage'], space_ids=[SPACE])
    managed = await space_module.SpaceService().get_info(SPACE)
    assert managed['catalog_restore_origin']['authorized_by']['name'] == 'restore-operator'
    assert 'SECRET' not in json.dumps(managed)


# ─────────────────────────────────────────────────────────────
# 2) Non-Hivemind -> "local_only" + golden equality des autres champs
# ─────────────────────────────────────────────────────────────


async def test_non_hivemind_summary_local_only_and_golden(patched_storage):
    await _seed_meta(patched_storage)
    resp = await space_module.SpaceService().get_summary(SPACE)
    assert resp["hive_status_label"] == "local_only"

    # Golden : après retrait du SEUL champ additif, le reste == ce que la
    # méthode pré-P2 aurait produit pour les mêmes objets seedés.
    complement = {k: v for k, v in resp.items() if k != "hive_status_label"}
    expected = {
        "status": "ok",
        "space_id": SPACE,
        "description": "desc-baseline",
        # #2810: a seeded label with no creation record is the legacy fallback.
        "created_by": {"source": "legacy_owner", "kind": None, "id": None, "name": "owner-baseline"},
        "rules": "# Rules\n",
        "bank_files": [{"filename": "activeContext.md", "content": "ctx body", "size": 8}],
        "bank_file_count": 1,
        "synthesis": None,
    }
    assert complement == expected


async def test_non_hivemind_export_local_only_and_golden(patched_storage):
    await _seed_meta(patched_storage)
    resp = await space_module.SpaceService().export_space(SPACE)
    assert resp["hive_status_label"] == "local_only"

    complement = {k: v for k, v in resp.items() if k != "hive_status_label"}
    # archive_base64 / archive_size dépendent du gzip (timestamp) : on vérifie
    # les clés et les champs déterministes, pas les octets compressés.
    assert set(complement.keys()) == {
        "status",
        "space_id",
        "archive_base64",
        "archive_size",
        "files_count",
    }
    assert complement["status"] == "ok"
    assert complement["space_id"] == SPACE
    assert complement["files_count"] == 5  # _meta + _rules + 2 .keep + bank/activeContext


async def test_non_hivemind_info_local_only_and_golden(patched_storage, stub_consolidation_queue, monkeypatch):
    from live_mem.core import analytics, space_agents
    monkeypatch.setattr(space_agents, "_spaces", type(space_agents._spaces)())
    monkeypatch.setattr(space_agents, "_seen", type(space_agents._seen)())
    monkeypatch.setattr(analytics, "read_surface", lambda: None)
    await _seed_meta(patched_storage)
    resp = await space_module.SpaceService().get_info(SPACE)
    assert resp["hive_status_label"] == "local_only"

    complement = {k: v for k, v in resp.items() if k != "hive_status_label"}
    # #2159: additive roster. No note and no analytics here: an empty roster
    # whose history is unknown (partial), never a zero total.
    as_of = complement["agents"].pop("as_of")
    assert as_of.endswith("Z")
    expected = {
        "status": "ok",
        "space_id": SPACE,
        "description": "desc-baseline",
        # #2810: a 1.6-style stored label is returned as recorded, as "created by".
        "created_by": {"source": "legacy_owner", "kind": None, "id": None, "name": "owner-baseline"},
        "created_at": "2026-01-01T00:00:00+00:00",
        "live": {"notes_count": 0, "total_size": 0},
        "bank": {
            "files_count": 1,
            "total_size": 8,
            "files": ["activeContext.md"],
        },
        "last_consolidation": None,
        "consolidation_count": 0,
        "total_notes_processed": 0,
        "consolidation_queue": {"pending": 0, "spaces": []},
        "automatic_consolidation": AUTOMATIC_STATUS,
        "agents": {"status": "partial", "history_from": None, "total": 0, "truncated": False, "next_cursor": "",
                   "notes_pending": 0, "users_count": None, "agents": [], "queue": []},
        "synthesis_exists": False,
    }
    assert complement == expected
    assert stub_consolidation_queue.automation.calls == [(SPACE, {"pending": 0, "spaces": []})]
    # #2243: the space's incarnation keeps its agents listed once a consolidation took their notes.
    await patched_storage.put(f"{SPACE}/live/n.md", _note("codex-billing", -2, agent_id=AGENT_A))
    listed = (await space_module.SpaceService().get_info(SPACE))["agents"]
    await patched_storage.delete(f"{SPACE}/live/n.md")
    kept = (await space_module.SpaceService().get_info(SPACE))["agents"]
    assert [(a["agent_id"], a["last_note_at"], a["notes_pending"]) for a in kept["agents"]] == [
        (AGENT_A, listed["agents"][0]["last_note_at"], 0)]
    assert kept["total"] == 1 and kept["notes_pending"] == 0
    # #2858: Hivemind provisions personal spaces for their users.
    meta = await patched_storage.get_json(f"{SPACE}/_meta.json")
    await patched_storage.put_json(f"{SPACE}/_meta.json", {**meta, "owner": "", "owner_user_id": "user-1"})
    expected_creator = {"source": "recorded", "kind": "system", "id": None, "name": "System"}
    assert (await space_module.SpaceService().get_info(SPACE))["created_by"] == expected_creator
    assert (await space_module.SpaceService().get_summary(SPACE))["created_by"] == expected_creator


async def test_space_info_normalizes_missing_informational_size(
    patched_storage,
    stub_consolidation_queue,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_meta(patched_storage)
    original_list_objects = patched_storage.list_objects

    async def list_without_bank_size(prefix: str, max_keys: int = 0) -> list[dict]:
        objects = await original_list_objects(prefix, max_keys=max_keys)
        for obj in objects:
            if obj["Key"] == f"{SPACE}/bank/activeContext.md":
                obj.pop("Size")
        return objects

    monkeypatch.setattr(patched_storage, "list_objects", list_without_bank_size)

    result = await space_module.SpaceService().get_info(SPACE)

    assert result["status"] == "ok"
    assert result["bank"]["files_count"] == 1
    assert result["bank"]["total_size"] == 0


async def test_not_found_early_return_shape_unchanged(patched_storage):
    # Lock the decision that the field exists only on the success path:
    # not_found keeps its exact two-key shape without hive_status_label.
    resp = await space_module.SpaceService().get_summary("does-not-exist")
    assert resp == {
        "status": "not_found",
        "message": "Space 'does-not-exist' not found",
    }
    assert "hive_status_label" not in resp


# ─────────────────────────────────────────────────────────────
# 3) LOAD-BEARING : corruption -> "unsafe", surface ne lève PAS, status ok
# ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("corrupt_file", ["node.json", "members.json", "node_status.json"])
async def test_corrupted_summary_is_unsafe_not_local_no_raise(patched_storage, corrupt_file):
    await _seed_meta(patched_storage)
    await _seed_healthy_hive(patched_storage)
    # Corrompt un fichier du read-set de détection sous _hivemind/, en gardant
    # un _meta.json VALIDE (un _meta.json corrompu serait un autre cas).
    await patched_storage.put(f"{SPACE}/_hivemind/{corrupt_file}", "{not valid json")

    resp = await space_module.SpaceService().get_summary(SPACE)
    assert resp["status"] == "ok"  # la surface reste utilisable
    assert resp["hive_status_label"] == "unsafe"
    assert resp["hive_status_label"] not in ("local_only", "not_a_space")


@pytest.mark.parametrize("corrupt_file", ["node.json", "members.json", "node_status.json"])
async def test_corrupted_export_is_unsafe_not_local_no_raise(patched_storage, corrupt_file):
    await _seed_meta(patched_storage)
    await _seed_healthy_hive(patched_storage)
    await patched_storage.put(f"{SPACE}/_hivemind/{corrupt_file}", "{not valid json")

    resp = await space_module.SpaceService().export_space(SPACE)
    assert resp["status"] == "ok"
    assert resp["hive_status_label"] == "unsafe"
    assert resp["hive_status_label"] not in ("local_only", "not_a_space")


@pytest.mark.parametrize("corrupt_file", ["node.json", "members.json", "node_status.json"])
async def test_corrupted_info_is_unsafe_not_local_no_raise(
    patched_storage, stub_consolidation_queue, corrupt_file
):
    await _seed_meta(patched_storage)
    await _seed_healthy_hive(patched_storage)
    await patched_storage.put(f"{SPACE}/_hivemind/{corrupt_file}", "{not valid json")

    resp = await space_module.SpaceService().get_info(SPACE)
    assert resp["status"] == "ok"
    assert resp["hive_status_label"] == "unsafe"
    assert resp["hive_status_label"] not in ("local_only", "not_a_space")


# ─────────────────────────────────────────────────────────────
# 4) graph_memory.token jamais exposé dans summary/export
# ─────────────────────────────────────────────────────────────


async def test_graph_memory_token_absent_from_summary_and_export(patched_storage):
    gm = {
        "url": "http://gm.example/mcp",
        "token": GM_TOKEN,
        "memory_id": "mem-1",
        "ontology": "general",
    }
    await _seed_meta(patched_storage, graph_memory=gm)

    summary = await space_module.SpaceService().get_summary(SPACE)
    # get_summary n'émet jamais graph_memory : le token brut est absent du dump
    # ENTIER (anti-régression : aucune imbrication accidentelle).
    assert GM_TOKEN not in json.dumps(summary)
    # Le test exerce bien le nouveau chemin (sinon vacuous).
    assert summary["hive_status_label"] == "local_only"

    export = await space_module.SpaceService().export_space(SPACE)
    # export masque via mask_meta_secrets : le token BRUT n'apparaît jamais,
    # ni aucun préfixe (#2788) : seul le masque constant "***" apparaît.
    import base64 as _b64
    import io as _io
    import tarfile as _tf

    raw = _b64.b64decode(export["archive_base64"])
    with _tf.open(fileobj=_io.BytesIO(raw), mode="r:gz") as tar:
        member = tar.extractfile("_meta.json")
        meta_in_archive = member.read().decode("utf-8")
    assert GM_TOKEN not in meta_in_archive
    assert GM_TOKEN[:8] not in meta_in_archive  # aucun préfixe du token
    assert '"token": "***"' in meta_in_archive  # masque constant présent
    assert export["hive_status_label"] == "local_only"


# ─────────────────────────────────────────────────────────────
# 5) WRITE PATH : update() persiste le document _meta.json COMPLET
# ─────────────────────────────────────────────────────────────


async def test_update_persists_full_meta_document_not_projected(patched_storage, monkeypatch):
    gm = {"url": "http://gm.example/mcp", "token": GM_TOKEN, "memory_id": "mem-1"}
    await _seed_meta(patched_storage, graph_memory=gm)

    # P5-8 (#16): SpaceService.update now routes the _meta.json durable write
    # through the per-space WriteSink (route-first), so the registry must resolve
    # against the SAME fake storage. SPACE here is non-Hivemind -> DIRECT_LOCAL
    # (DirectLocalWriteSink writes verbatim to the fake), which is exactly the
    # byte-for-byte full-meta-merge behaviour this golden pins.
    from live_mem.core import engines as engines_module
    from live_mem.core.engines import EngineRegistry

    registry = EngineRegistry(storage=patched_storage)
    monkeypatch.setattr(
        engines_module, "get_engine_registry", lambda: registry
    )

    await space_module.SpaceService().update(SPACE, description="new-desc")

    # Relire le _meta.json on-disk : doit rester le document COMPLET mergé,
    # jamais une projection lossy. Seul `description` a changé.
    raw = patched_storage.objects[f"{SPACE}/_meta.json"]
    persisted = json.loads(raw)
    assert persisted["description"] == "new-desc"
    assert persisted["owner"] == "owner-baseline"  # champ préservé
    assert persisted["graph_memory"] == gm  # bloc local préservé (non projeté)
    assert persisted["version"] == 1
    assert persisted["space_id"] == SPACE
    assert persisted["created_at"] == "2026-01-01T00:00:00+00:00"


@pytest.mark.parametrize("payload", [None, b"", "Résumé 🌿".encode(), b"\x01" * 65536], ids=["missing", "empty", "unicode", "byte-boundary"])
async def test_summary_projection_reads_only_bounded_synthesis(patched_storage, monkeypatch, payload):
    from unittest.mock import AsyncMock
    await _seed_meta(patched_storage)
    bounded = AsyncMock(return_value=payload)
    monkeypatch.setattr(patched_storage, "read_exact_bytes", bounded)
    for method in ("get", "get_json", "list_and_get", "list_objects"):
        monkeypatch.setattr(patched_storage, method, AsyncMock(side_effect=AssertionError("bulk read")))
    result = await space_module.SpaceService().get_summary(SPACE, synthesis_only=True)
    assert result == {"status": "ok", "space_id": SPACE, "synthesis_only": True,
                      "synthesis": None if payload is None else payload.decode("utf-8")}
    bounded.assert_awaited_once_with(f"{SPACE}/_synthesis.md", max_bytes=65536)
    assert len(json.dumps(result).encode()) < 512 * 1024


@pytest.mark.parametrize("payload", [b"x" * 65537, b"\xff", RuntimeError("private backend diagnostic")], ids=["oversize", "invalid-utf8", "io-failure"])
async def test_summary_projection_unavailable_is_not_empty_or_truncated(patched_storage, monkeypatch, payload):
    from unittest.mock import AsyncMock
    await _seed_meta(patched_storage)
    bounded = AsyncMock(**({"side_effect": payload} if isinstance(payload, Exception) else {"return_value": payload}))
    monkeypatch.setattr(patched_storage, "read_exact_bytes", bounded)
    result = await space_module.SpaceService().get_summary(SPACE, synthesis_only=True)
    assert result["status"] == "unavailable"
    assert "synthesis" not in result
    assert "private" not in json.dumps(result)


async def test_summary_projection_missing_space_does_not_read_synthesis(patched_storage, monkeypatch):
    from unittest.mock import AsyncMock
    bounded = AsyncMock(side_effect=AssertionError("missing space read"))
    monkeypatch.setattr(patched_storage, "read_exact_bytes", bounded)
    assert (await space_module.SpaceService().get_summary("missing", synthesis_only=True))["status"] == "not_found"
    bounded.assert_not_awaited()


# ─────────────────────────────────────────────────────────────
# #2159: the agents of a space (space_info.agents)
# ─────────────────────────────────────────────────────────────

AGENT_A = "00000000-0000-4000-8000-00000000000a"
AGENT_B = "00000000-0000-4000-8000-00000000000b"
AGENT_C = "00000000-0000-4000-8000-00000000000c"
INSTANCE = "00000000-0000-4000-8000-0000000000ff"
NOW = 1_800_000_000.0  # 2027-01-15T08:00:00Z


def _at(minutes):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(NOW + minutes * 60, timezone.utc).isoformat()


def _note(agent, minutes, *, agent_id=None, raw_header=""):
    from uuid import uuid4
    from live_mem.core.auth_authorship import NoteAuthor, label_note
    content = (f'---\ntimestamp: "{_at(minutes)}"\nagent: {json.dumps(agent)}\ncategory: "decision"\n'
               f'tags: []\nspace_id: "{SPACE}"\n{raw_header}---\n\nbody')
    if agent_id is not None:
        content = label_note(content, NoteAuthor(2, str(uuid4()), agent_id, "agent", agent_id,
                                                 INSTANCE, "none", None, 1, agent))
    return content


def _ref(kind, ident, name, minutes, deferrable=False):
    from live_mem.core.space_agents import NoteRef
    return NoteRef(kind, ident, name, None if minutes is None else NOW + minutes * 60, deferrable)


def test_space_agents_roster_merges_short_and_history_most_recent_first(monkeypatch):
    from live_mem.core import space_agents
    refs = [_ref("agent", AGENT_A, "codex-billing", -10), _ref("agent", AGENT_A, "codex-billing", -2),
            _ref("agent", AGENT_B, "claude-review", -30), _ref("label", "ops-lesur", "ops-lesur", -5),
            _ref("local", "actor-1", "cursor-ui", -50), _ref("unknown", None, "", None)]
    history = {"from": "2026-11-14T00:00:00.000Z", "complete": True, "agents": {
        ("agent", AGENT_A): (10, NOW - 600, "codex-billing"),
        ("agent", AGENT_C): (7, NOW - 3 * 86400, "gemini-docs"),  # asleep: its notes are consolidated
        ("label", "ops-lesur"): (3, NOW - 300, "ops-lesur"),
        ("label", "cursor-ui"): (4, NOW - 7200, "cursor-ui"),  # the local actor, keyed by its name
    }}
    roster = space_agents.build(refs, True, history, None, NOW)
    assert roster["status"] == "ok" and roster["total"] == 5 and roster["truncated"] is False
    assert roster["notes_pending"] == 6 and roster["users_count"] is None
    assert roster["history_from"] == history["from"]
    assert [(a["name"], a.get("agent_id") or a.get("local_actor_id"), a["notes_total"], a["notes_pending"])
            for a in roster["agents"]] == [
        ("codex-billing", AGENT_A, 10, 2), ("ops-lesur", None, 3, 1), ("claude-review", AGENT_B, 1, 1),
        ("cursor-ui", "actor-1", 4, 1), ("gemini-docs", AGENT_C, 7, 0)]
    assert roster["agents"][0]["last_note_at"] == "2027-01-15T07:58:00.000Z"
    assert roster["agents"][-1]["last_note_at"] == "2027-01-12T08:00:00.000Z"
    assert not any(key in json.dumps(roster) for key in ("owner_display_name", "owned_by_viewer"))
    # No analytics: the totals are unknown, never zero, and the roster says partial.
    unknown = space_agents.build(refs, True, None, None, NOW)
    assert unknown["status"] == "partial" and unknown["history_from"] is None
    assert [a["notes_total"] for a in unknown["agents"]] == [None] * 4
    # Incomplete history (an analytics gap, an uncollected or unverified hour) never
    # stands for a total: the counts are withheld, the waiting notes stay exact.
    gap = space_agents.build(refs, True, {**history, "complete": False}, None, NOW)
    assert gap["status"] == "partial" and gap["history_from"] == history["from"]
    assert [a["notes_total"] for a in gap["agents"]] == [None] * 5
    assert [a["notes_pending"] for a in gap["agents"]] == [2, 1, 1, 1, 0]
    # The response is bounded; the count stays exact.
    monkeypatch.setattr(space_agents, "MAX_AGENTS", 2)
    bounded = space_agents.build(refs, True, history, None, NOW)
    assert bounded["total"] == 5 and bounded["truncated"] is True and len(bounded["agents"]) == 2


def test_space_agents_history_attributes_unidentified_notes_from_entries_only():
    from uuid import UUID
    from live_mem.core.analytics.index import AdmissionFold
    from live_mem.core.space_agents import fold_history
    ident = UUID(AGENT_A).bytes
    hour = int(NOW // 3600) - 5
    entries = [(60_000, 10, "decision", ident, ident, "codex-billing"),  # identified
               (120_000, 10, "decision", "ops-lesur", None, None),
               (180_000, 10, "decision", "ops-lesur", None, None),
               (240_000, 10, "decision", None, None, None)]  # anonymous: nobody's
    fold = AdmissionFold()
    for _offset, size, category, agent, agent_id, display in entries:
        fold = fold.add(size, category, agent, agent_id=agent_id, display_name=display)
    folds = [("s", hour, fold)]
    window = (hour * 3600 - 86400, NOW)
    # The hour is not an edge hour: its entries come from the immutable history snapshot.
    got, exact = fold_history(folds, {}, {hour: entries}, set(), *window)
    assert exact is True and got == {
        ("agent", AGENT_A): (1, hour * 3600, "codex-billing"),
        ("label", "ops-lesur"): (2, hour * 3600, "ops-lesur")}
    # An edge hour reads the view's entries (buffered records included) and is exact to the ms.
    got, exact = fold_history(folds, {hour: entries}, None, {hour}, *window)
    assert exact is True and got[("label", "ops-lesur")] == (2, hour * 3600 + 180, "ops-lesur")
    assert got[("agent", AGENT_A)][1] == hour * 3600 + 60
    # Unidentified notes whose entries are missing, or do not match the fold, are not guessed.
    got, exact = fold_history(folds, {}, {}, set(), *window)
    assert exact is False and ("label", "ops-lesur") not in got
    got, exact = fold_history(folds, {}, {hour: entries[:2]}, set(), *window)
    assert exact is False
    # An hour whose agents overflowed has no usable counts.
    from dataclasses import replace
    _, exact = fold_history([("s", hour, replace(fold, agents_overflow=True))], {}, {hour: entries}, set(), *window)
    assert exact is False


def test_space_agents_queue_counts_are_exact_or_unknown_never_guessed():
    from live_mem.core import space_agents
    refs = [_ref("agent", AGENT_A, "codex-billing", -10), _ref("agent", AGENT_A, "codex-billing", -40),
            _ref("agent", AGENT_B, "claude-review", -30), _ref("label", "ops-lesur", "ops-lesur", -5),
            _ref("unknown", None, "", None)]

    def queued(job_id, **job):
        return {"job_id": job_id, "kind": "consolidation", **job}
    lane = {
        "running_job": None,
        "queued_jobs": [
            queued("a", scope="agent", agent=AGENT_A),
            queued("all", scope="all_agents"),
            queued("b", scope="agent", agent=AGENT_B),
            queued("legacy", scope_label="Agent: ops-lesur"),
            {"job_id": "gc", "kind": "gc"},
            {"job_id": "mid", "kind": "manual_compaction"},
        ],
    }

    def counts(listed=refs):
        return {row["job_id"]: row["notes_waiting"] for row in space_agents.build(listed, True, None, lane, NOW)["queue"]}
    # Nothing running: each queued consolidation would take exactly its scope's notes.
    assert counts() == {"a": 2, "all": 5, "b": 1, "legacy": 1}
    # A running run captured a selection this reader cannot see: every overlapping
    # count is unknown, never derived from timestamps.
    lane["running_job"] = {"job_id": "run", "kind": "consolidation", "scope": "all_agents", "started_at": _at(-20)}
    assert counts() == {"a": None, "all": None, "b": None, "legacy": None}
    lane["running_job"] = {"job_id": "run", "scope": "agent", "agent": AGENT_A, "started_at": _at(-20)}
    assert counts() == {"a": None, "all": None, "b": 1, "legacy": 1}
    # Garbage collection deletes SHORT notes too.
    lane["running_job"] = {"job_id": "run", "kind": "gc", "started_at": _at(-20)}
    assert counts() == {"a": None, "all": None, "b": None, "legacy": None}
    # A publication or receipt note may be deferred by the consolidator.
    lane["running_job"] = None
    held = [*refs, _ref("agent", AGENT_B, "claude-review", -1, deferrable=True)]
    assert counts(held) == {"a": 2, "all": None, "b": None, "legacy": 1}
    # An incomplete SHORT scan gives no count rather than a low one.
    assert space_agents.build(refs, False, None, lane, NOW)["queue"] == []


def test_space_agents_marks_publication_and_receipt_notes_deferrable(monkeypatch):
    from live_mem.core import publication, short_event, space_agents
    plain = _note("codex-billing", -2, agent_id=AGENT_A)
    assert space_agents.parse_ref("k", plain).deferrable is False
    for module in (publication, short_event):
        with monkeypatch.context() as patch:
            patch.setattr(module, "note_marker", lambda content: "marker")
            assert space_agents.parse_ref("k", plain).deferrable is True
            patch.setattr(module, "note_marker", lambda content: 1 / 0)  # unreadable: deferred, not counted
            assert space_agents.parse_ref("k", plain).deferrable is True
        assert space_agents.parse_ref("k", plain).deferrable is False


async def test_space_agents_keeps_agents_whose_notes_left_short(patched_storage, monkeypatch):
    """#2243, dev 2026-11-10: once a consolidation emptied SHORT the roster lost every agent the
    analytics history did not hold (notes written before SHORT collection started; a history still
    partial or not yet written minutes after the notes), so the Overview dropped its Agents block."""
    from types import SimpleNamespace
    from live_mem.core import analytics, space_agents
    monkeypatch.setattr(space_agents, "_spaces", type(space_agents._spaces)())
    monkeypatch.setattr(space_agents, "_seen", type(space_agents._seen)())
    monkeypatch.setattr(space_agents, "_written", type(space_agents._written)())
    history = None
    await _seed_meta(patched_storage)

    async def agent_history(space_id):
        return history
    monkeypatch.setattr(analytics, "read_surface", lambda: SimpleNamespace(agent_history=agent_history))
    born = "2026-01-01T00:00:00+00:00"

    async def roster(*, incarnation=born, now=NOW, catalog=None):
        objects = await patched_storage.list_objects(f"{SPACE}/live/")
        return await space_agents.space_agents(patched_storage, SPACE, objects, None, now=now,
                                               incarnation=incarnation, catalog=catalog)

    async def consolidate():
        for obj in await patched_storage.list_objects(f"{SPACE}/live/"):
            await patched_storage.delete(obj["Key"])

    def rows(result):
        return [(a["name"], a.get("agent_id"), a["last_note_at"], a["notes_total"], a["notes_pending"])
                for a in result["agents"]]
    # Case 1: agents that wrote days ago, before SHORT was collected; no analytics history at all.
    writers = [("codex-billing", AGENT_A, -3 * 1440), ("claude-review", AGENT_B, -2 * 1440),
               ("ops-lesur", None, -1440), ("night-batch", None, -4 * 1440), ("gemini-docs", AGENT_C, -5 * 1440)]
    for index, (name, agent_id, minutes) in enumerate(writers):
        for offset in (0, 30):
            await patched_storage.put(f"{SPACE}/live/{index}_{offset}.md", _note(name, minutes - offset, agent_id=agent_id))
    full = await roster()
    assert full["total"] == 5 and full["notes_pending"] == 10
    await consolidate()
    emptied = await roster()
    assert emptied["total"] == 5 and emptied["notes_pending"] == 0 and emptied["status"] == "partial"
    assert rows(emptied) == [(name, agent_id, last, None, 0) for name, agent_id, last, _total, _pending in rows(full)]
    # Case 2: an agent writes now; the history is partial and does not hold it yet (or holds it without a
    # total); its notes are consolidated a few minutes later. It stays listed, active, with its exact time.
    history = {"from": "2027-01-15T07:00:00.000Z", "complete": False, "agents": {}}
    for minutes in (-6, -5, -4):
        await patched_storage.put(f"{SPACE}/live/new_{-minutes}.md", _note("haiku-test", minutes, agent_id=AGENT_C))
    await roster(now=NOW - 180)
    await consolidate()
    later = await roster()
    assert rows(later)[0] == ("haiku-test", AGENT_C, "2027-01-15T07:56:00.000Z", None, 0)
    assert later["total"] == 5 and later["history_from"] == history["from"]  # gemini-docs took its new name
    history = {**history, "complete": True, "agents": {("agent", AGENT_C): (3, NOW - 240, "haiku-test")}}
    counted = await roster()
    assert rows(counted)[0] == ("haiku-test", AGENT_C, "2027-01-15T07:56:00.000Z", 3, 0)
    # Nothing is estimated: an agent the complete history does not hold counts no note in it.
    assert [a["notes_total"] for a in counted["agents"][1:]] == [0, 0, 0, 0]
    history = None
    # A newer note already consolidated is not hidden by an older one still waiting (a deferred
    # publication or receipt note the consolidator left): the agent keeps its newest time and name.
    await patched_storage.put(f"{SPACE}/live/old.md", _note("codex-old-name", -120, agent_id=AGENT_A))
    await patched_storage.put(f"{SPACE}/live/new.md", _note("codex-new-name", -3, agent_id=AGENT_A))
    await roster()
    await patched_storage.delete(f"{SPACE}/live/new.md")
    kept = (await roster())["agents"][0]
    assert (kept["name"], kept["last_note_at"], kept["notes_pending"]) == ("codex-new-name", space_agents._iso(NOW - 180), 1)
    await consolidate()
    # A note written and consolidated before any roster read is still remembered from the write path.
    from live_mem.auth.context import current_token_info
    from live_mem.core import live as live_module
    monkeypatch.setattr(live_module, "get_storage", lambda: patched_storage)
    current_token_info.set({"client_name": "quick-writer", "permissions": ["read", "write"], "allowed_resources": []})
    written = await live_module.LiveService().write_note(SPACE, "progress", "done")
    assert written["status"] == "created"
    await consolidate()
    from datetime import datetime
    moment = datetime.fromisoformat(written["timestamp"]).timestamp()
    quick = [a for a in (await roster(now=moment + 60))["agents"] if a["name"] == "quick-writer"]
    assert [(a["last_note_at"], a["notes_pending"]) for a in quick] == [(space_agents._iso(moment), 0)]
    # R2-F1: a lifecycle attempt that changes nothing (a create answered already_exists calls
    # space_changed too) keeps the remembered agents.
    analytics.space_changed(SPACE)
    assert "quick-writer" in [a["name"] for a in (await roster(now=moment + 60))["agents"]]
    # R3-F1: a restore keeps created_at and renews the catalog incarnation; the restored space
    # never shows the agents the overwritten one remembered.
    assert (await roster(now=moment + 60, catalog="restored"))["agents"] == []
    # A space deleted and recreated before the next roster read does not inherit a note written
    # to the old one: the note is older than the new incarnation.
    await live_module.LiveService().write_note(SPACE, "progress", "again")
    await consolidate()
    reborn = space_agents._iso(moment + 3600).replace("Z", "+00:00")
    assert (await roster(incarnation=reborn, now=moment + 3700))["agents"] == []
    assert SPACE not in space_agents._written
    # A space deleted and recreated under the same id inherits nothing; an unknown incarnation keeps nothing.
    history = None
    assert (await roster(incarnation="2027-01-15T07:59:00+00:00"))["agents"] == []
    assert (await roster(incarnation=None))["agents"] == []
    assert (await roster())["total"] == 6  # the five writers, renamed ones included, and quick-writer
    # Bounded: least recently read spaces go first, then a space's oldest agents.
    monkeypatch.setattr(space_agents, "SEEN_AGENTS", 3)
    await patched_storage.put(f"{SPACE}/live/again.md", _note("ops-lesur", -1, agent_id=None))
    bounded = await roster()
    assert [a["name"] for a in bounded["agents"]] == ["ops-lesur", "codex-new-name", "haiku-test"]
    await patched_storage.put("other/live/x.md", _note("other-agent", -1))
    await space_agents.space_agents(patched_storage, "other", [{"Key": "other/live/x.md"}], None, now=NOW, incarnation=born)
    assert list(space_agents._seen) == [("other", born, "")]


async def test_space_agents_forgets_agents_on_an_effective_lifecycle(patched_storage, monkeypatch):
    """#2243 R3-F1: an effective delete, restore or import forgets the agents of the space, those
    already read and those only written, whatever catalog incarnation is read next."""
    from live_mem.core import analytics, space_agents
    for name in ("_spaces", "_seen", "_written"):
        monkeypatch.setattr(space_agents, name, type(getattr(space_agents, name))())
    monkeypatch.setattr(analytics, "read_surface", lambda: None)
    await _seed_meta(patched_storage)
    born = "2026-01-01T00:00:00+00:00"

    async def listed(catalog="before"):
        objects = await patched_storage.list_objects(f"{SPACE}/live/")
        roster = await space_agents.space_agents(patched_storage, SPACE, objects, None, now=NOW,
                                                 incarnation=born, catalog=catalog,
                                                 read_from=space_agents.lifecycle(SPACE))
        return [a["name"] for a in roster["agents"]]

    async def created_at():
        return born
    for lifecycle in ("delete", "restore"):
        await patched_storage.put(f"{SPACE}/live/read.md", _note("read-writer", -2))
        assert await listed() == ["read-writer"]
        await patched_storage.delete(f"{SPACE}/live/read.md")
        space_agents.note_written(SPACE, f"{SPACE}/live/unread.md", _note("unread-writer", -1))
        if lifecycle == "delete":
            analytics.close_generation(SPACE)
        else:
            assert await analytics.require_new_generation(SPACE, created_at)
        assert await listed("after") == [] and await listed() == []
    # R4-F1: a space_info read that began before a restore (suspended while it reads the old
    # metadata, or later in the analytics history) never takes the writer handed over after it.
    import asyncio
    from types import SimpleNamespace
    from live_mem.core.space import SpaceService
    read_json = patched_storage.get_json
    for point in ("meta", "history"):
        suspended, resumed = asyncio.Event(), asyncio.Event()

        async def hold(at):
            if at == point and not resumed.is_set():
                suspended.set()
                await resumed.wait()

        async def get_json(key, *args, **kwargs):
            value = await read_json(key, *args, **kwargs)
            if key == f"{SPACE}/_meta.json":
                await hold("meta")
            return value

        async def agent_history(space_id):
            await hold("history")
            return None
        monkeypatch.setattr(patched_storage, "get_json", get_json)
        monkeypatch.setattr(analytics, "read_surface", lambda: SimpleNamespace(agent_history=agent_history))
        stale = asyncio.create_task(SpaceService().get_info(SPACE))
        await suspended.wait()
        assert await analytics.require_new_generation(SPACE, created_at)
        space_agents.note_written(SPACE, f"{SPACE}/live/restored.md", _note("restored-writer", -1))
        resumed.set()
        assert (await stale)["agents"]["agents"] == []
        monkeypatch.setattr(analytics, "read_surface", lambda: None)
        assert await listed("after") == ["restored-writer"], point


async def test_space_agents_reads_each_note_once_and_bounds_new_reads(patched_storage, monkeypatch):
    from live_mem.core import analytics, space_agents
    monkeypatch.setattr(space_agents, "_spaces", type(space_agents._spaces)())
    monkeypatch.setattr(analytics, "read_surface", lambda: None)
    await _seed_meta(patched_storage)
    notes = {
        "20270115T075800_a_decision_1.md": _note("codex-billing", -2, agent_id=AGENT_A),
        "20270115T075000_a_decision_2.md": _note("codex-billing", -10, agent_id=AGENT_A),
        "20270115T075500_ops_decision_3.md": _note("ops-lesur", -5),
        # Half an authorship header: never attributed, still waiting.
        "20270115T074000_x_decision_4.md": _note("forged", -20, raw_header=f'agent_id: "{AGENT_B}"\n'),
    }
    for name, content in notes.items():
        await patched_storage.put(f"{SPACE}/live/{name}", content)
    await patched_storage.put(f"{SPACE}/live/_origin/sidecar.md", "nested, never a note")
    reads = []
    original = patched_storage.get

    async def counted(key):
        reads.append(key)
        return await original(key)
    monkeypatch.setattr(patched_storage, "get", counted)
    objects = await patched_storage.list_objects(f"{SPACE}/live/")
    roster = await space_agents.space_agents(patched_storage, SPACE, objects, None, now=NOW)
    assert roster["status"] == "partial" and roster["notes_pending"] == 4
    assert [(a["name"], a.get("agent_id"), a["notes_pending"]) for a in roster["agents"]] == [
        ("codex-billing", AGENT_A, 2), ("ops-lesur", None, 1)]
    assert sorted(reads) == sorted(f"{SPACE}/live/{name}" for name in notes)
    reads.clear()
    assert await space_agents.space_agents(patched_storage, SPACE, objects, None, now=NOW) == roster
    assert reads == []  # notes are immutable: parsed once
    monkeypatch.setattr(space_agents, "_spaces", type(space_agents._spaces)())
    monkeypatch.setattr(space_agents, "MAX_NEW_READS", 1)
    cut = await space_agents.space_agents(patched_storage, SPACE, objects, None, now=NOW)
    assert len(reads) == 1 and cut["notes_pending"] is None
    assert all(a["notes_pending"] is None for a in cut["agents"])
    # A backlog larger than one call's reads completes over successive polls.
    for _ in range(3):
        await space_agents.space_agents(patched_storage, SPACE, objects, None, now=NOW)
    assert sorted(reads) == sorted(f"{SPACE}/live/{name}" for name in notes)
    assert await space_agents.space_agents(patched_storage, SPACE, objects, None, now=NOW) == roster
    assert len(reads) == 4
    # Overlapping polls of one space share its progress: they never regress it or reread a note.
    monkeypatch.setattr(space_agents, "_spaces", type(space_agents._spaces)())
    monkeypatch.setattr(space_agents, "MAX_NEW_READS", 1)
    reads.clear()
    import asyncio
    gate = asyncio.Event()

    async def slow(key):
        reads.append(key)
        await gate.wait()
        return await original(key)
    monkeypatch.setattr(patched_storage, "get", slow)
    polls = [asyncio.ensure_future(space_agents.space_agents(patched_storage, SPACE, objects, None, now=NOW))
             for _ in range(3)]
    for _ in range(20):
        await asyncio.sleep(0)
    assert len(reads) == 1  # the other polls wait for the scan in progress
    gate.set()
    await asyncio.gather(*polls)
    assert len(reads) == 3 and len(set(reads)) == 3 and len(space_agents._spaces[SPACE]) == 3
    assert space_agents._scans == {}
    final = await space_agents.space_agents(patched_storage, SPACE, objects, None, now=NOW)
    assert len(reads) == 4 and final == roster
    monkeypatch.setattr(patched_storage, "get", counted)
    # A space with more notes than the cache holds is never scanned, so never reread.
    monkeypatch.setattr(space_agents, "_spaces", type(space_agents._spaces)())
    monkeypatch.setattr(space_agents, "MAX_NEW_READS", 50)
    monkeypatch.setattr(space_agents, "CACHE_KEYS", 3)
    reads.clear()
    for _ in range(3):
        over = await space_agents.space_agents(patched_storage, SPACE, objects, None, now=NOW)
        assert over["notes_pending"] is None and over["queue"] == []
    assert reads == [] and SPACE not in space_agents._spaces
    # A space is evicted whole, least recently read first; the others keep their progress.
    monkeypatch.setattr(space_agents, "CACHE_KEYS", 4)
    await space_agents.space_agents(patched_storage, SPACE, objects, None, now=NOW)
    assert len(reads) == 4
    two = [f"{SPACE}/live/{name}" for name in list(notes)[:2]]
    refs, complete = await space_agents.short_refs(patched_storage, "other", two)
    assert complete and list(space_agents._spaces) == ["other"]
    assert await space_agents.short_refs(patched_storage, "other", two) == (refs, True)
    assert len(reads) == 6
    # A failure never breaks space_info: the block says unavailable.
    monkeypatch.setattr(space_agents, "build", lambda *args: 1 / 0)
    assert await space_agents.space_agents(patched_storage, SPACE, objects, None) == {"status": "unavailable"}



# ── #3780: every agent is reachable page by page ────────────────────────────

def _roster_refs(count, *, names=None):
    from live_mem.core.space_agents import NoteRef
    return [NoteRef("agent", f"agent-{index:04}", (names or "name-{:04}").format(index), 1_700_000_000.0 + index)
            for index in range(count)]


def _page(refs, space, cursor=""):
    """What get_info does for a roster read: the page, its next_cursor, no private fields."""
    import asyncio
    from live_mem.core import space_agents as roster

    class Storage:
        async def get(self, key):
            return None

    async def read():
        return await roster.space_agents(Storage(), space, [], None, now=1_800_000_000.0,
                                         after=roster.decode_cursor(cursor) if cursor else None)
    original = roster.short_refs

    async def refs_of(storage, space_id, keys):
        return refs, False
    roster.short_refs = refs_of
    try:
        return asyncio.run(read())
    finally:
        roster.short_refs = original


def test_roster_pages_reach_every_agent_without_duplicate_or_gap():
    refs = _roster_refs(250)
    pages, cursor = [], ""
    while True:
        page = _page(refs, "space-a", cursor)
        pages.append(page)
        if not page["truncated"]:
            break
        assert page["next_cursor"]
        cursor = page["next_cursor"]
    names = [agent["name"] for page in pages for agent in page["agents"]]
    assert [len(p["agents"]) for p in pages] == [100, 100, 50]
    assert names == [f"name-{index:04}" for index in range(249, -1, -1)]  # most recent first
    assert all(page["total"] == 250 for page in pages) and pages[-1]["next_cursor"] == ""
    assert "_order" not in pages[0]
    assert _page(refs, "space-a")["agents"] == pages[0]["agents"]  # no cursor: today's first page


def test_roster_paging_is_stable_when_an_unseen_agent_writes_between_pages():
    from live_mem.core.space_agents import NoteRef
    refs = _roster_refs(150)
    first = _page(refs, "space-a")
    # agent-0000 (oldest, still unseen) writes the newest note, and a brand new agent appears
    moved = [NoteRef("agent", "agent-0000", "name-0000", 1_800_000_000.0)] + refs[1:] + [
        NoteRef("agent", "agent-new", "name-new", 1_800_000_001.0)]
    second = _page(moved, "space-a", first["next_cursor"])
    names = [a["name"] for a in first["agents"]] + [a["name"] for a in second["agents"]]
    assert len(names) == len(set(names)) == 150 and "name-0000" in names and "name-new" not in names
    assert second["truncated"] is False


def test_roster_cursor_is_short_for_the_longest_names_and_forgeries_are_refused():
    from live_mem.core import space_agents as roster
    refs = _roster_refs(150, names="名" * 126 + "{:02}")
    cursor = _page(refs, "space-a")["next_cursor"]
    assert len(cursor) < 100 and _page(refs, "space-a", cursor)["agents"]
    other = "space-b"
    with pytest.raises(roster.AgentsCursorError):  # an order issued for another space
        _page(refs, other, cursor)
    for forged in ("!!", "e30", "x" * 2000, "eyJ2IjoxLCJzIjoiYWJjZGVmZ2hpIiwibyI6MX0",
                   "eyJ2IjoyLCJzIjoiYWJjZGVmZ2hpIiwibyI6MX0"):  # bad charset, empty, huge, v1, unknown order id
        with pytest.raises(roster.AgentsCursorError):
            _page(refs, "space-a", forged)
    roster._snapshots.clear()
    with pytest.raises(roster.AgentsCursorError):  # expired
        _page(refs, "space-a", cursor)


# ── #3846: a continuation belongs to one space lifecycle ────────────────────

async def _lifecycle_roster(monkeypatch, refs, space="space-a", *, hold=None, cursor="", incarnation="2026-01-01T00:00:00+00:00",
                            catalog="c1", read_from=None):
    """One roster read as get_info makes it; ``hold`` (an awaitable) suspends it while its notes are read."""
    from live_mem.core import analytics, space_agents as roster

    async def refs_of(storage, space_id, keys):
        if hold is not None:
            await hold
        return refs, False
    monkeypatch.setattr(roster, "short_refs", refs_of)
    monkeypatch.setattr(analytics, "read_surface", lambda: None)
    return await roster.space_agents(
        None, space, [], None, now=1_800_000_000.0, incarnation=incarnation, catalog=catalog,
        read_from=roster.lifecycle(space) if read_from is None else read_from,
        after=roster.decode_cursor(cursor) if cursor else None)


async def test_a_first_page_read_across_a_restore_issues_no_cursor_and_the_restored_roster_pages_completely(monkeypatch):
    """Search: test_roster_pages_reach_every_agent_without_duplicate_or_gap (paging) and
    test_space_agents_forgets_agents_on_an_effective_lifecycle (suspended read, no agents): extended with
    paged rosters; the in-flight read finishes after forget() and must not store an obsolete order."""
    import asyncio
    from live_mem.core import space_agents as roster
    gate = asyncio.Event()
    stale = asyncio.create_task(_lifecycle_roster(monkeypatch, _roster_refs(150), hold=gate.wait()))
    await asyncio.sleep(0)
    roster.forget("space-a")  # restore
    gate.set()
    first = await stale
    assert first["status"] == "partial" and first["next_cursor"] == ""
    assert not [held for held in roster._snapshots.values() if held[0] == "space-a"]
    restored, pages, cursor = _roster_refs(300), [], ""
    while True:
        page = await _lifecycle_roster(monkeypatch, restored, cursor=cursor)
        pages.append(page)
        if not page["truncated"]:
            break
        cursor = page["next_cursor"]
    assert sum(len(page["agents"]) for page in pages) == 300 and all(page["status"] == "partial" for page in pages)


async def test_a_continuation_is_refused_after_a_restore_a_changed_incarnation_or_a_read_that_spanned_one(monkeypatch):
    import asyncio
    from live_mem.core import space_agents as roster
    refs = _roster_refs(250)
    first = await _lifecycle_roster(monkeypatch, refs)
    cursor = first["next_cursor"]
    assert (await _lifecycle_roster(monkeypatch, refs, cursor=cursor))["agents"]  # same lifecycle: continues
    for changed in (dict(catalog="c2"), dict(incarnation="2026-02-01T00:00:00+00:00")):
        with pytest.raises(roster.AgentsCursorError):  # the space was restored or recreated under the same id
            await _lifecycle_roster(monkeypatch, refs, cursor=cursor, **changed)
    gate = asyncio.Event()
    spanning = asyncio.create_task(_lifecycle_roster(monkeypatch, refs, cursor=cursor, hold=gate.wait()))
    await asyncio.sleep(0)
    roster.forget("space-a")
    gate.set()
    with pytest.raises(roster.AgentsCursorError):  # a page that spanned the restore is never served
        await spanning
    with pytest.raises(roster.AgentsCursorError):  # the order went with the lifecycle
        await _lifecycle_roster(monkeypatch, refs, cursor=cursor)
    again = await _lifecycle_roster(monkeypatch, refs)
    with pytest.raises(roster.AgentsCursorError):  # a read that began before the next one
        await _lifecycle_roster(monkeypatch, refs, cursor=again["next_cursor"], read_from=roster.lifecycle("space-a") - 1)
