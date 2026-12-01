"""Closed private diagnostics for OIDC install and callback refusals (#1570).

Public API errors stay the fixed redacted codes. A refusal additionally gets one
finite reason code and an opaque correlation reference, written together to the
server log so an operator can map a user report to its cause. Nothing derived
from a token, claim, code, state, secret path or authorization URL is logged:
only the route, the reason and the random reference.
"""
import logging
import secrets

REASONS = frozenset({
    # Callback verification: the runtime is healthy, the sign-in itself was refused.
    'auth_time_missing', 'auth_time_stale', 'provider_transport', 'proof_invalid', 'callback_refused',
    # Install validation.
    'install_definition_invalid', 'install_composition_invalid', 'install_conflict',
    # The runtime or its registry lane genuinely cannot serve.
    'runtime_unavailable',
    'unclassified',
})
UNAVAILABLE = frozenset({'control_state', 'control_recovery_required', 'auth_runtime_state'})
log = logging.getLogger('live_mem.auth.oidc')


def classify(error, default='unclassified'):
    """Reason for a refusal from its private tag or type, never from its text."""
    from .auth_oidc_transport import FetchRefusal
    from .auth_oidc_secrets import SecretRefusal
    tag = getattr(error, 'detail', None) or getattr(error, 'reason', None)
    if tag in REASONS:
        return tag
    if isinstance(error, FetchRefusal):
        return 'provider_transport'
    if isinstance(error, SecretRefusal) or str(error) in UNAVAILABLE:
        return 'runtime_unavailable'
    return default


def record(route, error, default='unclassified'):
    """Log one refusal and return the reference the response carries to the caller."""
    reference = secrets.token_hex(8)
    log.warning('oidc_refusal route=%s reason=%s reference=%s', route, classify(error, default), reference)
    return reference
