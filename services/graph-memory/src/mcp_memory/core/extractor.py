# -*- coding: utf-8 -*-
"""
ExtractorService - Extraction d'entités et relations via l'inférence partagée.

Consomme le contrat ``ChatProvider`` de ``hivemind_inference`` (P13-1C /
ADR-0027) : le profil chat résolu — le MÊME que celui du cœur Hivemind —
porte modèle, température, plafond de sortie, transport (``PROXY_URL``, contrat
egress P12-3 inchangé) et le retry borné.
"""

import sys
import json
from typing import Optional, List

from pydantic import ValidationError
from jsonschema import Draft202012Validator
from hivemind_inference.text_envelope import TEXT_RESPONSE_SCHEMA, read_text_envelope

from .ingest_schemas import frozen_graph_wire_schema, graph_schema, parse_json

from hivemind_inference import InferenceError
from hivemind_inference.certification_budget import (
    protected_certification_discovery_timeout_seconds,
    protected_certification_model_discovery,
)
from hivemind_inference.records import ChatMessage, ChatRequest

from ..config import get_settings
from .egress import (
    redact_proxy_errors_async,
    redact_proxy_secrets,
)
from .models import (
    ExtractionResult, ExtractedEntity, ExtractedRelation,
    EntityType, RelationType
)
from .ontology import Ontology, get_ontology_manager
from .temporal import (
    ExtractionSource, TemporalOutputError, parse_occurrences,
    merge_occurrences, temporal_prompt,
)


# Minimal extraction prompt used as a fallback without an ontology.
# Domain logic (entity types, relations, and rules) comes from the ontology.
# This prompt is used only by extract_from_text() when no ontology is loaded.
EXTRACTION_PROMPT = """You are an expert in structured information extraction. Analyze the following document and extract important entities and relations.

DOCUMENT:
---
{document_text}
---

INSTRUCTIONS:
1. Identify named entities such as people, organizations, places, concepts, and values.
2. Identify relations between those entities.
3. Provide a short summary.

Entity names must be explicit and include values when relevant.
Create relations between the most specific entities instead of connecting
everything to a central entity. Prefer descriptive relation types such as
SIGNED_BY, HAS_DURATION, and DEFINES over RELATED_TO.

Return ONLY valid JSON:
```json
{{
  "entities": [
    {{"name": "Entity name", "type": "Person|Organization|Concept|Other", "description": "Short description"}}
  ],
  "relations": [
    {{"from_entity": "Source entity", "to_entity": "Target entity", "type": "RELATION_TYPE", "description": "Description"}}
  ],
  "summary": "A 2-3 sentence document summary",
  "key_topics": ["topic1", "topic2"]
}}
```
"""


class FrozenOntologyOutputError(ValueError):
    """A provider completion failed the frozen extraction contract."""

    def __init__(self, message: str, *, category: str = "unknown"):
        super().__init__(message)
        self.category = category
        self.finish_reason = None
        self.completion = None
        self.retryable_repair = False

    def safe_payload(self) -> dict:
        # Closed vocabulary only: never serialize completion or exception text.
        categories = {"malformed_json", "extraction_schema", "catalogue_validation",
                      "model_validation", "temporal_validation"}
        return {
            "phase": "llm_extract",
            "category": self.category if type(self.category) is str and self.category in categories else "unknown",
            "finish_reason": self.finish_reason if self.finish_reason in (
                "stop", "length", "content_rejected", "other") else None,
        }


def check_extraction_text_length(text: str) -> None:
    """Refuse a text over the extraction input ceiling.

    Garde-fou anti-DoS LLM : avec des chunks de 25K chars, un document de 950K
    = ~38 chunks. Ingestion also calls it before building any source index of
    the text (#2533, AUDIT-11-R1); the extractor keeps it for its other callers.
    """
    settings = get_settings()
    max_text_length = settings.extraction_max_text_length
    if len(text) > max_text_length:
        chunk_size = settings.extraction_chunk_size
        raise ValueError(
            f"Document is too large for extraction: {len(text):,} characters "
            f"(limit: {max_text_length:,}, configurable through EXTRACTION_MAX_TEXT_LENGTH). "
            f"With {chunk_size:,}-character chunks, this would require about "
            f"{len(text) // chunk_size} LLM calls."
        )


