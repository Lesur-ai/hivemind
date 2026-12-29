"""Per-tenant e-mail domains admitted by Claude Auto-connect (#2778).

A Claude assertion only proves that the issuer assigned the address to a seat
of the trusted organization. The tenant's list bounds which addresses that
assertion may match or create; an empty or missing list admits nobody.
"""
from uuid import uuid4

from hivemind_authority.claude import canonical_claude_domains, claude_domains
from hivemind_authority.protocol import Audit, StoreError


def parse_claude_domains(values):
    """Accept lowercase A-label domains only, as ``oidc provision`` does."""
    import idna
    result = []
    for value in values:
        try:
            encoded = idna.encode(value, uts46=True, transitional=False, std3_rules=True).decode('ascii').lower()
        except (idna.IDNAError, UnicodeError, ValueError, TypeError):
            raise ValueError('claude_domains') from None
        if encoded != value:
            raise ValueError('claude_domains')
        result.append(encoded)
    canonical_claude_domains(result)
    return sorted(result)


def claude_domain_admitted(q, tenant_id, email):
    """True only when the address's domain is in the tenant's current list."""
    row = q.get('claude_tenant_domains', (tenant_id,))
    if row is None:
        return False
    try:
        domains = claude_domains(row['allowed_email_domains'])
    except ValueError:
        return False
    _, at, domain = email.rpartition('@')
    return bool(at) and domain.lower() in domains


def _current(q, tenant_id):
    if q.get('tenants', (tenant_id,)) is None:
        raise ValueError('claude_domains_tenant')
    row = q.scoped(tenant_id).get('claude_tenant_domains', (tenant_id,))
    return None if row is None else dict(row)


def store_claude_domains(store, tenant_id):
    row = store.read(None, lambda q: _current(q, tenant_id))
    if row is None:
        return dict(tenant_id=tenant_id, allowed_email_domains=[], revision=0)
    return dict(row, allowed_email_domains=sorted(claude_domains(row['allowed_email_domains'])))


def store_set_claude_domains(store, tenant_id, domains, at, *, event_id=None):
    """Replace the tenant's list in one audited transaction; an unchanged list writes nothing."""
    if type(tenant_id) is not str or not tenant_id:
        raise ValueError('claude_domains_tenant')
    from .auth_email import revoke_all_claude_access
    text = canonical_claude_domains(domains)
    version, current = store.read(None, lambda q: (q.store_version, _current(q, tenant_id)))
    if current is not None and current['allowed_email_domains'] == text:
        return store_claude_domains(store, tenant_id), False
    row = dict(tenant_id=tenant_id, allowed_email_domains=text,
               revision=1 if current is None else current['revision'] + 1)
    audit = Audit(event_id or str(uuid4()), at, 'system', store.deployment_id, 'system', store.deployment_id,
                  'claude_domains_set', 'tenant', tenant_id, 'success')

    def apply(tx):
        if _current(tx, tenant_id) != current:
            raise StoreError('conflict')
        q = tx.scoped(tenant_id)
        # #2747: an account may be admitted through its own address and through merged ones, and its access does
        # not record which. When a merged address stops being admitted, that access ends; the others reconnect.
        merged = []
        for binding in q.scan('claude_agent_bindings'):
            source, agent = q.get('users', (binding['user_id'],)), q.get('agents', (binding['agent_id'],))
            if (source is not None and agent['owner_user_id'] != source['user_id']
                    and claude_domain_admitted(q, tenant_id, source['email_normalized'])):
                merged.append((agent['owner_user_id'], source['email_normalized']))
        q.put('claude_tenant_domains', row)
        for user_id in sorted({user_id for user_id, email in merged if not claude_domain_admitted(q, tenant_id, email)}):
            revoke_all_claude_access(tx, tenant_id, user_id, at)

    store.transact(None, version, audit, apply)
    return store_claude_domains(store, tenant_id), True
