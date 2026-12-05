"""STATS-2/STATS-3 observations at actual transitions.

Hooks do no I/O, hold no business authority and never affect business work.
"""
from __future__ import annotations

import asyncio
import functools
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone

from .. import analytics
from . import records as rec

# Only reviewed machine codes. Never persist arbitrary provider/result text.
ERRORS = frozenset({
    'consolidation_cancelled', 'consolidation_crashed', 'partial_consolidation',
    'batch_refresh_failed', 'batch_prompt_failed', 'batch_llm_failed',
    'metadata_update_failed', 'note_delete_failed', 'exact_selection_truncated',
    'native_settlement_refused', 'invalid_response', 'invalid_normal_schema',
    'batch_validation_failed', 'batch_write_failed', 'batch_snapshot_failed',
    'native_provenance_refused', 'batch_finalization_failed', 'note_finalization_plan_failed',
})
_inference_activity = ContextVar('analytics_consolidation_activity', default=None)
job_observation = ContextVar('analytics_durable_job_observation', default=None)
JOB_BIND_TIMEOUT_SECONDS = .25


def observe_job(values):
    activity = job_observation.get()
    if activity is not None:
        activity.update(values)


async def durable_generation(space, incarnation):
    """Best-effort binding at admission; never infer a generation from clocks."""
    writer = analytics.get_writer()
    if writer is None:
        return None
    try:
        registry = writer.registry
        epoch = registry.lifecycle_epoch(space)
        async with asyncio.timeout(JOB_BIND_TIMEOUT_SECONDS):
            gen = await registry.for_write(space)
            current = await registry.read(space) if gen is not None else None
            if (current is not None and current.gen == gen and current.closed_at is None
                    and rec.parse_time(current.created_at) == rec.parse_time(incarnation)
                    and analytics.get_writer() is writer and registry.lifecycle_epoch(space) == epoch):
                return gen
    except Exception:
        pass
    return None


@contextmanager
def track_inference(activity):
    token = _inference_activity.set(activity)
    try:
        yield
    finally:
        _inference_activity.reset(token)


async def observe_completion(complete, *args, **kwargs):
    """Observe actual normalized batch/dedup dispatches in the current operation."""
    activity = _inference_activity.get()
    if activity is not None:
        activity.attempts += 1
    result = await complete(*args, **kwargs)
    if activity is not None:
        # A raised or missing-usage completion leaves seen < attempts. No total
        # is then published as if the missing calls consumed zero tokens.
        try:
            for field, attr in [('llm_prompt_tokens', 'input_tokens'),
                                ('llm_completion_tokens', 'output_tokens')]:
                value = getattr(result, attr, None)
                if type(value) is int and value >= 0:
                    activity.usage[field] += value
                    activity.usage_seen[field] += 1
        except Exception:
            pass
    return result


# ── #2170: model tokens and MID file writes of a space's own work ─────
# Counted where the work happens, once: in a durable job of the worker on the
# job attempt's counters (persisted with its heartbeats), else on the writer of
# this process (a per-space sample). Without either nothing is counted, and
# nothing is claimed: the read reports those minutes as not collected.
_usage_space = ContextVar('analytics_usage_space', default=None)
job_usage = ContextVar('analytics_durable_job_usage', default=None)


@contextmanager
def usage_space(space):
    token = _usage_space.set(space)
    try:
        yield
    finally:
        _usage_space.reset(token)


def usage_scope(method):
    """Bind the space of a consolidator entry point (``space_id``) to its model calls."""
    @functools.wraps(method)
    async def call(self, *args, **kwargs):
        with usage_space(kwargs.get('space_id', args[0] if args else None)):
            return await method(self, *args, **kwargs)
    return call


def _call_tokens(result):
    prompt, completion = getattr(result, 'input_tokens', None), getattr(result, 'output_tokens', None)
    if type(prompt) is int and prompt >= 0 and type(completion) is int and completion >= 0:
        return prompt, completion
    return None


