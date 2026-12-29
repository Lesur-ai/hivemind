"""Bounded, one-use delivery of a fresh human session to a terminal (#1678).

This map is temporary delivery state, never identity or permission authority.
Existing Browser/Human routers verify local and OIDC proofs and mint sessions.
Only the session created by this request is withheld from browser cookies.
"""
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import re
import secrets
import time

from hivemind_identity.strict_json import _decode_registry_document
from ..core.control_errors import ControlError
from .browser import COOKIE, CSRF, FLOW_COOKIE, PREFIX as BROWSER, response
from .browser_transport import cookie, header, origin

PREFIX = '/api/auth17/cli'
BROWSER_COOKIE = '__Host-hivemind_cli'
BROWSER_CSRF = '__Host-hivemind_cli_csrf'
TTL = 300
MAX_PENDING = 32
ID = r'[A-Za-z0-9_-]{32}'
PATTERN = re.compile(PREFIX + r'/(?:start|poll|open/'+ID+r'|request/'+ID+r'(?:/(?:confirm|login|local/(?:start|enroll|finish)))?)\Z')


def public_cli(scope):
    path = scope.get('path', '')
    return PATTERN.fullmatch(path) is not None and scope.get('raw_path', b'') == path.encode('ascii')


def digest(value):
    return hashlib.sha256(value.encode('ascii')).hexdigest()


def token(value):
    return type(value) is str and re.fullmatch(r'[A-Za-z0-9_-]{43}', value) is not None


def local_challenge(value):
    return type(value) is str and re.fullmatch(r'[0-9a-f-]{36}\.[A-Za-z0-9_-]{43}', value) is not None


def matches(value, expected):
    return token(value) and hmac.compare_digest(digest(value), expected)


@dataclass
class Pending:
    verifier_hash: str
    code: str
    expires: float
    origin: str
    browser_hash: str = ''
    csrf_hash: str = ''
    oidc_hash: str = ''
    local_hash: str = ''
    local_enrollment: bool = False
    approved: bool = False
    # Raw session material is delivery-only and never appears in diagnostics.
    delivery: dict | None = field(default=None, repr=False)
    authenticating: bool = False
    loopback_port: int = 0
    loopback_state: str = field(default="", repr=False)
    loopback_hash: str = field(default="", repr=False)


async def body(receive):
    data = bytearray()
    while True:
        message = await receive()
        if message['type'] != 'http.request':
            raise ControlError('control_input')
        data.extend(message.get('body', b''))
        if len(data) > 8192:
            raise ControlError('control_input')
        if not message.get('more_body', False):
            break
    value = _decode_registry_document(bytes(data))
    if type(value) is not dict:
        raise ControlError('control_input')
    return value


def without_session(scope):
    """Fresh login: never pass an existing session as confirmation authority."""
    headers = []
    for key, value in scope.get('headers', ()):
        if key == b'authorization':
            raise ControlError('control_input')
        if key == b'cookie':
            pairs = [pair.strip() for pair in value.decode('ascii').split(';')
                     if pair.strip().partition('=')[0] not in (COOKIE, CSRF)]
            value = '; '.join(pairs).encode('ascii')
        headers.append((key, value))
    return {**scope, 'headers': headers}


