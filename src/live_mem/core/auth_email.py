"""AUTH-4: verified mutable metadata, committed in the authority store with its audit event."""
from .auth_policy import store_current_operator_grant

from hivemind_identity.email import normalize_email, rows_with_email, same_email_key
from .control_errors import ControlError


CLAUDE_RECORDED_EMAIL_ORIGINS = frozenset({'local', 'import_1_6'})


def normalized_email(email):
    from uuid import NAMESPACE_URL, uuid5
    from hivemind_identity.email import EmailPolicy
    return normalize_email(email, EmailPolicy(str(uuid5(NAMESPACE_URL, 'hivemind-import-v2')))).key[2]


def _store_email_input(user_id, email, expected_revision):
    from hivemind_authority.protocol import canonical_utc
    from hivemind_identity.values import IdentityValidationError
    if type(user_id) is not str or expected_revision is None or not canonical_utc(expected_revision):
        raise ControlError('control_input')
    try:
        return normalized_email(email)
    except IdentityValidationError:
        raise ControlError('control_input') from None


def _revoke_claude_access_on_email_change(tx, user, normalized, now):
    if user['origin'] in CLAUDE_RECORDED_EMAIL_ORIGINS and not same_email_key(user['email_normalized'], normalized):
        # An identity address belongs to the account across all of its tenants.
        for credential in tx.claude_credentials_to_revoke(user['user_id'], now):
            tx.scoped(credential['tenant_id']).put('credentials', dict(credential, revoked_at=now))


def revoke_all_claude_access(tx, tenant_id, user_id, now):
    """#2747: end every Claude access of one account in one tenant, whichever address obtained it.

    An access does not record that address. Expired rows are revoked too: a durable job stays admitted past
    its access's lifetime (#2925) and must stop with it. The connector obtains a new access by itself.
    """
    for credential in tx.claude_credentials_to_revoke(user_id, '1970-01-01T00:00:00.000000Z'):
        if credential['tenant_id'] == tenant_id:
            tx.scoped(tenant_id).put('credentials', dict(credential, revoked_at=now))


def _store_email_change(tx, tenant_id, user_id, email, normalized, expected_revision, now):
    from .auth_policy import deny
    user = tx.scoped(tenant_id).get('users', (user_id,))
    if user is None or user['status'] == 'deleted':
        deny()
    if user['updated_at'] != expected_revision or now <= expected_revision:
        raise ControlError('control_conflict')
    if any(row['user_id'] != user_id for row in rows_with_email(tx.scan('users'), normalized)):
        raise ControlError('control_conflict')
    if user['email'] != email:
        tx.delete('claude_verified_emails', (user_id,))
    _revoke_claude_access_on_email_change(tx, user, normalized, now)
    tx.put('users', dict(user) | {'email': email, 'email_normalized': normalized, 'updated_at': now})


def store_system_email(store, bearer, now, event_id, user_id, email, expected_revision, *, retry):
    from .auth_native import _store_system_transaction
    normalized = _store_email_input(user_id, email, expected_revision)
    return _store_system_transaction(store, bearer, now, event_id, 'user_email_set', 'user', user_id,
        lambda tx, identity, target: _store_email_change(tx, identity.tenant_id, target, email, normalized, expected_revision, now),
        instance_command=True, retry=retry)


def store_human_email(store, cookie, csrf, now, event_id, user_id, email, expected_revision, *, retry):
    from .auth_native import _store_human_transaction
    from .auth_policy import deny
    normalized = _store_email_input(user_id, email, expected_revision)
    def change(tx, session):
        operator = store_current_operator_grant(tx, session)
        if operator is None or operator['revoked_at'] is not None:
            deny()
        _store_email_change(tx, session['tenant_id'], user_id, email, normalized, expected_revision, now)
    return _store_human_transaction(store, cookie, csrf, now, event_id, 'user_email_set', 'user', user_id, change, retry=retry)


def apply_verified_oidc_email(tx, connection_id, user_id, claims, now):
    """Apply verifier-produced claims inside the login transaction, never from HTTP input."""
    from uuid import NAMESPACE_URL, uuid5
    from hivemind_identity.email import EmailPolicy
    from hivemind_identity.values import IdentityValidationError
    from .auth_policy import deny
    if (type(claims) is not dict or claims.get('email_verified') is not True or any(type(claims.get(key)) is not str
                                       for key in ('issuer', 'subject', 'email'))):
        deny()
    connection = tx.get('oidc_connections', (connection_id,))
    binding = tx.get('oidc_bindings', (connection_id, claims['subject']))
    user = tx.get('users', (user_id,))
    if (connection is None or connection['status'] != 'active' or connection['issuer'] != claims['issuer']
            or binding is None or binding['status'] != 'active' or binding['user_id'] != user_id
            or user is None or user['status'] not in ('active', 'pending') or user['updated_at'] > now):
        deny()
    try:
        normalized = normalize_email(claims['email'], EmailPolicy(str(uuid5(NAMESPACE_URL, 'hivemind-import-v2')))).key[2]
    except IdentityValidationError:
        deny()
    others = [row for row in rows_with_email(tx.scan('users'), normalized) if row['user_id'] != user_id]
    # ADR-0038: a claim for the account's own address in another case is still
    # verified evidence, even when a case twin (live or deleted, written before
    # the rule) holds the folded key and the legacy key cannot be rewritten.
    same_address = same_email_key(user['email_normalized'], normalized)
    if others and not same_address:
        previous = tx.get('claude_verified_emails', (user_id,))
        if (previous is not None and previous['connection_id'] == connection_id
                and previous['subject'] == claims['subject'] and not same_email_key(previous['email_normalized'], normalized)):
            tx.delete('claude_verified_emails', (user_id,))
        return False
    evidence = dict(user_id=user_id, email_normalized=normalized, connection_id=connection_id, subject=claims['subject'])
    if tx.get('claude_verified_emails', (user_id,)) != evidence:
        tx.put('claude_verified_emails', evidence)
    if others:
        return False  # keep the legacy key; UNIQUE or the twin forbids the folded one
    if (user['email'], user['email_normalized']) == (claims['email'], normalized):
        return False
    _revoke_claude_access_on_email_change(tx, user, normalized, now)
    tx.put('users', dict(user) | {'email': claims['email'], 'email_normalized': normalized, 'updated_at': now})
    return True
