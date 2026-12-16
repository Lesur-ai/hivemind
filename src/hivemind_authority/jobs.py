"""Durable job admission and per-space claims on the authority store."""
import json
import inspect
import re
from contextvars import ContextVar
from datetime import datetime, timedelta
from functools import wraps
from uuid import UUID, uuid4, uuid5
from hashlib import sha256
from typing import NamedTuple

from hivemind_identity.values import canonical_uuid

from .job_diagnostics import INTERVENTION, safe_diagnostic, safe_quarantine_counts, stops_retries
from .protocol import Audit, StoreError, canonical_utc, normalize_instant
from .repository import WORKER_EFFECT_TIMEOUT_SECONDS, validate_worker_space

BATCH_FAILURE_CODES = frozenset(('batch_llm_failed', 'batch_prompt_failed', 'batch_write_failed',
                                 'batch_refresh_failed', 'batch_finalization_failed',
                                 'batch_budget_exhausted', 'batch_budget_invalid'))
GC_REFUSAL_CODES = frozenset(('gc_reviewed_set_changed', 'eligible_set_proposal_required'))
JOB_ERROR_CODES = BATCH_FAILURE_CODES | GC_REFUSAL_CODES | frozenset(('provider_unavailable', 'inference_timeout', 'storage_unavailable',
                             'worker_failed', 'lease_expired', 'consolidation_partial',
                             'compaction_partial', 'gc_partial'))
# Per-attempt usage minutes (#2170): twelve hours of minutes, sixteen attempts.
USAGE_MINUTES = 720
USAGE_TERMS = 16


class SpaceActivity(NamedTuple):
    running: bool
    queued: int
    leased: bool
    mark: tuple


class JobExecutionError(Exception):
    """A deliberately bounded, non-sensitive reason for an execution failure."""
    def __init__(self, code, result, diagnostic=None):
        if (type(code) is not str or code not in BATCH_FAILURE_CODES | GC_REFUSAL_CODES | {'worker_failed'}
                or type(result) is not dict):
            raise ValueError('invalid job error')
        super().__init__(code)
        self.code, self.result = code, result
        # Closed description of the stop; never a permission to run again.
        self.diagnostic = safe_diagnostic(diagnostic)


class JobOwnershipConflict(StoreError):
    """A terminal refusal tied to one job; preserve the repository conflict code."""

    def __init__(self, reason):
        super().__init__('conflict')
        self.reason = reason


class _NoJob(Exception):
    pass


class _ExistingJob(Exception):
    def __init__(self, row):
        self.row = row


def valid_continuation(space, key):
    """A follow-up job's scan position: a key of this space's SHORT prefix (#3722)."""
    prefix = space + '/live/'
    return (type(key) is str and key.startswith(prefix) and len(key.encode('utf8')) <= 1024
            and '..' not in key.split('/') and not any(ord(char) < 32 or ord(char) == 127 for char in key))


_RAW_CLOCK = ContextVar('job_raw_clock', default=None)


def _with_raw_clock(method):
    """Retain the caller's physical sample while the transaction uses logical time."""
    signature = inspect.signature(method)
    @wraps(method)
    def call(self, *args, **kwargs):
        bound = signature.bind(self, *args, **kwargs)
        token = _RAW_CLOCK.set(bound.arguments['now'])
        try:
            return method(*bound.args, **bound.kwargs)
        finally:
            _RAW_CLOCK.reset(token)
    return call


