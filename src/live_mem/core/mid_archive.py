"""Storage-only records for immutable MID captures; never commit authority."""
from datetime import datetime, timezone
import hashlib
import json
import math
import re

from .models import EMBEDDED_TOKEN_SENTINEL

PENDING = '_mid_archive_pending'
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z')
_CAPTURE = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-[a-f0-9]{32}\Z')
_SHA = re.compile(r'[a-f0-9]{64}\Z')
ERRORS = {'projection_unavailable', 'invalid_record', 'identity_changed',
          'route_refused', 'archive_unverified', 'document_unverified', 'invalid_output',
          'inference_timeout', 'inference_rate_limited', 'inference_unavailable'}
REJECTION_REASONS = {'malformed_json', 'schema_failure', 'evidence_failure', 'catalogue_validation', 'unresolved_relation_endpoints'}
# A capture that fails is retried by the system, for as long as the space keeps
# automatic archive on (#3737). The delay doubles from RETRY_BASE_SECONDS with each
# consecutive failure up to a ceiling. A failure that cost a paid inference call
# (invalid model output, timeout) has the long ceiling: a capture that never
# recovers is retried 11 times in its first 24 hours (the delay doubles from 30 s; the
# 11th retry is at about 17 h), then at most 86400 / PAID_RETRY_CEILING_SECONDS = 2 times a day.
# This bounds the retries, not the calls inside one: a retry repeats one ingestion
# of the document that fails, whose model calls each cost up to four attempts (LONG's
# own bound) and, in frozen mode, one call per chunk.
# Other failures (LONG or storage unavailable, rate limit) keep their hourly ceiling.
RETRY_BASE_SECONDS = 30
RETRY_CEILING_SECONDS = 3600
PAID_RETRY_CEILING_SECONDS = 12 * 3600
PAID_RETRIES = {'invalid_output', 'inference_timeout'}
# From this many consecutive failures status calls the capture persistently failing.
WARN_AFTER_FAILURES = 3


def retry_delay(code, failures):
    """Seconds to wait after the ``failures``-th consecutive failure ending in ``code``."""
    ceiling = PAID_RETRY_CEILING_SECONDS if code in PAID_RETRIES else RETRY_CEILING_SECONDS
    return min(ceiling, RETRY_BASE_SECONDS * 2 ** min(max(failures, 1) - 1, 14))


def archive_index_hold(status):
    """Report a live projection hold separately from a capture's retry history."""
    collection = status.get('embedding_collection') if status.get('status') == 'ok' else None
    if not isinstance(collection, dict) or collection.get('state') != 'reindex_required':
        return None
    return {'code': 'archive_reindex_required', 'reason': collection.get('reason'),
            'action': 'long_archive_reindex'}


