"""Explicit closed mapping of one stored resource ceiling."""

from . import authority_values as v
from .directory_config import _record, _list


def ceiling(raw):
    return _record(v.ResourceCeilingValue, raw, {"actions": lambda r: _list(r, lambda a: a)})
