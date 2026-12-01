"""Small shared command surface for Click and the interactive shell.

The server owns request schemas and authorization. Request files also keep issued
credentials/provider configuration out of shell history; no local policy mirror.
"""
import json
from pathlib import Path


def arguments_file(filename):
    if filename is None:
        return {}
    with Path(filename).open() as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError('Request file must contain a JSON object.')
    return value


async def run(client, parts):
    command, *args = parts
    if command == 'tool' and 1 <= len(args) <= 2:
        return await client.call_tool(args[0], arguments_file(args[1] if len(args) == 2 else None))
    if command == 'personal':
        if not hasattr(client, 'native_action'):
            raise ValueError('Personal memory uses --user.')
        if args == ['ensure', '--confirm']:
            return await client.request('POST', '/api/auth17/browser/personal-space', {})
        if len(args) in (2, 3) and args[0] == 'read' and args[1] in ('short', 'mid'):
            return await client.request('POST', '/api/auth17/browser/personal-space/content',
                {'tier': args[1], **({'cursor': args[2]} if len(args) == 3 else {})})
        raise ValueError('Use personal ensure --confirm or personal read short|mid [CURSOR].')
    if command == 'access':
        if not hasattr(client, 'native_action'):
            raise ValueError('Access management uses your Portal account. Select --user.')
        if len(args) == 4 and args[0] == 'local' and args[1] in ('create','bind','reset','disable') and args[-1] == '--confirm':
            account = arguments_file(args[2])
            # Match the Portal's self-lockout UX guard; this never grants authority.
            # Native local.admin remains the sole permission/lifecycle owner.
            if args[1] in ('reset','disable'):
                identity = await client.request('GET', '/api/auth17/browser/session')
                if not identity.get('user_id') or account.get('user_id') == identity['user_id']:
                    raise ValueError('Use browser account security for your own local access; self-reset/disable is not offered.')
            return await client.request('POST', '/api/auth17/browser/local/accounts', {'mode': args[1], 'account': account})
        if len(args) == 4 and args[0] == 'retry' and args[-1] == '--confirm':
            return await client.retry_native(arguments_file(args[1]), arguments_file(args[2]))
        if args == ['inventory']:
            return await client.request('GET', '/api/auth17/browser/access')
        if len(args) == 4 and args[0] == 'action' and args[-1] == '--confirm':
            return await client.native_action(args[1], arguments_file(args[2]))
        raise ValueError('Use access inventory or access action ROUTE REQUEST.json --confirm.')
    raise ValueError('Use tool NAME [ARGUMENTS.json] or access inventory/action.')