class JobRepository:
    def __init__(self, store, *, clock=None):
        self.store, self.clock = store, clock

    def _fresh_if_behind(self, sampled, previous):
        if sampled >= previous or self.clock is None:
            return sampled
        current = self.clock()
        if not canonical_utc(current) or current is None or current < sampled:
            raise StoreError('conflict')
        return current

    @staticmethod
    def _safe_result(result, row, work):
        numeric = {'notes_processed', 'notes_total', 'bank_files_updated', 'batches_total', 'batches_completed',
                   'files_total', 'files_over_limit', 'total_size_before', 'total_size_after', 'files_applied_before_failure'}
        flags = {'recovery_required', 'apply_may_have_mutated'}
        safe = {k: v for k, v in result.items()
                if k in numeric and type(v) is int and 0 <= v <= 2**63-1
                or k in flags and type(v) is bool
                or k == 'status' and v in ('ok', 'error', 'partial', 'held', 'not_run')}
        if row['kind'] == 'consolidation':
            for key in ('isolated_batches', 'isolation_llm_tokens_used', 'failed_batch', 'failed_note'):
                value = result.get(key)
                if type(value) is int and 0 <= value <= 2**63-1:
                    safe[key] = value
            follow_up = result.get('follow_up_job_id')
            if type(follow_up) is str and re.fullmatch('consol_[0-9a-f]{32}', follow_up):
                safe['follow_up_job_id'] = follow_up
            counts = safe_quarantine_counts(result.get('quarantined_notes'))
            if counts:
                safe['quarantined_notes'] = counts
            reason = result.get('failure_reason')
            if type(reason) is str and reason in BATCH_FAILURE_CODES:
                safe['failure_reason'] = reason
                if reason == 'batch_write_failed' and result.get('failure_stage') in ('plan_validation', 'persistence'):
                    safe['failure_stage'] = result['failure_stage']
        if row['kind'] == 'consolidation' and type(result.get('auto_compaction')) is dict:
            report = result['auto_compaction']
            followup = JobRepository._safe_result(report, dict(row, kind='compaction'), work)
            status = report.get('status')
            if status in ('disabled', 'not_applicable', 'not_needed', 'cancelled'):
                followup['status'] = status
            reason = report.get('reason')
            # Older durable receipts can still contain the retired space step-up refusal,
            # or the caller refusal 1.7.0 wrote before every caller's job compacted (#2287).
            if reason in ('step_up_required', 'native_maintenance_unqualified', 'compaction_failed',
                          'direct_local_route_required', 'hivemind_state_corrupt'):
                followup['reason'] = reason
            preimage = report.get('preimage_id')
            if type(preimage) is str:
                from re import escape, fullmatch
                if fullmatch(escape(row['space_id']) +
                        r'/\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}(?:-[a-f0-9]{32})?', preimage):
                    followup['preimage_id'] = preimage
            if followup.get('status') in ('ok', 'error', 'partial', 'cancelled'):
                followup.update(JobRepository._compaction_timings(report))
            safe['auto_compaction'] = followup
        if row['kind'] == 'compaction':
            reason = result.get('failure_reason')
            if reason in ('compaction_prepare_failed', 'direct_local_route_required',
                          'compaction_preimage_source_read_failed', 'compaction_preimage_source_drift',
                          'compaction_preimage_capacity', 'compaction_preimage_backup_failed',
                          'compaction_preimage_backup_unverified', 'compaction_preimage_intent_unverified',
                          'compaction_apply_recovery_unverified', 'compaction_apply_reverted'):
                safe['failure_reason'] = reason
            if result.get('rollback_outcome') in ('not_needed', 'restored', 'unverified'):
                safe['rollback_outcome'] = result['rollback_outcome']
        if row['kind'] == 'gc' and result.get('reason') == 'selected_note_quarantined':
            safe['reason'] = 'selected_note_quarantined'
        keys = result.get('deleted_note_keys')
        if row['kind'] == 'gc' and keys is not None:
            selected = work['options']['selected_keys']
            prefix = row['space_id'] + '/live/'
            if (type(keys) is not list or len(keys) > 512 or len(set(keys)) != len(keys)
                    or any(type(key) is not str or not key.startswith(prefix)
                           or '/' in key[len(prefix):] or not key.endswith('.md') for key in keys)
                    or selected is not None and not set(keys) <= set(selected)):
                raise StoreError('constraint')
            safe['deleted_note_keys'] = keys
        return safe

    @staticmethod
    def _compaction_timings(report):
        """UTC start and end of an attempted compaction (#3121), or nothing.

        The observer writes ``datetime.isoformat()``; only its canonical UTC form
        is kept, so the sanitizer stays idempotent on what it stored.
        """
        try:
            started, finished = (normalize_instant(report[key]) for key in ('started_at', 'finished_at'))
        except (KeyError, ValueError, TypeError, OverflowError):
            return {}
        if not (canonical_utc(started) and canonical_utc(finished)) or started > finished:
            return {}
        return {'started_at': started, 'finished_at': finished}

    @staticmethod
    def _safe_progress(value):
        if type(value) is not dict:
            raise StoreError('input')
        phase = value.get('phase')
        if phase not in ('running', 'planned', 'batch_running', 'batch_retry_wait',
                         'batch_done', 'consolidated', 'compacting', 'failed'):
            raise StoreError('input')
        safe = {'phase': phase}
        for key in ('batch_size', 'notes_total', 'notes_done', 'batches_total', 'batches_done', 'current_batch'):
            if key in value:
                if type(value[key]) is not int or not 0 <= value[key] <= 2**63 - 1:
                    raise StoreError('input')
                safe[key] = value[key]
        return safe

    @staticmethod
    def activity_fields(value, kind):
        """Bounded observations kept outside the job status/result contract."""
        if type(value) is not dict:
            return {}
        compact = ('files_compacted', 'compacted_bytes_before', 'compacted_bytes_after')
        counts = compact if kind == 'compaction' else (
            'notes_total', 'notes_processed', 'notes_discarded_count', 'batches_total',
            'batches_completed', 'llm_attempts', 'llm_prompt_tokens', 'llm_completion_tokens',
        )
        safe = {key: v for key in counts if type(v := value.get(key)) is int and 0 <= v <= 2**63-1}
        if kind == 'gc' and value.get('gc_consolidation') is True:
            safe['gc_consolidation'] = True
        if kind == 'consolidation' and type(child := value.get('auto_compaction')) is dict:
            followup = JobRepository.activity_fields(child, 'compaction')
            for key in ('started_at', 'finished_at'):
                v = child.get(key)
                # Only UTC timings from the compaction observer; no receipt text.
                if type(v) is str and len(v) == 29 and v.endswith('+00:00'):
                    try:
                        if datetime.fromisoformat(v).isoformat(timespec='milliseconds') == v:
                            followup[key] = v
                    except ValueError:
                        pass
            if followup:
                safe['auto_compaction'] = followup
        return safe

    @staticmethod
    def _safe_author_refs(refs):
        # Match the native SHORT selection bound. Only local agent/owner IDs
        # or an unidentified source marker may be retained in progress.
        if type(refs) is not list or len(refs) > 512:
            raise StoreError('input')
        unique = set()
        for ref in refs:
            if ref is None:
                key = None
            else:
                if type(ref) is not list or len(ref) != 2:
                    raise StoreError('input')
                agent, owner = ref
                try:
                    key = (canonical_uuid(agent), canonical_uuid(owner) if owner is not None else None)
                except ValueError:
                    raise StoreError('input') from None
            if key in unique:
                raise StoreError('input')
            unique.add(key)
        return refs

    @staticmethod
    def safe_usage(value, *, through_limit=None):
        """One attempt's model tokens and MID file writes per minute (#2170), or ``None``.

        Kept in the payload's own ``usage`` key, never in ``progress``,
        ``result`` or ``activity``: older readers compare those to their
        sanitizers and must still read a newer row. Invalid usage is dropped,
        never raised: telemetry cannot fail a lease renewal or a job outcome.
        """
        try:
            through, final, minutes = value['through'], value['final'], value['minutes']
            if (not canonical_utc(through) or through is None or through_limit is not None and through > through_limit
                    or type(final) is not bool or type(minutes) is not list or len(minutes) > USAGE_MINUTES):
                return None
            last = int(datetime.fromisoformat(through).timestamp() // 60)
            clean, previous = [], None
            for item in minutes:
                if (type(item) is not list or len(item) != 6 or any(type(n) is not int or n < 0 for n in item)
                        or any(n > 2**63 - 1 for n in item[1:]) or previous is not None and item[0] <= previous
                        or item[0] > last):
                    return None
                clean.append(list(item))
                previous = item[0]
            safe = {'through': through, 'final': final, 'minutes': clean}
            first = value.get('from_minute')
            if first is not None:
                if type(first) is not int or not clean or first != clean[0][0]:
                    return None
                safe['from_minute'] = first
            return safe
        except (KeyError, TypeError, ValueError, OverflowError):
            return None

    def _with_usage(self, row, term, now, usage):
        safe = self.safe_usage(usage, through_limit=now) if usage is not None else None
        if safe is None:
            return row
        try:
            body = json.loads(row['payload'])
            held = body.get('usage')
            held = dict(held) if type(held) is dict else {}
            held[str(term)] = safe
            while len(held) > USAGE_TERMS:
                held.pop(min(held, key=lambda key: int(key) if key.isdigit() else -1))
            body['usage'] = held
            return dict(row) | {'payload': json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)}
        except (ValueError, TypeError):
            return row

    @_with_raw_clock
    def inference_budget(self, tenant, job_id, owner, term, now, operation, amount, *, sources=None):
        from .inference_budget import advance, BudgetError
        held = None
        def reserve(row, pending, _now):
            nonlocal held
            if row['kind'] != 'consolidation' or pending:
                raise StoreError('constraint')
            body = json.loads(row['payload'])
            if 'inference_budget' not in body:
                # An attempted historical job has no proof of spent inference.
                # Claim initializes only a previously unattempted row.
                raise BudgetError()
            previous_sources = body.get('inference_sources')
            next_sources = sources if operation == 'start' else previous_sources
            held = advance(body['inference_budget'], operation, amount,
                           before_sources=previous_sources, after_sources=next_sources)
            body['inference_budget'] = held
            if next_sources is not None:
                body['inference_sources'] = dict(next_sources)
            row['payload'] = json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
            return row
        self._owned_change(tenant, job_id, owner, term, now, 'job.inference_budget', reserve)
        return held

    @_with_raw_clock
    def consolidation_checkpoint(self, tenant, job_id, owner, term, now, operation, amount):
        from .consolidation_continuation import advance
        checkpoint = None
        def retain(row, pending, _now):
            nonlocal checkpoint
            if row['kind'] != 'consolidation' or pending:
                raise StoreError('constraint')
            body = json.loads(row['payload'])
            checkpoint = advance(body.get('continuation'), row['space_id'], operation, amount)
            body['continuation'] = checkpoint
            row['payload'] = json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
            return row
        self._owned_change(tenant, job_id, owner, term, now, 'job.continuation', retain)
        return checkpoint

    @_with_raw_clock
    def progress(self, tenant, job_id, owner, term, now, value):
        progress = self._safe_progress(value)
        authors = self._safe_author_refs(value['note_author_refs']) if 'note_author_refs' in value else None
        def update(row, _pending, now):
            if authors is not None and row['kind'] != 'consolidation':
                raise StoreError('input')
            body = json.loads(row['payload'])
            previous = body.get('progress', {'phase': 'running'})
            body['progress'] = {**self._safe_progress(previous), **progress}
            if authors is not None:
                body['progress']['note_author_refs'] = authors
            elif 'note_author_refs' in previous:
                body['progress']['note_author_refs'] = previous['note_author_refs']
            row['payload'] = json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
            return row
        return self._owned_change(tenant, job_id, owner, term, now, 'job.progress', update)

    @staticmethod
    def _committed_consolidation(row, result):
        return (row['kind'] == 'consolidation' and type(result) is dict
                and result.get('status') == 'ok' and type(result.get('notes_processed')) is int
                and result['notes_processed'] > 0)

    @_with_raw_clock
    def record_consolidation_result(self, tenant, job_id, owner, term, now, result, *, activity=None):
        """Retain committed work before the non-replayable maintenance window."""
        if (type(result) is not dict or result.get('status') != 'ok'
                or type(result.get('notes_processed')) is not int or result['notes_processed'] <= 0):
            raise StoreError('input')
        def update(row, _pending, now):
            if row['kind'] != 'consolidation':
                raise StoreError('input')
            body = json.loads(row['payload'])
            safe = self._safe_result(result, row, body['work'])
            if self._committed_consolidation(row, body.get('result')) and body['result'] != safe:
                raise StoreError('conflict')
            body['result'] = safe
            if 'continue_after' in result:
                # #3722: kept with the committed window, so every way this job
                # ends as succeeded (worker, claim recovery) queues the rest.
                self._follow_up(row, body, result['continue_after'])
                body['continue_after'] = result['continue_after']
            observed = self.activity_fields(activity, row['kind'])
            if observed:
                body['activity'] = observed
            row['payload'] = json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
            return row
        return self._owned_change(tenant, job_id, owner, term, now, 'job.consolidated', update)

    @staticmethod
    def _automatic_trigger(work):
        """The note-threshold trigger the worker admitted (#3121), or ``None``.

        Same shape check as the durable worker before it runs an automatic job;
        anything else is dropped, never raised, so completion cannot fail on it.
        """
        trigger, identity = work.get('trigger'), work.get('identity')
        if (type(trigger) is not dict or type(identity) is not dict
                or work.get('requested_by') != 'automatic' or work.get('selected') != ''
                or set(trigger) != {'kind', 'threshold', 'source', 'eligible_notes', 'space_created_at'}
                or trigger['kind'] != 'note_threshold' or trigger['source'] not in ('instance', 'space')
                or type(trigger['threshold']) is not int or not 1 <= trigger['threshold'] <= 2**63 - 1
                or type(trigger['eligible_notes']) is not int or not 0 <= trigger['eligible_notes'] <= 2**63 - 1
                or type(trigger['space_created_at']) is not str
                or trigger['space_created_at'] != identity.get('space_created_at')):
            return None
        return dict(trigger)

    @staticmethod
    def _completed_work(work, result):
        """Keep only status provenance, the admitted trigger and any GC keys already in the result."""
        kept = {key: work[key] for key in ('requested_by', 'selected', 'after') if key in work}
        trigger = JobRepository._automatic_trigger(work)
        if trigger is not None:
            kept['trigger'] = trigger
        if type(result) is dict and 'deleted_note_keys' in result:
            kept['options'] = {'selected_keys': list(result['deleted_note_keys'])}
        return kept

    @staticmethod
    def _plus(now, seconds):
        return (datetime.fromisoformat(now) + timedelta(seconds=seconds)).isoformat(
            timespec='microseconds').replace('+00:00', 'Z')

    @_with_raw_clock
    def acquire_worker(self, owner, now, *, lease_seconds, quarantine_seconds):
        if (type(owner) is not str or not owner or not canonical_utc(now) or now is None
                or type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600
                or type(quarantine_seconds) is not int or not WORKER_EFFECT_TIMEOUT_SECONDS <= quarantine_seconds <= 3600):
            raise StoreError('input')
        def acquire(tx, now):
            old = tx.get('worker_lease', (1,))
            if old is not None and old['lease_until'] > now:
                raise StoreError('worker_already_active')
            ready = now if old is None else max(old['not_before'], self._plus(old['lease_until'], quarantine_seconds))
            row = dict(singleton=1, worker_id=owner, term=1 if old is None else old['term'] + 1,
                       lease_until=self._plus(now, lease_seconds), not_before=ready, last_clock_at=_RAW_CLOCK.get())
            tx.put('worker_lease', row)
            return row
        return self._change(None, now, 'worker.acquire', owner, acquire)

    @_with_raw_clock
    def heartbeat_worker(self, owner, term, now, *, lease_seconds):
        if (type(owner) is not str or not owner or type(term) is not int or term < 1
                or not canonical_utc(now) or now is None or type(lease_seconds) is not int
                or not 1 <= lease_seconds <= 3600):
            raise StoreError('input')
        def renew(tx, now):
            old = tx.get('worker_lease', (1,))
            if old is None or old['worker_id'] != owner or old['term'] != term or old['lease_until'] <= now:
                raise StoreError('lease_lost')
            row = dict(old) | {'lease_until': max(old['lease_until'], self._plus(now, lease_seconds)),
                               'last_clock_at': _RAW_CLOCK.get()}
            tx.put('worker_lease', row)
            return row
        def check_raw(tx):
            old = tx.get('worker_lease', (1,))
            if old is not None and old['worker_id'] == owner and old['term'] == term:
                raw = self._fresh_if_behind(_RAW_CLOCK.get(), old['last_clock_at'])
                if raw < old['last_clock_at']:
                    raise StoreError('conflict')
                _RAW_CLOCK.set(raw)
        return self._change(None, now, 'worker.heartbeat', owner, renew, check_raw=check_raw)

    def check_worker(self, owner, term, now):
        """Check immediately before a physical effect; takeover risk is documented."""
        if (type(owner) is not str or not owner or type(term) is not int or term < 1
                or not canonical_utc(now) or now is None):
            raise StoreError('input')
        def check(q):
            row = q.get('worker_lease', (1,))
            tail = q.audit_tail()
            sampled = self._fresh_if_behind(now, row['last_clock_at']) if row is not None else now
            effective_now = max(sampled, tail['at_utc']) if tail else sampled
            if (row is None or row['worker_id'] != owner or row['term'] != term
                    or row['lease_until'] <= effective_now or sampled < row['last_clock_at']):
                raise StoreError('lease_lost')
            if row['not_before'] > effective_now:
                raise StoreError('worker_quarantined')
        return self.store.read(None, check)

    def check_worker_effect(self, owner, worker_term, job_id, job_term, event_id, key, content, operation, now):
        if (type(event_id) is not str or type(job_id) is not str or type(key) is not str
                or operation not in ('put', 'delete') or not canonical_utc(now) or now is None):
            raise StoreError('input')
        try:
            attempt_id = str(uuid5(UUID(event_id), 'attempted'))
            outcome_ids = (event_id, str(uuid5(UUID(event_id), 'refused')),
                           str(uuid5(UUID(event_id), 'uncertain')), str(uuid5(UUID(event_id), 'takeover')))
        except (ValueError, TypeError, AttributeError):
            raise StoreError('input') from None
        def check(q):
            worker, job, attempt, tail = (q.get('worker_lease', (1,)), q.worker_job(job_id),
                                           q.audit_event(attempt_id), q.audit_tail())
            sampled = self._fresh_if_behind(now, worker['last_clock_at']) if worker is not None else now
            effective = max(sampled, tail['at_utc']) if tail else sampled
            if (worker is None or worker['worker_id'] != owner or worker['term'] != worker_term
                    or worker['lease_until'] <= effective or worker['not_before'] > effective
                    or sampled < worker['last_clock_at']):
                raise StoreError('lease_lost')
            if (job is None or job['state'] != 'running' or job['lease_owner'] != owner
                    or job['lease_term'] != job_term or job['lease_until'] <= effective):
                raise StoreError('job_lease_lost')
            try:
                detail = json.loads(attempt['detail'])
                if (attempt['outcome'] != 'attempted' or attempt['target_id'] != key
                        or job['space_id'] != detail['space_id'] or detail['object_key'] != key
                        or detail['settles_event_id'] != event_id
                        or tuple(detail.get(k) for k in ('job_id', 'job_term', 'worker_id', 'worker_term'))
                           != (job_id, job_term, owner, worker_term)
                        or detail.get('effect', 'put') != operation
                        or operation == 'put' and (type(content) is not bytes
                            or detail['content_bytes'] != len(content)
                            or detail['content_sha256'] != sha256(content).hexdigest())
                        or any(q.audit_event(value) is not None for value in outcome_ids)):
                    raise ValueError
            except (ValueError, TypeError, KeyError):
                raise StoreError('constraint') from None
        return self.store.read(None, check)

    def get(self, tenant, job_id):
        """Return the internal tenant-scoped row; callers must authorize and project it."""
        if not all(type(value) is str and value for value in (tenant, job_id)):
            raise StoreError('input')
        return self.store.read(tenant, lambda q: q.get('jobs', (job_id,)))

    def status(self, tenant, job_id):
        """Project non-sensitive status; the API still must authorize space access."""
        row = self.get(tenant, job_id)
        if row is None:
            return None
        return self.project(row)

    @staticmethod
    def consolidation_interrupted(status):
        """Recognize the terminal record from an expired consolidation lease."""
        return (status['kind'] == 'consolidation' and status['state'] == 'dead_letter'
                and status['error_code'] == 'lease_expired')

    @staticmethod
    def project(row, *, include_author_refs=False):
        try:
            body = json.loads(row['payload'])
            created = body['created_at']
            started, finished = body.get('started_at'), body.get('finished_at')
            seen = body.get('last_seen_at')
            raw_seen = body.get('last_clock_at')
            error = body.get('error_code')
            result = body.get('result')
            progress = body.get('progress')
            budget = body.get('inference_budget')
            if 'inference_budget' in body:
                from .inference_budget import validate
                validate(budget)
            refs = None
            if type(progress) is dict and row['kind'] == 'consolidation':
                refs = progress.pop('note_author_refs', None)
            if progress is not None and progress != JobRepository._safe_progress(progress):
                raise ValueError
            if (type(body.get('work')) is not dict or not canonical_utc(created) or created is None
                    or started is not None and (not canonical_utc(started) or started < created)
                    or seen is not None and (not canonical_utc(seen) or started is None or seen < started)
                    or started is not None and (seen is None or not canonical_utc(raw_seen) or raw_seen is None or raw_seen > seen)
                    or finished is not None and (not canonical_utc(finished) or seen is None or finished < seen)
                    or row['state'] == 'running' and started is None
                    or row['state'] in ('queued', 'running') and finished is not None
                    or row['state'] in ('succeeded', 'failed', 'dead_letter') and finished is None
                    or error is not None and error not in JOB_ERROR_CODES or result is not None and
                    (type(result) is not dict or result != JobRepository._safe_result(result, row, body['work']))):
                raise ValueError
        except (ValueError, TypeError, KeyError, StoreError):
            raise StoreError('constraint') from None
        result = dict(job_id=row['job_id'], space_id=row['space_id'], kind=row['kind'],
                    state=row['state'], attempts=row['attempts'], created_at=created,
                    started_at=started, finished_at=finished, error_code=error, result=result)
        if progress is not None:
            result['progress'] = progress
        if budget is not None:
            result['inference_budget'] = budget
        # Optional and re-sanitized by this reader: a malformed or unrecognized
        # diagnostic is omitted and never invalidates the job read.
        diagnostic = safe_diagnostic(body.get('diagnostic'))
        if diagnostic is not None:
            result['diagnostic'] = diagnostic
        if include_author_refs and refs is not None and row['state'] != 'queued':
            try:
                result['note_author_refs'] = JobRepository._safe_author_refs(refs)
            except StoreError:
                pass  # Malformed optional attribution must not invalidate the job read.
        return result

    def space_activity(self, space, now):
        """One read of a space's jobs, for a process that does not run them.

        `leased` needs a live lease, so a crashed worker cannot hold the space.
        `mark` moves on every transition that may follow an effect: claim, retry,
        terminal state and lease expiry. `attempts` rules out ABA; heartbeats and
        progress leave it unchanged.
        """
        if type(space) is not str or not space or not canonical_utc(now) or now is None:
            raise StoreError('input')
        def read(q):
            active, latest = [], []
            for tenant in q.scan('tenants'):
                scoped = q.scoped(tenant['tenant_id'])
                active.extend(scoped.active_jobs_for_space(space))
                latest.extend(scoped.recent_jobs_for_space(space, 1))
            return active, latest
        def live(row):
            return row['state'] == 'running' and row['lease_until'] > now
        active, latest = self.store.read(None, read)
        return SpaceActivity(any(row['state'] == 'running' for row in active),
            sum(row['state'] == 'queued' for row in active), any(live(row) for row in active),
            (tuple(sorted((row['job_id'], row['state'], row['attempts'], live(row)) for row in active)),
             tuple(sorted((row['job_id'], row['state']) for row in latest))))

    def _change(self, tenant, now, action, target, change, *, check_raw=None):
        if not canonical_utc(now) or now is None:
            raise StoreError('input')
        for _ in range(8):
            audit = Audit(str(uuid4()), now, 'system', 'hivemind-worker', 'system',
                          'hivemind-worker', action, 'job', target, 'committed')
            def checked(tx):
                if check_raw is not None:
                    check_raw(tx)
                tail = tx.audit_tail()
                effective = max(now, _RAW_CLOCK.get(), tail['at_utc']) if tail is not None else max(now, _RAW_CLOCK.get())
                if effective != now and self.clock is None:
                    raise StoreError('conflict')
                # The store binds validation and audit to this same logical time.
                tx.store._set_operational_time(effective)
                return change(tx, effective)
            try:
                return self.store.operational_transact(audit, checked)
            except StoreError as error:
                if isinstance(error, JobOwnershipConflict) or str(error) != 'conflict':
                    raise
        raise StoreError('conflict')

    @_with_raw_clock
    def enqueue(self, tenant, job_id, space, kind, payload, now, *, coalesce=False, analytics_generation=None):
        if (not all(type(v) is str and v for v in (tenant, job_id, space, kind))
                or type(payload) is not dict or type(coalesce) is not bool or not canonical_utc(now) or now is None):
            raise StoreError('input')
        envelope = {'created_at': now, 'work': payload}
        if type(analytics_generation) is str and re.fullmatch('[0-9a-f]{32}', analytics_generation):
            envelope['analytics_generation'] = analytics_generation
        try:
            body = json.dumps(envelope, sort_keys=True,
                              separators=(',', ':'), ensure_ascii=False, allow_nan=False)
            if len(body.encode()) > (1024 * 1024 if kind == 'gc' else 16384):
                raise ValueError
        except (ValueError, TypeError):
            raise StoreError('input') from None
        row = dict(job_id=job_id, tenant_id=tenant, space_id=space, kind=kind,
                   state='queued', lease_owner=None, lease_until=None, lease_term=0,
                   attempts=0, payload=body)
        def put(tx, effective):
            scoped = tx.scoped(tenant)
            validate_worker_space(scoped.get('spaces', (space,)))
            if scoped.get('jobs', (job_id,)) is not None:
                raise StoreError('input')
            if coalesce:
                for existing in scoped.active_jobs_for_space(space):
                    if existing['kind'] != kind or existing['state'] != 'queued':
                        continue
                    try:
                        if json.loads(existing['payload'])['work'] == payload:
                            raise _ExistingJob(dict(existing))
                    except (ValueError, TypeError, KeyError):
                        raise StoreError('constraint') from None
            admitted_body = json.loads(row['payload']) | {'created_at': effective}
            admitted = row | {'enqueue_seq': tx.last_job_sequence() + 1,
                              'payload': json.dumps(admitted_body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)}
            scoped.put('jobs', admitted)
            return admitted
        try:
            return self._change(tenant, now, 'job.enqueue', job_id, put)
        except _ExistingJob as existing:
            return existing.row

    @_with_raw_clock
    def claim(self, tenant, owner, now, *, lease_seconds, kinds=None, worker_term=None, candidate=None):
        if (type(owner) is not str or not owner or type(lease_seconds) is not int
                or not 1 <= lease_seconds <= 3600 or not canonical_utc(now) or now is None
                or worker_term is not None and (type(worker_term) is not int or worker_term < 1)
                or kinds is not None and (type(kinds) is not tuple or not kinds
                    or any(type(kind) is not str or not kind for kind in kinds))
                or candidate is not None and (type(candidate) is not tuple or len(candidate) != 2
                    or any(type(value) is not str or not value for value in candidate))):
            raise StoreError('input')
        def take(tx, now):
            until = self._plus(now, lease_seconds)
            if worker_term is not None:
                worker = tx.get('worker_lease', (1,))
                if (worker is None or worker['worker_id'] != owner or worker['term'] != worker_term
                        or worker['lease_until'] <= now or worker['not_before'] > now
                        or _RAW_CLOCK.get() < worker['last_clock_at']):
                    raise StoreError('lease_lost')
            scoped = tx.scoped(tenant)
            chosen = scoped.next_job(now, kinds, consolidation_cutoff=_RAW_CLOCK.get(), candidate=candidate)
            if chosen is None:
                raise _NoJob
            try:
                body = json.loads(chosen['payload'])
                created = body['created_at']
                if not canonical_utc(created) or created is None or type(body['work']) is not dict:
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                raise StoreError('constraint') from None
            started = body.get('started_at', now)
            seen = body.get('last_seen_at', started)
            if (not canonical_utc(started) or started is None or not canonical_utc(seen)
                    or seen is None or started < created or seen < started or now < seen):
                raise StoreError('conflict')
            if chosen['kind'] == 'consolidation' and chosen['state'] == 'running':
                # A full MID result is never a prefix. Historical jobs lack
                # the new native continuation proof and keep their no-replay
                # policy. The eligible query still bars unsettled effects.
                # An earlier stop is not a description of this new attempt.
                body.pop('diagnostic', None)
                if self._committed_consolidation(chosen, body.get('result')):
                    follow_up = self._take_follow_up(chosen, body, None)
                    result = self._safe_result(body['result'], chosen, body['work'])
                    result['auto_compaction'] = {'status': 'cancelled', 'recovery_required': True}
                    if follow_up is not None:
                        result['follow_up_job_id'] = follow_up['job_id']
                    body.update(result=result, work=self._completed_work(body['work'], result))
                    body.pop('error_code', None)
                    state = 'succeeded'
                elif 'continuation' not in body:
                    body['error_code'] = 'lease_expired'
                    state = 'dead_letter'
                else:
                    from .consolidation_continuation import validate
                    from .inference_budget import validate as validate_budget
                    validate(body['continuation'], chosen['space_id'])
                    validate_budget(body.get('inference_budget'))
                    state = None
                if state is not None:
                    body.update(finished_at=now, last_seen_at=now)
                    updated = dict(chosen) | {'state': state, 'lease_owner': None, 'lease_until': None,
                        'payload': json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)}
                    scoped.put('jobs', updated)
                    if state == 'succeeded':
                        self._insert_follow_up(tx, scoped, follow_up, now)
                    return None
            if chosen['kind'] == 'compaction' and chosen['attempts']:
                # Compaction has no per-job replay journal. Even settled
                # effects may represent a partially or fully applied pass.
                try:
                    from .effect_window import has_attempt
                    attempted = has_attempt(tx, chosen['job_id'])
                except (ValueError, TypeError, KeyError, AttributeError):
                    raise StoreError('audit') from None
                if attempted:
                    body.pop('diagnostic', None)
                    body.update(error_code='compaction_partial', finished_at=now, last_seen_at=now,
                                result={'status': 'partial', 'recovery_required': True,
                                        'apply_may_have_mutated': True})
                    updated = dict(chosen) | {'state': 'dead_letter', 'lease_owner': None, 'lease_until': None,
                        'payload': json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)}
                    scoped.put('jobs', updated)
                    return None
            if chosen['attempts'] >= 3:
                body = json.loads(chosen['payload'])
                body.pop('diagnostic', None)
                body['error_code'], body['finished_at'], body['last_seen_at'] = 'lease_expired', now, now
                updated = dict(chosen) | {'state': 'dead_letter', 'lease_owner': None, 'lease_until': None,
                    'payload': json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)}
                scoped.put('jobs', updated)
                return None
            body.setdefault('started_at', now)
            if chosen['kind'] == 'consolidation' and not chosen['attempts'] and 'inference_budget' not in body:
                from .inference_budget import empty_budget
                body['inference_budget'] = empty_budget()
            if (chosen['kind'] == 'consolidation' and not chosen['attempts']
                    and worker_term is not None and 'identity' in body['work'] and 'continuation' not in body):
                from .consolidation_continuation import empty
                body['continuation'] = empty()
            if chosen['kind'] == 'consolidation' and type(body.get('progress')) is dict:
                body['progress'].pop('note_author_refs', None)
            body['last_seen_at'] = now
            body['last_clock_at'] = _RAW_CLOCK.get()
            updated = dict(chosen) | {'state': 'running', 'lease_owner': owner, 'lease_until': until,
                'lease_term': chosen['lease_term'] + 1, 'attempts': chosen['attempts'] + 1,
                'payload': json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)}
            scoped.put('jobs', updated)
            return updated | {'recovery_required': False}
        def check_raw(tx):
            if worker_term is None:
                return
            worker = tx.get('worker_lease', (1,))
            if worker is not None and worker['worker_id'] == owner and worker['term'] == worker_term:
                raw = self._fresh_if_behind(_RAW_CLOCK.get(), worker['last_clock_at'])
                if raw < worker['last_clock_at']:
                    raise StoreError('lease_lost')
                _RAW_CLOCK.set(raw)
        try:
            return self._change(None, now, 'job.claim', tenant, take, check_raw=check_raw)
        except _NoJob:
            return None

    def _owned_change(self, tenant, job_id, owner, term, now, action, change, *, follow=None):
        if (type(job_id) is not str or not job_id or type(owner) is not str or not owner
                or type(term) is not int or term < 1):
            raise StoreError('input')
        def update(tx, now):
            scoped = tx.scoped(tenant)
            row = scoped.get('jobs', (job_id,))
            if (row is None or row['state'] != 'running' or row['lease_owner'] != owner
                    or row['lease_term'] != term or row['lease_until'] <= now):
                raise JobOwnershipConflict('lease_lost')
            # A heartbeat only renews the lease and nothing reads a pending count
            # from it, while the count walks every unsettled-effect candidate the
            # space has ever recorded. Done under the writer lock every
            # lease/3 seconds, that walk outlasted the busy timeout of the
            # worker's own settlement append (#3133, #3162). Its result
            # therefore carries no `recovery_required`; the terminal writes and
            # dispatch keep their checks.
            pending = None if action == 'job.heartbeat' else tx.audit_count(
                None, row['space_id'], '1970-01-01T00:00:00.000000Z',
                outcomes=('attempted', 'uncertain'), unsettled_only=True, job_id=job_id)[0]
            if pending and action in ('job.fail', 'job.succeed'):
                raise JobOwnershipConflict('effect_unsettled')
            try:
                body = json.loads(row['payload'])
                seen = body['last_seen_at']
                if not canonical_utc(seen) or seen is None or now < seen:
                    raise ValueError
                body['last_seen_at'] = now
                body['last_clock_at'] = _RAW_CLOCK.get()
            except (ValueError, TypeError, KeyError):
                raise StoreError('conflict') from None
            row = dict(row) | {'payload': json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)}
            updated = change(row, bool(pending), now)
            scoped.put('jobs', updated)
            if follow is not None:
                follow(tx, scoped, updated, now)
            return updated if pending is None else updated | {'recovery_required': pending > 0}
        def check_raw(tx):
            row = tx.scoped(tenant).get('jobs', (job_id,))
            if row is not None and row['state'] == 'running' and row['lease_owner'] == owner and row['lease_term'] == term:
                try:
                    previous = json.loads(row['payload'])['last_clock_at']
                    if not canonical_utc(previous) or previous is None:
                        raise ValueError
                    raw = self._fresh_if_behind(_RAW_CLOCK.get(), previous)
                    if raw < previous:
                        raise ValueError
                    _RAW_CLOCK.set(raw)
                except (ValueError, TypeError, KeyError):
                    raise StoreError('conflict') from None
        return self._change(None, now, action, job_id, update, check_raw=check_raw)

    @_with_raw_clock
    def heartbeat(self, tenant, job_id, owner, term, now, *, lease_seconds, usage=None):
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600 or not canonical_utc(now) or now is None:
            raise StoreError('input')
        def renew(row, pending, now):
            row['lease_until'] = max(row['lease_until'], self._plus(now, lease_seconds))
            return self._with_usage(row, term, now, usage)
        return self._owned_change(tenant, job_id, owner, term, now, 'job.heartbeat', renew)

    @_with_raw_clock
    def hold(self, tenant, job_id, owner, term, now, diagnostic):
        """Record why a job this worker still owns cannot be closed.

        The job stays running: an unsettled effect refuses its terminal write.
        Only an intervention cause is accepted. The job lease ends now (#3133):
        the handler has returned, so no effect of this attempt can start any
        more, and the owning worker may settle its own effects once the
        physical deadline after this point has passed. The row stays with its
        owner and term; a claim still refuses it while an effect is unsettled.
        """
        stop = safe_diagnostic(diagnostic)
        if stop is None or stop['category'] != INTERVENTION:
            raise StoreError('input')
        def update(row, _pending, now):
            body = json.loads(row['payload'])
            body['diagnostic'] = stop
            row['payload'] = json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
            row['lease_until'] = now
            return row
        return self._owned_change(tenant, job_id, owner, term, now, 'job.hold', update)

    @_with_raw_clock
    def fail(self, tenant, job_id, owner, term, now, error_code, *, result=None, activity=None, cancelled=False,
             usage=None, diagnostic=None):
        if (type(error_code) is not str or error_code not in JOB_ERROR_CODES or error_code == 'lease_expired'
                or result is not None and type(result) is not dict):
            raise StoreError('input')
        # An invalid or unrecognized diagnostic is dropped; the failure is still recorded.
        stop = safe_diagnostic(diagnostic)
        follow_up = None
        def finish(row, _pending, now):
            nonlocal follow_up
            try:
                body = json.loads(row['payload'])
                if type(body) is not dict or type(body.get('work')) is not dict:
                    raise ValueError
            except (ValueError, TypeError):
                raise StoreError('constraint') from None
            checkpoint = body.get('result')
            committed = self._committed_consolidation(row, checkpoint)
            preserved_mid = committed and 'continuation' in body
            effective_error, effective_result = error_code, result
            if preserved_mid:
                # A full native MID result is durable; only its follow-up
                # failed. A partial prefix cannot satisfy this predicate.
                effective_result = dict(checkpoint, auto_compaction=(
                    result['auto_compaction'] if type(result) is dict and type(result.get('auto_compaction')) is dict
                    else {'status': 'cancelled', 'recovery_required': True}))
            elif committed:
                effective_error = 'consolidation_partial'
                effective_result = dict(checkpoint, status='partial', recovery_required=True,
                    auto_compaction={'status': 'partial', 'recovery_required': True})
                if result is not None:
                    effective_result.update(result)
                effective_result['status'] = 'partial'
            body['error_code'] = effective_error
            body.pop('result', None)
            if preserved_mid:
                follow_up = self._take_follow_up(row, body, None)
                if follow_up is not None:
                    effective_result = dict(effective_result, follow_up_job_id=follow_up['job_id'])
            else:
                body.pop('continue_after', None)
            if effective_result is not None:
                body['result'] = self._safe_result(effective_result, row, body['work'])
            if preserved_mid:
                body.pop('error_code', None)
                body['work'] = self._completed_work(body['work'], body['result'])
            body.pop('diagnostic', None)
            if stop is not None:
                body['diagnostic'] = stop
            # A recognized deterministic cause would stop the same way again:
            # close the job now instead of spending the remaining attempts.
            # An unknown or transient cause keeps the bounded retry policy.
            terminal = (committed or row['attempts'] >= 3 or effective_error in GC_REFUSAL_CODES
                        or effective_error in ('batch_budget_exhausted', 'batch_budget_invalid')
                        or effective_error in ('consolidation_partial', 'compaction_partial', 'gc_partial')
                        or stops_retries(stop))
            if terminal:
                body['finished_at'] = now
                retained = self.activity_fields(body.get('activity'), row['kind']) if committed else {}
                observed = retained | self.activity_fields(activity, row['kind'])
                if cancelled is True and not committed:
                    observed['cancelled'] = True
                if observed:
                    body['activity'] = observed
            elif row['kind'] == 'consolidation' and type(body.get('progress')) is dict:
                body['progress'].pop('note_author_refs', None)
            row.update(state='succeeded' if preserved_mid else 'dead_letter' if terminal else 'queued', lease_owner=None,
                       lease_until=None, payload=json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False))
            return self._with_usage(row, term, now, usage)
        def queue(tx, scoped, _updated, now):
            self._insert_follow_up(tx, scoped, follow_up, now)
        return self._owned_change(tenant, job_id, owner, term, now, 'job.fail', finish, follow=queue)

    @_with_raw_clock
    def succeed(self, tenant, job_id, owner, term, now, result=None, *, activity=None, usage=None):
        # Store bounded aggregates, never source text or provider output.
        if result is not None and type(result) is not dict:
            raise StoreError('input')
        after = None if result is None else result.get('continue_after')
        follow_up = None
        def finish(row, _pending, now):
            nonlocal follow_up
            try:
                body = json.loads(row['payload'])
                if type(body) is not dict:
                    raise ValueError
            except (ValueError, TypeError):
                raise StoreError('constraint') from None
            body.pop('error_code', None)
            body.pop('diagnostic', None)
            body['finished_at'] = now
            body.pop('result', None)
            follow_up = self._take_follow_up(row, body, after)
            if result is not None:
                body['result'] = self._safe_result(result if follow_up is None else
                    dict(result, follow_up_job_id=follow_up['job_id']), row, body['work'])
            observed = self.activity_fields(activity, row['kind'])
            if observed:
                body['activity'] = observed
            body['work'] = self._completed_work(body['work'], body.get('result'))
            row.update(state='succeeded', lease_owner=None, lease_until=None,
                       payload=json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False))
            return self._with_usage(row, term, now, usage)
        def queue(tx, scoped, _updated, now):
            self._insert_follow_up(tx, scoped, follow_up, now)
        return self._owned_change(tenant, job_id, owner, term, now, 'job.succeed', finish, follow=queue)

    @classmethod
    def _take_follow_up(cls, row, body, after):
        """The follow-up row for this job's remaining backlog, or ``None`` (#3722).

        ``after`` comes from the worker's result; otherwise the cursor
        recorded with the committed window. Either way it is consumed here,
        before the job's work is reduced to its completed form.
        """
        recorded = body.pop('continue_after', None)
        cursor = recorded if after is None else after
        return None if cursor is None else cls._follow_up(row, body, cursor)

    @staticmethod
    def _insert_follow_up(tx, scoped, follow_up, now):
        if follow_up is None:
            return
        if scoped.get('jobs', (follow_up['job_id'],)) is not None:
            raise StoreError('constraint')
        envelope = json.loads(follow_up['payload']) | {'created_at': now}
        scoped.put('jobs', follow_up | {'enqueue_seq': tx.last_job_sequence() + 1, 'payload': json.dumps(
            envelope, sort_keys=True, separators=(',', ':'), ensure_ascii=False)})

    @staticmethod
    def _follow_up(row, body, after):
        """The queued job that continues a consolidation backlog (#3722).

        Same captured identity and selection; admission, authority and the
        space checks run again when it is claimed. It is never coalesced or
        refused for the queue length: it is the rest of admitted work.
        """
        work = body.get('work')
        if (row['kind'] != 'consolidation' or type(work) is not dict
                or set(work) - {'after'} != {'identity', 'selected', 'requested_by'}
                or type(after) is not str or after and not valid_continuation(row['space_id'], after)):
            raise StoreError('input')
        envelope = {'work': {k: work[k] for k in ('identity', 'selected', 'requested_by')} | {'after': after},
                    'continues': row['job_id']}
        if type(body.get('analytics_generation')) is str:
            envelope['analytics_generation'] = body['analytics_generation']
        return dict(job_id='consol_' + uuid4().hex, tenant_id=row['tenant_id'], space_id=row['space_id'],
                    kind='consolidation', state='queued', lease_owner=None, lease_until=None, lease_term=0,
                    attempts=0, payload=json.dumps(envelope, sort_keys=True, separators=(',', ':'), ensure_ascii=False))
