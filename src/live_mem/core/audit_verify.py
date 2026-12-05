"""Daily full audit verification in a separate process (#3433).

Core's housekeeping runs ``python -m live_mem.core.audit_verify`` so the full
pass (every export object and the whole chain, never the checkpoint) does not
share Core's interpreter lock with request handling. The child opens the
configured store as Core does, runs ``verify_store_and_exports`` and, on
success, that call records the verification checkpoint Core's passes start
from. It prints one JSON line with a fixed status and code, never a path,
key or secret.
"""
import asyncio
import json
import sys

from hivemind_authority.protocol import StoreError

TIMEOUT = 3600
CODES = {'audit', 'conflict', 'verification_failed'}


async def verify(settings):
    from hivemind_authority.export import StorageAuditSink, verify_store_and_exports
    from hivemind_authority.schema import open_configured
    from .storage import get_storage
    store, storage = open_configured(settings), None
    try:
        storage = get_storage()
        return await verify_store_and_exports(store, StorageAuditSink(storage, prefix=settings.authority_audit_prefix))
    finally:
        try:
            store.close()
        finally:
            if storage is not None:
                await storage.close_exact_io()


def main():
    from ..config import get_settings
    try:
        asyncio.run(verify(get_settings()))
    except Exception as error:
        code = str(error) if isinstance(error, StoreError) and str(error) in CODES else 'verification_failed'
        print(json.dumps({'status': 'error', 'code': code}), flush=True)
        sys.exit(1)
    print(json.dumps({'status': 'ok'}), flush=True)


async def run_full_verification(*, timeout=TIMEOUT, argv=None):
    """Run the child; raise StoreError with a fixed code unless it verified the store."""
    process = await asyncio.create_subprocess_exec(
        *(argv or (sys.executable, '-m', 'live_mem.core.audit_verify')),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout)
    except BaseException as error:
        if process.returncode is None:
            process.kill()
        await asyncio.shield(process.wait())
        if isinstance(error, TimeoutError):
            raise StoreError('verification_timeout') from None
        raise
    try:
        result = json.loads(output.strip().splitlines()[-1])
    except (ValueError, IndexError, UnicodeError):
        result = {}
    if process.returncode == 0 and result == {'status': 'ok'}:
        return
    code = result.get('code') if type(result) is dict else None
    raise StoreError(code if code in CODES else 'verification_failed')


if __name__ == '__main__':
    main()
