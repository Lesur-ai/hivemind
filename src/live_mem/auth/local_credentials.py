"""Local proof routes; shared HTTPS, Origin, CSRF, session and operator owners."""
from hivemind_identity.strict_json import _decode_registry_document
from hivemind_authority.protocol import StoreError
from hivemind_identity.values import IdentityValidationError
from ..core.control_errors import ControlError
from ..core.auth_policy import RuntimeRefusal
from ..core.auth_oidc_secrets import SecretRefusal
from .browser_transport import header, cookie

PREFIX = '/api/auth17/browser/local/'
ROUTES = tuple(PREFIX + name for name in ('accounts', 'enroll', 'start', 'finish'))
PENDING = '__Host-hivemind_local'
PENDING_CSRF = '__Host-hivemind_local_csrf'


async def handle(runtime, scope, receive, send):
    from .browser import response, session_cookies, expired
    from .native import attached_call
    try:
        if scope.get('query_string') or header(scope, b'content-type', required=True) != b'application/json':
            raise ControlError('control_input')
        data = bytearray()
        while True:
            message = await receive()
            if message['type'] != 'http.request':
                raise ControlError('control_input')
            data.extend(message.get('body', b''))
            if len(data) > 8192:
                return await response(send, 413, {'error': 'local_auth_refused'})
            if not message.get('more_body', False):
                break
        value = _decode_registry_document(bytes(data))
        if type(value) is not dict:
            raise ControlError('control_input')
        human, route = runtime.native.human, scope['path'].rsplit('/', 1)[-1]
        if human is None:
            raise ControlError('control_state')
        from ..core.auth_local_store import StoreLocalCredentials
        if not hasattr(human, 'store_local'):
            human.store_local = StoreLocalCredentials(human)
        local = human.store_local
        async def store_session():
            import hmac
            from types import SimpleNamespace
            from ..core.auth_browser import hashed
            from ..core.auth_policy import store_admit
            from ..core.auth_oidc_flows import _store_call
            from .browser import COOKIE
            secret = cookie(scope, COOKIE)
            csrf = header(scope, b'x-hivemind-csrf', required=True).decode('ascii')
            def read(q):
                identity = store_admit(q, 'session', hashed(secret), runtime.clock())
                row = q.resolve('session', hashed(secret))
                if not hmac.compare_digest(row['csrf_hash'], hashed(csrf)):
                    raise ControlError('control_authority')
                values = dict(session_id=identity.credential_id, user_id=identity.principal_id, expires_at_utc=row['expires_at'])
                if row['auth_profile'] == 'local': values['local_credential_id'] = identity.principal_id
                return SimpleNamespace(**values)
            session = await _store_call(runtime.authority, runtime.authority.read, None, read)
            return secret, csrf, session
        if route == 'accounts':
            if not runtime.native_route_ready or set(value) != {'mode', 'account'}:
                raise ControlError('control_input')
            # #2761: no bearer, whatever its grant, reaches an operator mode. Bootstrap is
            # the offline `local setup`; online, only a browser operator session can act.
            if header(scope, b'authorization') is not None:
                raise ControlError('control_authority')
            identity, csrf, session = await store_session()
            # #1665: every operator mode needs this session's step-up.
            from ..core.auth_stepup import require, StepUpRequired
            try:
                require(runtime, session)
            except StepUpRequired as error:
                from ..core.auth_native import _store_audit_refusal
                from ..core.auth_oidc_flows import _store_call
                account, mode = value['account'], value['mode']
                required = {'email'} if mode == 'create' else {'email', 'user_id'} if mode == 'bind' else {'user_id'}
                if mode in ('create', 'bind', 'reset', 'disable') and type(account) is dict and set(account) == required:
                    from ..core.auth_email import normalized_email
                    from hivemind_identity.values import canonical_uuid
                    target = account.get('user_id', 'new')
                    try:
                        if 'user_id' in account: canonical_uuid(target)
                        if 'email' in account: normalized_email(account['email'])
                        valid = True
                    except (ValueError, IdentityValidationError):
                        valid = False
                    if valid:
                        await _store_call(runtime.authority, _store_audit_refusal, runtime.authority, runtime.clock(),
                            'user', session.user_id, 'session', session.session_id, 'local_' + mode, 'user', target, error)
                raise
            call = local.admin(identity, csrf, value['mode'], value['account'])
            from ..core.auth_oidc_flows import store_flow_owned
            call = store_flow_owned(human, call)
            result = await attached_call(call, receive)
            return await response(send, 200, result)
        if route == 'enroll':
            if set(value) != {'access', 'password'}:
                raise ControlError('control_input')
            call = local.enroll(value['access'], value['password'])
        elif route == 'start':
            if not {'email', 'password'} <= set(value) <= {'email', 'password', 'operation', 'new_password'}:
                raise ControlError('control_input')
            operation = value.get('operation', 'signin')
            secret = None
            if operation != 'signin':
                secret, _, _ = await store_session()
            call = local.start(value['email'], value['password'], operation=operation, cookie=secret,
                               new_password=value.get('new_password'))
        else:
            if set(value) != {'code'}:
                raise ControlError('control_input')
            call = local.finish(cookie(scope, PENDING), header(scope, b'x-hivemind-csrf', required=True).decode('ascii'), value['code'])
        from ..core.auth_oidc_flows import store_flow_owned
        call = store_flow_owned(human, call)
        result = await attached_call(call, receive)
        if result.get('step_up') == 'confirmed':
            # #1665: the held session is confirmed; its cookies are unchanged.
            return await response(send, 200, dict(status='ok', step_up=dict(
                confirmed_until_utc=result['confirmed_until_utc'])), expired((PENDING, PENDING_CSRF)))
        if 'cookie' in result:
            headers = session_cookies(result) + expired((PENDING, PENDING_CSRF))
            await response(send, 200, dict(status='ok', **({'recovery_codes': result['recovery_codes']}
                                 if 'recovery_codes' in result else {})), headers)
            from ..core.auth_oidc_flows import store_schedule_personal
            if scope.get('_auth17_defer_post_response'):
                scope['_auth17_post_response'] = lambda: store_schedule_personal(human, result)
            else:
                store_schedule_personal(human, result)
            return
        headers = [(b'set-cookie', (name + '=' + result[key]
                    + '; Secure; SameSite=Strict; Path=/; Max-Age=300' + suffix).encode())
                   for name, key, suffix in ((PENDING, 'challenge', '; HttpOnly'), (PENDING_CSRF, 'csrf', ''))]
        return await response(send, 200, dict(stage='enroll' if 'seed' in result else 'totp',
                              **{k: result[k] for k in ('seed', 'uri') if k in result}), headers)
    except (ControlError, RuntimeRefusal, SecretRefusal, StoreError, IdentityValidationError, ValueError,
            UnicodeError, TypeError, KeyError) as error:
        from ..core.auth_stepup import StepUpRequired, REQUIRED
        if isinstance(error, StepUpRequired):
            return await response(send, 403, {'error': REQUIRED})
        from ..core.auth_local_store import LocalChallengeCapacity
        from ..core.auth_oidc_flows import TenantMembershipRequired
        if isinstance(error, TenantMembershipRequired):
            return await response(send, 403, {'error': 'tenant_membership_required'})
        if isinstance(error, LocalChallengeCapacity):
            return await response(send, 429, {'error': 'local_challenge_capacity'})
        if isinstance(error, ControlError) and str(error) == 'control_conflict':
            return await response(send, 409, {'error': 'local_identifier_conflict'})
        unavailable = isinstance(error, (SecretRefusal, StoreError)) or isinstance(error, ControlError) and str(error) in (
            'control_state', 'control_recovery_required')
        return await response(send, 503 if unavailable else 403, {'error': 'local_auth_unavailable' if unavailable else 'local_auth_refused'})
