"""Project maintenance milestones committed by the worker, without a second writer."""

import json
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from hivemind_authority.jobs import GC_REFUSAL_CODES, JobRepository
from hivemind_authority.loader import offload_read
from hivemind_identity.values import canonical_uuid

from . import records as rec
from .activity import MEASURES, count
from .index import OpRow

FAMILIES = frozenset({'consolidation', 'compaction'})
# #3778: jobs are read one space at a time, in pages, never refused for their
# number of jobs or spaces. A page is the bound of one query, not of the view.
PAGE_JOBS = 1000
# These rows are never emitted by a writer or classified as process-local work.
SOURCE_ID = '0' * 32


class Projection(NamedTuple):
    rows: list[OpRow]
    gaps: tuple = ()
    # #2170: (space, epoch minute, prompt, completion, unmeasured calls, MID files,
    # uncertain MID writes)
    # reported by worker job attempts, and (space, start, end) spans in which a
    # job may have worked without a report: those minutes are unknown, never zero.
    usage: tuple = ()
    usage_unknown: tuple = ()


class Gap(NamedTuple):
    space: str
    family: str
    start: datetime
    end: datetime
    cause: str


def authority():
    from ...config import get_settings
    from ..auth_runtime import get_auth_runtime

    runtime = get_auth_runtime()
    return getattr(runtime, 'authority', None) if get_settings().hivemind_auth != 'off' else None


def _utc(value):
    if isinstance(value, str):
        value = rec.parse_time(value)
    return value.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def _requester(work):
    value = work.get('requested_by')
    if value == 'automatic':
        return value
    try:
        return canonical_uuid(value)
    except (TypeError, ValueError):
        return None


def _compaction_measures(result):
    return dict(files_examined=count(result.get('files_total')),
                files_over_limit=count(result.get('files_over_limit')),
                files_compacted=count(result.get('files_compacted')),
                compacted_bytes_before=count(result.get('compacted_bytes_before')),
                compacted_bytes_after=count(result.get('compacted_bytes_after')),
                bank_bytes_before=count(result.get('total_size_before')),
                bank_bytes_after=count(result.get('total_size_after')),
                recovery_required=result.get('recovery_required') is True)


def _compaction_state(result):
    if result.get('status') == 'ok':
        return 'no_action' if result.get('files_over_limit') == 0 else 'succeeded'
    return {'partial': 'partial', 'cancelled': 'cancelled', 'error': 'failed',
            'not_needed': 'no_action'}.get(result.get('status'))


def _record(gen, at, **fields):
    data = rec.operation(**fields)
    data['recorded_at'] = rec.iso(rec.parse_time(at))
    return OpRow(rec.finalize(data, writer=SOURCE_ID, gen=gen))


def _rows(row, gen, cutoff):
    job = JobRepository.project(row)
    body = json.loads(row['payload'])
    requester = _requester(body['work'])
    kind = job['kind']
    origin = 'gc' if kind == 'gc' else 'automatic' if requester == 'automatic' else 'manual'
    family = 'compaction' if kind == 'compaction' else 'consolidation'
    queued, started, finished = (job[k] for k in ('created_at', 'started_at', 'finished_at'))
    common = dict(space=job['space_id'], family=family, op=job['job_id'],
                  queued_at=queued, origin=origin, requested_by=requester)
    active_measures = {'gc_consolidation': False} if kind == 'gc' else None
    # A cursor sees the original milestones even if the worker has since
    # retried or completed. Retry waits don't open another logical operation.
    if started is None or started >= cutoff:
        return [_record(gen, queued, **common, rev=0, state='queued', measures=active_measures)]
    if finished is None or finished >= cutoff:
        return [_record(gen, started, **common, rev=1, state='running', started_at=started,
                        measures=active_measures)]

    observed = body.get('activity')
    activity = JobRepository.activity_fields(observed, kind)
    result = (job['result'] or {}) | activity
    code = job['error_code']
    recovery = result.get('recovery_required') is True
    if kind == 'gc' and code in GC_REFUSAL_CODES:
        state = 'skipped'  # No reviewed operation ran.
    elif JobRepository.consolidation_interrupted(job):
        state = 'cancelled'
    elif job['state'] != 'succeeded' and type(observed) is dict and observed.get('cancelled') is True:
        state = 'cancelled'
    elif result.get('status') == 'partial' or recovery:
        state = 'partial'
    elif job['state'] != 'succeeded':
        state = 'failed'
    elif kind == 'compaction':
        state = _compaction_state(result) or 'succeeded'
    else:
        no_action = row['deleted_count'] == 0 if kind == 'gc' else result.get('notes_total') == 0
        state = 'no_action' if no_action else 'succeeded'

    if kind == 'compaction':
        measures = _compaction_measures(result)
    else:
        measures = {k: count(result.get(k)) for k in (*MEASURES, 'llm_prompt_tokens', 'llm_completion_tokens')}
        if kind == 'gc':
            if row['deleted_count'] == -1:
                raise ValueError('invalid_maintenance_gc_result')
            measures['notes_deleted'] = count(row['deleted_count'])
            measures['gc_consolidation'] = activity.get('gc_consolidation') is True
    measures['job_attempts'] = job['attempts']
    terminal = _record(gen, finished, **common, rev=2, state=state, started_at=started,
                       finished_at=finished, error=code,
                       reason='recovery_required' if recovery else None,
                       attempts=count(result.get('llm_attempts')), measures=measures)
    rows = [terminal]
    followup = (job['result'] or {}).get('auto_compaction')
    if followup:
        followup = followup | activity.get('auto_compaction', {})
    if followup and (followup_state := _compaction_state(followup)) is not None:
        # One child for an actual follow-up (including a retained recovery
        # result), never a second consolidation or an unexecuted policy skip.
        end = followup.get('finished_at') or finished
        rows.append(_record(gen, finished, space=job['space_id'], family='compaction',
                            op=job['job_id'] + ':compaction', parent=job['job_id'], rev=2,
                            state=followup_state, origin='automatic', requested_by=requester,
                            started_at=followup.get('started_at'), finished_at=end,
                            error=followup.get('failure_reason') or (followup.get('reason') if followup_state == 'failed' else None),
                            reason='recovery_required' if followup.get('recovery_required') is True else None,
                            measures=_compaction_measures(followup)))
    return rows


