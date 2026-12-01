"""#1665 test support: confirm a browser session for suites testing other rules.

The step-up proof paths themselves are proven in ``test_auth_stepup_1665.py``;
suites whose oracle is another rule record the confirmation directly, through
the same ``StepUps.record`` the proofs use.
"""
from live_mem.core.auth_user import current_session


def confirm(runtime, delivery):
    session = current_session(runtime.policy, runtime.control._state()[1], runtime.clock(),
                              secret=delivery['cookie'])
    method = 'local' if hasattr(session, 'local_credential_id') else 'oidc'
    return runtime.step_ups.record(session, method, runtime.clock(), runtime.clock())
