"""Claude issuer trust selected and updated inside the native authority."""
from .auth_browser import hashed
from .auth_claude_assertion import ClaudeTrust, claude_assertion_route, valid_claude_issuer
from .auth_native import _store_human_transaction
from .auth_oidc_transport import FetchRefusal
from .auth_policy import deny, store_admit, store_current_operator_grant
from .control_errors import ControlError


def resolve_claude_trust(q, assertion):
    """Resolve exactly one current candidate before doing issuer-controlled I/O."""
    issuer, hint = claude_assertion_route(assertion)
    return current_claude_trust(q, issuer, hint)


def current_claude_trust(q, issuer, hint):
    matches = q.claude_trust_candidates(issuer, hint)
    if len(matches) != 1:
        raise FetchRefusal()
    row, = matches
    return ClaudeTrust(row['tenant_id'], row['issuer'], row['revision'])


def _operator_tenant_view(q, session):
    tenant_id = session['tenant_id']
    if tenant_id is None:
        deny()
    scoped = q.scoped(tenant_id)
    if scoped.get('tenant_members', (tenant_id, session['user_id'])) is None:
        deny()
    operator = store_current_operator_grant(q, session)
    if operator is None or operator['revoked_at'] is not None:
        deny()
    return scoped


def store_claude_trust_status(q, secret, now):
    identity = store_admit(q, 'session', hashed(secret), now)
    tenant_id = identity.tenant_id
    if tenant_id is None:
        deny()
    session = q.scoped(tenant_id).get('browser_sessions', (identity.credential_id,))
    scoped = _operator_tenant_view(q, session)
    trust = scoped.get('claude_tenant_trust', (tenant_id,))
    return dict(tenant_id=tenant_id, issuer=None, revision=0) if trust is None else dict(trust)


def store_set_claude_trust(store, secret, csrf, now, event_id, tenant_id, issuer, expected_revision, *, confirmed):
    if (type(tenant_id) is not str or not tenant_id or type(expected_revision) is not int
            or not 0 <= expected_revision < 2**63-1 or issuer is not None and not valid_claude_issuer(issuer)
            or not callable(confirmed)):
        raise ControlError('control_input')

    def apply(tx, session):
        if session['tenant_id'] != tenant_id:
            deny()
        scoped = _operator_tenant_view(tx, session)
        trust = scoped.get('claude_tenant_trust', (tenant_id,))
        revision = 0 if trust is None else trust['revision']
        if revision != expected_revision:
            raise ControlError('control_conflict')
        result = dict(tenant_id=tenant_id, issuer=issuer, revision=revision + 1)
        scoped.put('claude_tenant_trust', result)
        return result

    return _store_human_transaction(store, secret, csrf, now, event_id, 'claude_trust_set', 'tenant',
                                    tenant_id, apply, session_check=confirmed)
