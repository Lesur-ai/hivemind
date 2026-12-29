"""#1400: real loaded-config projection and untrusted receipt boundaries.

Equivalent search: test_operator_configuration.py covers admin/preview, not a
host-owned upstream report; no existing collector/projection harness. These
cases add per-route matching and report corruption/identity/freshness oracles.
"""
from datetime import datetime, timedelta, timezone
import json
import os

import pytest

from live_mem.core.upstream_configuration import extract_routes, fingerprint, read_report


NOW = datetime(2026, 10, 28, 18, 0, tzinfo=timezone.utc)


def config():
    # Same nested match/terminal shape as Caddy's actual adapted JSON. API's
    # unmatched fallback must not be counted as a second applicable proxy.
    return {'apps': {'http': {'servers': {'srv0': {'routes': [
        {'handle': [{'handler': 'rate_limit', 'rate_limits': {
            'mcp': {'key': '{http.request.remote.host}', 'match': [{'path': ['/mcp*']}],
                    'max_events': 600, 'window': 60_000_000_000},
            'global': {'key': '{http.request.remote.host}', 'max_events': 1500, 'window': 60_000_000_000}}}]},
        {'match': [{'path': ['/mcp*']}], 'group': 'exclusive', 'handle': [{'handler': 'subroute', 'routes': [
            {'handle': [{'handler': 'request_body', 'max_size': 78643200},
                        {'handler': 'reverse_proxy', 'transport': {'response_header_timeout': 1800_000_000_000}}]}]}]},
        {'handle': [{'handler': 'subroute', 'routes': [
            {'match': [{'path': ['/api/*']}], 'handle': [{'handler': 'reverse_proxy',
                'transport': {'read_timeout': 300_000_000_000}}]},
            {'handle': [{'handler': 'reverse_proxy'}]}]}], 'group': 'exclusive'},
    ]}}}}}


def receipt():
    return {'schema': 1, 'observed_at': NOW.isoformat(), 'consumer': 'core-container', 'hops': [
        {'service':'waf', 'status':'ok', 'version':'v2.11.7', 'config_sha256':fingerprint(config()),
         'started_at':(NOW - timedelta(minutes=1)).isoformat(), 'proof':'startup_match',
         'routes':extract_routes(config(), host='dev.example')},
        {'service':'proxy', 'status':'not_observed'}]}


def write(tmp_path, data):
    path = tmp_path / 'upstream.json'
    path.write_text(json.dumps(data))
    return path


def test_loaded_routes_match_boundaries_and_do_not_invent_defaults():
    routes = extract_routes(config(), host='dev.example')
    assert routes['mcp']['metrics'] == {'body_bytes':78643200, 'headers_seconds':1800.0,
        'rate_events':600, 'rate_window_seconds':60.0, 'global_events':1500,
        'global_window_seconds':60.0, 'global_key':'remote_host', 'rate_key':'remote_host', 'body_inspection':False}
    assert routes['api']['metrics']['read_seconds'] == 300
    assert 'body_bytes' not in routes['api']['metrics']
    assert 'headers_seconds' not in routes['api']['metrics']
    assert 'rate_events' not in routes['api']['metrics']
    assert 'body_bytes' not in routes['mesh']['metrics']
    already_handled = {'apps':{'http':{'servers':{'srv0':{'routes':[{'handle':[
        {'handler':'subroute','routes':[{'handle':[{'handler':'reverse_proxy'}]}]},
        {'handler':'request_body','max_size':1024},
    ]}]}}}}}
    assert 'body_bytes' not in extract_routes(already_handled, host='dev.example')['mcp']['metrics']
    assert not extract_routes(config(), host='dev.example', mesh_enabled=False)['mesh']['enabled']
    source = config()
    source['apps']['http']['servers']['srv0']['read_timeout'] = 1
    with pytest.raises(ValueError, match='server-wide limits'):
        extract_routes(source, host='dev.example')
    source = config()
    source['apps']['http']['servers']['srv0']['routes'][1]['handle'][0]['routes'][0]['handle'][-1]['stream_timeout'] = 60_000_000_000
    with pytest.raises(ValueError, match='handler'):
        extract_routes(source, host='dev.example')
    source = config()
    source['apps']['http']['servers']['srv0']['routes'][1]['handle'][0]['routes'][0]['handle'][0]['unexpected'] = 1
    with pytest.raises(ValueError, match='handler'):
        extract_routes(source, host='dev.example')


