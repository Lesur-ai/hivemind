"""Human CLI credentials and HTTP transport, separate from the MCP agent client.

The server remains the authority for identity, expiry, grants and native operations.
No saved session is ever substituted for a script's MCP key (or conversely).
"""

import copy
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import uuid
from urllib.parse import urlsplit

import click
import httpx2


class SessionUnavailable(ValueError):
    """A safe public refusal; never include credential or transport details."""


def origin_url(value):
    try:
        parts = urlsplit(value)
        if (parts.scheme != 'https' or not parts.hostname or parts.username is not None
                or parts.password is not None or parts.path not in ('', '/')
                or parts.query or parts.fragment or any(ord(c) <= 32 or c == '\\' for c in value)):
            raise ValueError
        host = parts.hostname.encode('idna').decode('ascii').lower()
        if ':' in host:
            host = '[' + host + ']'
        return 'https://' + host + (f':{parts.port}' if parts.port not in (None, 443) else '')
    except (ValueError, UnicodeError):
        raise SessionUnavailable('User login requires an HTTPS server origin, without credentials or a path.') from None


def _credential(value):
    return type(value) is str and re.fullmatch(r'[A-Za-z0-9_-]{43}', value) is not None


class SessionStore:
    """One private, atomic credential file per HTTPS origin (POSIX permissions)."""

    def __init__(self, directory=None):
        self.directory = Path(directory) if directory is not None else Path(click.get_app_dir('hivemind')) / 'cli-sessions'

    def _open_directory(self, create=False):
        if os.name != 'posix':
            raise SessionUnavailable('Private user-session storage requires POSIX file permissions. MCP keys remain available.')
        if create:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return None
        except OSError:
            raise SessionUnavailable('Session directory must be private and must not be a symbolic link.') from None
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            os.close(fd)
            raise SessionUnavailable('Session directory must belong to you and have mode 0700.')
        return fd

    @staticmethod
    def _name(origin):
        return hashlib.sha256(origin.encode()).hexdigest() + '.json'

    @staticmethod
    def _read(fd, name, *, decode=True):
        try:
            handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            return None
        except OSError:
            raise SessionUnavailable('Session file cannot be read safely.') from None
        with os.fdopen(handle, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                raise SessionUnavailable('Session file must be private, regular and owned by you (0600).')
            raw = stream.read(4097)
            if not decode:
                return raw
            try:
                return json.loads(raw)
            except (ValueError, UnicodeError):
                raise SessionUnavailable('Stored session is invalid. Sign in again.') from None

    def load(self, base_url):
        origin = origin_url(base_url)
        fd = self._open_directory()
        if fd is None:
            return None
        try:
            value = self._read(fd, self._name(origin))
        finally:
            os.close(fd)
        if value is not None and (type(value) is not dict or set(value) != {'origin', 'cookie', 'csrf'}
                or value['origin'] != origin or not _credential(value['cookie']) or not _credential(value['csrf'])):
            raise SessionUnavailable('Stored session is invalid or belongs to another server. Sign in again.')
        return value

    def save(self, base_url, cookie, csrf):
        origin = origin_url(base_url)
        if not _credential(cookie) or not _credential(csrf):
            raise SessionUnavailable('Server did not return a valid user session.')
        fd = self._open_directory(create=True)
        name = self._name(origin)
        temporary = '.' + secrets.token_hex(16)
        try:
            self._read(fd, name, decode=False)  # Refuse an unsafe existing target, including symlinks.
            handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(handle, 'w') as stream:
                json.dump(dict(origin=origin, cookie=cookie, csrf=csrf), stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
        except OSError:
            raise SessionUnavailable('Could not save the private user session.') from None
        finally:
            try:
                os.unlink(temporary, dir_fd=fd)
            except FileNotFoundError:
                pass
            os.close(fd)

    def clear(self, base_url):
        origin = origin_url(base_url)
        fd = self._open_directory()
        if fd is not None:
            try:
                # Explicit logout can remove a malformed owned file, but never follow a link.
                self._read(fd, self._name(origin), decode=False)
                try:
                    os.unlink(self._name(origin), dir_fd=fd)
                    os.fsync(fd)
                except FileNotFoundError:
                    pass
            finally:
                os.close(fd)


class UserSessionClient:
    def __init__(self, base_url, *, store=None, timeout=300.0, transport=None):
        self.base_url = origin_url(base_url)
        self.store = store or SessionStore()
        self.timeout = timeout
        self.transport = transport

    def _http(self):
        value = self.store.load(self.base_url)
        if value is None:
            raise SessionUnavailable('No user session for this server. Run login first.')
        return httpx2.AsyncClient(base_url=self.base_url, timeout=self.timeout,
            transport=self.transport, follow_redirects=False, headers={
                'Origin': self.base_url, 'X-Hivemind-CSRF': value['csrf'],
                'Cookie': '__Host-hivemind_session=' + value['cookie'],
            })

    async def request(self, method, path, body=None):
        try:
            async with self._http() as http:
                response = await http.request(method, path, json=body)
            try:
                result = response.json()
            except ValueError:
                result = None
            if not 200 <= response.status_code < 300:
                # Keep native refusal codes/references, including step-up, without
                # turning them into an expired-session claim or an agent fallback.
                if isinstance(result, dict):
                    return {**result, 'server_status':result.get('status'), 'status':'error', 'http_status':response.status_code}
                return {'status': 'error', 'message': f'Server refused the request (HTTP {response.status_code}).'}
            if not isinstance(result, dict):
                raise ValueError
            return result
        except SessionUnavailable as exc:
            return {'status': 'error', 'message': str(exc), 'local_error': True}
        except (httpx2.TransportError, ValueError):
            return {'status': 'unknown', 'message': 'No confirmed server result. Check the operation before retrying.'}

    async def session_ended(self):
        # The browser adapter maps some transient failures to 403. The Portal
        # read route distinguishes an ended cookie without requiring its CSRF.
        result = await self.request('GET', '/api/spaces')
        return result.get('http_status') == 401 and result.get('error') == 'browser_session_required'

    async def call_tool(self, tool_name, arguments, on_progress=None):
        return await self.request('POST', '/api/tool', {'tool': tool_name, 'arguments': arguments})

    async def native_action(self, route, request):
        # The client chooses the request ID; a retry reuses it and the server
        # answers it from its command receipts.
        body = {'route': route, 'request': copy.deepcopy(request), 'parent_request_id': str(uuid.uuid4())}
        result = await self.request('POST', '/api/auth17/browser/access/actions', body)
        return self._native_result(result, body)

    @staticmethod
    def _request_digest(route, request):
        return hashlib.sha256(json.dumps({'route':route,'request':request},sort_keys=True,separators=(',',':')).encode()).hexdigest()

    def _native_result(self, result, body):
        if result.get('local_error'):
            return result  # Nothing was sent; keep the actionable local refusal.
        if result.get('http_status') in (400,403):
            return result  # The native owner explicitly refused before admission.
        if result.get('http_status') or result.get('status') not in ('committed','completed','no-child'):
            result = {**result, 'server_status':result.get('server_status',result.get('status')), 'status':'unknown',
                'message':'Action not confirmed. Inspect it or retry the same prepared request; do not prepare another action.',
                'parent_request_id':body['parent_request_id'],
                'retry':{'origin':self.base_url,'route':body['route'],
                    'request_sha256':self._request_digest(body['route'],body['request'])}}
        return result

    async def retry_native(self, request, receipt):
        metadata = receipt.get('retry',{})
        if (type(metadata) is not dict or metadata.get('origin') != self.base_url
                or type(metadata.get('route')) is not str
                or metadata.get('request_sha256') != self._request_digest(metadata['route'],request)
                or type(receipt.get('parent_request_id')) is not str or not receipt['parent_request_id']):
            raise SessionUnavailable('Retry receipt must match this server and the original request file.')
        body = {'route':metadata['route'],'request':copy.deepcopy(request),'parent_request_id':receipt['parent_request_id']}
        return self._native_result(await self.request('POST','/api/auth17/browser/access/actions',body),body)



async def browser_login(base_url, on_started, *, store=None, transport=None):
    """A fresh browser login, bound to this terminal's own loopback listener."""
    import asyncio
    import time
    from .loopback import LoopbackReceiver

    origin = origin_url(base_url)
    store = store or SessionStore()
    existing = store.load(origin)
    if existing:
        client = UserSessionClient(origin,store=store,transport=transport)
        current = await client.request('GET','/api/auth17/browser/session')
        if current.get('user_id'):
            raise SessionUnavailable('Already signed in. Run logout before starting a new CLI session.')
        if current.get('http_status') not in (401,403) or not await client.session_ended():
            raise SessionUnavailable('Current CLI session could not be checked. It was kept; check it before signing in again.')
        store.clear(origin)
    verifier = secrets.token_urlsafe(32)
    receiver = None
    try:
        receiver = LoopbackReceiver()
        async with httpx2.AsyncClient(base_url=origin, timeout=30, follow_redirects=False,
                transport=transport, headers={'Origin': origin}) as http:
            start = await http.post('/api/auth17/cli/start', json={'verifier':verifier,
                'loopback_port':receiver.port,'loopback_state':receiver.state})
            if start.status_code != 200:
                raise SessionUnavailable('User login is unavailable or temporarily busy on this server.')
            value = start.json()
            identifier = value.get('request_id')
            if (type(identifier) is not str or re.fullmatch(r'[A-Za-z0-9_-]{32}', identifier) is None
                    or value.get('verification_uri') != origin+'/api/auth17/cli/open/'+identifier
                    or type(value.get('code')) is not str or re.fullmatch(r'[0-9A-F]{6}', value['code']) is None):
                raise SessionUnavailable('Server returned an invalid login request.')
            deadline = time.monotonic()+300
            on_started(value['verification_uri'],value['code'])
            try:
                proof = await asyncio.wait_for(asyncio.shield(receiver.proof),timeout=max(0,deadline-time.monotonic()))
            except TimeoutError:
                raise SessionUnavailable('Login expired before confirmation on this machine. Run login again.') from None
            while time.monotonic()<deadline:
                poll = {'request_id':identifier,'verifier':verifier,'loopback_proof':proof}
                result = await http.post('/api/auth17/cli/poll',json=poll)
                if result.status_code == 429:
                    # Poll is read-only while pending. Honour a bounded delay;
                    # never repeat a possibly consumed exchange after 5xx/loss.
                    await asyncio.sleep(5)
                    continue
                if result.status_code != 200:
                    raise SessionUnavailable('Login could not be confirmed. It may have expired; start login again explicitly.')
                delivery = result.json()
                if delivery.get('status') == 'ok':
                    if not receiver.proof.done():
                        raise SessionUnavailable('Login was not confirmed by this machine.')
                    store.save(origin,delivery.get('cookie'),delivery.get('csrf'))
                    return
                if delivery.get('status') != 'pending':
                    raise SessionUnavailable('Server did not confirm the login.')
                await asyncio.sleep(2)
            raise SessionUnavailable('Login expired. Run login again.')
    except (httpx2.TransportError, ValueError, OSError) as exc:
        if isinstance(exc,SessionUnavailable): raise
        raise SessionUnavailable('Login was not confirmed. Check the connection and run login again explicitly.') from None
    finally:
        if receiver is not None: await asyncio.to_thread(receiver.close)


async def download_archive(client, backup_id, destination):
    """Stream a complete archive to a private file; never overwrite a local file."""
    import asyncio
    import tempfile

    target = Path(destination)
    temporary = None
    if os.path.lexists(target):
        return {'status':'error','message':'Destination already exists. Choose a new file; no archive was transferred.'}
    try:
        async with client._http() as http, http.stream('GET', '/api/backups/archive', params={'backup_id': backup_id}) as response:
            if response.status_code != 200:
                # Owner refusals are bounded JSON, not an archive. Keep their code.
                raw = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    raw.extend(chunk)
                    if len(raw)>8192: break
                try: result = json.loads(raw) if len(raw)<=8192 else {}
                except ValueError: result = {}
                return {**(result if type(result) is dict else {}),'status':'error','http_status':response.status_code}
            if response.headers.get('content-type', '').split(';')[0] != 'application/gzip':
                return {'status':'error','message':'Server did not return an archive.'}
            length = response.headers.get('content-length')
            if not length or not length.isdecimal() or len(length) > 20 or response.headers.get('content-encoding', 'identity') != 'identity':
                return {'status':'error', 'message':'Archive transfer size could not be verified.'}
            handle, temporary = tempfile.mkstemp(prefix='.hivemind-download-', dir=target.parent)
            count, checksum = 0, hashlib.sha256()
            with os.fdopen(handle, 'wb') as output:
                async for chunk in response.aiter_raw(chunk_size=1024*1024):
                    count += len(chunk)
                    if count > int(length):
                        raise ValueError
                    checksum.update(chunk)
                    await asyncio.to_thread(output.write, chunk)
                if count != int(length):
                    raise ValueError
                output.flush()
                os.fsync(output.fileno())
            os.link(temporary, target)  # Atomic publication with no overwrite.
            return {'status':'ok', 'path':str(target), 'bytes':count, 'sha256':checksum.hexdigest()}
    except (OSError, ValueError, httpx2.TransportError, SessionUnavailable):
        return {'status':'error', 'message':'Archive download was not completed; destination must be new and writable. No existing file was overwritten.'}
    finally:
        if temporary is not None:
            os.unlink(temporary)


async def import_archive(client, backup_id, source):
    """Stream to the existing restore endpoint; acceptance is not completion."""
    import asyncio

    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ValueError
            async def chunks():
                while chunk := await asyncio.to_thread(stream.read, 1024*1024):
                    yield chunk
            async with client._http() as http:
                response = await http.post('/api/backups/archive', params={'backup_id': backup_id}, content=chunks(),
                    headers={'Content-Type':'application/gzip', 'Content-Length':str(info.st_size), 'X-Hivemind-Archive':'1'})
            try: result = response.json()
            except ValueError: result = {}
            if not isinstance(result, dict): result = {}
            if response.status_code >= 500:
                return {**result,'server_status':result.get('status'),'status':'unknown','http_status':response.status_code,
                    'message':'Import not confirmed. Inspect the restore operation before retrying.'}
            if response.status_code not in (200,202):
                return {**result,'status':result.get('status','error'),'http_status':response.status_code}
            if not result: raise ValueError
            return result
    except (OSError, ValueError, httpx2.TransportError, SessionUnavailable):
        return {'status':'unknown', 'message':'Import result not confirmed. Inspect the restore operation before retrying.'}
