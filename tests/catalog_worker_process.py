"""A durable worker in its own OS process, for the Core catalog witnesses (#1938).

The parent runs Core. This process has the production `JobWorker` and the real
`catalog_mutation`, and no `CoreCatalog`: exactly what `hivemind-worker` has. One
JSON line per stage goes to stdout; a line on stdin releases a paused job.
"""
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

from hivemind_authority.jobs import JobRepository
from hivemind_authority.sqlite import SQLiteAuthority
from live_mem.core import analytics, core_catalog
from live_mem.core.storage import SQLiteStorageService
from live_mem.worker import JobWorker


def clock():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def report(**values):
    print(json.dumps(values), flush=True)


@core_catalog.catalog_mutation()
async def remove_notes(space_id, storage, keys):
    for key in keys:
        await storage.delete(key)


async def main(config):
    store = SQLiteAuthority(config['authority'], config['deployment'])
    storage = SQLiteStorageService(SimpleNamespace(sqlite_path=config['objects'],
        sqlite_deployment_id=config['objects_deployment'], sqlite_create=False, sqlite_busy_timeout_ms=2000))

    async def handler(row):
        await remove_notes(row['space_id'], storage, config['first'])
        report(stage='running', pid=os.getpid(), no_catalog=core_catalog.get_core_catalog() is None,
               no_writer=analytics.get_writer() is None)
        if config['pause']:
            await asyncio.to_thread(sys.stdin.readline)
        await remove_notes(row['space_id'], storage, config['rest'])
        if config['result'] == 'cancel':
            raise asyncio.CancelledError
        if config['result'] == 'gc_refused':
            from hivemind_authority.jobs import JobExecutionError
            raise JobExecutionError('gc_reviewed_set_changed', {'status': 'error'})
        if config['result'] == 'gc_consolidation':
            from live_mem.core.analytics.activity import observe_gc_consolidation

            class Consolidator:
                async def consolidate(self, space, **options):
                    return {'status': 'ok', 'notes_processed': 1, 'notes_total': 1}

            await observe_gc_consolidation(Consolidator(), row['space_id'])
        if config['activity'] is not None:
            return config['activity']
        if config['result'] == 'retry':
            raise RuntimeError('worker fault')
        if config['result'] == 'partial':
            return {'status': 'partial', 'apply_may_have_mutated': True}
        return {'status': 'ok'}

    try:
        worker = JobWorker(JobRepository(store, clock=clock), {config['kind']: handler},
                           owner='process-worker', clock=clock)
        report(stage='done', outcome=await worker.run_once(config['tenant']))
    finally:
        await storage.close_exact_io()
        await storage.close_legacy_io()
        store.close()


if __name__ == '__main__':
    asyncio.run(main(json.loads(sys.stdin.readline())))