def _minute(value):
    return datetime.fromtimestamp(value * 60, timezone.utc)


def _usage(row, job, start, cutoff):
    """Usage minutes of one job inside ``[start, cutoff)`` and its unknown spans (#2170).

    Each attempt reports its minutes up to ``through``; a final report covers
    the attempt to its end. Anything else is unknown: a job without reports (an
    older worker, analytics off, an unbound job), an attempt that never
    reported, the time after a non-final report, minutes dropped by the bound.
    """
    if job['started_at'] is None:
        return [], []
    first = rec.parse_time(job['started_at'])
    end = rec.parse_time(job['finished_at']) if job['finished_at'] else cutoff
    whole = [(max(first, start), min(end, cutoff))] if first < cutoff and end > start else []
    try:
        held = json.loads(row['payload']).get('usage')
        terms = {int(key): JobRepository.safe_usage(value) for key, value in held.items()
                 if type(key) is str and key.isdigit()} if type(held) is dict else {}
    except (ValueError, TypeError, AttributeError):
        return [], whole
    if (row['analytics_generation'] is None or not terms or None in terms.values()
            or len(terms) != len(held) or len(terms) < job['attempts']):
        return [], whole
    space, low, high = job['space_id'], int(start.timestamp() // 60), cutoff.timestamp() / 60
    minutes, unknown = [], []
    for entry in terms.values():
        if 'from_minute' in entry:
            unknown.append((first, _minute(entry['from_minute'])))
        if not entry['final']:
            unknown.append((rec.parse_time(entry['through']), end))
        minutes.extend((space, m, *counts) for m, *counts in entry['minutes'] if low <= m < high)
    spans = [(max(a, start), min(b, cutoff)) for a, b in unknown]
    return minutes, [span for span in spans if span[0] < span[1]]


def _snapshot(store, scopes, partitions, start, cutoff):
    """Every maintenance job of the scopes, in one read transaction (one snapshot).

    Each space is read on its own, in keyset pages (#3778): with the space
    fixed, ``jobs_space_fifo(tenant_id, space_id, enqueue_seq)`` returns the
    rows in order and stops at the page, so a page costs one page of rows on
    every dialect. Each page is folded into the projection at once, so memory
    holds one page of rows plus the derived projection, never every raw row.
    """
    operations, gaps, usage, unknown = [], [], [], []
    start_time, end_time = rec.parse_time(start), rec.parse_time(cutoff)

    def fold(row):
        minutes, spans = _usage(row, JobRepository.project(row), start_time, end_time)
        usage.extend(minutes)
        unknown.extend((row['space_id'], a, b) for a, b in spans)
        if row['analytics_generation'] is None:
            # Historical/unbound jobs can prove uncertainty only. Even a
            # matching timestamp cannot prove the job belongs to a generation.
            job = JobRepository.project(row)
            left = max(start_time, rec.truncate_ms(rec.parse_time(job['created_at'])))
            finished = job['finished_at']
            right = min(end_time, rec.truncate_ms(rec.parse_time(finished)) + timedelta(milliseconds=1)) if finished else end_time
            if left < right:
                family = 'compaction' if job['kind'] == 'compaction' else 'consolidation'
                gaps.append(Gap(job['space_id'], family, left, right, 'maintenance_unbound'))
            return
        operations.extend(_rows(row, partitions[row['space_id']], cutoff))

    def collect(q):
        for scope in scopes:
            batch, after = (scope,), None
            while True:
                rows = q.maintenance_activity_jobs(batch, start, cutoff, PAGE_JOBS, after)
                keys = [(row['space_id'], row['enqueue_seq']) for row in rows]
                if keys != sorted(set(keys)) or (after is not None and keys and keys[0] <= after):
                    # A page that does not strictly advance would loop or repeat: fail closed.
                    raise ValueError('maintenance_activity_order')
                for row in rows:
                    fold(row)
                if len(rows) < PAGE_JOBS:
                    break
                after = (rows[-1]['space_id'], rows[-1]['enqueue_seq'])

    store.read(None, collect)
    return Projection(operations, tuple(gaps), tuple(usage), tuple(unknown))


async def read(store, generations, *, start, cutoff):
    """One bounded read transaction, plus safe operation shaping off-loop."""
    if not generations or cutoff <= start:
        return Projection([])
    scopes = tuple((space, _utc(generation.created_at), generation.gen, _utc(generation.started_at))
                   for space, generation in sorted(generations.items()))
    partitions = {space: generation.gen for space, generation in generations.items()}
    result = await offload_read(store, _snapshot, store, scopes, partitions, _utc(start), _utc(cutoff))
    gaps = list(result.gaps)
    for space, generation in generations.items():
        # Before a space existed it could not have produced an observation.
        left = max(start, rec.parse_time(generation.created_at))
        right = min(cutoff, generation.started_at)
        if left < right:
            gaps.extend(Gap(space, family, left, right, 'collection_not_started') for family in FAMILIES)
    return Projection(result.rows, tuple(gaps), result.usage, result.usage_unknown)