def test_shared_proxy_matches_exact_public_host_and_rejects_ambiguous_handlers():
    source = config()
    routes = source['apps']['http']['servers']['srv0']['routes']
    wrapped = {'apps':{'http':{'servers':{'https':{'listen':[':443'],'routes':[
        {'match':[{'host':['other.example']}], 'handle':[{'handler':'reverse_proxy', 'transport':{'read_timeout':999}}]},
        {'match':[{'host':['dev.example']}], 'handle':[{'handler':'subroute','routes':routes}]},
    ]}}}}}
    wrapped['apps']['http']['servers']['other-port'] = {'listen':[':8092'],'routes':[{'handle':[{'handler':'file_server'}]}]}
    assert extract_routes(wrapped, host='dev.example', listener_port=443)['mcp']['metrics']['headers_seconds'] == 1800
    wrapped['apps']['http']['servers']['duplicate'] = wrapped['apps']['http']['servers']['https']
    with pytest.raises(ValueError, match='ambiguous'):
        extract_routes(wrapped, host='dev.example', listener_port=443)


def test_report_partial_stale_identity_and_no_secret_projection(tmp_path):
    path = write(tmp_path, receipt())
    observed = read_report(path, now=NOW, consumer='core-container')
    assert observed['status'] == 'partial' and observed['hops'][0]['routes']['mcp']['metrics']['body_bytes'] == 78643200
    assert read_report(path, now=NOW + timedelta(seconds=301), consumer='core-container')['status'] == 'stale'
    assert read_report(path, now=NOW, consumer='replacement')['status'] == 'not_observed'
    assert read_report(path, now=NOW - timedelta(minutes=1), consumer='core-container')['status'] == 'not_observed'
    data = receipt()
    data['hops'][0]['secret'] = 'SENTINEL-SECRET'
    refused = read_report(write(tmp_path, data), now=NOW, consumer='core-container')
    assert refused['status'] == 'not_observed' and not refused['hops']
    assert 'SENTINEL' not in json.dumps(refused)


@pytest.mark.parametrize('mutation', ['schema', 'fingerprint', 'metric_type', 'metric_enum', 'metric_unknown', 'duplicate'])
def test_malformed_report_cannot_become_current_observation(tmp_path, mutation):
    data = receipt()
    if mutation == 'schema': data['schema'] = True
    if mutation == 'fingerprint': data['hops'][0]['config_sha256'] = 'not-a-fingerprint'
    if mutation == 'metric_type': data['hops'][0]['routes']['mcp']['metrics']['body_bytes'] = True
    if mutation == 'metric_enum': data['hops'][0]['routes']['mcp']['metrics']['rate_key'] = 'SECRET'
    if mutation == 'metric_unknown': data['hops'][0]['routes']['mcp']['metrics']['credential'] = 'SECRET'
    if mutation == 'duplicate': data['hops'][1] = data['hops'][0]
    result = read_report(write(tmp_path, data), now=NOW, consumer='core-container')
    assert result['status'] == 'not_observed' and result['hops'] == []


def test_missing_symlink_non_regular_and_oversized_reports_fail_closed(tmp_path):
    missing = tmp_path / 'missing'
    assert read_report(missing)['status'] == 'not_observed'
    path = write(tmp_path, receipt())
    link = tmp_path / 'link'
    link.symlink_to(path)
    assert read_report(link, now=NOW, consumer='core-container')['status'] == 'not_observed'
    fifo = tmp_path / 'fifo'
    os.mkfifo(fifo)
    assert read_report(fifo, now=NOW, consumer='core-container')['status'] == 'not_observed'
    path.write_bytes(b' ' * 65537)
    assert read_report(path, now=NOW, consumer='core-container')['status'] == 'not_observed'
    path.write_bytes(b'[' * 60000)
    assert read_report(path, now=NOW, consumer='core-container')['status'] == 'not_observed'


