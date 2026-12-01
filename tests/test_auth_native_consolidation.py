"""Managed caller's actual MCP queue and conditional storage effects."""

import json
import pytest


def uid(n):
    return f"00000000-0000-4000-8000-{n:012x}"


# ── #1259 (ACCESS-1c): managed resource mutations through MID commit tickets ──

def test_mid_rules_key_is_a_manage_put_only():
    from types import SimpleNamespace
    from live_mem.core.auth_native_values import mid_scope
    from live_mem.core.control_errors import ControlError
    from hivemind_identity.authority_values import ResourceCeilingValue
    def request(actions):
        return SimpleNamespace(agent_id=uid(1), resource_scope=(ResourceCeilingValue('space', 'ordinary', actions),),
                               worker_ref=SimpleNamespace(kind='core'))
    payload = SimpleNamespace(key='ordinary/_rules.md', operation='put', selected_agent='')
    mid_scope(request(('manage', 'read', 'write')), payload)
    with pytest.raises(ControlError, match='^control_input$'):
        mid_scope(request(('read', 'write')), SimpleNamespace(**(vars(payload) | {'selected_agent': uid(1)})))
    with pytest.raises(ControlError, match='^control_input$'):
        mid_scope(request(('manage', 'read', 'write')), SimpleNamespace(**(vars(payload) | {'operation': 'delete'})))
