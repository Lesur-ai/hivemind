"""Reserved internal READ rendez-vous; caller bearer never becomes an admin transport."""
from live_mem.auth.context import read_authority
from hivemind_authority.loader import offload_read
import json
import logging
from hivemind_identity.strict_json import _decode_registry_document
from hivemind_identity.values import IdentityValidationError
from ..core.auth_policy import RuntimeRefusal

PATH = '/_internal/auth17/check'
MAX_RESPONSE = 8 * 1024 * 1024
# #1280: a remote worker's commit-ticket protocol, behind the same internal transport.
TICKETS = '/_internal/auth17/tickets/'
TICKET_FIELDS = {
    'register': {'version', 'deployment_id', 'parent_request_id', 'agent_id', 'credential_id',
                 'association_revision', 'space_id', 'actions', 'worker'},
    'check': {'version', 'deployment_id', 'ticket_id', 'worker'},
    'report': {'version', 'deployment_id', 'ticket_id', 'worker', 'disposition', 'report_sha256', 'finished_at_utc'},
}
TICKET_FIELDS['personal-register'] = (TICKET_FIELDS['register'] - {'actions'}) | {'memory_id'}
TICKET_FIELDS['personal-read'] = TICKET_FIELDS['personal-register'] - {'parent_request_id', 'worker'}
# #1422: read-only proof of a converted legacy credential or the bootstrap key.
TICKET_FIELDS['legacy-read'] = {'version', 'deployment_id', 'mode', 'credential_id', 'token_hash', 'agent_id',
                                'association_revision', 'capability_id', 'space_id', 'memory_id'}
# #1592: read-only proof of one browser session's current right (R1-F2).
TICKET_FIELDS['session-read'] = {'version', 'deployment_id', 'session_id', 'user_id', 'binding_id',
                                 'space_id', 'memory_id'}
TICKET_FIELDS['session-authorize'] = TICKET_FIELDS['session-read'] | {'operation', 'level'}
TICKET_FIELDS['session-register'] = TICKET_FIELDS['session-authorize'] | {'parent_request_id', 'worker'}
TICKET_FIELDS['long-observer-authorize'] = {'version', 'deployment_id', 'proof'}
from ..core.store_space_backup import FIELDS as BACKUP_FIELDS
TICKET_FIELDS['backup-authorize'] = BACKUP_FIELDS | {'version', 'deployment_id'}
from ..core.store_space_restore import FIELDS as RESTORE_FIELDS
TICKET_FIELDS['backup-restore-authorize'] = RESTORE_FIELDS | {'version', 'deployment_id'}
from ..core.auth_capture import FIELDS as CAPTURE_FIELDS
TICKET_FIELDS['capture-authorize'] = CAPTURE_FIELDS | {'version', 'deployment_id'}
TICKET_FIELDS['capture-register'] = TICKET_FIELDS['capture-authorize'] | {'parent_request_id', 'worker'}
# #715: Graph echoes a publication binding it was given by Core's bridge.
PUBLICATION_ROUTES = ('register', 'check')
# #1777: the ticket routes an authority store serves; the others answer a fixed 503.
STORE_ROUTES = ('register', 'check', 'report', 'personal-read', 'session-read', 'session-authorize', 'session-register',
                'capture-authorize', 'capture-register', 'backup-authorize', 'backup-restore-authorize',
                'long-observer-authorize')


def ticket_fields(route, value):
    """The exact field set, with the optional publication binding on its routes."""
    fields = set(value)
    if route in PUBLICATION_ROUTES:
        fields.discard('publication')
    if route in ('check', 'report'):
        fields.discard('archive_memory_id')  # Bound by the stored ticket's worker digest.
    return fields == TICKET_FIELDS[route]


async def ticket_call(runtime, route, value, *, reader=None):
    """Current caller read/operation authority; these proofs submit no commit."""
    if route == 'personal-read':
        # Existing wire name: both common and personal managed reads use it.
        from ..core.authority_reads import managed_graph_read
        return await managed_graph_read(runtime, value, reader=reader)
    if route == 'long-observer-authorize':
        from ..core.authority_reads import authorize_long_observer
        return authorize_long_observer(runtime, value['proof'], reader=reader)
    if route == 'backup-authorize':
        from ..core.store_space_backup import authorize_export
        return await authorize_export(runtime, {key: value[key] for key in BACKUP_FIELDS})
    if route == 'backup-restore-authorize':
        from ..core.store_space_restore import authorize
        return await authorize(runtime, {key:value[key] for key in RESTORE_FIELDS})
    if route == 'capture-authorize':
        from ..core.auth_capture import authorize
        return await authorize(runtime, {k: value[k] for k in CAPTURE_FIELDS})
    if route == 'session-authorize':
        from .long_session import ARCHIVE_OPERATIONS, authorize, FIELDS, prove_archive_target
        caller = {k: value[k] for k in FIELDS}
        incarnation = (await prove_archive_target(runtime, caller, reader=reader)
                       if caller['operation'] in ARCHIVE_OPERATIONS else None)
        return authorize(runtime, caller, reader=reader, archive_incarnation=incarnation)
    if route != 'session-read':
        from ..core.control_errors import ControlError
        raise ControlError('control_state')
    result = await runtime.session_graph_read(value, reader=reader)
    # Keep route serialization stable while avoiding a second authority read.
    job_access = result.pop('_job_access', None)
    if job_access is None:
        from .long_session import info, ACTIONS
        actions = (await read_authority(runtime.browser_actions, info(value), value['space_id']))
        if 'read' not in actions:
            from ..core.control_errors import ControlError
            raise ControlError('control_authority')
        job_access = 'manage' if ACTIONS['manage'] <= actions else 'own'
    return dict(result, job_access=job_access)