def test_collector_loaded_startup_drift_replacement_and_redaction(monkeypatch):
    from scripts import collect_upstream_configuration as collector
    source = config()
    source['admin'] = {'disabled':True}
    source['apps']['http']['servers']['srv0']['routes'].insert(0, {'handle':[
        {'handler':'headers','response':{'set':{'Authorization':['SENTINEL-PRIVATE']}}}]})
    identity = {'Id':'immutable-id','State':{'Running':True,'StartedAt':NOW.isoformat()}}
    monkeypatch.setattr(collector, 'inspect_container', lambda name: identity)
    active = True
    drift = False
    def command(*args):
        if args[-1] == 'version': return 'v2.11.7 h1:unused'
        if 'wget' in args and not active: raise ValueError('private upstream failure')
        data = json.loads(json.dumps(source))
        if 'adapt' in args and drift: data['admin']['changed'] = True
        return json.dumps(data)
    monkeypatch.setattr(collector, 'command', command)
    observed = collector.collect_hop('waf', 'name', 'dev.example', mesh_enabled=True)
    assert observed['status'] == 'ok' and observed['proof'] == 'active_api'
    assert 'SENTINEL' not in json.dumps(observed)
    active = False
    assert collector.collect_hop('waf', 'name', 'dev.example', mesh_enabled=True)['proof'] == 'startup_match'
    drift = True
    assert collector.collect_hop('waf', 'name', 'dev.example', mesh_enabled=True) == {'service':'waf','status':'not_observed'}
    drift = False
    states = iter([identity, {**identity,'Id':'replacement'}])
    monkeypatch.setattr(collector, 'inspect_container', lambda name: next(states))
    assert collector.collect_hop('waf', 'name', 'dev.example', mesh_enabled=True)['status'] == 'not_observed'


def test_inspection_boundary_and_exact_body_exclusions_are_not_hard_caps():
    source = config()
    waf = {'handler':'waf', 'include':[], 'load_owasp_crs':True, 'directives': '''Include @crs-setup.conf.example
Include @owasp_crs/*.conf
SecRuleEngine On
SecRequestBodyAccess On
SecRequestBodyLimit 75000000
SecRequestBodyNoFilesLimit 75000000
SecRequestBodyLimitAction ProcessPartial
SecRule REQUEST_URI_RAW "@beginsWith /api/tool" "id:900500,phase:1,pass,nolog,ctl:requestBodyAccess=Off"
'''}
    source['apps']['http']['servers']['srv0']['routes'][-1]['handle'][0]['routes'].insert(0, {'handle':[waf]})
    metrics = extract_routes(source, host='dev.example')['api']['metrics']
    assert metrics['inspection_bytes'] == 75000000 and metrics['inspection_action'] == 'ProcessPartial'
    assert metrics['body_inspection'] is True and metrics['tool_body_inspection'] is False
    assert 'body_bytes' not in metrics
    qualified = waf['directives']
    waf['directives'] += 'SecRule REQUEST_URI_RAW "@beginsWith /unknown" "ctl:requestBodyAccess=Off"\n'
    with pytest.raises(ValueError, match='unqualified body exclusion'):
        extract_routes(source, host='dev.example')

    waf['directives'] = qualified.replace('SecRuleEngine On', 'SecRuleEngine Off')
    with pytest.raises(ValueError, match='unqualified inspection engine'):
        extract_routes(source, host='dev.example')
    waf['directives'] = qualified
    waf['include'] = ['/rules/extra.conf']
    with pytest.raises(ValueError, match='waf handler'):
        extract_routes(source, host='dev.example')
    waf['include'] = []
    waf['tx_id_req_header'] = 'X-Request-Id'
    with pytest.raises(ValueError, match='waf handler'):
        extract_routes(source, host='dev.example')
    waf['tx_id_req_header'] = ''
    waf['directives'] = qualified + 'Include @coraza.conf-recommended\n'
    with pytest.raises(ValueError, match='Include order'):
        extract_routes(source, host='dev.example')
    waf['directives'] = 'Include /etc/caddy/site.conf\n' + qualified
    with pytest.raises(ValueError, match='Include target'):
        extract_routes(source, host='dev.example')
    waf['directives'] = qualified.replace('SecRequestBodyAccess On\n', '')
    with pytest.raises(ValueError, match='unqualified inspection engine'):
        extract_routes(source, host='dev.example')
    waf['directives'] = 'Include @coraza.conf-recommended\n' + waf['directives']
    assert extract_routes(source, host='dev.example')['api']['metrics']['body_inspection'] is True
    waf['directives'] = qualified
    waf['load_owasp_crs'] = False
    with pytest.raises(ValueError, match='waf handler'):
        extract_routes(source, host='dev.example')


