"""Immutable, instance-local ontology choice committed with a new space."""
import hashlib
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator


class OntologySetup(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Literal["automatic", "named"]
    name: str = ""
    content: str = ""
    sha256: str = ""

    @model_validator(mode="after")
    def valid_snapshot(self):
        if self.mode == "automatic":
            if self.name or self.content or self.sha256:
                raise ValueError("Automatic setup cannot contain a chosen definition")
        elif (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", self.name)
              or re.fullmatch(r"auto_[0-9a-f]{16}", self.name)
              or not self.content or len(self.content.encode()) > 512 * 1024
              or hashlib.sha256(self.content.encode()).hexdigest() != self.sha256):
            raise ValueError("Invalid frozen ontology definition")
        return self


async def prepare_ontology_setup(ontology: str, ontology_yaml: str | None) -> OntologySetup:
    """Resolve and validate before any space prefix or scope is written."""
    if not isinstance(ontology, str) or not ontology.strip():
        raise ValueError("ontology must be a name or auto")
    ontology = ontology.strip()
    if ontology_yaml is None and ontology == "auto":
        return OntologySetup(mode="automatic")
    if ontology_yaml is not None and ontology != "auto":
        raise ValueError("Provide an ontology name or ontology_yaml, not both")
    if ontology_yaml is not None and (not isinstance(ontology_yaml, str)
            or len(ontology_yaml.encode()) > 512 * 1024):
        raise ValueError("Invalid ontology_yaml size or type")
    from .engines import get_engine_registry
    engine = get_engine_registry().long_engine()
    if ontology_yaml is None:
        result = await engine.get_ontology("", ontology)
        if result.get("status") != "ok" or not isinstance(result.get("content"), str):
            raise ValueError("Ontology model is unavailable")
        ontology_yaml = result["content"]
    result = await engine.validate_ontology("", ontology_yaml)
    if result.get("status") != "ok" or result.get("valid") is not True:
        raise ValueError("; ".join(result.get("errors") or ["Ontology validation failed"]))
    content = result["yaml_content"]
    return OntologySetup(mode="named", name=result["name"], content=content,
                         sha256=hashlib.sha256(content.encode()).hexdigest())
