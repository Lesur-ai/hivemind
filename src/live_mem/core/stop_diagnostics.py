"""Closed classification of the fixed-code exceptions that stop a memory job.

Only exception classes whose message is a fixed code by construction are
read, and only through closed tables: no exception text, provider output,
key or path reaches a diagnostic. An unrecognized exception yields ``None``,
so an unobserved cause stays unknown.
"""
from hivemind_authority.job_diagnostics import PHASES, diagnostic

# Phases that only read stored state: the same job reads the same state again.
_READ_PHASES = frozenset(('admission', 'collection', 'journal', 'preflight', 'refresh'))
_CONTROL = {
    'control_authority': 'authority_refused',
    'control_recovery_required': 'recovery_required',
    'control_conflict': 'storage_conflict',
    'write_pending': 'effect_unsettled',
    'maintenance_paused': 'maintenance_paused',
    'space_unavailable': 'space_unavailable',
}
_JOURNAL = {
    'journal_selection_required': 'journal_selection_required',
    'journal_recovery_required': 'journal_recovery_required',
    'journal_pending_capacity': 'capacity_exceeded',
    'journal_source_capacity': 'capacity_exceeded',
}
_PROVIDER = frozenset(('auth', 'quota_exhausted', 'rate_limited', 'timeout', 'unsupported',
                       'invalid_request', 'content_rejected', 'invalid_response', 'unavailable'))


def journal_cause(code):
    """Cause of a closed journal refusal code; every other code is a plain refusal."""
    return _JOURNAL.get(code, 'journal_refused') if type(code) is str else 'journal_refused'


def tag_phase(error, phase):
    """Remember the first phase an escaping exception crossed; never alters it otherwise."""
    if phase in PHASES and getattr(error, '_stop_phase', None) is None:
        try:
            error._stop_phase = phase
        except Exception:
            pass  # Immutable envelopes keep an unknown phase.
    return error


def exception_cause(error, phase='unknown'):
    """Closed cause of a fixed-code exception, or ``None`` when it is not one."""
    from hivemind_authority.jobs import JobOwnershipConflict
    from hivemind_inference.errors import InferenceError
    from .auth_mid import PostimageUnverified
    from .consolidation_journal import JournalError
    from .control_errors import (ControlError, LocalCommitError, _AutomaticCapacityRefused,
                                 _JobAuthorizationEnded, _OAuthPolicyMissing)
    from .exact_io import ExactStorageIOError
    from .auth_policy import RuntimeRefusal

    code = str(error)
    if isinstance(error, _AutomaticCapacityRefused):
        return 'automation_capacity'
    if isinstance(error, _OAuthPolicyMissing):
        return 'oauth_policy_missing'
    if isinstance(error, _JobAuthorizationEnded):
        from .auth_policy import JOB_AUTHORIZATION_CAUSES
        return error.cause if error.cause in JOB_AUTHORIZATION_CAUSES else 'authority_refused'
    if isinstance(error, ControlError):
        if code == 'control_capacity':
            # A bound met while writing depends on the generated plan.
            return 'capacity_exceeded' if phase in _READ_PHASES else 'write_capacity_exceeded'
        return _CONTROL.get(code)
    if isinstance(error, JournalError):
        return journal_cause(code)
    if isinstance(error, PostimageUnverified):
        return 'effect_unsettled'
    if isinstance(error, JobOwnershipConflict):
        return 'effect_unsettled' if error.reason == 'effect_unsettled' else None
    if isinstance(error, ExactStorageIOError):
        if code == 'exact_io_inventory_capacity':
            return 'capacity_exceeded' if phase in _READ_PHASES else 'write_capacity_exceeded'
        return 'storage_conflict' if code == 'exact_io_condition_failed' else None
    if isinstance(error, LocalCommitError):
        return 'recovery_required' if code == 'local_recovery_required' else None
    if isinstance(error, RuntimeRefusal):
        return 'authority_refused' if code == 'auth_runtime_authority' else None
    if isinstance(error, InferenceError) and error.role == 'chat' and error.category in _PROVIDER:
        return 'provider_' + error.category
    return None


def exception_diagnostic(error):
    """Diagnostic of an exception that ended a job attempt, or ``None``."""
    phase = getattr(error, '_stop_phase', None)
    phase = phase if type(phase) is str and phase in PHASES else 'unknown'
    cause = exception_cause(error, phase)
    return diagnostic(cause, phase) if cause is not None else None
