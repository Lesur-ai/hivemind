"""Read the current exact ontology selection retained by a memory."""
from .ontology import is_automatic_ontology_name
from .ontology_validator import _validate_and_parse_ontology


def chosen_definition(memory) -> str | None:
    get = memory.get if isinstance(memory, dict) else lambda key: getattr(memory, key, None)
    mode, content = get("ontology_setup_mode"), get("ontology_setup_yaml")
    identity = get("ontology_setup_id")
    if identity is not None and (not isinstance(identity, str) or len(identity) != 64
            or any(char not in "0123456789abcdef" for char in identity) or mode is None):
        raise ValueError("ontology setup identity is invalid")
    if mode is None:
        if content is not None:
            raise ValueError("ontology setup is corrupt")
        return None
    if mode == "automatic" and content is None:
        if get("ontology") != "general" and not is_automatic_ontology_name(get("ontology") or ""):
            raise ValueError("automatic ontology setup is corrupt")
        return None
    if mode != "named" or not isinstance(content, str):
        raise ValueError("ontology setup is corrupt")
    validation, _ = _validate_and_parse_ontology(content)
    if (not validation.get("valid") or validation.get("name") != get("ontology")
            or is_automatic_ontology_name(get("ontology") or "")):
        raise ValueError("frozen ontology definition is invalid")
    return content
