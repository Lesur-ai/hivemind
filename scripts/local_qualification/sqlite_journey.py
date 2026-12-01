#!/usr/bin/env python3
"""Run a partial synthetic LONG/read workload on a disposable local stack.

Invoke as ``python -m scripts.local_qualification.sqlite_journey``. The caller
must independently provision the isolated SQLite stack, synthetic inference,
and S3/client/metadata guards. This probe cannot verify those prerequisites,
backup, migration, transitions, real providers, or release qualification.
It creates a fresh space and never deletes it. One delayed job-list read is
made; the public ingest API marks status polling as manual-only.
"""

from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4

from scripts.local_qualification.attribution_check import call


def jobs_complete(selected, rows):
    """Fail closed for missing, duplicated, or unsuccessful selected jobs."""
    if not selected or len(set(selected)) != len(selected):
        return False
    matches = [row for row in rows if row.get('job_id') in selected]
    return (len(matches) == len(selected)
            and len({row.get('job_id') for row in matches}) == len(selected)
            and all(row.get('status') == 'succeeded' for row in matches))


def run(base, count, settle_seconds, space, progress):
    start = time.monotonic()
    def invoke(tool, args):
        began = time.monotonic()
        status, response = call(base, tool, args, declarations=('qual-alpha',))
        return status, response, round(time.monotonic() - began, 4)

    status, created, _ = invoke('space_create', {'space_id': space, 'description': 'Synthetic local qualification'})
    if status != 200 or created.get('status') != 'created':
        raise RuntimeError('space_create_failed')
    status, note, _ = invoke('short_note', {'space_id': space, 'category': 'observation',
                                            'content': 'Synthetic qualification note.'})
    if status != 200 or note.get('status') != 'created' or not note.get('filename'):
        raise RuntimeError('short_note_failed')
    docs, content = [], {}
    for i in range(count):
        raw = (f'# Synthetic document {i}\n\n' + 'Qualification beacon for local memory. ' * 12 + '\n').encode()
        path = f'qualification/load-{i}.md'
        content[path] = raw
        docs.append(dict(filename=f'load-{i}.md', source_path=path,
                         content_base64=base64.b64encode(raw).decode(), sha256=hashlib.sha256(raw).hexdigest()))
    status, batch, submission_time = invoke('long_ingest_async', {'space_id': space, 'documents': docs})
    items = batch.get('items', [])
    progress['job_ids'] = [item.get('job_id') for item in items if isinstance(item, dict)
                           and isinstance(item.get('job_id'), str)] if isinstance(items, list) else []
    if (status != 200 or batch.get('status') != 'ok' or len(items) != count
            or any(not isinstance(item.get('job_id'), str) or not item['job_id'] for item in items)):
        raise RuntimeError('long_submission_failed')
    ids = [item['job_id'] for item in items]
    if len(set(ids)) != count:
        raise RuntimeError('long_submission_duplicate')

    def read_notes():
        return [invoke('short_read', {'space_id': space}) for _ in range(10)]
    with ThreadPoolExecutor(max_workers=1) as pool:
        reads = pool.submit(read_notes).result()
    if any(s != 200 or body.get('status') != 'ok' or not any(
            n.get('filename') == note['filename'] and n.get('content') == 'Synthetic qualification note.'
            for n in body.get('notes', [])) for s, body, _ in reads):
        raise RuntimeError('concurrent_read_failed')
    # One deliberately scheduled observation, not polling the manual-only job API.
    time.sleep(settle_seconds)
    status, listing, _ = invoke('long_ingest_list', {'space_id': space, 'limit': 100})
    if status != 200 or listing.get('status') != 'ok' or not jobs_complete(ids, listing.get('jobs', [])):
        raise RuntimeError('long_jobs_incomplete')
    status, result, query_time = invoke('long_query', {'space_id': space, 'query': 'Qualification beacon', 'limit': 1})
    if status != 200 or result.get('status') != 'ok':
        raise RuntimeError('long_query_failed')
    raw_times = []
    for path, expected in content.items():
        status, result, elapsed = invoke('long_document_get', {'space_id': space, 'source_path': path,
                                                'include_content': True, 'content_format': 'raw'})
        try:
            actual = base64.b64decode(result.get('content_base64', ''), validate=True)
        except (ValueError, TypeError):
            raise RuntimeError('long_original_invalid') from None
        if status != 200 or result.get('status') != 'ok' or actual != expected:
            raise RuntimeError('long_original_mismatch')
        raw_times.append(elapsed)
    return dict(status='ok', scope='partial synthetic local workload only', space=space, documents=count,
                submission_seconds=submission_time, short_reads=len(reads),
                short_read_max_seconds=max(x[2] for x in reads), long_query_seconds=query_time,
                raw_read_max_seconds=max(raw_times), elapsed_seconds=round(time.monotonic()-start, 3),
                unverified=['sqlite_backend', 's3_client_and_egress', 'cloud_metadata', 'real_provider',
                            'backup_restore', 'migration', 'auth_transitions', 'release_qualification'])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', required=True, help='loopback HTTP origin of a disposable stack')
    parser.add_argument('--documents', type=int, default=4, choices=range(1, 51))
    parser.add_argument('--settle-seconds', type=int, default=15, choices=range(0, 61))
    parser.add_argument('--disposable-synthetic-provider', action='store_true', required=True,
                        help='acknowledge this is an isolated test stack with synthetic inference')
    args = parser.parse_args(argv)
    url = urlsplit(args.base)
    if (url.scheme != 'http' or url.hostname not in ('localhost', '127.0.0.1', '::1')
            or url.username or url.password or url.path not in ('', '/') or url.query or url.fragment):
        parser.error('--base must be a loopback HTTP origin')
    space = 'qual-sqlite-' + uuid4().hex[:16]
    progress = {'job_ids': []}
    try:
        result = run(args.base, args.documents, args.settle_seconds, space, progress)
    except Exception as error:
        print(json.dumps(dict(status='error', code=str(error) if isinstance(error, RuntimeError) else 'probe_failed',
                              scope='partial synthetic local workload only', space=space, **progress)))
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