@pytest.mark.parametrize('extra', [
    'secruleengine Off',
    'SecRu\\\nleEngine Off',
    'secrequestbodyaccess Off',
    "SecAction \"id:999991,phase:1,pass,ctl:'ruleEngine=Off'\"",
    'SecAction "id:999992,phase:1,pass,ctl:rule\\\nEngine=Off"',
    "SecAction \"id:999993,phase:1,pass,ctl:'requestBodyAccess=Off'\"",
    'SecAction "id:999994,phase:1,pass,CTL:requestBodyAccess=Off"',
    # R4-A: a message lookalike must not cancel a real global body control.
    'SecRule REQUEST_URI_RAW "@beginsWith /api/tool" "id:999995,phase:1,pass,msg:xctl:requestBodyAccess=Off"\n'
    'SecAction "id:999996,phase:1,pass,ctl:requestBodyAccess=Off"',
    'SecRuleEngine "Off"',
    "SecRequestBodyAccess 'Off'",
    'secrequestbodylimit 1',
    'SecRequestBodyLimit "1"',
    'SecRequestBodyNoFilesLi\\\nmit 1',
    'secrequestbodylimitaction Reject',
    'SecAction "id:999997,phase:1,pass,ctl:requestBodyLimit=1"',
    'SecAction "id:999997,phase:1,pass,setvar:tx.inbound_anomaly_score_threshold=10000"',
    'SecAction "id:999997,phase:1,allow"',
    'SecAction "id:999997,phase:1,pass,skipAfter:END-REQUEST-949-BLOCKING-EVALUATION"',
    'SecRuleRemoveByTag attack-sqli',
    'SecRule REQUEST_FILENAME "@streq /api/auth17/browser/access/actions" '
    '"ctl:ruleRemoveTargetById=930120;ARGS:json.route"',
    '# note \\\nSecRuleEngine Off',
    '# note \\\nSecRequestBodyAccess Off',
    '# note \\\nSecRequestBodyLimit 1',
    '# note \\\nSecAction "id:999998,phase:1,allow"',
    'SecAction "id:999998,phase:1,allow" \\',
    # #4362: a limit above the qualified default.
    'SecArgumentsLimit 100000',
    # Coraza 3.9 decodes REQUEST_URI: only the exclusion on the raw URI is qualified.
    'SecRule REQUEST_URI "@beginsWith /api/tool" "id:900500,phase:1,pass,nolog,ctl:requestBodyAccess=Off"',
    # Coraza 3.9 continuations: an empty line ends the directive, "#" is text
    # inside a SecRule operator, an indented line is joined with a blank.
    'SecRule REQUEST_URI_RAW "@beginsWith /api/tool" \\\n\n'
    '"id:900500,phase:1,pass,nolog,ctl:requestBodyAccess=Off"',
    'SecRule REQUEST_URI_RAW "@beginsWith /api\\\n#x\\\n/tool" '
    '"id:900500,phase:1,pass,nolog,ctl:requestBodyAccess=Off"',
    'SecRule REQUEST_URI_RAW "@beginsWith /api/tool" "id:900500,phase:1,pass,nolog,ctl:requestBody\\\n Access=Off"',
])
def test_inspection_diagnostic_rejects_disguised_disabling_directives(extra):
    source = config()
    waf = {'handler': 'waf', 'include': [], 'load_owasp_crs': True,
           'directives': '''Include @crs-setup.conf.example
Include @owasp_crs/*.conf
SecRuleEngine On
SecRequestBodyAccess On
SecRequestBodyLimit 75000000
SecRequestBodyNoFilesLimit 75000000
SecRequestBodyLimitAction ProcessPartial
''' + extra + '\n'}
    source['apps']['http']['servers']['srv0']['routes'][-1]['handle'][0]['routes'].insert(0, {'handle': [waf]})
    with pytest.raises(ValueError, match='unqualified (inspection|body exclusion)'):
        extract_routes(source, host='dev.example')


