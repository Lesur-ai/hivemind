"""#758 qualification tooling: the admission oracle of the real-network ingress probe.

Existing coverage searched with `rg` over `tests/` for `local_ingress_probe`,
`run_matrix` and `local_mode_unavailable`: only `tests/test_local_ingress.py` mentions
the LOCAL-1 `503 local_mode_unavailable` catch-all, as a unit-level scaffold of the
unwired routes, and nothing exercises `scripts/local_ingress_probe.py`. The additional
oracle here is the probe's own verdict on "admitted" requests: after LOCAL-2 wired
`/mcp`, the MCP SDK answers a JSON-only POST with a JSON-RPC error itself, so a probe
still expecting 503 reports every correct deployment as broken (found qualifying
#758), and a probe accepting any non-`local_` answer certifies a deployment whose
proxy answers 401/403/404 (R1-3 of the independent review of PR #1537).
"""

import pytest

from scripts import local_ingress_probe as probe

ADMITTED = {"mcp admitted", "ipv4 literal host admitted", "chained XFF is not an authority"}


def _verdicts(monkeypatch, status, payload):
    monkeypatch.setattr(probe, "_exchange", lambda address, request, timeout: (status, payload))
    return {row["case"]: row["ok"] for row in probe.run_matrix("127.0.0.1:1", 8080, 1.0)}


@pytest.mark.parametrize("status,payload", [
    (406, {"jsonrpc": "2.0", "id": "server-error", "error": {"code": -32600}}),  # MCP SDK, JSON-only POST
    (400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32602}}),
    (200, {"jsonrpc": "2.0", "id": 1, "result": {}}),
])
def test_admitted_cases_accept_any_non_ingress_answer(monkeypatch, status, payload):
    verdicts = _verdicts(monkeypatch, status, payload)
    assert {case for case in ADMITTED if verdicts[case]} == ADMITTED


@pytest.mark.parametrize("status,payload", [
    (421, {"error": "local_host_rejected"}),
    (403, {"error": "local_origin_rejected"}),
    (400, {"error": "local_mode_rejects_credentials"}),
    (503, {"error": "local_mode_unavailable"}),  # the retired LOCAL-1 catch-all is not admission
    (500, {"jsonrpc": "2.0", "id": None, "error": {"code": -32603}}),  # server error, even in an envelope
    # Generic answers of a proxy, an auth layer or a missing route: no JSON-RPC envelope.
    (401, {"error": "unauthorized"}),
    (403, {"error": "Forbidden"}),
    (404, {"detail": "Not Found"}),
    (302, {"raw": ""}),
])
def test_admitted_cases_reject_ingress_refusals_and_server_errors(monkeypatch, status, payload):
    verdicts = _verdicts(monkeypatch, status, payload)
    assert not any(verdicts[case] for case in ADMITTED)


def test_refusal_cases_still_require_the_exact_status_and_code(monkeypatch):
    # An admitted-looking 406 must not satisfy a case that expects a refusal.
    verdicts = _verdicts(monkeypatch, 406, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600}})
    assert not verdicts["hostile host / DNS rebinding"]
    assert not verdicts["bearer credential"]


def test_sqlite_journey_job_verdict_requires_each_unique_submitted_job_to_succeed():
    from scripts.local_qualification.sqlite_journey import jobs_complete

    selected = ['a', 'b']
    assert jobs_complete(selected, [{'job_id': 'a', 'status': 'succeeded'},
                                    {'job_id': 'b', 'status': 'succeeded'}])
    assert not jobs_complete(selected, [{'job_id': 'a', 'status': 'succeeded'}])
    assert not jobs_complete(selected, [{'job_id': 'a', 'status': 'succeeded'},
                                       {'job_id': 'b', 'status': 'failed'}])
    assert not jobs_complete(selected, [{'job_id': 'a', 'status': 'succeeded'},
                                       {'job_id': 'b', 'status': 'succeeded'},
                                       {'job_id': 'b', 'status': 'failed'}])
    assert not jobs_complete(['a', 'a'], [{'job_id': 'a', 'status': 'succeeded'}])


def test_sqlite_journey_refuses_remote_target_and_retains_failed_run_identity(monkeypatch, capsys):
    import json
    from scripts.local_qualification import sqlite_journey

    with pytest.raises(SystemExit):
        sqlite_journey.main(['--base', 'http://example.com:8080', '--disposable-synthetic-provider'])
    capsys.readouterr()

    def failed_run(base, count, delay, space, progress):
        progress['job_ids'] = ['ing_abc']
        raise RuntimeError('long_jobs_incomplete')

    monkeypatch.setattr(sqlite_journey, 'run', failed_run)
    assert sqlite_journey.main(['--base', 'http://localhost:8080', '--disposable-synthetic-provider']) == 1
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'error' and result['code'] == 'long_jobs_incomplete'
    assert result['space'].startswith('qual-sqlite-') and result['job_ids'] == ['ing_abc']


@pytest.mark.parametrize("status,payload,refused", [
    (403, {"raw": "WAF"}, True), (415, {"error": "local_content_type_rejected"}, True),
    (404, {"error": "not_found"}, True), (200, {"status": "ok"}, False),
    (302, {"raw": ""}, False), (500, {"error": "boom"}, False),
    (406, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600}}, False),
])
def test_layer_refusal_cases_accept_only_a_client_error_from_any_layer(monkeypatch, status, payload, refused):
    """#2914: the WAF may refuse before the ingress; an admission or a server error never passes."""
    verdicts = _verdicts(monkeypatch, status, payload)
    assert verdicts["archive binary body elsewhere"] is refused
    assert verdicts["archive method DELETE"] is refused
