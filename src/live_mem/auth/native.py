"""Closed native control surface; no legacy cookie/query or caller-selected IDs."""
import asyncio
import json
from hivemind_identity.strict_json import _decode_registry_document
from hivemind_identity.values import canonical_uuid, IdentityValidationError
from hivemind_authority.protocol import StoreError
from ..core.control_errors import ControlError
from ..core.auth_policy import RuntimeRefusal

PREFIX = '/api/auth17/native'
# #1258: resource administration routes; every record ID is Core-allocated.
RESOURCE_ROUTES = ('groups', 'projects', 'members', 'grants', 'deployment-grants')


def reduction_retry(action):
    from hashlib import sha256
    from ..core.canonical_json import encode
    return sha256(encode(['reductions', action])).hexdigest(), '{"status":"committed"}'


def namespace(scope):
    return scope.get('path', '').startswith(PREFIX) or scope.get('raw_path', b'').lower().startswith(PREFIX.encode())


def bearer(scope):
    from .middleware import _peer_is_trusted_proxy
    headers = scope.get('headers', ())
    auth = [v for k, v in headers if k == b'authorization']
    forwarded = [v for k, v in headers if k == b'x-forwarded-proto']
    peer = scope.get('client')
    secure = (scope.get('scheme') == 'https' or (len(forwarded) == 1 and forwarded[0] == b'https'
        and _peer_is_trusted_proxy(peer[0] if peer else None)))
    if not secure or len(auth) != 1 or not auth[0].startswith(b'Bearer ') or scope.get('query_string'):
        raise RuntimeRefusal('auth_runtime_authority')
    token = auth[0][7:].decode('utf8')
    if not 1 <= len(token.encode()) <= 4096:
        raise RuntimeRefusal('auth_runtime_authority')
    return token


async def respond(send, status, value):
    body = json.dumps(value, separators=(',', ':')).encode()
    await send({'type':'http.response.start', 'status':status, 'headers':[
        (b'content-type', b'application/json'), (b'cache-control', b'no-store'),
        (b'content-length', str(len(body)).encode())]})
    await send({'type':'http.response.body', 'body':body})


async def attached_call(call, receive):
    """Observe ASGI disconnect; detach the waiter, never cancel owned native work."""
    async def disconnect():
        while (await receive())['type'] != 'http.disconnect':
            pass
    waiter, watcher = asyncio.create_task(call), asyncio.create_task(disconnect())
    try:
        await asyncio.wait((waiter, watcher), return_when=asyncio.FIRST_COMPLETED)
        if watcher.done():
            watcher.result()
            raise asyncio.CancelledError
        return waiter.result()
    finally:
        for task in (waiter, watcher):
            if not task.done():
                task.cancel()
        await asyncio.gather(waiter, watcher, return_exceptions=True)


