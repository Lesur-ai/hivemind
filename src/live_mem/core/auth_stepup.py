"""Fresh authentication confirmations of one browser session (#1665).

Protected identity, access and Mesh actions need a recent proof through the
same method as the browser session (its OIDC connection, or its local password
and TOTP).

The confirmation is server-side process state keyed by the exact session id.
It is not a session, a cookie, a scope or a grant: it only lets a request the
session's current rights already permit pass one more gate. It is never
persisted, so a restart, a rotation (a new session id) or the end of the
session drops it and the next guarded action asks again. Its single serving
process owns the browser sessions too (``server.py`` runs one process).
"""

from dataclasses import dataclass
from datetime import timedelta

from hivemind_identity._directory_validation import utc
from .control_errors import ControlError

STAMP = '%Y-%m-%dT%H:%M:%S.%fZ'
# The stable public refusal: distinct from access_denied, and identical for
# every guarded action, so it reveals nothing about the target resource.
REQUIRED = 'step_up_required'
# Shared with the Portal so a route-agnostic refusal shows one prompt.
MESSAGE = 'Confirm your identity again to continue with this action.'


class StepUpRequired(ControlError):
    """A guarded action presented by a session without a current confirmation.

    It is an authority refusal in the closed control vocabulary, so any owner
    that does not know it still refuses; guarded surfaces answer ``REQUIRED``.
    """

    def __init__(self):
        super().__init__('control_authority')


@dataclass(frozen=True, slots=True)
class Confirmation:
    user_id: str
    method: str
    authenticated_at_utc: str
    until_utc: str


def method_of(session):
    return 'local' if hasattr(session, 'local_credential_id') else 'oidc'


class StepUps:
    """Bounded per-session confirmations; at most one per active session."""

    def __init__(self, seconds, capacity):
        self.seconds, self.capacity = seconds, capacity
        self.rows = {}
        self.reservations = set()

    def reserve(self, session, method, authenticated_at_utc, stamp):
        """Reserve bounded confirmation capacity before a durable proof commit."""
        if method != method_of(session):
            raise ControlError('control_authority')
        at = utc(authenticated_at_utc)
        until = min(at + timedelta(seconds=self.seconds), utc(session.expires_at_utc))
        if not at <= utc(stamp) + timedelta(seconds=30) or utc(stamp) >= until:
            raise ControlError('control_authority')
        self.collect(stamp)
        occupied = set(self.rows) | self.reservations
        if session.session_id in self.reservations:
            raise ControlError('control_conflict')
        if session.session_id not in occupied and len(occupied) >= self.capacity:
            raise ControlError('control_capacity')
        self.reservations.add(session.session_id)

    def release(self, session_id):
        self.reservations.discard(session_id)

    def record(self, session, method, authenticated_at_utc, stamp):
        """Confirm ``session`` from a proof authenticated at ``authenticated_at_utc``.

        The window runs from the proof's own authentication time, never from
        when the answer was processed, so a late callback or a renewal cannot
        stretch it; it never outlives the session. A proof that is already
        outside the window confirms nothing.
        """
        if method != method_of(session):
            raise ControlError('control_authority')
        at = utc(authenticated_at_utc)
        until = min(at + timedelta(seconds=self.seconds), utc(session.expires_at_utc))
        if not at <= utc(stamp) + timedelta(seconds=30) or utc(stamp) >= until:
            raise ControlError('control_authority')
        previous = self.rows.get(session.session_id)
        if previous is not None and utc(previous.until_utc) >= until:
            return previous  # A concurrent older proof never shortens a newer one.
        if session.session_id not in self.rows and session.session_id not in self.reservations and len(set(self.rows) | self.reservations) >= self.capacity:
            self.collect(stamp)
            if len(set(self.rows) | self.reservations) >= self.capacity:
                raise ControlError('control_capacity')
        row = Confirmation(session.user_id, method, at.strftime(STAMP), until.strftime(STAMP))
        self.rows[session.session_id] = row
        return row

    def current(self, session, stamp):
        """The confirmation still valid for this exact session, else ``None``."""
        row = self.rows.get(session.session_id)
        if row is None:
            return None
        if (row.user_id != session.user_id or row.method != method_of(session)
                or not utc(row.authenticated_at_utc) - timedelta(seconds=30) <= utc(stamp) < utc(row.until_utc)):
            self.rows.pop(session.session_id, None)
            return None
        return row

    def clear(self, session_id):
        self.rows.pop(session_id, None)

    def collect(self, stamp):
        for key, row in list(self.rows.items()):
            if utc(stamp) >= utc(row.until_utc):
                del self.rows[key]

    def view(self, session, stamp):
        """``GET /session`` projection: method, window and current deadline."""
        row = self.current(session, stamp)
        return dict(method=method_of(session), window_seconds=self.seconds,
                    confirmed_until_utc=None if row is None else row.until_utc)


