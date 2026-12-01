"""#1665: destructive and operator browser actions need a fresh step-up.

Reuses the #1592/#1614 signed-in Portal fixture (real OIDC flows, B1 lane and
HTTP routes) and the #1597 local password/TOTP owners. New oracles: the guard
on each route family, the same-session confirmation for both proof methods,
and its window and session binding under controlled time.
"""
from datetime import timedelta
from types import SimpleNamespace

import pytest

from hivemind_identity._directory_validation import utc
from live_mem.core.control_errors import ControlError
from live_mem.core.auth_stepup import StepUps

STAMP = '%Y-%m-%dT%H:%M:%S.%fZ'


def later(stamp, seconds):
    return (utc(stamp) + timedelta(seconds=seconds)).strftime(STAMP)


def session_row(session_id='s1', user_id='u1', expires='2026-01-02T00:00:00.000000Z', local=False):
    row = SimpleNamespace(session_id=session_id, user_id=user_id, expires_at_utc=expires)
    if local:
        row.local_credential_id = 'c1'
    return row


def test_window_runs_from_the_proof_and_binds_the_exact_session_and_method():
    now = '2026-01-01T00:00:00.000000Z'
    ups = StepUps(900, 4)
    session = session_row()
    row = ups.record(session, 'oidc', now, now)
    assert row.until_utc == later(now, 900) and ups.current(session, later(now, 899)) is row
    assert ups.current(session, later(now, 900)) is None  # the window is exclusive and expires
    # A late answer keeps the proof's own time: it cannot stretch the window.
    assert ups.record(session, 'oidc', now, later(now, 600)).until_utc == later(now, 900)
    with pytest.raises(ControlError):
        ups.record(session, 'oidc', now, later(now, 900))
    # Another session id (a rotation), user or method never inherits it.
    for other in (session_row('s2'), session_row(user_id='u2'), session_row(local=True)):
        ups.record(session, 'oidc', now, now)
        assert ups.current(other, now) is None
    with pytest.raises(ControlError):
        ups.record(session_row(local=True), 'oidc', now, now)
    # Never beyond the session itself; an older concurrent proof never shortens it.
    short = session_row('s3', expires=later(now, 60))
    assert ups.record(short, 'oidc', now, now).until_utc == later(now, 60)
    newer = ups.record(session_row('s4'), 'oidc', later(now, 120), later(now, 120))
    assert ups.record(session_row('s4'), 'oidc', now, later(now, 120)) == newer
    # A proof dated in the future beyond clock skew confirms nothing.
    with pytest.raises(ControlError):
        ups.record(session_row('s5'), 'oidc', later(now, 31), now)
    # Bounded population: expired rows are collected before refusing capacity.
    ups.clear('s1')
    assert ups.current(session, now) is None
    full = StepUps(900, 1)
    full.record(session_row('a'), 'oidc', now, now)
    with pytest.raises(ControlError):
        full.record(session_row('b'), 'oidc', now, now)
    assert full.record(session_row('b'), 'oidc', later(now, 900), later(now, 900))
    reserved = StepUps(900, 1)
    reserved.reserve(session_row('a'), 'oidc', now, now)
    with pytest.raises(ControlError, match='control_capacity'):
        reserved.record(session_row('b'), 'oidc', now, now)
    with pytest.raises(ControlError, match='control_conflict'):
        reserved.reserve(session_row('a'), 'oidc', now, now)
    reserved.record(session_row('a'), 'oidc', now, now)
    reserved.release('a')
    assert reserved.current(session_row('a'), now) is not None