def namespace(scope):
    return (scope.get('path', '').startswith('/_internal/auth17')
            or scope.get('raw_path', b'').lower().startswith(b'/_internal/auth17'))


async def respond(send, status, value):
    body = json.dumps(value, separators=(',', ':')).encode()
    if len(body) > MAX_RESPONSE:
        status, body = 503, b'{"error":"auth_runtime_capacity"}'
    await send({'type':'http.response.start', 'status':status,
                'headers':[(b'content-type',b'application/json'),(b'content-length',str(len(body)).encode())]})
    await send({'type':'http.response.body','body':body})


class GraphReadRouter:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or not namespace(scope):
            return await self.app(scope, receive, send)
        from hivemind_inference.selective_maintenance import REMOTE_PARENT, PARENT_HEADER, operation
        from hivemind_inference.maintenance import MaintenanceError, operation_id
        headers = [v for k, v in scope.get('headers', []) if k.lower() == PARENT_HEADER.lower().encode()]
        parent = None
        try:
            if headers:
                if len(headers) != 1 or not scope.get('auth17_transport_bearer'):
                    raise MaintenanceError('maintenance_binding')
                parent = headers[0].decode('ascii')
                operation_id(parent)
        except (MaintenanceError, UnicodeError):
            return await respond(send, 403, {'error': 'maintenance_binding'})
        inherited = REMOTE_PARENT.set(parent)
        path = scope.get('path')
        kind = ('read' if path in (PATH, TICKETS+'check', TICKETS+'personal-read', TICKETS+'legacy-read',
                                  TICKETS+'session-read', TICKETS+'session-authorize',
                                  TICKETS+'capture-authorize', TICKETS+'backup-authorize',
                                  TICKETS+'backup-restore-authorize', TICKETS+'long-observer-authorize') else 'mutation')
        try:
            async with operation('core', None, kind):
                return await self._dispatch(scope, receive, send)
        finally:
            REMOTE_PARENT.reset(inherited)

    async def _dispatch(self, scope, receive, send):
        if scope['type'] != 'http' or not namespace(scope):
            return await self.app(scope, receive, send)
        path = scope.get('path')
        route = path[len(TICKETS):] if type(path) is str and path.startswith(TICKETS) else None
        if (path != PATH and route not in TICKET_FIELDS) or scope.get('raw_path', path.encode()) != path.encode():
            return await respond(send,404,{'error':'auth_runtime_route'})
        if scope.get('method') != 'POST':
            return await respond(send,405,{'error':'auth_runtime_route'})
        from ..core.auth_runtime import get_auth_runtime
        runtime = get_auth_runtime()
        if runtime is None:
            return await respond(send,503,{'error':'auth_runtime_state'})
        try:
            body = bytearray()
            while True:
                message = await receive()
                if message['type'] != 'http.request':
                    raise ValueError
                body.extend(message.get('body', b''))
                if len(body) > 8192:
                    return await respond(send,413,{'error':'auth_runtime_input'})
                if not message.get('more_body', False):
                    break
            value = _decode_registry_document(bytes(body))
            if route is not None:
                if route not in STORE_ROUTES:
                    return await respond(send, 503, {'error': 'control_state'})
                reader = (await offload_read(getattr(runtime, 'authority', None), runtime.authority_reader))
                expected_deployment = reader.deployment()['deployment_id']
                if (type(value) is not dict or not ticket_fields(route, value) or type(value['version']) is not int
                        or value['version'] != 1 or value['deployment_id'] != expected_deployment):
                    raise ValueError
                from ..core.control_errors import ControlError
                try:
                    from ..core.authority_reads import bearer_admission
                    bearer_admission(runtime, scope['auth17_transport_bearer'], reader=reader)
                    if route not in ('personal-read', 'session-read', 'session-authorize', 'capture-authorize',
                                     'backup-authorize', 'backup-restore-authorize', 'long-observer-authorize'):
                        from ..core.long_tickets import call
                        return await respond(send, 200, await call(runtime, route, value))
                    return await respond(send, 200, await ticket_call(runtime, route, value, reader=reader))
                except ControlError as error:
                    logging.getLogger(__name__).warning('long_ticket_refused route=%s code=%s', route,
                        str(error) if str(error).startswith('control_') else 'control_state')
                    status = 400 if str(error) == 'control_input' else 403 if str(error) in (
                        'control_authority', 'control_epoch', 'control_ticket') else 503
                    return await respond(send, status, {'error': str(error)})
            keys = {'version','deployment_id','snapshot_sha256','caller_bearer'}
            if (type(value) is not dict or set(value) != keys or type(value['version']) is not int
                    or value['version'] != 1 or (value['caller_bearer'] is not None and (
                        type(value['caller_bearer']) is not str or not 1 <= len(value['caller_bearer'].encode()) <= 4096))):
                raise ValueError
            transport = scope['auth17_transport_bearer']
            result = await runtime.graph_read(transport,value['caller_bearer'],value['snapshot_sha256'],value['deployment_id'])
        except (ValueError, IdentityValidationError):
            return await respond(send,400,{'error':'auth_runtime_input'})
        except RuntimeRefusal:
            return await respond(send,403,{'error':'auth_runtime_authority'})
        return await respond(send,200,result)