def refusal():
    """The Portal API body of the refusal (HTTP 403)."""
    return {'status': 'error', 'code': REQUIRED, 'message': MESSAGE}


# Inventory of the guarded browser actions (#1665), by surface. Each is
# decided from the request shape alone, before any resource lookup.
#   POST /api/auth17/browser/access/{operations,actions}: these routes.
GUARDED_ROUTES = frozenset({
    'reductions',          # user/agent suspension or deletion, group deletion,
                           # association change, credential/session/grant/
                           # membership revocation, connection/client disable,
                           # project rebind, resource reassignment
    'approvals',           # operator approval of agent grants
    'memberships',         # operator agent-to-group membership
    'agents',              # operator agent creation and association
    'credentials',         # operator credential issuance for any agent
    'providers',           # OIDC provider installation and secrets
    'oauth-clients',       # static OAuth client registration (#2645)
    'oauth-dcr',           # hosted DCR profile of the session's tenant (#2655)
    'groups', 'projects', 'members', 'grants', 'deployment-grants',  # rights changes
    'operator-archive-rebuild',
    'space-settings',      # operator settings without a grant, incl. consent revocation (#2196)
    # A self-issued credential outlives the browser session that issued it,
    # and its revocation is destructive: the session alone is not enough.
    'self.credentials', 'self.rotations', 'self.revocations',
    'self.agents.delete',  # revokes the owned agent's credentials and grants
    'self.agents.space-grant',  # changes the reach of already issued credentials
    'space.access-grant',       # changes direct access to an ordinary space
})
#   POST /api/auth17/browser/local/accounts: every operator mode
#   (create, bind, reset, disable).
#   POST /api/admin/mesh/<mutation>: every confirmed Mesh mutation.


def require(runtime, session):
    """Refuse a guarded action unless ``session`` holds a current confirmation."""
    if runtime.step_ups.current(session, runtime.clock()) is None:
        raise StepUpRequired()


def require_identity(identity):
    """The Portal API form: ``identity`` is the admitted browser request identity.

    The middleware already authenticated the session for this request; this
    re-reads it by id from current authority, so a session that ended since then
    is refused like a missing confirmation would be.
    """
    from .auth_runtime import get_auth_runtime
    from .auth_policy import RuntimeRefusal, store_admit
    from hivemind_authority.protocol import StoreError

    runtime = get_auth_runtime()
    if runtime is None or getattr(runtime, 'step_ups', None) is None:
        raise StepUpRequired()
    try:
        if getattr(runtime, 'authority', None) is not None:
            from types import SimpleNamespace
            def read(q):
                scopes = [identity['tenant_id']] if 'tenant_id' in identity else [None, *(t['tenant_id'] for t in q.scan('tenants'))]
                for tenant in scopes:
                    scoped = q if tenant is None else q.scoped(tenant)
                    row = scoped.get('browser_sessions', (identity['session_id'],))
                    if row is None:
                        continue
                    admitted = store_admit(q, 'session', row['cookie_hash'], runtime.clock())
                    if (admitted.credential_id, admitted.principal_id, admitted.tenant_id) != (identity['session_id'], identity['user_id'], tenant):
                        raise StepUpRequired()
                    fields = dict(session_id=row['session_id'], user_id=row['user_id'], expires_at_utc=row['expires_at'])
                    if row['connection_id'] is None:
                        fields['local_credential_id'] = row['user_id']
                    return SimpleNamespace(**fields)
                raise StepUpRequired()
            session = runtime.authority.read(None, read)
        else:
            raise StepUpRequired()
    except (ControlError, KeyError, TypeError, RuntimeRefusal, StoreError):
        raise StepUpRequired() from None
    require(runtime, session)