class NativeRouter:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or not namespace(scope):
            return await self.app(scope, receive, send)
        from ..core.auth_runtime import get_auth_runtime
        runtime = get_auth_runtime()
        path = scope.get('path')
        if path in tuple(PREFIX+'/self/'+r for r in ('agents','credentials','rotations','revocations')):
            return await respond(send, 503, {'error':'auth_runtime_adapter'})
        routes = ('agents','credentials','rotations','approvals','reductions','memberships','recoveries','remote-recoveries','oauth-clients','user-lookups')
        if path not in tuple(PREFIX+'/'+r for r in routes + RESOURCE_ROUTES) or scope.get('raw_path', b'') != path.encode():
            return await respond(send, 404, {'error':'auth_runtime_route'})
        if scope.get('method') != 'POST':
            return await respond(send, 405, {'error':'auth_runtime_route'})
        if runtime is None or not runtime.native_route_ready:
            return await respond(send, 503, {'error':'auth_runtime_state'})
        try:
            token = bearer(scope)
            body = bytearray()
            while True:
                message = await receive()
                if message['type'] != 'http.request':
                    raise ValueError
                body.extend(message.get('body', b''))
                if len(body) > 65536:
                    return await respond(send, 413, {'error':'control_input'})
                if not message.get('more_body', False):
                    break
            raw = _decode_registry_document(bytes(body))
            if not path.endswith('/user-lookups'):
                # Every command carries its client-chosen parent; the retired
                # preparation envelope is refused, never ignored (#1731).
                if type(raw) is not dict or 'operation_envelope' in raw:
                    raise ValueError
                canonical_uuid(raw['parent_request_id'])
            if (path.endswith('/reductions')
                    and type(raw) is dict and type(raw.get('action')) is dict
                    and raw['action'].get('tag') in ('tenant_member_add', 'tenant_member_remove')):
                from ..core.auth_user import store_system_tenant_member, tenant_member_action
                if set(raw) != {'parent_request_id', 'action'}:
                    raise ValueError
                parent = canonical_uuid(raw['parent_request_id'])
                store_system_tenant_member(runtime.authority, token, runtime.clock(), parent,
                    **tenant_member_action(raw['action']), retry=reduction_retry(raw['action']))
                return await respond(send, 200, dict(status='committed', parent_request_id=parent))
            if (path.endswith('/reductions')
                    and type(raw) is dict and type(raw.get('action')) is dict and raw['action'].get('tag') == 'user_email_set'):
                from ..core.auth_email import store_system_email
                action = raw['action']
                if set(raw) != {'parent_request_id', 'action'} or set(action) != {'tag', 'user_id', 'email', 'expected_revision'}:
                    raise ValueError
                parent = canonical_uuid(raw['parent_request_id'])
                store_system_email(runtime.authority, token, runtime.clock(), parent, action['user_id'], action['email'],
                                   action['expected_revision'], retry=reduction_retry(action))
                return await respond(send, 200, dict(status='committed', parent_request_id=parent))
            if (path.endswith('/reductions')
                    and type(raw) is dict and type(raw.get('action')) is dict and raw['action'].get('tag') == 'group_delete'):
                from ..core.auth_native import store_system_delete_group
                action = raw['action']
                if set(raw) != {'parent_request_id', 'action'} or set(action) != {'tag', 'group_id'}:
                    raise ValueError
                parent = canonical_uuid(raw['parent_request_id'])
                store_system_delete_group(runtime.authority, token, runtime.clock(), parent, action['group_id'], retry=reduction_retry(action))
                return await respond(send, 200, dict(status='committed', parent_request_id=parent))
            if (path.endswith('/reductions')
                    and type(raw) is dict and type(raw.get('action')) is dict and raw['action'].get('tag') == 'connection_disable'):
                from ..core.auth_oidc_flows import store_system_disable_connection
                action = raw['action']
                if (set(raw) != {'parent_request_id', 'action'} or
                        set(action) != {'tag', 'connection_kind', 'connection_id'} or action['connection_kind'] != 'oidc'):
                    raise ValueError
                parent = canonical_uuid(raw['parent_request_id'])
                store_system_disable_connection(runtime.authority, token, runtime.clock(), parent, action['connection_id'], retry=reduction_retry(action))
                return await respond(send, 200, dict(status='committed', parent_request_id=parent))
            if (path.endswith('/reductions')
                    and type(raw) is dict and type(raw.get('action')) is dict and raw['action'].get('tag') == 'client_disable'):
                from ..core.auth_oauth import store_system_disable_client
                action = raw['action']
                if set(raw) != {'parent_request_id', 'action'} or set(action) != {'tag', 'client_id'}:
                    raise ValueError
                parent = canonical_uuid(raw['parent_request_id'])
                store_system_disable_client(runtime.authority, token, runtime.clock(), parent, action['client_id'], retry=reduction_retry(action))
                return await respond(send, 200, dict(status='committed', parent_request_id=parent))
            if (path.endswith('/reductions')
                    and type(raw) is dict and type(raw.get('action')) is dict and raw['action'].get('tag') == 'space_project_rebind'):
                from uuid import UUID, uuid5
                from ..core.auth_native import store_system_rebind
                action = raw['action']
                if (set(raw) != {'parent_request_id', 'action'} or
                        set(action) != {'tag', 'space_id', 'expected_binding_id', 'new_project_id'}):
                    raise ValueError
                parent = canonical_uuid(raw['parent_request_id'])
                binding = None if action['new_project_id'] is None else str(uuid5(UUID(parent), 'binding'))
                store_system_rebind(runtime.authority, token, runtime.clock(), parent, action['space_id'],
                                    action['expected_binding_id'], action['new_project_id'], binding, retry=reduction_retry(action))
                return await respond(send, 200, dict(status='committed', parent_request_id=parent))
            if (path.endswith('/reductions')
                    and type(raw) is dict and type(raw.get('action')) is dict and raw['action'].get('tag') == 'resource_reassign'):
                from ..core.auth_native import store_system_resource_reassign
                action = raw['action']
                if (set(raw) != {'parent_request_id', 'action'} or
                        set(action) != {'tag', 'resource_kind', 'resource_id', 'successor_grants'}):
                    raise ValueError
                parent = canonical_uuid(raw['parent_request_id'])
                store_system_resource_reassign(runtime.authority, token, runtime.clock(), parent, action['resource_kind'],
                    action['resource_id'], action['successor_grants'], retry=reduction_retry(action))
                return await respond(send, 200, dict(status='committed', parent_request_id=parent))
            if (path.endswith('/reductions')
                    and type(raw) is dict and type(raw.get('action')) is dict and raw['action'].get('tag') == 'association_change'):
                from ..core.auth_native import store_system_association_change
                action = raw['action']
                if (set(raw) != {'parent_request_id', 'action'} or
                        set(action) != {'tag', 'agent_id', 'expected_association_revision', 'new_kind', 'new_principal_id'}
                        or action['new_kind'] != 'user'):
                    raise ValueError
                parent = canonical_uuid(raw['parent_request_id'])
                store_system_association_change(runtime.authority, token, runtime.clock(), parent, action['agent_id'],
                    action['expected_association_revision'], action['new_principal_id'], retry=reduction_retry(action))
                return await respond(send, 200, dict(status='committed', parent_request_id=parent))
            if (path.endswith('/reductions')
                    and type(raw) is dict and type(raw.get('action')) is dict and raw['action'].get('tag') == 'principal_reduce'):
                from ..core.auth_user import store_system_suspend
                action = raw['action']
                if (set(raw) != {'parent_request_id', 'action'} or
                        set(action) != {'tag', 'principal_kind', 'principal_id', 'terminal_status'} or
                        action['terminal_status'] not in ('suspended', 'deleted')):
                    raise ValueError
                parent = canonical_uuid(raw['parent_request_id'])
                store_system_suspend(runtime.authority, token, runtime.clock(), parent,
                                     action['principal_kind'], action['principal_id'], terminal_status=action['terminal_status'], retry=reduction_retry(action))
                return await respond(send, 200, dict(status='committed', parent_request_id=parent))
            if (path.endswith('/reductions')
                    and type(raw) is dict and type(raw.get('action')) is dict
                    and raw['action'].get('tag') in ('membership_remove', 'grant_remove', 'record_revoke')):
                from ..core.auth_native import store_system_remove
                if set(raw) != {'parent_request_id', 'action'}:
                    raise ValueError
                parent, action = canonical_uuid(raw['parent_request_id']), raw['action']
                if action['tag'] == 'membership_remove' and set(action) == {'tag', 'membership_id'}:
                    kind, identifier = 'membership', action['membership_id']
                elif (action['tag'] == 'grant_remove' and set(action) == {'tag', 'grant_kind', 'grant_id'}
                      and action['grant_kind'] == 'resource'):
                    kind, identifier = 'grant', action['grant_id']
                elif (action['tag'] == 'grant_remove' and set(action) == {'tag', 'grant_kind', 'grant_id'}
                      and action['grant_kind'] == 'deployment'):
                    from ..core.auth_native import store_system_operator_grant
                    store_system_operator_grant(runtime.authority, token, runtime.clock(), parent,
                                                action['grant_id'], operation='remove', retry=reduction_retry(action))
                    return await respond(send, 200, dict(status='committed', parent_request_id=parent))
                elif (action['tag'] == 'record_revoke' and set(action) == {'tag', 'record_kind', 'record_id'}
                      and action['record_kind'] in ('session', 'credential', 'oauth_grant')):
                    kind, identifier = action['record_kind'], action['record_id']
                else:
                    raise ValueError
                store_system_remove(runtime.authority, token, runtime.clock(), parent, kind, identifier, retry=reduction_retry(action))
                return await respond(send, 200, dict(status='committed', parent_request_id=parent))
            if path.endswith('/deployment-grants'):
                from ..core.auth_native import store_system_operator_grant
                if type(raw) is not dict or set(raw) != {'parent_request_id', 'action'} or type(raw['action']) is not dict:
                    raise ValueError
                action = raw['action']
                if (set(action) != {'target_kind', 'target_id', 'purpose'} or action['target_kind'] != 'user'
                        or type(action['target_id']) is not str or type(action['purpose']) is not str or not action['purpose'].strip()):
                    raise ValueError
                parent = canonical_uuid(raw['parent_request_id'])
                from hashlib import sha256
                from ..core.canonical_json import encode
                retry = (sha256(encode(['deployment-grants', action])).hexdigest(), '{"status":"committed"}')
                grant_id = store_system_operator_grant(runtime.authority, token, runtime.clock(), parent,
                                                       action['target_id'], operation='create', retry=retry)
                return await respond(send, 200, dict(status='committed', parent_request_id=parent,
                    deployment_grant=dict(deployment_grant_id=grant_id, target_kind='user', target_id=action['target_id'],
                                          capability='deployment_operator', status='active')))
            if path.rsplit('/', 1)[-1] in ('agents', 'credentials', 'rotations'):
                from uuid import UUID, uuid5
                from hashlib import sha256
                from ..core.canonical_json import encode
                from ..core.auth_native import store_system_create_agent, store_system_credential
                if type(raw) is not dict:
                    raise ValueError
                parent = canonical_uuid(raw['parent_request_id'])
                route = path.rsplit('/', 1)[-1]
                if route == 'agents':
                    if set(raw) != {'parent_request_id', 'display_name', 'association_kind', 'associated_principal_id', 'delegations'}:
                        raise ValueError
                    result = store_system_create_agent(runtime.authority, token, runtime.clock(), parent,
                        str(uuid5(UUID(parent), 'agent')), raw['display_name'], raw['association_kind'],
                        raw['associated_principal_id'], raw['delegations'],
                        sha256(encode([route, {k: v for k, v in raw.items() if k != 'parent_request_id'}])).hexdigest())
                else:
                    rotate = route == 'rotations'
                    field = 'credential_id' if rotate else 'agent_id'
                    fields = set(raw) if rotate else set(raw) - {'description'}
                    if (fields != {'parent_request_id', field, 'resource_ceiling', 'capability_flags', 'expires_at_utc'}
                            or raw['resource_ceiling'] != [] or raw['capability_flags'] != []):
                        raise ValueError
                    result = store_system_credential(runtime.authority, token, runtime.clock(), parent,
                        str(uuid5(UUID(parent), 'credential')), raw[field], rotate=rotate, expires=raw['expires_at_utc'],
                        description=raw.get('description'),
                        request_digest=sha256(encode([route, {k: v for k, v in raw.items() if k != 'parent_request_id'}])).hexdigest())
                return await respond(send, 200, result)
            if path.rsplit('/', 1)[-1] in ('members', 'grants'):
                from uuid import UUID, uuid5
                from hashlib import sha256
                from ..core.canonical_json import encode
                from ..core.auth_native import store_system_member, store_system_grant
                if type(raw) is not dict or set(raw) != {'parent_request_id', 'action'} or type(raw['action']) is not dict:
                    raise ValueError
                parent, action = canonical_uuid(raw['parent_request_id']), raw['action']
                request_digest = sha256(encode([path.rsplit('/', 1)[-1], action])).hexdigest()
                if type(action.get('purpose')) is not str or not action['purpose'].strip():
                    raise ValueError
                if path.endswith('/members'):
                    if (set(action) != {'group_id', 'member_kind', 'member_id', 'expected_association_revision', 'purpose'}
                            or action['member_kind'] != 'user' or action['expected_association_revision'] is not None
                            or type(action['group_id']) is not str or type(action['member_id']) is not str):
                        raise ValueError
                    result = store_system_member(runtime.authority, token, runtime.clock(), parent,
                                                 action['group_id'], action['member_id'], request_digest)
                    return await respond(send, 200, dict(status='committed', parent_request_id=parent, membership=result))
                if set(action) != {'recipient_kind', 'recipient_id', 'resource', 'purpose'} or type(action['resource']) is not dict:
                    raise ValueError
                resource = action['resource']
                if set(resource) != {'resource_kind', 'resource_id', 'actions'} or type(resource['actions']) is not list:
                    raise ValueError
                level = {('read',): 'read', ('read', 'write'): 'write', ('manage', 'read', 'write'): 'manage'}.get(
                    tuple(sorted(resource['actions'])))
                if level is None:
                    raise ValueError
                identifier = store_system_grant(runtime.authority, token, runtime.clock(), parent,
                    str(uuid5(UUID(parent), 'grant')), action['recipient_kind'], action['recipient_id'],
                    resource['resource_kind'], resource['resource_id'], level, request_digest)
                return await respond(send, 200, dict(status='committed', parent_request_id=parent,
                    grant=dict(grant_id=identifier, recipient_kind=action['recipient_kind'], recipient_id=action['recipient_id'],
                               resource_kind=resource['resource_kind'], resource_id=resource['resource_id'],
                               actions=sorted(resource['actions']))))
            if path.rsplit('/', 1)[-1] in ('groups', 'projects'):
                from uuid import UUID, uuid5
                from ..core.auth_native import store_system_create_resource
                if type(raw) is not dict or set(raw) != {'parent_request_id', 'action'}:
                    raise ValueError
                action = raw['action']
                if (type(action) is not dict or set(action) != {'display_name', 'purpose'}
                        or type(action['purpose']) is not str or not action['purpose'].strip()):
                    raise ValueError
                parent = canonical_uuid(raw['parent_request_id'])
                kind = 'group' if path.endswith('/groups') else 'project'
                identifier = str(uuid5(UUID(parent), kind))
                from hashlib import sha256
                from ..core.canonical_json import encode
                request_digest = sha256(encode([path.rsplit('/', 1)[-1], action])).hexdigest()
                value = store_system_create_resource(runtime.authority, token, runtime.clock(), parent,
                                                     kind, identifier, action['display_name'], request_digest)
                return await respond(send, 200, dict(status='committed', parent_request_id=parent, **{kind: value}))
            if path.endswith('/oauth-clients'):
                if type(raw) is not dict or set(raw) != {'parent_request_id', 'client_kind', 'redirect_uris', 'scope'}:
                    raise ValueError
                if runtime.native.oauth is None:
                    return await respond(send, 503, {'error': 'auth_runtime_adapter'})
                from ..core.auth_oauth import store_register_client
                parent = canonical_uuid(raw['parent_request_id'])
                result = store_register_client(runtime.authority, token, runtime.clock(), parent,
                    runtime.native.oauth.policy, raw['client_kind'], raw['redirect_uris'], raw['scope'])
                return await respond(send, 200, result)
            # Routes without a store transaction stay unavailable; there is no other path.
            if not path.endswith('/user-lookups'):
                return await respond(send, 503, {'error': 'auth_runtime_adapter'})
            # #1608: read-only exact lookup; no parent request or write.
            if type(raw) is not dict or not {'email'} <= set(raw) <= {'email','trust_domain_id'}:
                raise ValueError
            from ..core.auth_user import store_lookup_user
            found = store_lookup_user(runtime.authority, token, runtime.clock(), raw['email'], raw.get('trust_domain_id'))
            return await respond(send, {'found':200,'not_found':404,'ambiguous':409}[found['status']],
                found if found['status'] == 'found' else dict(found, error='lookup_'+found['status']))
        except StoreError as error:
            status = 400 if str(error) == 'input' else 503
            return await respond(send, status, {'error': 'control_input' if status == 400 else 'auth_runtime_state'})
        except (ValueError, KeyError, TypeError, IdentityValidationError):
            return await respond(send, 400, {'error':'control_input'})
        except ControlError as error:
            status = 400 if str(error) == 'control_input' else 403 if str(error) in ('control_authority','control_epoch') else 503
            return await respond(send, status, {'error':str(error)})
        except RuntimeRefusal:
            return await respond(send, 403, {'error':'auth_runtime_authority'})
        except Exception:
            return await respond(send, 503, {'error':'auth_runtime_state'})
