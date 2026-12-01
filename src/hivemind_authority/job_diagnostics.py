"""Closed, bounded description of why a durable job stopped.

A diagnostic describes the last observed stop. It is never a permission:
nothing reads it to lease, requeue or resume a job, and admissibility is
recomputed from current authority, journal and effects at claim time.

It lives in its own payload key, outside ``result``, ``progress`` and
``error_code``: older readers compare those to their sanitizers and must still
read a newer row. No free text, provider output, key or path can enter it.
"""

TRANSIENT, PERMANENT, INTERVENTION, UNKNOWN = 'transient', 'permanent', 'intervention', 'unknown'

# ``permanent`` is reserved for causes proven deterministic for the same job:
# running it again reads the same state and stops the same way. A cause whose
# persistence is not established stays ``unknown`` and keeps the bounded
# retry policy.
CAUSES = {
    'provider_timeout': TRANSIENT,
    'provider_rate_limited': TRANSIENT,
    'provider_unavailable': TRANSIENT,
    'cooldown_active': TRANSIENT,
    'provider_auth': PERMANENT,
    'provider_quota_exhausted': PERMANENT,
    'provider_unsupported': PERMANENT,
    'provider_invalid_request': PERMANENT,
    'provider_unconfigured': PERMANENT,
    # An initial prompt of a normal batch or a capacity-isolated source is
    # rebuilt from stored state, so the same job exhausts the window again.
    'context_window_exhausted': PERMANENT,
    'metadata_invalid': PERMANENT,
    # A bound met while reading stored state. A bound met while writing
    # depends on the generated plan: ``write_capacity_exceeded`` below.
    'capacity_exceeded': PERMANENT,
    'journal_selection_required': PERMANENT,
    'batch_budget_exhausted': PERMANENT,
    'batch_budget_invalid': PERMANENT,
    # The worker process loads its OAuth policy once, at start, and holds the
    # single deployment lease: the next attempt of the same job runs in the
    # same process and meets the same absence. A worker recreated with the
    # policy is new state; the job is then requested again.
    'oauth_policy_missing': PERMANENT,
    'effect_unsettled': INTERVENTION,
    'recovery_required': INTERVENTION,
    'journal_recovery_required': INTERVENTION,
    'maintenance_paused': INTERVENTION,
    # The authorization a job was requested under is revoked, superseded by a
    # revision, or past its own end (#2925). A revocation is never cleared, a
    # revision only grows and time only passes: the same job stops the same way.
    'authorization_revoked': PERMANENT,
    'authorization_expired': PERMANENT,
    'provider_invalid_response': UNKNOWN,
    # A content filter can act on the sampled output: not proven repeatable.
    'provider_content_rejected': UNKNOWN,
    'automation_capacity': UNKNOWN,
    'write_capacity_exceeded': UNKNOWN,
    # The window was exhausted by a prompt built while correcting a refused
    # answer (corrective completion or note-by-note replay). That prompt
    # carries content sampled in this run; a fresh run starts from the
    # original prompt and may succeed.
    'correction_window_exhausted': UNKNOWN,
    'model_invalid_json': UNKNOWN,
    'model_empty_response': UNKNOWN,
    'model_truncated': UNKNOWN,
    'model_invalid_encoding': UNKNOWN,
    'model_invalid_plan': UNKNOWN,
    'plan_refused': UNKNOWN,
    'prompt_failed': UNKNOWN,
    'authority_refused': UNKNOWN,
    'journal_refused': UNKNOWN,
    'provenance_refused': UNKNOWN,
    'storage_conflict': UNKNOWN,
    'storage_failed': UNKNOWN,
    'finalization_failed': UNKNOWN,
    'metadata_update_failed': UNKNOWN,
    'space_unavailable': UNKNOWN,
    # The stop was located (phase, counters) but its cause was not observed.
    'unknown': UNKNOWN,
}
PHASES = frozenset((
    'admission', 'collection', 'journal', 'preflight', 'refresh', 'prompt', 'generation',
    'plan_validation', 'provenance', 'persistence', 'finalization', 'settlement', 'batch', 'unknown',
))
ATTEMPTS = ('generation', 'correction', 'transient_retry')
WORK = ('notes', 'batches')
_COUNTERS = {'attempts': ATTEMPTS, 'acquired': WORK, 'remaining': WORK}
_LIMIT = 2**63 - 1


def _counts(value, names):
    if type(value) is not dict or not value or not set(value) <= set(names):
        return None
    if any(type(n) is not int or not 0 <= n <= _LIMIT for n in value.values()):
        return None
    return {name: value[name] for name in names if name in value}


def safe_diagnostic(value):
    """Return the closed form of ``value``, or ``None``.

    Invalid input is dropped, never raised: a diagnostic cannot fail a job
    outcome or a status read. An unrecognized cause or phase drops the whole
    diagnostic, so an unobserved cause stays unknown. ``category`` is always
    derived from the cause, never read from the input.
    """
    if type(value) is not dict or not set(value) <= {'cause', 'category', 'phase', *_COUNTERS}:
        return None
    cause, phase = value.get('cause'), value.get('phase')
    if type(cause) is not str or cause not in CAUSES or type(phase) is not str or phase not in PHASES:
        return None
    safe = {'cause': cause, 'category': CAUSES[cause], 'phase': phase}
    for key, names in _COUNTERS.items():
        if key in value:
            counts = _counts(value[key], names)
            if counts is None:
                return None
            safe[key] = counts
    return safe


def diagnostic(cause, phase, *, attempts=None, acquired=None, remaining=None):
    """Build a diagnostic from engine observations, or ``None`` when not closed."""
    value = {'cause': cause, 'phase': phase}
    for key, counts in (('attempts', attempts), ('acquired', acquired), ('remaining', remaining)):
        if counts:
            value[key] = counts
    return safe_diagnostic(value)


def safe_quarantine_counts(value):
    """Closed, content-free observations from a single consolidation selection."""
    if type(value) is not dict:
        return {}
    return {reason: value[reason] for reason in ('journal_source_capacity', 'context_source_capacity')
            if type(value.get(reason)) is int and 0 < value[reason] <= 2**63-1}


def stops_retries(value):
    """Whether a job that failed with this diagnostic must not run again.

    Decided when the failure is recorded, from the closed cause table. It is
    not stored and is never consulted to resume anything.
    """
    safe = safe_diagnostic(value)
    return safe is not None and safe['category'] == PERMANENT