def projection_diagnostic(value, documents):
    """Optional explanation only; unknown metadata never decides capture safety."""
    from hivemind_inference.errors import ERROR_CATEGORIES, ERROR_DIAGNOSTICS
    from hivemind_inference.records import _validate_correlation_id
    if not isinstance(value, dict) or value.get('phase') not in (
        'destination', 'preparation', 'extraction', 'embedding', 'indexing', 'submission', 'source_verification',
    ):
        return None
    result = {'phase': value['phase']}
    for field, allowed in (('category', ERROR_CATEGORIES), ('reason', ERROR_DIAGNOSTICS | REJECTION_REASONS)):
        candidate = value.get(field)
        result[field] = candidate if isinstance(candidate, str) and candidate in allowed else None
    try:
        _validate_correlation_id(value.get('correlation_id'))
        result['correlation_id'] = value['correlation_id']
    except ValueError:
        result['correlation_id'] = None
    path = value.get('bank_path')
    result['bank_path'] = path if isinstance(path, str) and any(d['bank_path'] == path for d in documents) else None
    job = value.get('job_id')
    result['job_id'] = job if isinstance(job, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', job) else None
    stamp = value.get('observed_at')
    try:
        if isinstance(stamp, str) and len(stamp) <= 40 and datetime.fromisoformat(stamp).tzinfo is not None:
            result['observed_at'] = stamp
    except ValueError:
        pass
    return result


def archive_eligibility(settings, space_id):
    """One startup policy for the automatic worker, manual retry and status (#1993).

    The global switch wins over the allowlist, and an unset list keeps the
    historical every-space behavior. Exclusion only withholds admission:
    captures, retry state and destinations stay untouched for a later pass.
    """
    if not settings.mid_auto_archive:
        return 'global_pause'
    allowed = settings.mid_auto_archive_spaces
    if allowed is not None and space_id not in allowed:
        return 'not_allowlisted'
    return 'eligible'


def require(condition, code='invalid_record'):
    if not condition:
        raise ValueError(code)


def pending_prefix(space_id):
    require(isinstance(space_id, str) and _ID.fullmatch(space_id))
    return f'{space_id}/{PENDING}/'


def capture_id(space_id, preimage_id):
    pending_prefix(space_id)
    require(isinstance(preimage_id, str) and preimage_id.startswith(space_id + '/'))
    capture = preimage_id[len(space_id) + 1:]
    require(_CAPTURE.fullmatch(capture))
    return capture


def source_path(record, document):
    return f".hivemind/mid-archive/{record['preimage_id']}/bank/{document['bank_path']}"


def space_identity(meta, space_id, *, archive=False):
    """Fingerprint an opaque destination, without validating LONG configuration.

    Capture accepts unavailable/malformed LONG configuration. The bridge owns
    its validation; this digest only detects changes before projection. Tokens
    and operational metadata are excluded, and only the digest is persisted.
    """
    require(isinstance(meta, dict) and meta.get('space_id') == space_id, 'identity_changed')
    created = meta.get('created_at')
    require(isinstance(created, str) and created, 'identity_changed')
    try:
        require(datetime.fromisoformat(created.replace('Z', '+00:00')).tzinfo is not None,
                'identity_changed')
    except (ValueError, TypeError):
        raise ValueError('identity_changed') from None
    block = meta.get('graph_memory')
    if not block:
        # No persisted destination yet: capture never reads operator settings.
        return created, None
    if isinstance(block, dict):
        binding = block.get('binding')
        if binding is None:
            binding = 'embedded' if block.get('token') == EMBEDDED_TOKEN_SENTINEL else 'explicit'
        url = block.get('url')
        if isinstance(url, str):
            # Same slash/suffix normalization as the transport. Fold only
            # scheme/DNS authority; paths, queries and userinfo are case-sensitive.
            # This stays lexical, accepting malformed configuration unchanged.
            url = url.strip().rstrip('/')
            for suffix in ('/mcp', '/sse'):
                if url.endswith(suffix):
                    url = url[:-len(suffix)]
            url = url.rstrip('/')
            match = re.fullmatch(r'([A-Za-z][A-Za-z0-9+.-]*://)([^/?#]*)(.*)', url, re.DOTALL)
            if match:
                scheme, authority, rest = match.groups()
                userinfo, separator, host = authority.rpartition('@')
                host = host if separator else authority
                # Preserve IPv6 literals, including case-sensitive zone IDs.
                if not host.startswith('['):
                    host = host.lower()
                url = scheme.lower() + (userinfo + separator if separator else '') + host + rest
        destination = [binding, url, block.get('memory_id')]
        if not archive:
            destination.append(block.get('ontology', 'general'))
    else:
        destination = ['invalid_binding', block]
    raw = json.dumps(destination, ensure_ascii=True, sort_keys=True).encode()
    return created, hashlib.sha256(raw).hexdigest()


def validate_record(record, space_id, key):
    require(isinstance(record, dict) and type(record.get('version')) is int
            and record['version'] in (1, 2)
            and record.get('space_id') == space_id)
    capture = capture_id(space_id, record.get('preimage_id'))
    require(key == pending_prefix(space_id) + capture + '.json')
    require('binding_sha256' in record and (record['binding_sha256'] is None or
            (isinstance(record['binding_sha256'], str) and _SHA.fullmatch(record['binding_sha256']))))
    require(isinstance(record.get('space_created_at'), str) and record['space_created_at'])
    created = datetime.fromisoformat(record['created_at'].replace('Z', '+00:00'))
    require(created.tzinfo is not None)
    for number in ('next_attempt_at', 'failures'):
        value = record.get(number)
        require(type(value) in (int, float) and math.isfinite(value) and value >= 0)
    require(type(record['failures']) is int)
    count = record.get('invalid_output_failures', 0)
    require(type(count) is int and count >= 0)
    reason = record.get('rejection_reason')
    require(reason is None or (isinstance(reason, str) and reason in REJECTION_REASONS))
    require(record.get('error') is None or record['error'] in ERRORS)
    documents = record.get('documents')
    require(isinstance(documents, list) and documents)
    paths = set()
    for document in documents:
        require(isinstance(document, dict) and set(document) == {'bank_path', 'sha256', 'size_bytes'})
        path = document['bank_path']
        require(isinstance(path, str) and path and path not in paths and '\\' not in path
                and not any(ord(c) < 32 or ord(c) == 127 for c in path)
                and all(part not in ('', '.', '..') for part in path.split('/')))
        paths.add(path)
        require(isinstance(document['sha256'], str) and _SHA.fullmatch(document['sha256']))
        require(type(document['size_bytes']) is int and document['size_bytes'] >= 0)
    completed = record.get('completed', [])
    require(isinstance(completed, list) and all(isinstance(path, str) for path in completed))
    require(len(completed) == len(set(completed))
            and set(completed) <= {source_path(record, d) for d in documents})
    jobs = record.get('jobs')
    require(isinstance(jobs, dict) and set(jobs) <= {source_path(record, d) for d in documents})
    require(all(isinstance(j, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', j) for j in jobs.values()))
    if 'submission' in record:
        # LOCAL-2 (§7.5): closed provenance and mode epoch of an ``off`` capture.
        from hivemind_identity.local_mode_values import LocalModeValueError, parse_submission
        try:
            parse_submission(record['submission'])
        except LocalModeValueError:
            require(False)
    if 'mode_context' in record:
        from hivemind_identity.local_mode_values import LocalModeValueError, parse_job_context, job_mode
        try:
            parse_job_context(record['mode_context'])
            if 'submission' in record:
                require(job_mode(record['submission']) == job_mode(record['mode_context']))
        except LocalModeValueError:
            require(False)
    return record


async def archive_bytes(storage, record, document):
    value = await storage.get(f"_backups/{record['preimage_id']}/bank/{document['bank_path']}")
    require(isinstance(value, str), 'archive_unverified')
    raw = value.encode('utf-8')
    require(len(raw) == document['size_bytes'] and hashlib.sha256(raw).hexdigest() == document['sha256'],
            'archive_unverified')
    return raw


async def prepare_mid_archive(storage, *, space_id, preimage_id, documents):
    """Persist and verify an intent before MID mutation; never consult LONG."""
    key = pending_prefix(space_id) + capture_id(space_id, preimage_id) + '.json'
    existing = await storage.get_json(key)
    if existing is not None:
        validate_record(existing, space_id, key)
    version = existing['version'] if existing is not None else 2
    created, binding = space_identity(await storage.get_json(f'{space_id}/_meta.json'),
                                      space_id, archive=version == 2)
    record = {'version': version, 'space_id': space_id, 'preimage_id': preimage_id,
              'created_at': datetime.now(timezone.utc).isoformat(), 'space_created_at': created,
              'binding_sha256': binding, 'documents': documents, 'jobs': {}, 'completed': [],
              'next_attempt_at': 0, 'failures': 0, 'error': None}
    # LOCAL-2 (§7.5): a capture made under ``off`` carries its submitter's
    # closed provenance; an ``off`` process never creates an anonymous one.
    # #2913: the submitter is the request's caller, else the local job whose
    # compaction runs in this task (its captured submission).
    from ..auth.context import get_local_caller
    from .local_mode import current_local_job, local_mode_active
    caller = get_local_caller()
    submission = caller.submission() if caller is not None else current_local_job(space_id)
    require(submission is not None or not local_mode_active(), 'route_refused')
    if submission is not None:
        record['submission'] = submission
    from .local_mode import capture_job_context
    mode_context = capture_job_context()
    if mode_context is not None and submission is None:
        record['mode_context'] = mode_context
    validate_record(record, space_id, key)
    for document in documents:
        await archive_bytes(storage, record, document)
    if existing is not None:
        require(all(existing[k] == record[k] for k in
                    ('space_created_at', 'binding_sha256', 'documents', 'preimage_id')))
        return key
    await storage.put_json(key, record)
    require(await storage.get_json(key) == record)
    from .analytics.activity import archive
    archive(space_id, record, state="queued")
    return key


async def projection_status(storage, space_id):
    """Passive status and bounded diagnosis; never provider/source content."""
    result = {'pending': 0, 'oldest_at': None, 'oldest_age_seconds': None, 'error': None,
              'blocked': 0, 'retrying': 0, 'failures': 0, 'next_attempt_at': None, 'rejection_reason': None,
              'readable': True, 'diagnostic': None}
    try:
        items = await storage.list_objects(pending_prefix(space_id))
        result['pending'] = len(items)
        for item in items:
            try:
                record = validate_record(await storage.get_json(item['Key']), space_id, item['Key'])
                result['failures'] = max(result['failures'], record['failures'])
                # #3737: a failing capture is retried at next_attempt_at, not paused:
                # ``blocked`` counts the persistently failing ones, ``retrying`` all failing.
                if record['error'] and record['failures'] >= WARN_AFTER_FAILURES:
                    result['blocked'] += 1
                if record['error'] or record['failures']:
                    result['retrying'] += 1
                if result['next_attempt_at'] is None or record['next_attempt_at'] < result['next_attempt_at']:
                    result['next_attempt_at'] = record['next_attempt_at']
                if record.get('rejection_reason'):
                    result['rejection_reason'] = result['rejection_reason'] or record['rejection_reason']
                timestamp = record['created_at']
                if result['oldest_at'] is None or timestamp < result['oldest_at']:
                    result['oldest_at'] = timestamp
                if record['error'] and result['error'] is None:
                    result['error'] = record['error']
                    detail = projection_diagnostic(record.get('diagnostic'), record['documents'])
                    if detail is not None:
                        result['diagnostic'] = {**detail, 'preimage_id': record['preimage_id']}
            except Exception:
                result['error'] = 'invalid_record'
                result['diagnostic'] = None
        if result['oldest_at']:
            timestamp = datetime.fromisoformat(result['oldest_at'].replace('Z', '+00:00'))
            result['oldest_age_seconds'] = max(0, (datetime.now(timezone.utc) - timestamp).total_seconds())
    except Exception:
        result['error'] = 'projection_unavailable'
        result['readable'] = False
        result['diagnostic'] = None
    return result


async def pending_files(storage, long_engine, space_id, *, limit=25, offset=0):
    """Read retained file versions, then annotate from a bounded job window.

    This observation never verifies/acknowledges sources or changes ingestion.
    Totals cover the durable inventory only when every bounded read succeeded.
    """
    if type(limit) is not int or not 1 <= limit <= 50 or type(offset) is not int or offset < 0:
        raise ValueError('invalid pending file page')
    read_at = datetime.now(timezone.utc)
    from .mid_automation import automation_policy
    result = dict(status='ok', partial=False, read_at=read_at.isoformat(), captures=[],
                  capture_count=None, file_count=None, count=0, limit=limit, offset=offset,
                  has_more=False, warnings=[], inventory_limit=100, job_window=100, automation=await automation_policy(space_id))
    rows = []
    prefix = pending_prefix(space_id)
    try:
        meta = await storage.get_json(f'{space_id}/_meta.json')
        if not meta:
            return {**result, 'status': 'not_found', 'partial': True}
        require(isinstance(meta, dict) and meta.get('space_id') == space_id)
        destinations = {version: space_identity(meta, space_id, archive=version == 2)[1] for version in (1, 2)}
        objects = await storage.list_objects(prefix, max_keys=101)
        if len(objects) > 100:
            result['partial'] = True
            result['warnings'].append('inventory_limit')
        for item in objects[:100]:
            try:
                key = item['Key']
                require(isinstance(key, str) and key.startswith(prefix) and key.endswith('.json'))
                capture_id(space_id, space_id + '/' + key[len(prefix):-5])
                require(type(item.get('Size')) is int and 0 < item['Size'] <= 262144)
                record = validate_record(await storage.get_json(key), space_id, key)
                require(record['space_created_at'] == meta.get('created_at'))
                require(all(len(d['bank_path']) <= 1024 for d in record['documents']))
                for document in sorted(record['documents'], key=lambda d: d['bank_path']):
                    if source_path(record, document) not in record.get('completed', []):
                        rows.append((record, document))
            except Exception:
                result['partial'] = True
                if 'capture_unreadable' not in result['warnings']:
                    result['warnings'].append('capture_unreadable')
    except Exception:
        return {**result, 'status': 'error', 'partial': True, 'warnings': ['inventory_unavailable']}

    if not result['partial']:
        result.update(capture_count=len({r['preimage_id'] for r, _ in rows}), file_count=len(rows))
    selected = rows[offset:offset + limit]
    result.update(count=len(selected), has_more=offset + limit < len(rows))
    archive_hold = None
    if any(record['version'] == 2 and record['binding_sha256'] in (None, destinations[2])
           for record, _ in selected):
        archive_hold = archive_index_hold(await long_engine.archive_index_status(space_id))
    job_windows = {}
    # Resolve only existing recorded job references, in their original memory.
    for record, document in selected:
        archive = record['version'] == 2
        detail = projection_diagnostic(record.get('diagnostic'), record['documents'])
        job_id = record['jobs'].get(source_path(record, document)) or (
            detail.get('job_id') if detail and detail.get('bank_path') == document['bank_path'] else None)
        target_matches = record['binding_sha256'] is not None and record['binding_sha256'] == destinations[record['version']]
        if job_id and target_matches and archive not in job_windows:
            try:
                history = await long_engine.ingest_list(space_id=space_id, archive=archive, limit=100, offset=0)
                require(isinstance(history, dict) and history.get('status') == 'ok' and isinstance(history.get('jobs'), list))
                job_windows[archive] = history['jobs'][:100]
            except Exception:
                job_windows[archive] = None

    file_counts = {}
    for record, _ in rows:
        file_counts[record['preimage_id']] = file_counts.get(record['preimage_id'], 0) + 1
    groups = {}
    for record, document in selected:
        persistent = bool(record['error']) and record['failures'] >= WARN_AFTER_FAILURES
        detail = projection_diagnostic(record.get('diagnostic'), record['documents'])
        group = groups.setdefault(record['preimage_id'], {
            'preimage_id': record['preimage_id'], 'created_at': record['created_at'], 'archive': record['version'] == 2,
            'blocked': int(persistent), 'failures': record['failures'], 'error': record['error'],
            'pending_file_count': file_counts[record['preimage_id']],
            'next_attempt_at': record['next_attempt_at'],
            'diagnostic': {**detail, 'preimage_id': record['preimage_id']} if detail else None, 'files': [],
        })
        if archive_hold and record['version'] == 2 and record['binding_sha256'] in (None, destinations[2]):
            group['hold'] = archive_hold
        path = source_path(record, document)
        job_id = record['jobs'].get(path) or (
            detail.get('job_id') if detail and detail.get('bank_path') == document['bank_path'] else None)
        target_matches = record['binding_sha256'] is not None and record['binding_sha256'] == destinations[record['version']]
        window = job_windows.get(record['version'] == 2) if target_matches else None
        job = next((j for j in window or [] if isinstance(j, dict)
                    and j.get('job_id') == job_id and job_id
                    and j.get('source_path') == path and j.get('sha256') == document['sha256']
                    and j.get('status') in ('queued', 'running', 'failed', 'cancelled', 'succeeded', 'skipped', 'changed_skipped')), None)
        state = 'pending'
        if job and job['status'] in ('queued', 'running'):
            state = job['status']
        elif 'hold' in group:
            state = 'paused'
        elif job and job['status'] in ('succeeded', 'skipped', 'changed_skipped'):
            state = 'verification_pending'
        elif record['error'] and record['next_attempt_at'] > read_at.timestamp():
            state = 'retry_wait'
        elif job and job['status'] in ('failed', 'cancelled'):
            state = job['status']
        progress = job.get('progress_percent') if job else None
        if type(progress) not in (int, float) or not math.isfinite(progress) or not 0 <= progress <= 100:
            progress = None
        step = job.get('current_step') if job else None
        if step not in ('queued', 'replace', 's3_upload', 'text_extract', 'llm_extract', 'chunking',
                        'embedding', 'graph_write', 'vector_store', 'promote', 'purge_old', 'done', 'failed', 'cancelled'):
            step = None
        group['files'].append({**document, 'origin': 'mid_archive', 'state': state,
            'job_id': job_id, 'job_status': job['status'] if job else None,
            'job_history': 'not_recorded' if not job_id else 'unavailable' if window is None else 'matched' if job else 'not_in_window',
            'current_step': step, 'progress_percent': progress})
    result['captures'] = list(groups.values())
    return result
