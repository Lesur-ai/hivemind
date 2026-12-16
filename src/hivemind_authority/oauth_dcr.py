"""Stored form of a tenant's hosted DCR profile (#2655, authority schema 6).

The store knows only the shape: 0 to 16 entries, each a canonical UUID client ID
and an HTTPS callback, IDs and callbacks unique, encoded as one canonical JSON
array sorted by client ID, at most ``MAX_DCR_PROFILE_TEXT`` characters long (the
column's ``CHECK(length(clients)<=16384)``). Escaping can double a callback, so
16 callbacks of 512 characters do not always fit: the encoded length is checked
here, before any write. ``[]`` is a disabled profile. Whether an entry names
an active static ``web_public`` client with exactly that callback is checked by
the action layer before the write and again by the runtime on every request.
"""
import json
from uuid import UUID

MAX_DCR_PROFILE_CLIENTS = 16
MAX_DCR_CALLBACK = 512
MAX_DCR_PROFILE_TEXT = 16384  # Same bound as the DDL CHECK on oauth_dcr_profiles.clients.


def _client_id(value):
    if type(value) is not str or len(value) != 36 or str(UUID(value)) != value:
        raise ValueError('oauth_dcr_profile')
    return value


def _callback(value):
    if (type(value) is not str or not value.startswith('https://') or not len(value) <= MAX_DCR_CALLBACK
            or any(not '!' <= character <= '~' for character in value)):
        raise ValueError('oauth_dcr_profile')
    return value


def canonical_dcr_clients(entries):
    """Encode profile entries exactly as the store keeps them; refuse anything else."""
    try:
        if not isinstance(entries, (list, tuple)) or len(entries) > MAX_DCR_PROFILE_CLIENTS:
            raise ValueError
        pairs = []
        for entry in entries:
            if type(entry) is not dict or set(entry) != {'client_id', 'redirect_uri'}:
                raise ValueError
            pairs.append((_client_id(entry['client_id']), _callback(entry['redirect_uri'])))
        if len({p[0] for p in pairs}) != len(pairs) or len({p[1] for p in pairs}) != len(pairs):
            raise ValueError
    except (TypeError, ValueError, AttributeError):
        raise ValueError('oauth_dcr_profile') from None
    text = json.dumps([dict(client_id=c, redirect_uri=r) for c, r in sorted(pairs)], ensure_ascii=True,
                      separators=(',', ':'))
    if len(text) > MAX_DCR_PROFILE_TEXT:
        raise ValueError('oauth_dcr_profile')
    return text


def dcr_clients(text):
    """Decode a stored profile; anything but its canonical form is refused."""
    try:
        entries = json.loads(text) if type(text) is str else None
        if canonical_dcr_clients(entries) != text:
            raise ValueError
    except ValueError:
        raise ValueError('oauth_dcr_profile') from None
    return tuple((entry['client_id'], entry['redirect_uri']) for entry in entries)
