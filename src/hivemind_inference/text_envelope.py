"""Wire contract for operations whose public value is one text string."""

import json

TEXT_RESPONSE_SCHEMA = json.dumps(
    {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
        "additionalProperties": False,
    }
)


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Repeated key in structured text")
    return values


def read_text_envelope(raw: str) -> str:
    value = json.loads(raw, object_pairs_hook=_unique)
    if (
        not isinstance(value, dict)
        or set(value) != {"text"}
        or not isinstance(value["text"], str)
        or not value["text"].strip()
    ):
        raise ValueError("Invalid structured text")
    return value["text"]
