"""Core's machine-only socket for Graph's local profile (LS3 #1433, #1777).

With ``STORAGE_BACKEND=sqlite`` Graph asks Core's authority-store ``check`` on
a second, machine-only socket: never on the published listener and never
through the ``off`` ingress. The former Root registry observation is gone with
the ledger engine (#1731); its route answers a fixed refusal and reads nothing.
"""
import json

PATH = '/_internal/local/v1/observation'
SCOPES = ('mode', 'authority')
MAX_REQUEST_BYTES = 256
MAX_OBSERVATIONS = 16


class ObservationRefused(Exception):
    """Fixed refusal; ``status`` and ``code`` never carry a supplied value."""

    def __init__(self, status, code):
        super().__init__(code)
        self.status, self.code = status, code


class InternalListenerRouter:
    """Dispatch on the accepting socket, never on a header or a peer address.

    ``scope['server']`` is the local address uvicorn reads from the accepted
    socket. Only requests accepted on the internal port reach the machine app;
    the public stack, which has no observation route, receives everything else.
    """

    def __init__(self, app, internal_app, internal_port):
        self.app, self.internal_app, self.internal_port = app, internal_app, internal_port

    async def __call__(self, scope, receive, send):
        server = scope.get('server') if scope['type'] in ('http', 'websocket') else None
        if server is not None and len(server) == 2 and server[1] == self.internal_port:
            return await self.internal_app(scope, receive, send)
        return await self.app(scope, receive, send)


async def _respond(send, status, value):
    body = json.dumps(value, separators=(',', ':')).encode()
    await send({'type': 'http.response.start', 'status': status, 'headers': [
        (b'content-type', b'application/json'), (b'cache-control', b'no-store'),
        (b'content-length', str(len(body)).encode())]})
    await send({'type': 'http.response.body', 'body': body})


class MachineObservationApp:
    """The only application reachable on the machine-only socket."""

    def __init__(self):
        self._active = 0

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'websocket':
            return await send({'type': 'websocket.close', 'code': 1008})
        if scope['type'] != 'http':
            return None
        from .graph_read import PATH as CHECK_PATH
        if scope.get('path') == CHECK_PATH and _store_runtime():
            # #1777: an authority store has no Root to observe. Graph's local profile asks the
            # store ``check`` here, in both modes, behind the same internal-bearer admission.
            from .graph_read import GraphReadRouter
            from .middleware import AuthMiddleware
            return await AuthMiddleware(GraphReadRouter(_not_found))(scope, receive, send)
        if scope.get('path') in BACKUP_TICKETS and _store_runtime() and _local_off():
            # #2914: the ``off`` ingress never serves /_internal/auth17, so Graph's two
            # complete-archive proofs come here, behind the same machine-bearer admission.
            return await _backup_ticket(scope, receive, send)
        try:
            if scope.get('path') != PATH or scope.get('raw_path', PATH.encode()) != PATH.encode():
                raise ObservationRefused(404, 'not_found')
            if scope.get('method') != 'POST':
                raise ObservationRefused(405, 'method_not_allowed')
            headers = scope.get('headers') or ()
            types = [v for k, v in headers if k == b'content-type']
            if len(types) != 1 or types[0].split(b';', 1)[0].strip().lower() != b'application/json':
                raise ObservationRefused(415, 'observation_input')
            authorization = [v for k, v in headers if k == b'authorization']
            if len(authorization) != 1 or not authorization[0].startswith(b'Bearer '):
                raise ObservationRefused(401, 'observation_authority')
            try:
                bearer = authorization[0][7:].decode('ascii')
            except UnicodeDecodeError:
                raise ObservationRefused(401, 'observation_authority') from None
            scope_name = _request_scope(await _body(receive))
            if self._active >= MAX_OBSERVATIONS:
                raise ObservationRefused(503, 'observation_capacity')
            self._active += 1
            try:
                from hivemind_inference.selective_maintenance import operation
                async with operation('core', None, 'read'):
                    result = await observe(scope_name, bearer)
            finally:
                self._active -= 1
        except ObservationRefused as refused:
            _audit(refused.status, refused.code)
            return await _respond(send, refused.status, {'error': refused.code})
        return await _respond(send, 200, result)


BACKUP_TICKETS = frozenset({'/_internal/auth17/tickets/backup-authorize',
                            '/_internal/auth17/tickets/backup-restore-authorize'})


def _local_off():
    from ..core.local_mode import current_mode_state
    state = current_mode_state()
    return state is not None and state.store_bound and state.mode == 'off'


async def _backup_ticket(scope, receive, send):
    """Admit Core's machine bearer exactly like ``check``, then the closed ticket router."""
    from .context import current_token_info
    from .graph_read import GraphReadRouter
    from ..core.auth_runtime import get_auth_runtime
    from ..core.authority_reads import bearer_admission
    runtime = get_auth_runtime()
    header = [v for k, v in scope.get('headers', ()) if k == b'authorization']
    try:
        if runtime is None or len(header) != 1 or not header[0].startswith(b'Bearer '):
            raise ValueError
        token = header[0][7:].decode('utf8')
        bearer_admission(runtime, token)
    except (ValueError, RuntimeError, UnicodeError):
        _audit(401, 'auth_runtime_authority')
        return await _respond(send, 401, {'error': 'auth_runtime_authority'})
    tok = current_token_info.set({'type': 'auth17-internal', 'client_name': 'internal-long', 'permissions': []})
    try:
        return await GraphReadRouter(_not_found)(dict(scope, auth17_transport_bearer=token), receive, send)
    finally:
        current_token_info.reset(tok)


def _store_runtime():
    from ..core.auth_runtime import get_auth_runtime
    runtime = get_auth_runtime()
    return runtime is not None and getattr(runtime, '_store_only', False)


async def _not_found(scope, receive, send):
    await _respond(send, 404, {'error': 'not_found'})


async def _body(receive):
    body = bytearray()
    while True:
        message = await receive()
        if message['type'] != 'http.request':
            raise ObservationRefused(400, 'observation_input')
        body.extend(message.get('body', b''))
        if len(body) > MAX_REQUEST_BYTES:
            raise ObservationRefused(413, 'observation_input')
        if not message.get('more_body', False):
            return bytes(body)


def _request_scope(raw):
    try:
        value = json.loads(raw.decode('ascii'))
    except (UnicodeDecodeError, ValueError):
        raise ObservationRefused(400, 'observation_input') from None
    if (type(value) is not dict or set(value) != {'version', 'scope'} or type(value['version']) is not int
            or value['version'] != 1 or value['scope'] not in SCOPES):
        raise ObservationRefused(400, 'observation_input')
    return value['scope']


async def observe(scope_name, bearer):
    """The authority store has no Root or mode record to disclose (#1777, #1731).

    Graph's local profile asks the store ``check`` on this socket instead; the
    former registry observation is refused without reading storage.
    """
    if type(bearer) is not str or not 1 <= len(bearer.encode()) <= 4096:
        raise ObservationRefused(401, 'observation_authority')
    if _store_runtime():
        raise ObservationRefused(404, 'not_found')
    raise ObservationRefused(503, 'observation_unavailable')


def _audit(status, code):
    import logging
    from ..middleware import current_request_id
    logging.getLogger('live_mem.audit').info(json.dumps({
        'event': 'machine_observation_refused', 'request_id': current_request_id.get(),
        'status': status, 'reason': code}, separators=(',', ':')))
