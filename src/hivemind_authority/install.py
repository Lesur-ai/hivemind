"""Atomic first-owner bootstrap for a fresh authority store."""
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
from hashlib import sha256

from hivemind_identity.email import EmailPolicy, normalize_email
from hivemind_identity.values import IdentityValidationError

from .protocol import Audit, AuthorityStore, canonical_utc


class InstallError(ValueError):
    """Stable bootstrap refusal without credentials or backend details."""


def bootstrap(store: AuthorityStore, *, deployment_id: str, tenant_id: str, user_id: str,
              owner_email: str, now: str, audit: Audit, auth_mode: str = 'on',
              internal_secret: str | None = None, instance_id: str | None = None,
              local_setup: dict | None = None) -> None:
    try:
        for value in (deployment_id, tenant_id, user_id):
            if type(value) is not str or str(UUID(value)) != value or UUID(value).int == 0:
                raise ValueError
        if type(now) is not str or not canonical_utc(now) or auth_mode not in ('on', 'off'):
            raise ValueError
        if internal_secret is not None and (type(internal_secret) is not str or not internal_secret):
            raise ValueError
        if local_setup is not None and type(local_setup) is not dict:
            raise ValueError
        internal_hash = None if internal_secret is None else 'sha256:' + sha256(internal_secret.encode()).hexdigest()
        email = (normalize_email(owner_email, EmailPolicy(str(uuid5(NAMESPACE_URL, 'hivemind-import-v2')))).key[2]
                 if auth_mode == 'on' else None)
        if (type(audit) is not Audit or audit.action != 'install' or audit.actor_kind != 'system'
                or audit.target_kind != 'deployment' or audit.target_id != deployment_id):
            raise ValueError
    except (ValueError, TypeError, AttributeError, IdentityValidationError):
        raise InstallError('install_input') from None
    snapshot = store.snapshot()
    if snapshot.deployment_id != deployment_id or snapshot.store_version != 0:
        raise InstallError('install_target_not_empty')
    def command(tx):
        tx.set_instance_id(str(uuid4()) if instance_id is None else instance_id)
        tx.set_auth_mode(auth_mode)
        tx.put('tenants', dict(tenant_id=tenant_id, name='Default', status='active'))
        tx.set_default_tenant(tenant_id)
        if auth_mode == 'on':
            tx.put('users', dict(user_id=user_id, status='pending', origin='install', email=owner_email,
                                 email_normalized=email, created_at=now, updated_at=now))
            tx.scoped(tenant_id).put('tenant_members', dict(tenant_id=tenant_id, user_id=user_id, role='manager'))
            tx.put('operator_grants', dict(user_id=user_id, created_by=None, revoked_at=None))
            if local_setup is not None:
                if local_setup.get('user_id') != user_id or local_setup.get('operation') != 'setup':
                    raise InstallError('install_input')
                tx.put('local_challenges', local_setup)
        elif local_setup is not None:
            raise InstallError('install_input')
        if internal_hash is not None:
            agent = str(uuid5(UUID(deployment_id), 'internal-long-agent'))
            credential = str(uuid5(UUID(deployment_id), 'internal-long-credential'))
            scoped = tx.scoped(tenant_id)
            scoped.put('agents', dict(agent_id=agent, tenant_id=tenant_id, name='internal-long', revision=1,
                                      kind='system', status='active', owner_user_id=None))
            scoped.put('credentials', dict(credential_id=credential, tenant_id=tenant_id, kind='internal',
                                           principal_kind='agent', principal_id=agent, secret_hash=internal_hash,
                                           not_after=None, revoked_at=None))
            tx.put('agent_operator_grants', dict(agent_id=agent, origin='install', created_by=None, revoked_at=None))
    store.transact(None, 0, audit, command)