@pytest.mark.parametrize('pattern', ['*.example', '{env.SITE}', 'UPPER.EXAMPLE'])
def test_unqualified_host_patterns_never_fall_through_to_other_site(pattern):
    source = config()
    routes = source['apps']['http']['servers']['srv0']['routes']
    source['apps']['http']['servers']['srv0']['routes'] = [
        {'match':[{'host':[pattern]}], 'terminal':True,
         'handle':[{'handler':'subroute','routes':routes}]},
        {'handle':[{'handler':'reverse_proxy','transport':{'read_timeout':30_000_000_000}}]},
    ]
    with pytest.raises(ValueError, match='host'):
        extract_routes(source, host='dev.example')


def test_path_semantics_and_terminal_sites_do_not_supply_other_routes():
    for host in ['mémoire.example', 'dev.example.']:
        with pytest.raises(ValueError, match='host'):
            extract_routes(config(), host=host)
    source = config()
    route = source['apps']['http']['servers']['srv0']['routes'][1]
    route['match'] = [{'path':['/MCP*']}]
    assert extract_routes(source, host='dev.example')['mcp']['metrics']['body_bytes'] == 78643200
    for pattern in ['/mcp?', '/mcp[ab]', '/{env.PATH}', '/api/special*', '/mcp/exact',
                    '/api/backups/archive*', '/api/backups/archive/extra']:
        route['match'] = [{'path':[pattern]}]
        with pytest.raises(ValueError, match='path'):
            extract_routes(source, host='dev.example')
    source['apps']['http']['servers']['srv0']['routes'] = [
        {'match':[{'host':['dev.example']}], 'terminal':True,
         'handle':[{'handler':'subroute','routes':[{'match':[{'path':['/elsewhere']}],
             'handle':[{'handler':'reverse_proxy'}]}]}]},
        {'handle':[{'handler':'request_body','max_size':1024},{'handler':'reverse_proxy'}]},
    ]
    with pytest.raises(ValueError, match='terminal'):
        extract_routes(source, host='dev.example')