def observe_usage(result=None, *, space=None, failed=False, files=0, uncertain=0):
    """Count one finished model call, or MID file writes, of a space (#2170).

    ``result`` is a completed chat result. ``failed`` is a call that raised once
    it reached the provider: what it cost is unknown, so its minute never reports
    tokens. A result without integer input and output tokens is unknown too.
    ``uncertain`` counts MID writes that raised or were cancelled and may have
    persisted: their minute's file count is unknown, never under-counted.
    Observational only: never raises, never awaits.
    """
    try:
        if failed or result is not None:
            tokens = None if failed else _call_tokens(result)
            counts = (0, 0, 1, 0, 0) if tokens is None else (*tokens, 0, 0, 0)
        elif type(files) is int and files > 0:
            counts = (0, 0, 0, files, 0)
        elif type(uncertain) is int and uncertain > 0:
            counts = (0, 0, 0, 0, uncertain)
        else:
            return
        sink = job_usage.get()
        if sink is not None:
            sink.add(counts)
            return
        space = space if space is not None else _usage_space.get()
        meter = getattr(analytics.get_writer(), 'usage', None)
        if meter is not None and type(space) is str:
            meter.add(space, counts)
    except Exception:
        pass


# ── #2171: agent reads of SHORT, MID and LONG ─────────────────────────
# Canonical tool name -> tier index in ``records.READ_TIERS``. Aliases share the
# handler and the canonical name of the exposure gate. Every other tool,
# ``space_rules`` included, is not a memory read.
READ_TOOLS = {
    'short_read': 0, 'short_search': 0,
    'mid_read': 1, 'mid_read_all': 1, 'mid_list': 1, 'space_summary': 1,
    'long_query': 2,
}
# Set for the duration of a call made through the Portal tool proxy
# (``call_tool_direct``): the Portal's views are not agent reads.
portal_call = ContextVar('analytics_portal_call', default=False)


def observe_read(name, space, result):
    """Count one successful agent read of a memory tier (#2171).

    Counted only when the handler answered ``status: "ok"``, outside the Portal
    proxy and for a credential that is not a browser session (admitted on the
    Portal routes only, never on MCP). In memory only: no I/O, no await, no
    lock; never raises. A read that cannot be counted is a counted drop, so its
    window is unknown, never short.
    """
    tier = READ_TOOLS.get(name)
    if tier is None:
        return
    writer = None
    try:
        if portal_call.get() or type(result) is not dict or result.get('status') != 'ok':
            return
        writer = analytics.get_writer()
        if writer is None or type(space) is not str:
            return
        from ...auth.context import get_effective_token_info, is_browser
        if is_browser(get_effective_token_info()):
            return
        writer.usage.count_read(space, tier)
    except Exception:
        try:
            if writer is not None:
                writer._drop(space if type(space) is str and rec.SPACE_ID_RE.fullmatch(space)
                             else rec.INSTANCE_SCOPE, writer._now())
        except Exception:
            pass


