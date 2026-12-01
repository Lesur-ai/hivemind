"""Secret-free durable job identity; rights are always revalidated at execution.

A job requested by an agent belongs to that agent, not to the credential that
carried the request (#2925): the stored credential names the authorization the
request was made under, and its own expiry or replacement does not stop the job.
"""
from hivemind_authority.loader import offload_read
from .auth_automation_values import AutomaticIdentity
from .auth_policy import RequestIdentity
from .auth_maintenance import MaintenanceIdentity
from .control_errors import ControlError, _JobAuthorizationEnded, _OAuthPolicyMissing
from .auth_session_ticket import SessionIdentity
from .store_effect_guard import admit_memory_effect
from hivemind_authority.protocol import canonical_utc


def _space(runtime, space):
    reader = runtime.authority_reader()
    matches = [(tenant['tenant_id'], reader.scoped(tenant['tenant_id']).get('spaces', (space,)))
               for tenant in reader.scan('tenants')]
    matches = [(tenant, row) for tenant, row in matches if row is not None]
    if len(matches) != 1:
        raise ControlError('control_authority')
    tenant, row = matches[0]
    if row['created_at'] is None or not canonical_utc(row['created_at']):
        raise ControlError('control_authority')
    return reader, tenant, row


async def capture_job_identity(runtime, identity, space, selected):
    if type(space) is not str or not space or type(selected) is not str:
        raise ControlError('control_input')
    (await offload_read(getattr(runtime, 'authority', None), admit_memory_effect, runtime, space, 'background'))
    await runtime.mid.authorize(identity, space, selected)
    _, tenant, row = (await offload_read(getattr(runtime, 'authority', None), _space, runtime, space))
    if type(identity) is RequestIdentity and identity.mode == 'managed':
        subject = dict(kind='agent', credential_id=identity.credential_id, agent_id=identity.agent_id,
                       association_revision=identity.association_revision)
    elif type(identity) is MaintenanceIdentity:
        subject = dict(kind='maintenance', user_id=identity.user_id, session_id=identity.session_id,
                       binding_id=identity.binding_id, level=identity.level, purpose=identity.purpose)
    elif type(identity) is SessionIdentity:
        subject = dict(kind='session', user_id=identity.user_id, session_id=identity.session_id,
                       binding_id=identity.binding_id, level=identity.level)
    elif type(identity) is AutomaticIdentity:
        subject = dict(kind='automatic', user_id=identity.user_id, authorization_id=identity.authorization_id,
                       space_id=identity.space_id, space_created_at=identity.space_created_at, purpose=identity.purpose)
    else:
        raise ControlError('control_authority')
    return dict(tenant_id=tenant, space_id=space, space_created_at=row['created_at'], selected=selected, subject=subject)


async def restore_job_identity(runtime, work, space, selected):
    try:
        if (type(work) is not dict or set(work) != {'tenant_id', 'space_id', 'space_created_at', 'selected', 'subject'}
                or work['space_id'] != space or work['selected'] != selected or type(work['subject']) is not dict):
            raise ValueError
        reader, tenant, row = (await offload_read(getattr(runtime, 'authority', None), _space, runtime, space))
        if work['tenant_id'] != tenant or work['space_created_at'] != row['created_at']:
            raise ValueError
        subject = work['subject']
        kind = subject.get('kind')
        if kind == 'agent' and set(subject) == {'kind', 'credential_id', 'agent_id', 'association_revision'}:
            credential = reader.scoped(tenant).get('credentials', (subject['credential_id'],))
            if credential is None:
                raise ValueError
            if credential['kind'] == 'oauth' and getattr(getattr(runtime, 'native', None), 'oauth', None) is None:
                # Without a policy every ``oauth`` credential is refused; name
                # that cause instead of the generic refusal (#2919).
                raise _OAuthPolicyMissing()
            identity = RequestIdentity('job', subject['credential_id'], credential['secret_hash'],
                                       subject['agent_id'], subject['association_revision'], None)
        elif kind == 'maintenance' and set(subject) == {'kind', 'user_id', 'session_id', 'binding_id', 'level', 'purpose'}:
            identity = MaintenanceIdentity(subject['user_id'], subject['session_id'], subject['binding_id'],
                                           subject['level'], subject['purpose'])
        elif kind == 'session' and set(subject) == {'kind', 'user_id', 'session_id', 'binding_id', 'level'}:
            identity = SessionIdentity(subject['user_id'], subject['session_id'], subject['binding_id'], subject['level'])
        elif kind == 'automatic' and set(subject) == {'kind', 'user_id', 'authorization_id', 'space_id', 'space_created_at', 'purpose'}:
            identity = AutomaticIdentity(subject['user_id'], subject['authorization_id'], subject['space_id'],
                                         subject['space_created_at'], subject['purpose'])
        else:
            raise ValueError
        (await offload_read(getattr(runtime, 'authority', None), admit_memory_effect, runtime, space, 'background'))
        if type(identity) is RequestIdentity:
            (await offload_read(getattr(runtime, 'authority', None), _admit_agent, runtime, identity))
        await runtime.mid.authorize(identity, space, selected)
        return identity
    except _OAuthPolicyMissing:
        raise _OAuthPolicyMissing() from None
    except _JobAuthorizationEnded as ended:
        raise _JobAuthorizationEnded(ended.cause) from None
    except Exception:
        raise ControlError('control_authority') from None


def _admit_agent(runtime, identity):
    """Name a revoked or expired authorization; every other refusal stays generic."""
    from .auth_policy import JobAuthorizationEnded, store_job_admit
    oauth = getattr(getattr(runtime, 'native', None), 'oauth', None)
    policy = None if oauth is None else oauth.policy
    try:
        store_job_admit(runtime.authority_reader(), identity, runtime.clock(),
                        issuer=None if policy is None else policy.issuer,
                        audience=None if policy is None else policy.resource)
    except JobAuthorizationEnded as ended:
        if ended.cause is None:
            raise ControlError('control_authority') from None
        raise _JobAuthorizationEnded(ended.cause) from None
