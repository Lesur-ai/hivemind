"""Fixed redacted control refusals shared by identity, memory and maintenance paths."""
from __future__ import annotations


class ControlError(RuntimeError):
    """Fixed redacted denial, independent of callback/backend diagnostics.

    ``detail`` is an optional private tag from the closed ``auth_oidc_reasons``
    vocabulary. It never changes the public reason or the message.
    """

    def __init__(self, reason, *, detail=None):
        reasons = {'control_recovery_required', 'control_input', 'control_binding',
                   'control_document', 'control_authority', 'control_capacity', 'control_conflict',
                   'control_ticket', 'control_epoch', 'control_counter', 'control_state', 'short_capacity'}
        super().__init__(reason if reason in reasons else 'control_recovery_required')
        self.detail = detail


class _JobAuthorizationEnded(ControlError):
    """Private origin: a durable job's authorization was revoked or expired (#2925).

    The public reason stays ``control_authority``; only the job diagnostic
    names ``cause``, one of ``auth_policy.JOB_AUTHORIZATION_CAUSES``.
    """
    def __init__(self, cause):
        super().__init__('control_authority')
        self.cause = cause


class _AutomaticCapacityRefused(ControlError):
    """Private origin: an automatic effect was refused before its ticket/write."""
    def __init__(self):
        super().__init__('control_capacity')


class _OAuthPolicyMissing(ControlError):
    """Private origin: an ``oauth`` credential met a process without an OAuth policy.

    Without the policy every ``oauth`` credential is refused, so the public
    reason is the ordinary ``control_authority``; only the job diagnostic
    names this cause.
    """
    def __init__(self):
        super().__init__('control_authority')


class LocalCommitError(RuntimeError):
    """Fixed local refusal; never retains payload/backend/authorizer diagnostics."""

    def __init__(self, code):
        codes = {'local_input', 'local_binding', 'local_policy', 'local_conflict',
                 'local_pending', 'local_recovery_required', 'local_final_io_deadline', 'local_prewrite_refusal'}
        super().__init__(code if type(code) is str and code in codes else 'local_recovery_required')