class JobUsage:
    """Per-minute counters of one durable job attempt, reported with its heartbeats (#2170).

    Minutes are epoch minutes of the worker clock. A report covers every call
    finished up to ``through``; only the newest :data:`MAX_MINUTES` minutes are
    kept, the report then names the first kept minute so older ones read as unknown.
    """
    MAX_MINUTES = 720

    def __init__(self, clock=None):
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.minutes = {}

    def add(self, counts):
        minute = int(self._clock().timestamp() // 60)
        row = self.minutes.get(minute)
        if row is None:
            row = self.minutes[minute] = [0, 0, 0, 0, 0]
        for index, value in enumerate(counts):
            row[index] += value

    def report(self, through, *, final=False):
        try:
            items = sorted(self.minutes.items())
            report = {'through': through, 'final': final is True,
                      'minutes': [[minute, *row] for minute, row in items[-self.MAX_MINUTES:]]}
            if len(items) > self.MAX_MINUTES:
                report['from_minute'] = report['minutes'][0][0]
            return report
        except Exception:
            return None


MEASURES = ('notes_total', 'notes_processed', 'notes_discarded_count',
            'batches_total', 'batches_completed')


def outcome(result):
    if result.get('failure_reason') == 'consolidation_cancelled':
        return 'cancelled'
    if result.get('status') == 'ok':
        return 'no_action' if result.get('notes_total') == 0 else 'succeeded'
    return 'partial' if result.get('status') == 'partial' else 'failed'


class InferenceActivity:
    """Collect bounded usage independently of the presence of a writer."""
    def __init__(self):
        self.attempts = 0
        self.usage = {'llm_prompt_tokens': 0, 'llm_completion_tokens': 0}
        self.usage_seen = dict.fromkeys(self.usage, 0)

    def measures(self):
        return {key: value if self.attempts > 0 and self.usage_seen[key] == self.attempts else None
                for key, value in self.usage.items()}

    def observe_job(self, result):
        result = result if type(result) is dict else {}
        observe_job({
            **{k: count(result.get(k)) for k in MEASURES},
            **self.measures(), 'llm_attempts': self.attempts,
        })


class ConsolidationActivity(InferenceActivity):
    """One logical operation, with real LLM calls counted independently."""
    def __init__(self, space, op, requested_by=None, *, origin='manual', queued_at=None):
        super().__init__()
        self.space, self.op, self.requested_by = space, op, requested_by
        self.origin, self.queued_at = origin, queued_at
        self.started_at = None
        self.rev = 0
        self.writer = analytics.get_writer()
        self.epoch = self.writer.registry.lifecycle_epoch(space) if self.writer is not None else None
        self.progress = {}

    def observe_progress(self, progress):
        for source, dest in [('notes_total', 'notes_total'), ('notes_done', 'notes_processed'),
                             ('batches_total', 'batches_total'), ('batches_done', 'batches_completed')]:
            if type(progress.get(source)) is int and progress[source] >= 0:
                self.progress[dest] = progress[source]

    def record(self, state, *, started_at=None, finished_at=None, result=None):
        # Everything here is observational. A malformed producer must not change
        # the business outcome, even before the schema builder is reached.
        try:
            if (self.writer is None or self.writer is not analytics.get_writer()
                    or self.writer.registry.lifecycle_epoch(self.space) != self.epoch):
                return
            self.rev += 1
            if started_at is not None:
                self.started_at = started_at
            result = result if type(result) is dict else {}
            measures = {name: result.get(name, self.progress.get(name)) for name in MEASURES}
            measures = {k: v if type(v) is int and v >= 0 else None for k, v in measures.items()}
            measures.update(self.measures())
            code = result.get('failure_reason')
            code = code if type(code) is str and code in ERRORS else ('consolidation_failed' if state in {'failed', 'partial'} else None)
            analytics.emit(rec.operation, space=self.space, family='consolidation', op=self.op,
                 rev=self.rev, state=state, origin=self.origin, requested_by=self.requested_by,
                 queued_at=self.queued_at, started_at=self.started_at, finished_at=finished_at,
                 error=code, attempts=self.attempts, measures=measures)
        except Exception:
            pass


async def observe_gc_consolidation(consolidator, space, **options):
    """Wrap only an admitted GC consolidator call, legacy or native.

    Notices, scans, delete-only, conflicts and pre-gate refusals stay outside.
    The existing caller keeps all mutation/authorization/recovery authority.
    """
    if job_observation.get() is not None:
        # The enclosing durable GC job is the operation. Emitting here would
        # describe only its consolidation substep and count the job twice.
        usage = InferenceActivity()
        observe_job({'gc_consolidation': True})
        result = None
        try:
            with track_inference(usage):
                result = await consolidator.consolidate(space, **options)
                return result
        finally:
            usage.observe_job(result)

    observation = ConsolidationActivity(space, "gc_" + uuid.uuid4().hex,
                                        origin="gc", queued_at=rec.utc_now())
    observation.record("queued")
    observation.record("running", started_at=rec.utc_now())

    async def progress(fields):
        observation.observe_progress(fields)

    try:
        with track_inference(observation):
            result = await consolidator.consolidate(space, progress_callback=progress, **options)
    except BaseException as exc:
        cancelled = isinstance(exc, asyncio.CancelledError)
        observation.record("cancelled" if cancelled else "failed", finished_at=rec.utc_now(),
                           result={"failure_reason": "consolidation_cancelled" if cancelled else "consolidation_crashed"})
        raise
    observation.record(outcome(result), finished_at=rec.utc_now(), result=result)
    return result


archive_submission = ContextVar("analytics_archive_submission", default=False)


def count(value):
    return value if type(value) is int and value >= 0 else None


def time_value(value):
    try:
        return rec.iso(value) if type(value) is datetime else rec.iso(rec.parse_time(value))
    except (ValueError, TypeError):
        return None


def destination(url, memory):
    """One opaque destination for shared bindings; never hash/store a bearer."""
    url = url.rstrip('/')
    for suffix in ('/mcp', '/sse'):
        if url.endswith(suffix):
            url = url[:-len(suffix)]
    return rec.record_id('long_destination', url, memory)


def compaction_totals(result):
    files = result.get('files')
    if type(files) is not list or result.get('status') not in ('ok', 'not_needed'):
        return {}
    selected = [f for f in files if type(f) is dict and 'compacted_size' in f]
    # Success receipts mark candidates only after verified apply/readback.
    if not all(count(f.get('size')) is not None and count(f.get('compacted_size')) is not None
               and type(f.get('result_sha256')) is str for f in selected):
        return {}
    return dict(files_compacted=len(selected), compacted_bytes_before=sum(f['size'] for f in selected),
                compacted_bytes_after=sum(f['compacted_size'] for f in selected))


def compaction(space, op, result, *, origin, parent=None, started_at=None, requested_by=None, binding=None):
    try:
        status = result.get('status')
        if result.get('dry_run') is True or status=='conflict':
            return
        state = {'disabled':'skipped', 'not_applicable':'skipped', 'not_run':'skipped',
                 'not_needed':'no_action', 'ok':'succeeded', 'partial':'partial',
                 'error':'failed', 'cancelled':'cancelled'}.get(status, 'unknown')
        if status == 'ok' and result.get('files_over_limit') == 0:
            state = 'no_action'
        reason = {'disabled':'policy_disabled', 'not_applicable':'route',
                  'not_run':'route'}.get(status)
        if state == 'partial' and result.get('recovery_required') is True:
            reason = 'recovery_required'
        analytics.emit(rec.operation, binding=binding, space=space, family='compaction', op=op, rev=1,
             state=state, origin=origin, parent=parent, requested_by=requested_by or None,
             started_at=time_value(result.get('started_at') or started_at),
             finished_at=time_value(result.get('finished_at')) or rec.iso(rec.utc_now()),
             reason=reason, measures=dict(files_examined=count(result.get('files_total')),
                 files_over_limit=count(result.get('files_over_limit')),
                 bank_bytes_before=count(result.get('total_size_before')),
                 bank_bytes_after=count(result.get('total_size_after')),
                 recovery_required=result.get('recovery_required') is True,
                 **(dict.fromkeys(('files_compacted', 'compacted_bytes_before', 'compacted_bytes_after'))
                    | compaction_totals(result))))
    except Exception:
        # This wrapper also isolates receipt extraction and faulty test/custom writers.
        pass


def archive(space, record, *, state=None, failed=False, started=False):
    """Observe a verified capture, not individual Graph ingestion jobs."""
    try:
        writer = analytics.get_writer()
        if writer is not None and getattr(writer, 'long_activity', None) is not None:
            writer.long_activity.archive(space, record, state=state, failed=failed, started=started)
    except Exception:
        pass


def submitted(space, config, documents, result, *, queued_at, binding=None, requested_by=None):
    try:
        if archive_submission.get():
            return
        writer = analytics.get_writer()
        if writer is not None and getattr(writer, 'long_activity', None) is not None:
            writer.long_activity.submitted(space, config, documents, result, queued_at=queued_at,
                                           binding=binding, requested_by=requested_by)
    except Exception:
        pass


def binding_for(space):
    try:
        writer = analytics.get_writer()
        return writer.registry.binding(space) if writer is not None else None
    except Exception:
        return None
