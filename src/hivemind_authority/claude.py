"""Durable identity reserved for the Claude Auto-connect connector."""
import json
import re
from uuid import NAMESPACE_URL, UUID, uuid5

_DOMAIN = re.compile(r'(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?')
MAX_CLAUDE_DOMAINS = 64


def canonical_claude_domains(domains):
    """Encode a tenant's Claude allowed-domain list exactly as the store keeps it (#2778)."""
    if (not isinstance(domains, (list, tuple)) or len(domains) > MAX_CLAUDE_DOMAINS
            or any(type(value) is not str or _DOMAIN.fullmatch(value) is None for value in domains)
            or len(set(domains)) != len(domains)):
        raise ValueError('claude_domains')
    return json.dumps(sorted(domains), ensure_ascii=True, separators=(',', ':'))


def claude_domains(text):
    """Decode a stored list; anything but its canonical form is refused."""
    try:
        domains = json.loads(text) if type(text) is str else None
        if type(domains) is not list or canonical_claude_domains(domains) != text:
            raise ValueError
    except ValueError:
        raise ValueError('claude_domains') from None
    return frozenset(domains)


def claude_agent_id(tenant_id, user_id):
    """Return the dedicated agent ID for one member of one tenant."""
    return str(uuid5(NAMESPACE_URL, f'hivemind:claude-auto-connect:{tenant_id}:{user_id}'))


USER_MERGE_ACTION = 'user_merge'  # #2747: retire the target account and point its Claude identity at another


def valid_merge_detail(audit, detail):
    """A merge names the surviving account (a refusal only ``reason``); no other action carries the key."""
    if audit.action != USER_MERGE_ACTION:
        return 'into_user_id' not in detail
    if audit.target_kind != 'user':
        return False
    if audit.outcome == 'refused':
        return set(detail) == {'reason'}
    return (audit.outcome == 'success' and set(detail) == {'into_user_id'} and type(detail['into_user_id']) is str
            and str(UUID(detail['into_user_id'])) == detail['into_user_id'] != audit.target_id)


def is_claude_agent(row):
    return (row['kind'] == 'owned'
            and row['agent_id'] == claude_agent_id(row['tenant_id'], row['owner_user_id']))
