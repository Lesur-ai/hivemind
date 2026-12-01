"""Closed, stateless model-library transport for the installed Core service.

This route never accepts a memory namespace. Effective/private ontologies keep
using the ordinary native caller proof on MCP.
"""


async def endpoint(middleware, scope, receive, send):
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from .configuration import internal_authorized
    from .auth.native_reader import get_native_reader, BRIDGE_HEADER, LEGACY_HEADER, SESSION_HEADER
    from .auth.s3_token_validator import get_s3_token_validator
    from .core.ontology_validator import MAX_ONTOLOGY_BYTES
    from .core.ontology import is_automatic_ontology_name
    import json

    headers = scope.get('headers', [])
    credentials = [v for k, v in headers if k.lower() == b'authorization']
    try:
        if (scope['method'] != 'POST' or len(credentials) != 1
                or not credentials[0].startswith(b'Bearer ')
                or any(k.lower() in (BRIDGE_HEADER, LEGACY_HEADER, SESSION_HEADER) for k, v in headers)):
            raise PermissionError
        token = credentials[0][7:].decode('utf-8')
        async def authorized():
            return await internal_authorized(middleware._settings, token,
                reader=get_native_reader(), validator=get_s3_token_validator())
        try:
            if not await authorized():
                raise PermissionError
        except Exception:
            raise PermissionError from None
    except Exception:
        return await middleware._send_error(send, 403, 'ontology_library_refused')

    try:
        body = bytearray()
        async for chunk in Request(scope, receive).stream():
            body.extend(chunk)
            if len(body) > MAX_ONTOLOGY_BYTES + 65536:
                raise ValueError
        value = json.loads(body)
        if type(value) is not dict or set(value) != {'tool', 'arguments'} or type(value['arguments']) is not dict:
            raise ValueError
        tool, args = value['tool'], value['arguments']
        from . import server
        if tool == 'ontology_list' and not args:
            result = await server.ontology_list()
        elif tool == 'ontology_get' and set(args) == {'name'} and type(args['name']) is str:
            name = server._safe_ontology_name(args['name'])
            if is_automatic_ontology_name(name):
                raise ValueError
            result = await server.ontology_get(name=name)
        elif tool == 'ontology_validate' and set(args) == {'content_yaml'} and type(args['content_yaml']) is str:
            result = await server.ontology_validate(content_yaml=args['content_yaml'])
        else:
            raise ValueError
        if not await authorized():
            return await middleware._send_error(send, 403, 'ontology_library_refused')
        return await JSONResponse(result, headers={'Cache-Control': 'no-store'})(scope, receive, send)
    except Exception:
        return await middleware._send_error(send, 400, 'ontology_library_refused')
