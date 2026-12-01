"""Bounded binary Portal transfer; existing tool authorization remains decisive."""
from live_mem.auth.context import read_authority
import base64
import asyncio
from functools import lru_cache
from urllib.parse import parse_qs, urlencode

from hivemind_inference.space_archive import ArchiveError, MAX_ARCHIVE, require

PATH = '/api/backups/archive'
@lru_cache(maxsize=1)
def _transfer_slots():
    from ..config import get_settings
    capacity = get_settings().backup_transfer_concurrency
    # A download never consumes the administrator import pool. No waiting queue.
    return {method: asyncio.Semaphore(capacity) for method in ('GET', 'POST')}


# #1423: per-input bound of a supplied 1.6 archive (formerly backup_import.archive).
MAX_COMPRESSED = 100 * 1024 * 1024


class Parts:
    """Closed multipart grammar: file parts `space` (required) and `long`, nothing else.

    Each part streams to its own workspace file under the disk headroom check
    and the #1423 per-input bound; no field, repeated name or extra part.
    """
    NAMES = ('space', 'long')

    def __init__(self, workspace, content_type):
        from python_multipart.multipart import MultipartParser, parse_options_header
        kind, options = parse_options_header(content_type)
        require(kind == b'multipart/form-data' and options.get(b'boundary'), 'backup_content_type_refused')
        self.workspace, self.limit, self.parse_header = workspace, MAX_COMPRESSED, parse_options_header
        self.files, self.error, self.output, self.size, self.ended = {}, None, None, 0, False
        self.field = self.value = b''
        self.headers = {}
        self.parser = MultipartParser(options[b'boundary'], dict(
            on_part_begin=self._begin, on_header_field=self._field, on_header_value=self._value,
            on_header_end=self._header, on_headers_finished=self._open, on_part_data=self._data,
            on_part_end=self._close, on_end=self._end), max_size=2*MAX_COMPRESSED+65536)

    def _guard(function):
        def guarded(self, *args):
            if self.error is None:
                try:
                    function(self, *args)
                except ArchiveError as error:
                    self.error = error
        return guarded

    @_guard
    def _begin(self):
        self.headers, self.field, self.value = {}, b'', b''

    @_guard
    def _field(self, data, start, end):
        self.field += data[start:end]
        require(len(self.field) <= 256, 'backup_archive_invalid')

    @_guard
    def _value(self, data, start, end):
        self.value += data[start:end]
        require(len(self.value) <= 1024, 'backup_archive_invalid')

    @_guard
    def _header(self):
        name = self.field.lower()
        require(name not in self.headers, 'backup_archive_invalid')
        self.headers[name], self.field, self.value = self.value, b'', b''

    @_guard
    def _open(self):
        kind, options = self.parse_header(self.headers.get(b'content-disposition', b''))
        name = options.get(b'name', b'').decode('ascii', 'replace')
        require(kind == b'form-data' and name in self.NAMES and name not in self.files
                and b'filename' in options, 'backup_archive_invalid')
        self.files[name] = self.workspace.new()
        self.output, self.size = self.files[name].open('wb'), 0

    @_guard
    def _data(self, data, start, end):
        from hivemind_inference.space_archive_files import space
        require(self.output is not None, 'backup_archive_invalid')
        self.size += end-start
        require(self.size <= self.limit, 'backup_archive_capacity')
        space(self.workspace.path, end-start)
        self.output.write(data[start:end])

    @_guard
    def _close(self):
        require(self.output is not None, 'backup_archive_invalid')
        self.output.close(); self.output = None

    @_guard
    def _end(self):
        self.ended = True

    def abort(self):
        if self.output is not None:
            self.output.close(); self.output = None

    def _raise(self):
        if self.error is not None:
            raise self.error

    def write(self, chunk):
        self._raise()
        try:
            self.parser.write(chunk)
        except ArchiveError:
            raise
        except Exception:
            raise ArchiveError('backup_archive_invalid') from None
        self._raise()

    def finish(self):
        try:
            self.parser.finalize()
        except Exception:
            raise ArchiveError('backup_archive_invalid') from None
        self._raise()
        require(self.ended and self.output is None and 'space' in self.files, 'backup_archive_invalid')
        return dict(self.files)


