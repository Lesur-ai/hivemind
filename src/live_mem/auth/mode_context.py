"""Deployment context precondition for browser work, never an auth credential."""
import json
from urllib.parse import parse_qs

from ..core.local_mode import mode_fields


class ModeContextMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        fields = mode_fields()
        context = f"{fields['auth_mode']}:{fields['mode_epoch']}".encode('ascii')
        supplied = [v for k, v in scope.get('headers', ()) if k == b'x-hivemind-context']
        # Browser-native attachment downloads cannot set custom headers. Only
        # this GET route accepts the same non-secret precondition in its URL;
        # cookies and all ordinary resource checks still authorize the request.
        if scope.get('path') == '/api/backups/archive' and scope.get('method') == 'GET':
            try:
                query = parse_qs(scope.get('query_string', b'').decode('ascii'), strict_parsing=True)
                supplied += [v.encode('ascii') for v in query.get('context', [])]
            except (ValueError, UnicodeError):
                supplied = [b'invalid']

        async def contextual(message):
            if message['type'] == 'http.response.start':
                message = dict(message)
                headers = [(k, v) for k, v in message.get('headers', ())
                           if k.lower() not in (b'x-hivemind-mode', b'x-hivemind-epoch')]
                headers += [(b'x-hivemind-mode', fields['auth_mode'].encode('ascii')),
                            (b'x-hivemind-epoch', str(fields['mode_epoch']).encode('ascii'))]
                message['headers'] = headers
            await send(message)

        if supplied and supplied != [context]:
            body = json.dumps(dict(error='mode_changed', **fields)).encode()
            await contextual(dict(type='http.response.start', status=409, headers=[
                (b'content-type', b'application/json'), (b'cache-control', b'no-store')]))
            return await contextual(dict(type='http.response.body', body=body))
        return await self.app(scope, receive, contextual)