class CliLoginRouter:
    def __init__(self, app, *, clock=time.monotonic):
        self.app, self.clock, self.pending = app, clock, {}

    def prune(self):
        now = self.clock()
        self.pending = {key: item for key, item in self.pending.items() if item.expires > now}

    def browser_request(self, scope, identifier, expected):
        item = self.pending.get(identifier)
        if item is None or item.origin != expected or not matches(cookie(scope, BROWSER_COOKIE, required=False), item.browser_hash):
            raise ControlError('control_authority')
        if scope.get('method') != 'GET':
            csrf = (header(scope, b'x-hivemind-cli-csrf') or b'').decode('ascii')
            if not matches(csrf, item.csrf_hash):
                raise ControlError('control_authority')
        return item

    @staticmethod
    def session(runtime, item):
        if item.delivery is None:
            raise ControlError('control_authority')
        from types import SimpleNamespace
        from ..core.auth_browser import hashed
        from ..core.auth_policy import RuntimeRefusal, store_admit
        try:
            # Recheck the store at confirmation and exchange, never cached rights.
            def read(q):
                identity = store_admit(q, 'session', hashed(item.delivery['cookie']), runtime.clock())
                scoped = q if identity.tenant_id is None else q.scoped(identity.tenant_id)
                session = scoped.get('browser_sessions', (identity.credential_id,))
                if not hmac.compare_digest(session['csrf_hash'], hashed(item.delivery['csrf'])):
                    raise ControlError('control_authority')
                user = scoped.get('users', (identity.principal_id,))
                return SimpleNamespace(user_id=identity.principal_id, display_email=user['email'])
            return runtime.authority.read(None, read)
        except (RuntimeRefusal, KeyError, TypeError):
            raise ControlError('control_authority') from None

    async def __call__(self, scope, receive, send):
        from hivemind_authority.protocol import StoreError
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        path = scope.get('path', '')
        self.prune()
        # Frame the existing HTTP-only OIDC correlation cookie for CLI flows.
        # A late callback remains recognizably CLI after expiry/restart and can
        # never fall through into a normal browser login. Core still verifies
        # the original nonce; no retained flow/Root format is changed.
        from .human import public_callback
        framed_cookie = any(key == b'cookie' and FLOW_COOKIE.encode() + b'=cli.' in value for key, value in scope.get('headers', ()))
        if framed_cookie and public_callback(scope):
            try:
                framed = cookie(scope, FLOW_COOKIE, required=False)
                if framed and framed.startswith('cli.'):
                    match = re.fullmatch(r'cli\.('+ID+r')\.([A-Za-z0-9_-]{43})', framed)
                    if match is None:
                        raise ControlError('control_authority')
                    identifier, nonce = match.groups()
                    item = self.pending.get(identifier)
                    if (item is None or item.delivery is not None or item.authenticating
                            or item.origin.encode() != b'https://' + header(scope, b'host', required=True)
                            or not matches(cookie(scope, BROWSER_COOKIE, required=False), item.browser_hash)
                            or not matches(nonce, item.oidc_hash)):
                        raise ControlError('control_authority')
                    forwarded = {**scope, 'headers': [(key,
                        b'; '.join((FLOW_COOKIE.encode()+b'='+nonce.encode()) if pair.strip().startswith(FLOW_COOKIE.encode()+b'=')
                                   else pair.strip() for pair in value.split(b';')) if key == b'cookie' else value)
                        for key, value in scope.get('headers', ())]}
                    forwarded['_auth17_defer_post_response'] = True
                    return await self.delegate(forwarded, receive, send, identifier, item, callback=True)
            except (ControlError, UnicodeError):
                return await response(send, 403, {'error': 'cli_login_refused'})
            return await self.app(scope, receive, send)
        if path != PREFIX and not path.startswith(PREFIX+'/'):
            return await self.app(scope, receive, send)
        from ..core.auth_runtime import get_auth_runtime
        runtime = get_auth_runtime()
        if runtime is None or runtime.state != 'ready':
            return await response(send, 503, {'error': 'auth_runtime_state'})
        try:
            if not public_cli(scope) or scope.get('query_string'):
                raise ControlError('control_input')
            method = scope.get('method')
            get = '/open/' in path or re.fullmatch(PREFIX+'/request/'+ID, path) is not None
            if method != ('GET' if get else 'POST'):
                return await response(send, 405, {'error': 'cli_login_refused'})
            expected = origin(scope, required=not get)
            value = {}
            if not get:
                if header(scope, b'content-type', required=True) != b'application/json':
                    raise ControlError('control_input')
                value = await body(receive)
            if path == PREFIX+'/start':
                if (set(value) != {'verifier','loopback_port','loopback_state'} or not token(value['verifier'])
                        or type(value['loopback_port']) is not int or not 1024 <= value['loopback_port'] <= 65535
                        or not token(value['loopback_state'])):
                    raise ControlError('control_input')
                if len(self.pending) >= MAX_PENDING:
                    oldest = next((key for key,item in self.pending.items() if item.delivery is None and not item.authenticating and not item.local_hash),None)
                    if oldest is None:
                        # Password-only challenges are replaceable natively. Never
                        # evict a consumed first-use/recovery access or a delivery.
                        oldest = next((key for key,item in self.pending.items()
                            if item.delivery is None and not item.authenticating
                            and item.local_hash and not item.local_enrollment),None)
                    if oldest is None: return await response(send,429,{'error':'cli_login_busy'})
                    del self.pending[oldest]
                identifier = secrets.token_urlsafe(24)
                item = Pending(digest(value['verifier']), secrets.token_hex(3).upper(), self.clock()+TTL, expected)
                item.loopback_port, item.loopback_state = value['loopback_port'], value['loopback_state']
                self.pending[identifier] = item
                return await response(send, 200, dict(request_id=identifier, code=item.code,
                    verification_uri=expected+PREFIX+'/open/'+identifier, expires_in=TTL))
            if path == PREFIX+'/poll':
                if (not {'request_id','verifier'} <= set(value) <= {'request_id','verifier','loopback_proof'}
                        or type(value['request_id']) is not str):
                    raise ControlError('control_input')
                item = self.pending.get(value['request_id'])
                if item is None or item.origin != expected or not matches(value['verifier'], item.verifier_hash):
                    raise ControlError('control_authority')
                if not item.approved or 'loopback_proof' not in value:
                    return await response(send, 200, {'status': 'pending'})
                if not matches(value['loopback_proof'], item.loopback_hash):
                    raise ControlError('control_authority')
                self.session(runtime, item)
                # No await between consume and response: concurrent polls deliver once.
                del self.pending[value['request_id']]
                return await response(send, 200, dict(status='ok', **item.delivery))
            if '/open/' in path:
                identifier = path.rsplit('/', 1)[-1]
                item = self.pending.get(identifier)
                if item is None or item.origin != expected:
                    raise ControlError('control_authority')
                if item.browser_hash:
                    self.browser_request(scope, identifier, expected)
                    headers = []
                else:
                    proof, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
                    item.browser_hash, item.csrf_hash = digest(proof), digest(csrf)
                    headers = [(b'set-cookie', (BROWSER_COOKIE+'='+proof+'; Secure; HttpOnly; SameSite=Lax; Path=/; Max-Age=300').encode()),
                        (b'set-cookie', (BROWSER_CSRF+'='+csrf+'; Secure; SameSite=Strict; Path=/; Max-Age=300').encode())]
                return await response(send, 303, {}, [(b'location', ('/#/cli-login/'+identifier).encode()), *headers])
            identifier = path[len(PREFIX+'/request/'):].split('/')[0]
            item = self.browser_request(scope, identifier, expected)
            tail = path[len(PREFIX+'/request/'+identifier):]
            if tail == '':
                result = dict(status='approved' if item.approved else 'authenticated' if item.delivery else 'pending', code=item.code)
                if item.delivery:
                    session = self.session(runtime, item)
                    result['email'] = session.display_email
                return await response(send, 200, result)
            if tail == '/confirm':
                if value:
                    raise ControlError('control_input')
                self.session(runtime, item)
                if item.approved:
                    raise ControlError('control_authority')
                proof = secrets.token_urlsafe(32)
                item.loopback_hash, item.approved = digest(proof), True
                from urllib.parse import urlencode
                target = 'http://127.0.0.1:'+str(item.loopback_port)+'/callback?'+urlencode({'state':item.loopback_state,'proof':proof})
                return await response(send,200,{'status':'ok','loopback_url':target})
            if item.delivery is not None or item.authenticating:
                raise ControlError('control_authority')
            if tail == '/login':
                if set(value) != {'connection_id'}:
                    raise ControlError('control_input')
                target = BROWSER+'/login'
            else:
                target = BROWSER+tail
                # CLI login cannot be used for password/factor changes or operator admin.
                allowed = {'/local/start': {'email','password'}, '/local/enroll': {'access','password'}, '/local/finish': {'code'}}
                if tail not in allowed or set(value) != allowed[tail]:
                    raise ControlError('control_input')
            if tail == '/local/finish':
                from .local_credentials import PENDING as LOCAL_PENDING
                challenge = cookie(scope, LOCAL_PENDING, required=False)
                if not local_challenge(challenge) or not hmac.compare_digest(digest(challenge), item.local_hash):
                    raise ControlError('control_authority')
            forwarded = without_session(scope)
            forwarded.update(path=target, raw_path=target.encode('ascii'))
            forwarded['_auth17_defer_post_response'] = True
            encoded = json.dumps(value).encode()
            delivered = False
            async def replay():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {'type':'http.request', 'body':encoded, 'more_body':False}
                return await receive()
            return await self.delegate(forwarded, replay, send, identifier, item)
        except StoreError:
            return await response(send, 503, {'error': 'auth_runtime_state'})
        except (ControlError, ValueError, UnicodeError, TypeError, KeyError) as exc:
            status = 400 if isinstance(exc, ControlError) and str(exc) == 'control_input' else 403
            return await response(send, status, {'error': 'cli_login_refused'})

    async def delegate(self, scope, receive, send, identifier, item, *, callback=False):
        """Reuse exact existing handlers; intercept only fresh session delivery."""
        item.authenticating = True
        messages = []
        try:
            await self.app(scope, receive, _collector(messages))
            start = next(m for m in messages if m['type'] == 'http.response.start')
            headers = start.get('headers', [])
            found = {}
            for index, (key, value) in enumerate(headers):
                if key != b'set-cookie':
                    continue
                name, _, credential = value.decode('ascii').split(';',1)[0].partition('=')
                if name in (COOKIE, CSRF) and token(credential):
                    found['cookie' if name == COOKIE else 'csrf'] = credential
                from .local_credentials import PENDING as LOCAL_PENDING
                if name == LOCAL_PENDING and local_challenge(credential):
                    item.local_hash = digest(credential)
                    try:
                        result = json.loads(b''.join(m.get('body',b'') for m in messages if m['type'] == 'http.response.body'))
                    except (ValueError, UnicodeError):
                        result = {}
                    # Only the native password/TOTP stage is safely replaceable.
                    item.local_enrollment = not isinstance(result,dict) or result.get('stage') != 'totp'
                if name == FLOW_COOKIE and token(credential):
                    item.oidc_hash = digest(credential)
                    framed = 'cli.'+identifier+'.'+credential
                    headers[index] = (key, value.replace((FLOW_COOKIE+'='+credential).encode(), (FLOW_COOKIE+'='+framed).encode(), 1))
            # Only this verification's correlation/pending cookies may change.
            # Leave normal browser identity and any OAuth return state untouched.
            start['headers'] = [(k,v) for k,v in headers if k != b'set-cookie' or v.split(b'=',1)[0] in (FLOW_COOKIE.encode(), b'__Host-hivemind_local', b'__Host-hivemind_local_csrf')]
            if set(found) == {'cookie','csrf'} and 200 <= start['status'] < 400:
                item.delivery = found
                item.local_hash, item.local_enrollment = '', False
                # Never overwrite the browser's current human session, including on errors.
                if callback:
                    await response(send, 303, {}, [(b'location', ('/#/cli-login/'+identifier).encode()),
                        *[(k,v) for k,v in start['headers'] if k == b'set-cookie']])
                    post_response = scope.pop('_auth17_post_response', None)
                    if post_response is not None:
                        post_response()
                    return
            for message in messages:
                await send(message)
            post_response = scope.pop('_auth17_post_response', None)
            if post_response is not None:
                post_response()
        finally:
            item.authenticating = False


def _collector(messages):
    async def collect(message):
        messages.append(message)
    return collect