class ExtractorService:
    """
    Service d'extraction via la frontière d'inférence partagée.

    Aucun SDK provider n'est construit ici : le runtime du service possède
    l'adapter enregistré, son transport et le retry borné ADR-0027.
    """

    def __init__(self):
        """Snapshotte le profil chat résolu de la frontière partagée (P13-1C).

        Un profil chat absent est un démarrage VALIDE : chaque opération
        échoue alors explicitement, sans accès réseau.
        """
        settings = get_settings()

        from .inference_runtime import get_inference_runtime

        self._chat_profile = get_inference_runtime().config.chat
        self._model = (
            self._chat_profile.configured_model if self._chat_profile else ""
        )
        self._timeout = settings.extraction_timeout_seconds
        self._max_text_length = settings.extraction_max_text_length

    async def close(self) -> None:
        """Compatibilité shutdown : no-op idempotent.

        P13-1C : le transport appartient au runtime d'inférence partagé, fermé
        par le lifespan ASGI via ``close_inference_runtime_if_initialized``.
        Une annulation d'appel en vol ne peut donc pas le fermer.
        """
        return None

    async def _complete(
        self, messages: list[dict], *, response_schema: dict, max_output_tokens: int | None = None,
        discard_temporal_output: bool = False, allow_format_correction: bool = False,
        catalogue: tuple[set[str], set[str]] | None = None,
    ):
        """Requête chat normalisée vers l'adapter enregistré (P13-1C).

        Le modèle et la température viennent EXCLUSIVEMENT du profil résolu ;
        ``max_output_tokens`` ne peut qu'abaisser son plafond (``None`` =
        plafond du profil). Lève ``InferenceError`` (enveloppe sûre) quand le
        provider échoue et ``InferenceRoleUnavailable`` quand le rôle chat
        n'est pas configuré — le retry borné vit dans l'adapter (les
        décorateurs ``tenacity`` historiques, qui rejouaient jusqu'à 3 fois une
        requête dont la livraison était ambiguë, sont supprimés).
        """
        from .inference_runtime import get_inference_runtime

        provider = get_inference_runtime().chat_provider()
        effective_max = max_output_tokens
        if effective_max is not None and self._chat_profile is not None:
            effective_max = max(
                1, min(effective_max, self._chat_profile.max_output_tokens)
            )
        # Restrict generation while retaining the parser's normalization and rejection diagnostics.
        wire_schema = response_schema
        if catalogue is not None:
            wire_schema = frozen_graph_wire_schema(response_schema, *catalogue)
        request = ChatRequest(
            messages=tuple(
                ChatMessage(role=message["role"], content=message["content"])
                for message in messages
            ),
            timeout_seconds=self._timeout,
            max_output_tokens=effective_max,
            response_schema_json=json.dumps(wire_schema),
        )
        result = await provider.complete(request)
        category = "malformed_json"
        retryable_repair = "withdrawn" in response_schema.get("properties", {})
        try:
            if result.finish_reason != "stop":
                raise ValueError
            value = parse_json(result.text)
            category = "extraction_schema"
            temporal_fields = ("temporal_schema_version", "occurrences")
            if discard_temporal_output and isinstance(value, dict):
                # Old gateways may add time metadata even though it was neither
                # requested nor permitted. The domain parser counts and drops it
                # from the original response; validate only the requested fields.
                value = {key: item for key, item in value.items() if key not in temporal_fields}
            if retryable_repair and isinstance(value, dict):
                # Explicit field errors are terminal even alongside a broken
                # envelope. An absent field remains a wire shape error.
                invalid_type = (self._frozen_type_error(value, *catalogue, allow_incomplete=True)
                                if catalogue is not None else None)
                bad_withdrawal = ("withdrawn" in value
                                  and not self._valid_withdrawal_list(value["withdrawn"]))
                if bad_withdrawal or invalid_type:
                    retryable_repair = False
                    category = "extraction_schema" if bad_withdrawal else invalid_type
                    raise ValueError
            violation = next(Draft202012Validator(response_schema).iter_errors(value), None)
            if violation is not None:
                if ("occurrences" in response_schema["properties"] and isinstance(value, dict)
                        and ((violation.path and violation.path[0] in temporal_fields)
                             or (not violation.path and violation.validator == "required"
                                 and all(key in value for key in violation.validator_value
                                         if key not in temporal_fields)))):
                    category = "temporal_validation"
                raise ValueError
        except (TypeError, ValueError, RecursionError):
            error = FrozenOntologyOutputError("Invalid extraction for frozen ontology", category=category)
            error.finish_reason = result.finish_reason
            error.retryable_repair = retryable_repair
            # Preserve the bounded existing format correction, including its answer history.
            if allow_format_correction:
                error.completion = result
            raise error from None
        return result

    @redact_proxy_errors_async
    async def extract_from_text(
        self,
        text: str,
    ) -> ExtractionResult:
        """
        Extrait les entités et relations d'un texte.
        
        Args:
            text: Texte à analyser
            
        Returns:
            ExtractionResult avec entités, relations, résumé
        """
        prompt = EXTRACTION_PROMPT.format(document_text=text)
        
        try:
            print(f"🔍 [Extractor] Extracting ({len(text)} chars)...", file=sys.stderr)
            
            chat_result = await self._complete(
                [
                    {
                        "role": "system",
                        "content": "You specialize in structured information extraction. Reply with valid JSON only."
                    },
                    {
                        "role": "user",
                        "content": prompt
                    }
                ], response_schema=graph_schema(),
            )

            # Diagnostic à métadonnées SÛRES uniquement (ADR-0027) : ni le
            # message provider brut ni un fragment de complétion.
            print(f"🔍 [Extractor] DEBUG finish_reason: {chat_result.finish_reason}", file=sys.stderr)
            content = chat_result.text
            if not content:
                print(f"⚠️ [Extractor] Empty LLM response (finish_reason={chat_result.finish_reason})", file=sys.stderr)
                return ExtractionResult(summary=None)

            print(f"🔍 [Extractor] DEBUG content length: {len(content)}", file=sys.stderr)
            result = self._parse_extraction(content)

            print(f"✅ [Extractor] Extracted: {len(result.entities)} entities, {len(result.relations)} relations", file=sys.stderr)

            return result

        except InferenceError as e:
            if e.category == "timeout":
                print("⏰ [Extractor] Timeout — the document may be too long", file=sys.stderr)
            else:
                # Enveloppe sûre par construction (ADR-0027) ; redaction
                # conservée en défense en profondeur.
                print(f"❌ [Extractor] Provider error: {redact_proxy_secrets(str(e))}", file=sys.stderr)
            raise

    def _parse_extraction(
        self,
        content: str,
        known_relation_types: Optional[set] = None,
        known_entity_types: Optional[set] = None,
        *,
        strict: bool = False,
        source_slice=None,
        discard_temporal_output: bool = False,
    ) -> ExtractionResult:
        """
        Parse la réponse JSON du LLM.
        
        Args:
            content: Contenu JSON brut du LLM
            known_relation_types: Types de relations connus (depuis l'ontologie).
                                   Si None, utilise BASE_RELATION_TYPES.
            known_entity_types: Types d'entités connus (depuis l'ontologie).
                                 Permet d'accepter les types dynamiques (ex: Differentiator, KPI…).
                                 Si None, seuls les 12 types de base sont reconnus.
            discard_temporal_output: occurrence extraction off (#999). Temporal
                                 fields the model emitted unasked are removed
                                 before any validation and only counted.
        """
        if discard_temporal_output and source_slice is not None:
            raise AssertionError("occurrences cannot be both requested and discarded")
        category = "malformed_json"
        try:
            content = content.strip()
            if strict:
                # Construction and frozen-label extraction accept the same
                # complete framing; never repair/truncate a strict payload.
                from .ontology_construction import _parse
                data = _parse(content)
            else:
                # Preserve the legacy non-strict extraction fallback.
                if content.startswith("```"):
                    start = content.find("{")
                    end = content.rfind("}") + 1
                    content = content[start:end]
                data = json.loads(content)
            category = "extraction_schema"
            discarded = 0
            if discard_temporal_output:
                if type(data) is dict:
                    # Not requested, so neither validated nor kept: the 1.6.2
                    # contract ignores them and no temporal rejection can occur.
                    discarded = sum(key in data for key in ("temporal_schema_version", "occurrences"))
                    data = {k: v for k, v in data.items() if k not in ("temporal_schema_version", "occurrences")}
                    if discarded:
                        print(f"⚠️ [Extractor] temporal_output_discarded={discarded}", file=sys.stderr)
            if strict:
                if type(data) is not dict:
                    raise ValueError("invalid extraction shape")
                type_error = self._frozen_type_error(data, known_entity_types, known_relation_types)
                if type_error:
                    category = type_error
                    raise ValueError("invalid extraction type")

            # Parser les entités
            entities = []
            for e in data.get("entities", []):
                entity_type = self._normalize_entity_type(
                    e.get("type", "Other"),
                    known_types=known_entity_types,
                )
                entities.append(ExtractedEntity(
                    name=e.get("name", "").strip(),
                    type=entity_type,
                    description=e.get("description")
                ))
            
            # Parser les relations — avec les types connus de l'ontologie
            relations = []
            for r in data.get("relations", []):
                rel_type = self._parse_relation_type(
                    r.get("type", "RELATED_TO"),
                    known_types=known_relation_types
                )
                relations.append(ExtractedRelation(
                    from_entity=r.get("from_entity", "").strip(),
                    to_entity=r.get("to_entity", "").strip(),
                    type=rel_type,
                    description=r.get("description")
                ))
            
            temporal = source_slice is not None or "temporal_schema_version" in data or "occurrences" in data
            try:
                occurrences = parse_occurrences(data, source_slice, relations) if temporal else []
            except (ValueError, TypeError, KeyError, AttributeError):
                raise TemporalOutputError("invalid_temporal_output") from None
            return ExtractionResult(
                temporal_schema_version=1 if temporal else None,
                occurrences=occurrences,
                context_status=source_slice.context_status if source_slice is not None else "complete",
                context_warnings=source_slice.warnings if source_slice is not None else [],
                temporal_output_discarded=discarded,
                entities=entities,
                relations=relations,
                summary=data.get("summary"),
                key_topics=data.get("key_topics", [])
            )
            
        except (json.JSONDecodeError, AttributeError, TypeError, ValueError) as e:
            if isinstance(e, TemporalOutputError) and not strict:
                raise
            if strict:
                if isinstance(e, TemporalOutputError):
                    category = "temporal_validation"
                elif isinstance(e, ValidationError):
                    category = "model_validation"
                raise FrozenOntologyOutputError(
                    "Invalid extraction for frozen ontology", category=category,
                ) from None
            # ADR-0027 : AUCUN fragment de complétion dans les logs. Un JSON
            # syntaxiquement valide peut encore violer le contrat structurel
            # (racine non-objet, collections/scalaires inattendus, validation
            # Pydantic). Il suit le même chemin dégradé qu'un JSON invalide afin
            # que l'ingestion RAG puisse continuer sans publier la complétion.
            print(
                "⚠️ [Extractor] Invalid structured response: "
                f"kind={type(e).__name__} raw_len={len(content)}",
                file=sys.stderr,
            )
            # Retourner un résultat vide plutôt que crasher
            return ExtractionResult(summary=None)
    
    @staticmethod
    def _frozen_type_error(data, entity_types, relation_types, *, allow_incomplete=False):
        def entity_label(label):
            return label.lower()

        def relation_label(label):
            return label.upper().replace(" ", "_").replace("-", "_")

        for key, labels, fallbacks, normalize in (
            ("entities", entity_types, {"Other"}, entity_label),
            ("relations", relation_types, {"OTHER", "RELATED_TO"}, relation_label),
        ):
            items = data.get(key)
            if type(items) is not list:
                if allow_incomplete:
                    continue
                return "extraction_schema"
            allowed = {normalize(label) for label in (labels or set()) | fallbacks}
            for item in items:
                if type(item) is not dict or "type" not in item:
                    if allow_incomplete:
                        continue
                    return "extraction_schema"
                label = item["type"]
                if type(label) is not str:
                    return "extraction_schema"
                if normalize(label.strip()) not in allowed:
                    return "catalogue_validation"
        return None

    @staticmethod
    def _normalize_entity_type(type_str: str, known_types: Optional[set] = None) -> str:
        """
        Normalise un type d'entité selon l'ontologie active.
        
        Règle unique : l'ontologie est la seule source de vérité.
        - Si le type retourné par le LLM est dans l'ontologie → retourner avec la casse exacte de l'ontologie
        - Sinon → "Other"
        
        Si aucune ontologie n'est chargée (known_types=None), tout est "Other".
        
        Args:
            type_str: Type brut retourné par le LLM (ex: "Differentiator", "KPI", "Person")
            known_types: Set des types définis par l'ontologie (ex: {"Differentiator", "KPI", "Organization"})
        """
        if not type_str or not known_types:
            return "Other"
        
        type_lower = type_str.strip().lower()
        for kt in known_types:
            if kt.lower() == type_lower:
                return kt  # Casse exacte de l'ontologie
        
        # LOG: capturer les types LLM rejetés pour analyse
        print(f"⚠️ [Normalize] Rejected LLM type: '{type_str}' → Other (known: {len(known_types)} types)", file=sys.stderr)
        return "Other"
    
    # Types de base (utilisés quand aucune ontologie n'est chargée)
    BASE_RELATION_TYPES = {
        "MENTIONS", "DEFINES", "RELATED_TO", "BELONGS_TO",
        "SIGNED_BY", "CREATED_BY", "REFERENCES", "CONTAINS",
        "HAS_VALUE", "CERTIFIES", "PART_OF",
    }
    
    @staticmethod
    def _parse_relation_type(type_str: str, known_types: Optional[set] = None) -> str:
        """
        Convertit une string en type de relation.
        
        Accepte les types définis par l'ontologie (dynamique).
        Les types inconnus qui ont un format valide (MAJ + underscores) sont acceptés tels quels.
        
        Args:
            type_str: Type brut retourné par le LLM
            known_types: Set de types connus (provenant de l'ontologie). Si None, utilise BASE_RELATION_TYPES.
        """
        # Normaliser : majuscules, underscores
        normalized = type_str.strip().upper().replace(" ", "_").replace("-", "_")
        
        # Types connus depuis l'ontologie (ou base par défaut)
        valid_types = known_types or ExtractorService.BASE_RELATION_TYPES
        
        if normalized in valid_types:
            return normalized
        for known in valid_types:
            if known.upper().replace(" ", "_").replace("-", "_") == normalized:
                return known.upper()
        
        # Accepter tout type au format valide (MAJ + underscores) — le LLM peut inventer
        if normalized.replace("_", "").isalpha() and normalized == normalized.upper():
            return normalized
        
        return "RELATED_TO"

    @staticmethod
    def _retained_entity_names(entities):
        """First spelling per name/type, with unambiguous declared and folded aliases."""
        retained = {}
        declarations = {}
        for entity in entities:
            name = retained.setdefault((entity.name.strip().lower(), entity.type), entity.name)
            declarations.setdefault(entity.name, set()).add(name)
        spellings = {}
        for (folded, _), name in retained.items():
            spellings.setdefault(folded, set()).add(name)
        return (set(retained.values()),
                {folded: next(iter(names)) for folded, names in spellings.items() if len(names) == 1},
                {name: next(iter(names)) for name, names in declarations.items() if len(names) == 1})

    # Endpoint closure may spend at most this many targeted corrections per
    # call, that is per extraction chunk (#2743 owner decision). A full
    # format correction spends one of these two slots.
    ENDPOINT_CORRECTION_LIMIT = 2

    @staticmethod
    def _valid_withdrawal_list(withdrawn) -> bool:
        return type(withdrawn) is list and all(type(name) is str for name in withdrawn)

    @staticmethod
    def _endpoint_withdrawals(text: str, requested: list[str], declared: set[str]) -> set[str]:
        """Listed names the model explicitly withdrew instead of declaring them.

        Only exact names the server listed count; a name the same complement
        declares stays (contradictory evidence never drops a relation).
        """
        from .ontology_construction import _parse
        payload = _parse((text or "").strip())
        withdrawn = payload.get("withdrawn")
        if withdrawn is None:
            return set()  # Absent or null: no withdrawal.
        if not ExtractorService._valid_withdrawal_list(withdrawn):
            raise FrozenOntologyOutputError(
                "Invalid extraction for frozen ontology", category="extraction_schema",
            )
        return {name for name in withdrawn
                if name in requested and name.strip().lower() not in declared}

    @staticmethod
    def _append_correction(messages: list, chat_result, correction: str) -> None:
        # Keep correction context private and bounded; never log the
        # rejected output or expand the caller's catalogue.
        excerpt = redact_proxy_secrets(chat_result.text or "").encode("utf-8")[:16_384]
        excerpt = excerpt.decode("utf-8", errors="ignore")
        if excerpt.strip():
            messages.append({"role": "assistant", "content": excerpt})
        messages.append({"role": "user", "content": correction})

    async def _extract_frozen_catalogue(
        self, prompt: str, entity_types: set[str], relation_types: set[str],
        *, source_slice=None, discard_temporal_output: bool = False, known_entities=(),
    ) -> ExtractionResult:
        """Validate closed vocabularies; permit one explicit output correction,
        sharing the two correction slots with targeted endpoint repairs."""
        if source_slice is not None:
            prompt += temporal_prompt(source_slice)
        entity_types = entity_types | {"Other"}
        relation_types = relation_types | {"OTHER", "RELATED_TO"}
        vocabulary = (
            "Use only these entity labels: " + json.dumps(sorted(entity_types))
            + ". Use only these relation labels: " + json.dumps(sorted(relation_types))
            + ". Preserve the catalogue definitions; use Other or RELATED_TO only when needed."
        )
        messages = [
            {"role": "system", "content": "You specialize in structured information extraction. Reply with valid JSON only. " + vocabulary},
            {"role": "user", "content": prompt},
        ]
        retained = None
        requested: list[str] = []
        withdrawn: set[str] = set()
        endpoint_corrections = 0
        format_corrected = False
        # Bounded by construction: each further call needs an unspent correction.
        schema = graph_schema(temporal=source_slice is not None)
        while True:
            chat_result = None
            try:
                if retained is not None:
                    schema = graph_schema(repair=True)
                chat_result = await self._complete(
                    messages, response_schema=schema, catalogue=(entity_types, relation_types),
                    discard_temporal_output=discard_temporal_output or retained is not None,
                    allow_format_correction=not format_corrected and not endpoint_corrections,
                )
                if retained is not None:
                    complement = self._parse_extraction(
                        chat_result.text or "", known_entity_types=entity_types,
                        known_relation_types=relation_types, strict=True, discard_temporal_output=True,
                    )
                    # Only requested declarations contribute; all original facts stay retained.
                    repair_names = {name.strip().lower() for name in requested}
                    additions = [entity for entity in complement.entities
                                 if entity.name.strip() and entity.name.strip().lower() in repair_names]
                    # The model may instead withdraw a listed endpoint; the server
                    # only applies that explicit decision and counts it.
                    withdrawn |= self._endpoint_withdrawals(
                        chat_result.text, requested, {entity.name.strip().lower() for entity in additions})
                    result = retained.model_copy(update={'entities': [*retained.entities, *additions]})
                else:
                    result = self._parse_extraction(
                        chat_result.text or "", known_entity_types=entity_types,
                        known_relation_types=relation_types, strict=True, source_slice=source_slice,
                        discard_temporal_output=discard_temporal_output,
                    )
            except ValueError as error:
                if isinstance(error, FrozenOntologyOutputError):
                    if error.completion is not None:
                        chat_result = error.completion
                        error.completion = None
                    if chat_result is not None:
                        error.finish_reason = getattr(chat_result, "finish_reason", None)
                    # Retry a malformed wire response only. Parsed catalogue violations stay terminal.
                    if (retained is not None and error.retryable_repair
                            and endpoint_corrections + int(format_corrected) < self.ENDPOINT_CORRECTION_LIMIT):
                        # Retry only the same targeted request. Never retain a rejected complement.
                        endpoint_corrections += 1
                        messages.append({"role": "user", "content": (
                            "Invalid repair (" + error.safe_payload()["category"] + "). "
                            "Repeat the requested complement only, with entities (name, type, description), "
                            "relations: [] and withdrawn. Use null for missing descriptions."
                        )})
                        continue
                if chat_result is None or format_corrected or endpoint_corrections:
                    raise
                format_corrected = True
                self._append_correction(messages, chat_result, (
                    "The output did not conform to the frozen catalogue or JSON structure. "
                    "Return a corrected complete JSON object with entities and relations arrays. "
                    + ("Also include integer temporal_schema_version:1 and occurrences for every relation. "
                       "Use only the supplied passage and owning scope references; preserve original "
                       "expressions, unknown/ambiguous statuses and supported validity evidence. "
                       "Do not normalize relatives or drop the temporal fields. " if source_slice is not None else "")
                    + vocabulary
                ))
                continue
            declared, aliases, exact_aliases = self._retained_entity_names([*known_entities, *result.entities])
            def canonical(fact):
                return fact.model_copy(update={
                    field: exact_aliases.get(getattr(fact, field),
                        aliases.get(getattr(fact, field).strip().lower(), getattr(fact, field)))
                    for field in ('from_entity', 'to_entity')})
            # A declaration outranks a withdrawal across rounds too: a withdrawn
            # name that a later answer declares (possibly as the alias the
            # facts now canonicalise to) is no longer withdrawn.
            standing = withdrawn - declared
            def kept(fact):
                return fact.from_entity not in standing and fact.to_entity not in standing
            asserted = [canonical(relation) for relation in result.relations]
            relations = [relation for relation in asserted if kept(relation)]
            missing_endpoints = sorted({name for relation in relations
                for name in (relation.from_entity, relation.to_entity) if name not in declared})
            if missing_endpoints:
                print(f"🔗 [Extractor] Endpoint check after {endpoint_corrections}/"
                      f"{self.ENDPOINT_CORRECTION_LIMIT} corrections: "
                      f"{len(missing_endpoints)} undeclared names", file=sys.stderr)
            if (missing_endpoints
                    and endpoint_corrections + int(format_corrected) < self.ENDPOINT_CORRECTION_LIMIT):
                endpoint_corrections += 1
                retained, requested = result, missing_endpoints
                self._append_correction(messages, chat_result, (
                    "Every relation endpoint must resolve. The prior extraction is retained unchanged. "
                    "Answer for every name in this list: "
                    + redact_proxy_secrets(json.dumps(missing_endpoints))
                    + '. Use {"entities":[...],"relations":[],"withdrawn":[...]}. Classify every listed name '
                    "already asserted by the retained facts, including inferred descriptive labels, as an entity. "
                    "Copy each given name exactly. Use Other when its type is uncertain. "
                    "Use the passage and cumulative context to choose labels. Only when the passage does not "
                    'support a listed name as an entity, copy that name into "withdrawn" instead of declaring it: '
                    "every retained relation that uses it is then withdrawn and counted. Never both declare and "
                    "withdraw a name. Do not regenerate relations, occurrences, summary or topics; "
                    "the original facts and temporal evidence are preserved. " + vocabulary
                ))
                continue
            if len(relations) != len(asserted):
                print(f"🔗 [Extractor] Endpoint withdrawals: {len(asserted) - len(relations)} relations",
                      file=sys.stderr)
            # Remaining gaps go to Graph, which resolves cross-document endpoints
            # already stored in this memory, or refuses the document as before.
            occurrences = [occurrence.model_copy(update={'fact': canonical(occurrence.fact)})
                           for occurrence in result.occurrences]
            return result.model_copy(update={
                'relations': relations,
                'occurrences': [occurrence for occurrence in occurrences if kept(occurrence.fact)],
                'endpoint_corrections': endpoint_corrections,
                'relations_withdrawn': len(asserted) - len(relations),
            })
    
    @redact_proxy_errors_async
    async def extract_with_ontology(
        self,
        text: str,
        ontology_name: str = "default",
        *, source_context: ExtractionSource | None = None,
        discard_temporal_output: bool = False,
    ) -> ExtractionResult:
        """
        Extrait les entités et relations d'un texte en utilisant une ontologie.
        
        Args:
            text: Texte à analyser
            ontology_name: Nom de l'ontologie à utiliser (ex: "legal", "cloud")
            
        Returns:
            ExtractionResult avec entités, relations, résumé
        """
        # Charger l'ontologie — OBLIGATOIRE
        if source_context is not None and discard_temporal_output:
            raise ValueError("occurrences cannot be both requested and discarded")
        if source_context is not None and source_context.text != text:
            raise TemporalOutputError("temporal_source_text_mismatch")
        ontology_manager = get_ontology_manager()
        ontology = ontology_manager.get_ontology(ontology_name)
        
        if not ontology:
            available = [o["name"] for o in ontology_manager.list_ontologies()]
            label = ontology_manager.get_ontology_label(ontology_name)
            raise ValueError(
                f"Ontology '{label}' not found or invalid. "
                f"Available ontologies: {available}. "
                "Every memory MUST have a valid ontology."
            )
        
        # Construire le prompt avec l'ontologie
        prompt = ontology.build_prompt(text)
        
        try:
            print(f"🔍 [Extractor] Extracting with ontology '{ontology.name}' ({len(text)} chars)...", file=sys.stderr)
            
            # Extraire les types depuis l'ontologie chargée
            ontology_relation_types = {
                rt.name.upper() for rt in ontology.relation_types
            }
            ontology_entity_types = {et.name for et in ontology.entity_types}
            
            print(f"🔗 [Extractor] Ontology '{ontology.name}' types: {len(ontology_entity_types)} entities, {len(ontology_relation_types)} relations", file=sys.stderr)
            
            result = await self._extract_frozen_catalogue(
                prompt, ontology_entity_types, ontology_relation_types,
                source_slice=source_context.slice(0, len(text)) if source_context is not None else None,
                discard_temporal_output=discard_temporal_output,
            )
            
            print(f"✅ [Extractor] Extracted ({ontology.name}): {len(result.entities)} entities, {len(result.relations)} relations", file=sys.stderr)

            return result

        except InferenceError as e:
            if e.category == "timeout":
                print("⏰ [Extractor] Timeout — the document may be too long", file=sys.stderr)
            else:
                print(f"❌ [Extractor] Provider error: {redact_proxy_secrets(str(e))}", file=sys.stderr)
            raise

    # =========================================================================
    # Extraction chunked (gros documents)
    # =========================================================================

    @redact_proxy_errors_async
    async def extract_with_ontology_chunked(
        self,
        text: str,
        ontology_name: str = "default",
        progress_callback=None,
        *, source_context: ExtractionSource | None = None,
        discard_temporal_output: bool = False,
    ) -> ExtractionResult:
        """
        Extrait les entités et relations d'un texte long en le découpant en chunks.
        
        Stratégie séquentielle avec contexte cumulatif :
        - Si le texte est court (< extraction_chunk_size), délègue à extract_with_ontology()
        - Sinon, découpe en chunks aux frontières de sections
        - Chaque chunk reçoit le contexte des entités/relations déjà extraites
        - Les résultats sont fusionnés à la fin
        
        Args:
            text: Texte complet du document
            ontology_name: Nom de l'ontologie à utiliser
            
        Returns:
            ExtractionResult fusionné avec toutes les entités et relations
        """
        if source_context is not None and discard_temporal_output:
            raise ValueError("occurrences cannot be both requested and discarded")
        if source_context is not None and source_context.text != text:
            raise TemporalOutputError("temporal_source_text_mismatch")
        settings = get_settings()
        chunk_size = settings.extraction_chunk_size
        check_extraction_text_length(text)
        
        # Si le texte tient dans un seul chunk, pas besoin de découper
        if len(text) <= chunk_size:
            print(f"📄 [Extractor] Short document ({len(text)} chars ≤ {chunk_size}) → single extraction",
                  file=sys.stderr)
            if progress_callback:
                await progress_callback("extraction_start", {
                    "chunks_total": 1, "chunk_current": 1,
                    "text_length": len(text), "mode": "single"
                })
            result = await self.extract_with_ontology(
                text, ontology_name, **({"source_context": source_context} if source_context is not None else {}),
                **({"discard_temporal_output": True} if discard_temporal_output else {}))
            if progress_callback:
                await progress_callback("extraction_chunk_done", {
                    "chunk": 1, "chunks_total": 1,
                    "entities_new": len(result.entities),
                    "relations_new": len(result.relations),
                    "entities_cumul": len(result.entities),
                    "relations_cumul": len(result.relations),
                    "endpoint_corrections": result.endpoint_corrections,
                    "relations_withdrawn": result.relations_withdrawn,
                })
            return result
        
        # Découper le texte en chunks aux frontières de sections
        chunks = self._split_text_for_extraction(text, chunk_size)
        print(f"📐 [Extractor] Long document ({len(text)} chars) → {len(chunks)} extraction chunks",
              file=sys.stderr)
        
        # Notifier le début de l'extraction multi-chunk
        if progress_callback:
            await progress_callback("extraction_start", {
                "chunks_total": len(chunks), "chunk_current": 0,
                "text_length": len(text), "mode": "chunked",
                "chunk_sizes": [len(c) for c in chunks],
            })
        
        # Charger l'ontologie (une seule fois)
        ontology_manager = get_ontology_manager()
        ontology = ontology_manager.get_ontology(ontology_name)
        if not ontology:
            available = [o["name"] for o in ontology_manager.list_ontologies()]
            label = ontology_manager.get_ontology_label(ontology_name)
            raise ValueError(
                f"Ontology '{label}' not found or invalid. "
                f"Available ontologies: {available}."
            )
        
        # Types depuis l'ontologie (entités et relations)
        ontology_relation_types = {
            rt.name.upper() for rt in ontology.relation_types
        }
        ontology_entity_types = {et.name for et in ontology.entity_types}
        
        # Extraction séquentielle avec contexte cumulatif
        all_entities: List[ExtractedEntity] = []
        all_relations: List[ExtractedRelation] = []
        all_summaries: List[str] = []
        all_key_topics: List[str] = []
        
        all_occurrences = []
        context_warnings = []
        discarded = 0
        endpoint_corrections = 0
        relations_withdrawn = 0
        source_cursor = 0
        for i, chunk_text in enumerate(chunks):
            chunk_num = i + 1
            
            # Construire le contexte cumulatif (vide pour le premier chunk)
            cumulative_context = ""
            if all_entities or all_relations:
                cumulative_context = self._build_cumulative_context(all_entities, all_relations)
            
            print(f"🔄 [Extractor] Chunk {chunk_num}/{len(chunks)} "
                  f"({len(chunk_text)} chars, cumulative context: {len(all_entities)} entities, "
                  f"{len(all_relations)} relations)", file=sys.stderr)
            
            # Construire le prompt avec contexte cumulatif
            prompt = ontology.build_prompt(chunk_text, cumulative_context=cumulative_context)
            
            source_slice = None
            if source_context is not None:
                start = text.find(chunk_text, source_cursor)
                if start < 0:
                    raise TemporalOutputError("unmapped_extraction_slice")
                source_cursor = start + len(chunk_text)
                source_slice = source_context.slice(start, source_cursor)

            try:
                result = await self._extract_frozen_catalogue(
                    prompt, ontology_entity_types, ontology_relation_types,
                    source_slice=source_slice, discard_temporal_output=discard_temporal_output,
                    known_entities=all_entities,
                )
                
                print(f"✅ [Extractor] Chunk {chunk_num}: +{len(result.entities)} entities, "
                      f"+{len(result.relations)} relations", file=sys.stderr)
                
                # Accumuler les résultats
                all_occurrences.extend(result.occurrences)
                context_warnings.extend(result.context_warnings)
                discarded += result.temporal_output_discarded
                endpoint_corrections += result.endpoint_corrections
                relations_withdrawn += result.relations_withdrawn
                all_entities.extend(result.entities)
                all_relations.extend(result.relations)
                if result.summary:
                    all_summaries.append(result.summary)
                all_key_topics.extend(result.key_topics)
                
                # Notifier la progression
                if progress_callback:
                    await progress_callback("extraction_chunk_done", {
                        "chunk": chunk_num, "chunks_total": len(chunks),
                        "chunk_chars": len(chunk_text),
                        "entities_new": len(result.entities),
                        "relations_new": len(result.relations),
                        "entities_cumul": len(all_entities),
                        "relations_cumul": len(all_relations),
                        "endpoint_corrections": result.endpoint_corrections,
                        "relations_withdrawn": result.relations_withdrawn,
                    })
                
            except FrozenOntologyOutputError as error:
                safe = error.safe_payload()
                print(f"[Extractor] Chunk {chunk_num}/{len(chunks)} rejected: "
                      f"category={safe['category']} finish_reason={safe['finish_reason']}", file=sys.stderr)
                raise
            except InferenceError as e:
                # Every chunk is required. Let the caller retain/retry the
                # document instead of publishing an incomplete extraction.
                print(f"❌ [Extractor] Provider error for chunk {chunk_num}/{len(chunks)}: {redact_proxy_secrets(str(e))}", file=sys.stderr)
                raise
        
        # Fusionner les résultats
        merged = self._merge_extraction_results(
            all_entities, all_relations, all_summaries, all_key_topics, all_occurrences,
            temporal_schema_version=1 if source_context is not None else None)
        merged.context_warnings = sorted(set(context_warnings))
        merged.context_status = "partial" if context_warnings else "complete"
        merged.temporal_output_discarded = discarded
        merged.endpoint_corrections = endpoint_corrections
        merged.relations_withdrawn = relations_withdrawn
        
        print(f"🏁 [Extractor] Chunked extraction completed: "
              f"{len(merged.entities)} entities, {len(merged.relations)} relations "
              f"(from {len(chunks)} chunks)", file=sys.stderr)
        
        return merged

    def _split_text_for_extraction(self, text: str, chunk_size: int) -> List[str]:
        """
        Découpe un texte long en chunks pour l'extraction graph.
        
        Stratégie : découpe aux frontières de sections (double saut de ligne,
        articles, titres) pour ne jamais couper au milieu d'un paragraphe.
        
        Args:
            text: Texte complet du document
            chunk_size: Taille max en caractères par chunk
            
        Returns:
            Liste de chunks de texte
        """
        import re
        
        # Identifier les points de coupe naturels (double saut de ligne)
        # On préfère couper aux frontières de sections/articles
        sections = re.split(r'(\n\s*\n)', text)
        
        chunks = []
        current_chunk = ""
        
        for section in sections:
            # Si ajouter cette section dépasse la taille ET qu'on a déjà du contenu
            if len(current_chunk) + len(section) > chunk_size and current_chunk.strip():
                chunks.append(current_chunk.strip())
                current_chunk = section
            else:
                current_chunk += section
        
        # Dernier chunk
        if current_chunk.strip():
            chunks.append(current_chunk.strip())
        
        # Si un chunk est encore trop gros (section unique très longue),
        # on le re-découpe sur les simples sauts de ligne
        final_chunks = []
        for chunk in chunks:
            if len(chunk) > chunk_size * 1.5:  # Tolérance de 50%
                sub_chunks = self._force_split_chunk(chunk, chunk_size)
                final_chunks.extend(sub_chunks)
            else:
                final_chunks.append(chunk)
        
        return final_chunks

    def _force_split_chunk(self, text: str, chunk_size: int) -> List[str]:
        """
        Découpe forcée d'un chunk trop gros (section unique très longue).
        
        Coupe aux frontières de lignes pour ne jamais couper mid-phrase.
        """
        lines = text.split('\n')
        chunks = []
        current_chunk = ""
        
        for line in lines:
            if len(current_chunk) + len(line) + 1 > chunk_size and current_chunk.strip():
                chunks.append(current_chunk.strip())
                current_chunk = line + '\n'
            else:
                current_chunk += line + '\n'
        
        if current_chunk.strip():
            chunks.append(current_chunk.strip())
        
        return chunks

    @staticmethod
    def _build_cumulative_context(
        entities: List[ExtractedEntity],
        relations: List[ExtractedRelation]
    ) -> str:
        """
        Construit un résumé compact des entités et relations déjà extraites.
        
        Format optimisé pour le budget tokens :
        - ~10-15 tokens par entité
        - ~15-20 tokens par relation
        - Total typique : 2-3K tokens pour 100 entités + 100 relations
        
        Args:
            entities: Entités déjà extraites
            relations: Relations déjà extraites
            
        Returns:
            Texte compact du contexte cumulatif
        """
        parts = []
        
        # Liste compacte des entités (nom + type)
        if entities:
            entity_lines = []
            for e in entities:
                entity_lines.append(f"- {e.name} ({e.type})")
            parts.append("ENTITIES ALREADY EXTRACTED:\n" + "\n".join(entity_lines))
        
        # Liste compacte des relations (from --TYPE--> to)
        if relations:
            relation_lines = []
            for r in relations:
                relation_lines.append(f"- {r.from_entity} --{r.type}--> {r.to_entity}")
            parts.append("RELATIONS ALREADY EXTRACTED:\n" + "\n".join(relation_lines))
        
        return "\n\n".join(parts)

    @staticmethod
    def _merge_extraction_results(
        all_entities: List[ExtractedEntity],
        all_relations: List[ExtractedRelation],
        all_summaries: List[str],
        all_key_topics: List[str],
        all_occurrences=None,
        *, temporal_schema_version=None,
    ) -> ExtractionResult:
        """
        Fusionne les résultats de N extractions chunked.
        
        Déduplication :
        - Entités : par (nom normalisé, type), on garde la description la plus longue
        - Relations : par (from, to, type), on garde la description la plus longue
        - Key topics : unicité
        - Summaries : concaténation
        
        Args:
            all_entities: Toutes les entités extraites (avec doublons potentiels)
            all_relations: Toutes les relations extraites
            all_summaries: Résumés partiels de chaque chunk
            all_key_topics: Topics de chaque chunk
            
        Returns:
            ExtractionResult fusionné et dédupliqué
        """
        # Dédupliquer les entités par (nom normalisé, type)
        entity_map = {}  # (name_lower, type) -> ExtractedEntity
        for e in all_entities:
            key = (e.name.strip().lower(), e.type)
            if key not in entity_map:
                entity_map[key] = e
            else:
                # Garder la description la plus longue (la plus riche)
                existing = entity_map[key]
                if e.description and (not existing.description or len(e.description) > len(existing.description)):
                    entity_map[key] = ExtractedEntity(
                        name=existing.name,  # Garder le nom original (première occurrence)
                        type=existing.type,
                        description=e.description
                    )
        
        # Keep exact declarations before deduplication loses their spelling.
        # Only unambiguous case aliases may resolve names that were not declared.
        _, aliases, exact_aliases = ExtractorService._retained_entity_names(all_entities)

        def retained_name(name):
            return exact_aliases.get(name, aliases.get(name.strip().lower(), name))

        # Canonical retained names are case-sensitive Graph identities.
        relation_map = {}  # (from, to, type) -> ExtractedRelation
        for r in all_relations:
            r = r.model_copy(update={"from_entity": retained_name(r.from_entity),
                                     "to_entity": retained_name(r.to_entity)})
            key = (r.from_entity, r.to_entity, r.type)
            if key not in relation_map:
                relation_map[key] = r
            else:
                existing = relation_map[key]
                if r.description and (not existing.description or len(r.description) > len(existing.description)):
                    relation_map[key] = ExtractedRelation(
                        from_entity=existing.from_entity,
                        to_entity=existing.to_entity,
                        type=existing.type,
                        description=r.description
                    )
        
        # Fusionner les résumés
        canonical_occurrences = []
        for occurrence in all_occurrences or []:
            fact = occurrence.fact
            relation = relation_map.get((retained_name(fact.from_entity), retained_name(fact.to_entity), fact.type))
            if relation is None:
                raise TemporalOutputError("unknown_temporal_fact")
            canonical_occurrences.append(occurrence.model_copy(update={
                "fact": fact.model_copy(update={"from_entity": relation.from_entity,
                                                "to_entity": relation.to_entity})}))
        merged_summary = " ".join(all_summaries) if all_summaries else None
        
        # Dédupliquer les topics
        seen_topics = set()
        unique_topics = []
        for topic in all_key_topics:
            topic_lower = topic.strip().lower()
            if topic_lower not in seen_topics:
                seen_topics.add(topic_lower)
                unique_topics.append(topic.strip())
        
        return ExtractionResult(
            temporal_schema_version=temporal_schema_version,
            occurrences=merge_occurrences(canonical_occurrences),
            entities=list(entity_map.values()),
            relations=list(relation_map.values()),
            summary=merged_summary,
            key_topics=unique_topics
        )

    async def test_connection(self) -> dict:
        """Sonde de santé du provider chat — discovery UNIQUEMENT (P13-1C).

        HM-12 / ADR-0027 : plus AUCUNE complétion réelle ici — l'ancienne
        sonde envoyait un prompt et dépensait des tokens à CHAQUE appel santé.
        Une absence de ``/models`` (``discovery="unsupported"``) reste un
        endpoint joignable, pas une panne. Forme historique préservée :
        ``{status, model, message}``.
        """
        from .inference_runtime import get_inference_runtime

        try:
            runtime = get_inference_runtime()
            if runtime.config.chat is None:
                return {
                    "status": "error",
                    "model": "",
                    "message": "LLMaaS error: chat provider is not configured",
                }
            discovery_contract = protected_certification_model_discovery(
                role="chat",
                provider_id=runtime.config.chat.provider_id,
                endpoint=runtime.config.chat.endpoint,
                configured_model=runtime.config.chat.configured_model,
            )
            if discovery_contract == "unsupported":
                return {
                    "status": "ok",
                    "model": self._model,
                    "message": (
                        "LLMaaS catalog unavailable for the protected "
                        "certification profile"
                    ),
                }
            probe = runtime.chat_probe()
            timeout_seconds = protected_certification_discovery_timeout_seconds()
            if timeout_seconds is None:
                # Preserve the adapter-owned ordinary-runtime default exactly.
                result = await probe.probe()
            else:
                result = await probe.probe(timeout_seconds=timeout_seconds)
        except Exception as e:
            return {
                "status": "error",
                "model": self._model,
                # P12-3 : jamais d'URL proxy brute dans la sortie santé.
                "message": f"LLMaaS error: {redact_proxy_secrets(str(e))}",
            }
        if result.healthy:
            return {
                "status": "ok",
                "model": self._model,
                "message": "LLMaaS connection successful",
            }
        return {
            "status": "error",
            "model": self._model,
            "message": "LLMaaS error: provider unreachable"
            + (
                f" ({result.error_category})"
                if result.error_category is not None
                else ""
            ),
        }


    async def generate_answer(self, prompt: str) -> str:
        """
        Génère une réponse à partir d'un prompt.
        
        Utilisé pour le Q&A sur le graphe de connaissances.
        
        Args:
            prompt: Prompt complet avec contexte et question
            
        Returns:
            Réponse générée par le LLM
        """
        try:
            # P13-1C : température per-call supprimée — le profil résolu
            # gouverne (ADR-0027 : aucun override par opération).
            chat_result = await self._complete(
                [
                    {
                        "role": "system",
                        "content": "You are an expert assistant answering questions from a knowledge graph. Put your concise, accurate answer in the text field."
                    },
                    {
                        "role": "user",
                        "content": prompt
                    }
                ], response_schema=json.loads(TEXT_RESPONSE_SCHEMA),
            )

            return read_text_envelope(chat_result.text)

        except (FrozenOntologyOutputError, ValueError, RecursionError):
            raise ValueError("Invalid or incomplete structured graph answer") from None
        except InferenceError as error:
            raise RuntimeError(f"Graph answer unavailable ({error.category})") from None
        except Exception as e:
            # P12-3 R1 : chemin récupéré retourné au client — redaction
            # systématique (no-op sans secret proxy dans le message).
            safe_message = redact_proxy_secrets(str(e))
            print(
                f"❌ [Extractor] Answer-generation error: {safe_message}",
                file=sys.stderr,
            )
            return f"Error generating the answer: {safe_message}"


# Singleton pour usage global
_extractor_service: Optional[ExtractorService] = None


def get_extractor_service() -> ExtractorService:
    """Retourne l'instance singleton du ExtractorService."""
    global _extractor_service
    if _extractor_service is None:
        _extractor_service = ExtractorService()
    return _extractor_service


async def close_extractor_service_if_initialized() -> None:
    """Ferme le singleton s'il a été instancié (shutdown du service).

    Depuis P13-1C, ``ExtractorService.close`` est un no-op : le transport
    appartient au runtime d'inférence partagé, fermé par le lifespan ASGI.
    Sans instanciation préalable, no-op.
    """
    global _extractor_service
    if _extractor_service is not None:
        service = _extractor_service
        _extractor_service = None
        await service.close()