async def endpoint(middleware, scope, receive, send):
    from .context import get_effective_token_info, check_admin_permission
    from ..tools import call_tool_direct
    from hivemind_inference.space_archive_files import Workspace, file_io, space, size
    from ..core.complete_backup import TRANSFER
    workspace = Workspace()
    transfer = {'workspace':workspace}
    context = TRANSFER.set(transfer)
    started = False
    admitted = None
    try:
        require(get_effective_token_info() is not None, 'backup_authority_refused')
        params = parse_qs(scope.get('query_string', b'').decode('ascii'), strict_parsing=True)
        require(set(params) <= {'backup_id','context'} and len(params.get('backup_id', [])) == 1)
        require(scope['method'] == 'GET' or 'context' not in params)
        backup_id = params['backup_id'][0]
        from ..core.backup_ids import parse_backup_id
        sid, suffix, error = parse_backup_id(backup_id)
        require(error is None)
        if scope['method'] == 'GET':
            # Same Portal tier decision as /api/tool. Tool/resource guards still apply.
            from .context import write_permission_error
            from .portal_access import portal_read_only_tool_allowed
            token = get_effective_token_info()
            allowed = write_permission_error(token) is None
            require(allowed or portal_read_only_tool_allowed(token, 'backup_download'), 'backup_authority_refused')
            transfer['check'] = [v for k,v in scope.get('headers',[]) if k.lower() == b'x-hivemind-archive'] == [b'check']
            if not transfer['check']:
                slots = _transfer_slots()['GET']
                require(not slots.locked(), 'backup_transfer_busy')
                await slots.acquire(); admitted = slots
            result = await call_tool_direct('backup_download', dict(backup_id=backup_id))
            if result.get('status') != 'ok':
                return await middleware._send_json(send, result, 409)
            if transfer['check']:
                mode = [v.decode('ascii') for k,v in scope.get('headers',[]) if k.lower() == b'x-hivemind-context']
                require(len(mode) <= 1)
                url = PATH+'?'+urlencode(dict(backup_id=backup_id, **({'context':mode[0]} if mode else {})))
                return await middleware._send_json(send, dict(status='ok', download_url=url), 200)
            blob = transfer.get('download')
            if blob is None:
                # Historical MCP archives remain bounded compatibility payloads.
                encoded = result.get('archive_base64') or result.get('archive')
                require(type(encoded) is str and len(encoded) <= 4*((MAX_ARCHIVE+2)//3), 'backup_archive_capacity')
                content = base64.b64decode(encoded, validate=True)
                require(len(content) <= MAX_ARCHIVE, 'backup_archive_capacity')
                blob = workspace.new(); await file_io(blob.write_bytes, content)
            from .context import check_access
            require((await read_authority(check_access, sid)) is None, 'backup_authority_refused')
            if (prove := transfer.get('prove')) is not None:
                await read_authority(prove)
            await send(dict(type='http.response.start', status=200, headers=[
                (b'content-type', b'application/gzip'), (b'cache-control', b'no-store'),
                (b'content-disposition', ('attachment; filename="'+sid+'-backup.tar.gz"').encode()),
                (b'content-length', str(size(blob)).encode()), (b'x-content-type-options', b'nosniff')]))
            started = True
            with blob.open('rb') as source:
                while chunk := await file_io(source.read, 1024*1024):
                    await send(dict(type='http.response.body', body=chunk, more_body=True))
            return await send(dict(type='http.response.body', body=b''))
        from .backup_authority import restore_refusal
        from .context import is_browser
        async def upload_allowed():
            from ..core.store_space_backup import local_backup_runtime
            if local_backup_runtime() is not None:
                return True  # #2914: backup_restore decides for the local actor.
            return ((await read_authority(restore_refusal, sid)) is None if is_browser(get_effective_token_info())
                    else (await read_authority(check_admin_permission)) is None)
        require(scope['method'] == 'POST' and await upload_allowed(), 'backup_authority_refused')
        # A custom header prevents cross-site form/cookie imports; no CORS is
        # granted here. Browser transport sends it only on the same origin.
        headers = scope.get('headers', [])
        require([v for k,v in headers if k.lower() == b'x-hivemind-archive'] == [b'1'], 'backup_authority_refused')
        raw_types = [v for k,v in headers if k.lower() == b'content-type']
        content_types = [v.split(b';',1)[0].strip().lower() for v in raw_types]
        require(len(content_types) == 1 and content_types[0] in (b'application/gzip',b'application/octet-stream',
                                                                 b'multipart/form-data'), 'backup_content_type_refused')
        legacy_16 = Parts(workspace, raw_types[0]) if content_types[0] == b'multipart/form-data' else None
        require(not any(k.lower() == b'sec-fetch-site' and v == b'cross-site' for k,v in headers), 'backup_authority_refused')
        slots = _transfer_slots()['POST']
        require(not slots.locked(), 'backup_transfer_busy')
        await slots.acquire(); admitted = slots
        if legacy_16 is not None:
            # Supplied 1.6 space (+ LONG) archives (#1532): one closed form.
            try:
                while True:
                    message = await receive()
                    require(message['type'] == 'http.request', 'backup_upload_interrupted')
                    await file_io(legacy_16.write, message.get('body', b''))
                    if not message.get('more_body', False): break
                files = await file_io(legacy_16.finish)
            finally:
                legacy_16.abort()
            require(await upload_allowed(), 'backup_authority_refused')
            transfer['upload_16'] = files
            result = await call_tool_direct('backup_restore', dict(backup_id=backup_id, confirm=True))
            return await middleware._send_json(send, result, 202 if result.get('status') == 'accepted' else 409)
        target = workspace.new()
        with target.open('wb') as output:
            while True:
                message = await receive()
                require(message['type'] == 'http.request', 'backup_upload_interrupted')
                chunk = message.get('body', b'')
                space(workspace.path, len(chunk)); await file_io(output.write, chunk)
                if not message.get('more_body', False): break
        require(await upload_allowed(), 'backup_authority_refused')
        transfer['upload'] = target
        result = await call_tool_direct('backup_restore', dict(backup_id=backup_id, confirm=True))
        return await middleware._send_json(send, result, 202 if result.get('status') == 'accepted' else 409)
    except ArchiveError as error:
        if started: raise
        return await middleware._send_json(send, dict(status='error', code=str(error)),
                                          429 if str(error) == 'backup_transfer_busy' else
                                          413 if str(error) in ('backup_archive_capacity','backup_temporary_capacity') else 403)
    except Exception:
        if started: raise
        return await middleware._send_json(send, dict(status='error', code='backup_transfer_refused'), 400)
    finally:
        TRANSFER.reset(context)
        try: workspace.close()
        finally:
            if admitted is not None: admitted.release()