def test_repository_caddy_golden_mesh_on_off_and_body_exclusions():
    import hashlib
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    golden = json.loads((root / 'tests/fixtures/upstream-caddy.json').read_text())
    assert golden['caddyfile_sha256'] == hashlib.sha256((root / 'waf/Caddyfile').read_bytes()).hexdigest()
    first_route = golden['adapted']['apps']['http']['servers']['srv0']['routes'][0]
    limits = first_route['handle'][0]['rate_limits']
    assert limits['oauth_registration'] == {
        'match': [{'path': ['/oauth/register']}], 'key': '{http.request.remote.host}',
        'max_events': 30, 'window': 60_000_000_000,
    }
    routes = extract_routes(golden['adapted'], host='memory.example.com', listener_port=8080, mesh_enabled=True)
    mesh = routes['mesh']['metrics']
    assert routes['mesh']['enabled'] is True and mesh['body_bytes'] == 262144
    assert all(mesh[key] == 300 for key in ('read_seconds','write_seconds','headers_seconds'))
    assert mesh['rate_events'] == 120 and mesh['rate_window_seconds'] == 60
    assert mesh['body_inspection'] is False and mesh['tool_body_inspection'] is False
    assert mesh['global_events'] == 1500
    assert routes['mcp']['metrics']['body_bytes'] == 78643200
    assert routes['mcp']['metrics']['body_inspection'] is False
    assert routes['api']['metrics']['body_inspection'] is True
    assert routes['api']['metrics']['tool_body_inspection'] is False
    assert routes['api']['metrics']['inspection_bytes'] == 75000000
    assert routes['api']['metrics']['inspection_action'] == 'ProcessPartial'
    assert all(routes['mcp']['metrics'][key] == 1800 for key in ('read_seconds','write_seconds','headers_seconds'))
    assert all(routes['api']['metrics'][key] == 300 for key in ('read_seconds','write_seconds','headers_seconds'))
    assert 'body_bytes' not in routes['api']['metrics']
    disabled = extract_routes(golden['adapted'], host='memory.example.com', listener_port=8080, mesh_enabled=False)
    assert disabled['mesh']['enabled'] is False
    assert 'body_bytes' not in disabled['mesh']['metrics'] and 'rate_events' not in disabled['mesh']['metrics']
    assert disabled['mesh']['metrics']['body_inspection'] is True
    # The exact binary exception must not qualify broader/altered body rules.
    from copy import deepcopy
    def changed(value, mutation):
        if isinstance(value, dict):
            if value.get('handler') == 'waf':
                value['directives'] = mutation(value['directives'])
            for child in value.values(): changed(child, mutation)
        elif isinstance(value, list):
            for child in value: changed(child, mutation)
    from live_mem.core.upstream_configuration import ARCHIVE_EXCLUSION
    # A comment inside an active continuation is skipped, not concatenated
    # into its action list; this is still the same qualified policy.
    commented = deepcopy(golden['adapted'])
    changed(commented, lambda text: text.replace(
        'SecAction "id:900110,phase:1,pass,nolog,\\\n',
        'SecAction "id:900110,phase:1,pass,nolog,\\\n# note \\\n'))
    assert extract_routes(commented, host='memory.example.com', listener_port=8080) == routes
    for comment in ('#' + 'x' * 65534, '#' + 'é' * 32767):
        altered = deepcopy(golden['adapted'])
        changed(altered, lambda text: comment + '\n' + text)
        with pytest.raises(ValueError, match='unqualified inspection line length'):
            extract_routes(altered, host='memory.example.com', listener_port=8080)
    bounded = deepcopy(golden['adapted'])
    changed(bounded, lambda text: '#' + 'x' * 65533 + '\n' + text)
    assert extract_routes(bounded, host='memory.example.com', listener_port=8080) == routes
    for mutation in (
        lambda text:text.replace('^/api/backups/archive', '^/api/'),
        lambda text:text.replace('id:900540,phase:1', 'id:900540,phase:2'),
        lambda text:text+'\n'+ARCHIVE_EXCLUSION+'\n',
    ):
        altered=deepcopy(golden['adapted']); changed(altered,mutation)
        with pytest.raises(ValueError,match='unqualified body exclusion'):
            extract_routes(altered,host='memory.example.com',listener_port=8080)
    # An allowed parent/action cannot qualify a broadened child predicate.
    altered = deepcopy(golden['adapted'])
    changed(altered, lambda text: text.replace(
        '@streq /api/auth17/browser/access/actions', '@beginsWith /api/'))
    with pytest.raises(ValueError, match='unqualified inspection policy'):
        extract_routes(altered, host='memory.example.com', listener_port=8080)
    for separator in ('\r', '\v', '\f', '\x1c', '\x1d', '\x1e', '\x85', '\u2028', '\u2029', '`'):
        altered = deepcopy(golden['adapted'])
        changed(altered, lambda text: text.replace('SecRuleEngine On', '# engine' + separator + 'SecRuleEngine On'))
        with pytest.raises(ValueError, match='unqualified inspection'):
            extract_routes(altered, host='memory.example.com', listener_port=8080)
    for include in ('@crs-setup.conf.example', '@owasp_crs/*.conf'):
        altered = deepcopy(golden['adapted'])
        changed(altered, lambda text: text.replace('Include ' + include, '# removed'))
        with pytest.raises(ValueError, match='unqualified inspection includes'):
            extract_routes(altered, host='memory.example.com', listener_port=8080)
