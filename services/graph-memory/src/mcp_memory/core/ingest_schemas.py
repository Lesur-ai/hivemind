"""Portable provider shapes for ingestion. Source grounding and vocabulary stay local."""

import json
from copy import deepcopy


def parse_json(raw):
    """Read exactly one JSON value; reject duplicate keys and nonfinite numbers."""

    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError
            out[key] = value
        return out

    def invalid(_):
        raise ValueError

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)


def portable(schema):
    """Project our finite canonical shapes to the portable provider vocabulary."""
    if isinstance(schema, list):
        return [portable(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out = {}
    for key, value in schema.items():
        if key in {
            "minLength",
            "minItems",
            "minimum",
            "exclusiveMinimum",
            "pattern",
            "title",
            "description",
            "default",
        }:
            continue
        if key in {"properties", "$defs"}:
            out[key] = {field: portable(s) for field, s in value.items()}
        elif key == "const":
            out["enum"] = [value]
        elif key == "type" and isinstance(value, list):
            out["anyOf"] = [{"type": kind} for kind in value]
        else:
            out[key] = portable(value)
    if "enum" in out and "type" not in out:
        out["type"] = (
            "string" if all(type(x) is str for x in out["enum"]) else "integer"
        )
    return out


def _object(properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _array(items):
    return {"type": "array", "items": items}


def graph_schema(*, temporal=False, repair=False):
    text = {"type": "string"}
    description = {"anyOf": [text, {"type": "null"}]}
    entity = _object({"name": text, "type": text, "description": description})
    relation = _object(
        {
            "from_entity": text,
            "to_entity": text,
            "type": text,
            "description": description,
        }
    )
    properties = {"entities": _array(entity), "relations": _array(relation)}
    if repair:
        properties["withdrawn"] = _array(text)
        return _object(properties)
    properties.update(summary=description, key_topics=_array(text))
    if not temporal:
        return _object(properties)
    from .temporal import temporal_wire_schema

    occurrence = portable(temporal_wire_schema())
    definitions = occurrence.pop("$defs")
    properties.update(
        temporal_schema_version={"type": "integer", "enum": [1]},
        occurrences=_array(occurrence),
    )
    return {**_object(properties), "$defs": definitions}


# Keep each enum within the portable gateway limit. The union still contains
# every label, including fallbacks.
_ENUM_BRANCH_SIZE = 250


def _label_schema(labels):
    ordered = sorted(labels)
    if len(ordered) <= _ENUM_BRANCH_SIZE:
        return {"type": "string", "enum": ordered}
    return {"anyOf": [
        {"type": "string", "enum": ordered[start:start + _ENUM_BRANCH_SIZE]}
        for start in range(0, len(ordered), _ENUM_BRANCH_SIZE)
    ]}


def frozen_graph_wire_schema(shape, entity_types, relation_types):
    """Constrain generation without changing the local normalization contract."""
    schema = deepcopy(shape)
    properties = schema["properties"]
    properties["entities"]["items"]["properties"]["type"] = _label_schema(entity_types)
    relation_label = _label_schema(relation_types)
    if "occurrences" in properties:
        definitions = schema["$defs"]
        definitions["CatalogueRelationType"] = relation_label
        relation_label = {"$ref": "#/$defs/CatalogueRelationType"}
        definitions["Fact"]["properties"]["type"] = relation_label
    properties["relations"]["items"]["properties"]["type"] = relation_label
    return schema
