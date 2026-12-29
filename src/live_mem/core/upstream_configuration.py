"""Read-only, deployment-owned upstream observations. Never control a proxy here."""
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import re
import stat

REPORT_PATH = Path('/data/operator/upstream.json')
MAX_REPORT_BYTES = 65536
MAX_AGE_SECONDS = 300
ROUTES = {'mcp': '/mcp', 'api': '/api/example', 'mesh': '/mesh/v1/state'}
ARCHIVE_PATH = '/api/backups/archive'
ARCHIVE_EXCLUSION = (
    r'SecRule REQUEST_URI_RAW "@rx ^/api/backups/archive(?:\?|$)" '
    '"id:900540,phase:1,pass,nolog,ctl:requestBodyAccess=Off,'
    'ctl:responseBodyAccess=Off,ctl:ruleRemoveById=920420"'
)
METRICS = {
    'body_bytes': int, 'read_seconds': (int, float), 'write_seconds': (int, float),
    'headers_seconds': (int, float), 'rate_events': int, 'rate_window_seconds': (int, float),
    'global_events': int, 'global_window_seconds': (int, float),
    'inspection_bytes': int, 'inspection_no_files_bytes': int,
    'inbound_score': int, 'outbound_score': int,
    'rate_key': str, 'global_key': str, 'body_inspection': bool, 'tool_body_inspection': bool,
    'inspection_action': str,
}
ENUMS = {'rate_key': {'remote_host', 'client_ip', 'other'},
         'global_key': {'remote_host', 'client_ip', 'other'},
         'inspection_action': {'ProcessPartial', 'Reject'}}


def fingerprint(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _timestamp(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError('invalid timestamp')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('timezone required')
    return parsed


def consumer_identity():
    # Linux image PID 1 generation changes even when a container is restarted
    # without replacing its hostname. An old report cannot qualify that process.
    ticks = Path('/proc/1/stat').read_text().rsplit(')', 1)[1].split()[19]
    return os.environ['HOSTNAME'] + ':' + ticks


def read_report(path=None, *, now=None, consumer=None):
    """A report is diagnostic evidence, never an environment/settings source."""
    unknown = dict(service='upstream', status='not_observed', entries=[], hops=[],
                   message='Upstream collection is unavailable. No effective limits are substituted.')
    try:
        fd = os.open(path or REPORT_PATH, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_REPORT_BYTES:
                return unknown
            payload = stream.read(MAX_REPORT_BYTES + 1)
        if len(payload) > MAX_REPORT_BYTES:
            return unknown
        data = json.loads(payload)
        if (type(data) is not dict or set(data) != {'schema', 'observed_at', 'consumer', 'hops'}
                or data['schema'] != 1 or type(data['schema']) is not int
                or data['consumer'] != (consumer or consumer_identity())
                or type(data['hops']) is not list or len(data['hops']) != 2):
            return unknown
        current = now or datetime.now(timezone.utc)
        age = (current - _timestamp(data['observed_at'])).total_seconds()
        if age < -30:
            return unknown
        hops = []
        for hop in data['hops']:
            if type(hop) is not dict or hop.get('service') not in {'waf', 'proxy'}:
                return unknown
            service = hop['service']
            if hop.get('status') == 'not_observed':
                if set(hop) != {'service', 'status'}:
                    return unknown
                hops.append(dict(service=service, status='not_observed'))
                continue
            if (set(hop) != {'service', 'status', 'version', 'config_sha256', 'started_at', 'proof', 'routes'}
                    or hop['status'] != 'ok'
                    or not re.fullmatch(r'v?\d+\.\d+\.\d+', hop['version'])
                    or not re.fullmatch(r'[a-f0-9]{64}', hop['config_sha256'])
                    or hop['proof'] not in {'active_api', 'startup_match'}
                    or type(hop['routes']) is not dict or set(hop['routes']) != set(ROUTES)
                    or _timestamp(hop['started_at']) > _timestamp(data['observed_at'])):
                return unknown
            for route in hop['routes'].values():
                if (type(route) is not dict or set(route) != {'enabled', 'metrics'}
                        or type(route['enabled']) is not bool or type(route['metrics']) is not dict
                        or not set(route['metrics']) <= set(METRICS)):
                    return unknown
                for key, value in route['metrics'].items():
                    expected = METRICS[key]
                    if type(value) not in (expected if isinstance(expected, tuple) else (expected,)):
                        return unknown
                    if key in ENUMS and value not in ENUMS[key]:
                        return unknown
                    if type(value) in (int, float) and (not 0 <= value <= 10**12):
                        return unknown
            hops.append(hop)
        if {hop['service'] for hop in hops} != {'waf', 'proxy'}:
            return unknown
        stale = age > MAX_AGE_SECONDS
        return dict(service='upstream', status='stale' if stale else
                    'ok' if all(hop['status'] == 'ok' for hop in hops) else 'partial',
                    entries=[], observed_at=data['observed_at'], max_age_seconds=MAX_AGE_SECONDS,
                    hops=hops, message='Last observations are old; refresh deployment collection.' if stale else '')
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError):
        return unknown


def _plain_host(value):
    return (isinstance(value, str) and len(value) <= 253
            and re.fullmatch(r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*', value)
            and all(len(label) <= 63 for label in value.split('.')))


def _matches(matchers, path, host, mesh_enabled):
    if not matchers:
        return True
    for matcher in matchers:
        if set(matcher) - {'host', 'path', 'not', 'expression'}:
            raise ValueError('unsupported matcher')
        if 'host' in matcher:
            if any(not _plain_host(item) for item in matcher['host']):
                raise ValueError('unqualified host pattern')
            if host not in matcher['host']:
                continue
        if 'path' in matcher:
            patterns = matcher['path']
            for pattern in patterns:
                if not isinstance(pattern, str) or any(c in pattern for c in '?[]{}%'):
                    raise ValueError('unqualified path pattern')
                lowered = pattern.lower()
                if lowered not in {'/mcp*', '/api/*', '/mesh/v1*', '/oauth/authorize', '/*', '*', ARCHIVE_PATH}:
                    if '*' in lowered or lowered.startswith(('/mcp', '/api', '/mesh')):
                        raise ValueError('unqualified path scope')
            if not any(re.fullmatch(re.escape(pattern.lower()).replace(r'\*', '.*'), path.lower())
                       for pattern in patterns):
                continue
        if 'not' in matcher and _matches(matcher['not'], path, host, mesh_enabled):
            continue
        if 'expression' in matcher:
            expr = matcher['expression']
            expr = expr.get('expr') if isinstance(expr, dict) else expr
            if expr != '{env.HIVEMIND_MESH_ENABLED} == "true"':
                raise ValueError('unsupported expression')
            if not mesh_enabled:
                continue
        return True
    return False


# Complete statements keep action names, arguments and method/path chains bound.
# This is a qualified subset of the bundled policy, not a Coraza interpreter.
QUALIFIED_CORAZA_BLOCKS = (
    (
        'SecRule REQUEST_URI_RAW "@rx ^/api/backups/archive(?:\\?|$)" "id:900540,phase:1,pass,nolog,ctl:requestBodyAccess=Off,ctl:responseBodyAccess=Off,ctl:ruleRemoveById=920420"',
    ),
    (
        'SecAction "id:900110,phase:1,pass,nolog,setvar:tx.inbound_anomaly_score_threshold=5,setvar:tx.outbound_anomaly_score_threshold=4"',
    ),
    (
        'SecAction "id:900220,phase:1,pass,nolog,setvar:\'tx.allowed_request_content_type=|application/json|text/plain|multipart/form-data|application/x-www-form-urlencoded|application/octet-stream|\'"',
    ),
    (
        'SecRule REQUEST_URI_RAW "@beginsWith /api/tool" "id:900500,phase:1,pass,nolog,ctl:requestBodyAccess=Off"',
    ),
    (
        'SecRule REQUEST_FILENAME "@rx ^/oauth/(?:authorize|token)$" "id:900510,phase:1,pass,nolog,ctl:ruleRemoveTargetById=931100;ARGS:redirect_uri,ctl:ruleRemoveTargetById=934110;ARGS:redirect_uri"',
    ),
    (
        'SecRule REQUEST_METHOD "@streq POST" "id:900520,phase:1,pass,nolog,chain"',
        'SecRule REQUEST_FILENAME "@streq /api/auth17/oidc/install" "ctl:ruleRemoveTargetById=930120;ARGS_NAMES:/^json\\.secrets(?:\\.[0-9]+)?$/"',
    ),
    (
        'SecRule REQUEST_METHOD "@streq GET" "id:900530,phase:1,pass,nolog,chain"',
        'SecRule REQUEST_FILENAME "@streq /auth/oidc/google/callback" "ctl:ruleRemoveTargetById=930120;ARGS:scope"',
    ),
    (
        'SecRule REQUEST_METHOD "@streq POST" "id:900541,phase:1,pass,nolog,chain"',
        'SecRule REQUEST_FILENAME "@streq /api/auth17/browser/access/actions" "ctl:ruleRemoveTargetById=930120;ARGS:json.route"',
    ),
    (
        'SecRule REQUEST_URI_RAW "@beginsWith /mesh/v1" "id:900490,phase:1,pass,nolog,ctl:requestBodyAccess=Off"',
    ),
)


def _qualify_coraza(directives):
    # Coraza v3.9 skips each physical comment before accumulating continued
    # lines. Joining first would hide an override after a comment ending in \.
    # Reject alternate separators/backtick blocks rather than reinterpret them.
    if any((ord(char) < 32 and char not in '\n\t') or char in '`\x85\u2028\u2029'
           for char in directives):
        raise ValueError('unqualified inspection line syntax')
    lines, pending = [], None
    for physical in directives.split('\n'):
        # Coraza before v3.8 silently stopped at a 64 KiB physical line, even on
        # a comment. Never claim settings beyond such a line.
        if len(physical.encode('utf-8')) >= 65535:
            raise ValueError('unqualified inspection line length')
        line = physical.strip()
        # Coraza v3.9 ends a continued directive on an empty line, reads "#" as
        # text inside a SecRule operator, and puts a blank before an indented
        # continued line (harmless after a blank or a comma).
        if pending is not None and (
                not line
                or line.startswith('#') and pending.lower().startswith('secrule')
                or not line.startswith('#') and physical[0] in ' \t' and pending[-1:] not in (' ', '\t', ',')):
            raise ValueError('unqualified inspection continuation')
        if not line or line.startswith('#'):
            continue
        if line.endswith('\\'):
            pending = (pending or '') + line[:-1]
            continue
        lines.append((pending or '') + line)
        pending = None
    if pending is not None:
        raise ValueError('unqualified inspection continuation')
    includes, settings, seen_blocks, exclusions = set(), {}, set(), set()
    names = {'SecRuleEngine', 'SecRequestBodyAccess', 'SecRequestBodyLimit',
             'SecRequestBodyNoFilesLimit', 'SecRequestBodyLimitAction'}
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith('Include '):
            target = line.removeprefix('Include ')
            if settings:
                raise ValueError('unqualified Include order')
            if target not in {'@coraza.conf-recommended', '@crs-setup.conf.example', '@owasp_crs/*.conf'} or target in includes:
                raise ValueError('unqualified Include target')
            includes.add(target)
            index += 1
            continue
        parts = line.split()
        if parts[0] in names:
            name = parts[0]
            if name in settings or len(parts) != 2:
                raise ValueError('unqualified inspection setting')
            value = parts[1]
            if name in {'SecRuleEngine', 'SecRequestBodyAccess'} and value != 'On':
                raise ValueError('unqualified inspection engine')
            if name in {'SecRequestBodyLimit', 'SecRequestBodyNoFilesLimit'} and not re.fullmatch(r'[0-9]{1,12}', value):
                raise ValueError('unqualified inspection limit')
            if name == 'SecRequestBodyLimitAction' and value not in ENUMS['inspection_action']:
                raise ValueError('unqualified inspection action')
            settings[name] = value
            index += 1
            continue
        for block in QUALIFIED_CORAZA_BLOCKS:
            if tuple(lines[index:index + len(block)]) == block:
                if block in seen_blocks:
                    if 'requestBodyAccess' in block[0]:
                        raise ValueError('unqualified body exclusion')
                    raise ValueError('unqualified inspection duplicate rule')
                seen_blocks.add(block)
                for prefix in ('/api/tool', '/mesh/v1'):
                    if block[0].startswith('SecRule REQUEST_URI_RAW "@beginsWith ' + prefix + '" '):
                        exclusions.add(prefix)
                index += len(block)
                break
        else:
            # Includes and complete blocks are deliberately closed: allow,
            # skipAfter, arbitrary setvar/ctl and orphan chains cannot qualify.
            if 'requestbodyaccess' in line.lower():
                raise ValueError('unqualified body exclusion')
            raise ValueError('unqualified inspection policy')
    if (settings.get('SecRuleEngine') != 'On'
            or ('SecRequestBodyAccess' not in settings and '@coraza.conf-recommended' not in includes)):
        raise ValueError('unqualified inspection engine')
    # load_owasp_crs only exposes embedded files; these Include statements
    # actually load setup and detection rules into the engine.
    if not {'@crs-setup.conf.example', '@owasp_crs/*.conf'} <= includes:
        raise ValueError('unqualified inspection includes')
    if not {'SecRequestBodyLimit', 'SecRequestBodyNoFilesLimit', 'SecRequestBodyLimitAction'} <= settings.keys():
        raise ValueError('unqualified inspection')
    return settings, exclusions, seen_blocks


def extract_routes(config, *, host, mesh_enabled=True, listener_port=None):
    """Project only matched known Caddy handlers. Unsupported policy fails closed.

    This deliberately is not a generic proxy/configuration interpreter. Defaults
    omitted from Caddy's loaded JSON remain unqualified, rather than guessed.
    """
    if not _plain_host(host):
        raise ValueError('unqualified observed host')
    servers = [server for server in config['apps']['http']['servers'].values()
               if listener_port is None or any(address.rsplit(':', 1)[-1] == str(listener_port)
                   for address in server.get('listen', []))]
    if any(set(server) & {'read_timeout', 'read_header_timeout', 'write_timeout',
                          'idle_timeout', 'max_header_bytes'} for server in servers):
        raise ValueError('server-wide limits require qualification')
    result = {}
    for name, path in ROUTES.items():
        metrics, proxies, bodies, wafs, zones = {}, [], [], [], []

        def walk(routes):
            matched_groups = set()
            for route in routes:
                group = route.get('group')
                if group and group in matched_groups:
                    continue
                if not _matches(route.get('match'), path, host, mesh_enabled):
                    continue
                if group:
                    matched_groups.add(group)
                for handler in route.get('handle', []):
                    kind = handler.get('handler')
                    if kind == 'subroute':
                        if walk(handler.get('routes', [])):
                            return True
                    elif kind == 'reverse_proxy':
                        if set(handler) - {'handler', 'upstreams', 'transport', 'flush_interval', 'headers'}:
                            raise ValueError('unsupported proxy handler options')
                        proxies.append(handler)
                        return True
                    elif kind == 'request_body':
                        if set(handler) - {'handler', 'max_size'}:
                            raise ValueError('unsupported request body handler options')
                        bodies.append(handler['max_size'])
                    elif kind == 'waf':
                        if (set(handler) - {'handler', 'directives', 'include', 'load_owasp_crs',
                                                'tx_id_req_header'}
                                or handler.get('include') not in (None, [])
                                or handler.get('tx_id_req_header') not in (None, '')
                                or handler.get('load_owasp_crs') is not True):
                            raise ValueError('unsupported waf handler options')
                        wafs.append(handler)
                    elif kind == 'rate_limit':
                        zones.extend(handler['rate_limits'].values())
                    elif kind == 'static_response':
                        return True
                    elif kind != 'headers':
                        raise ValueError('unsupported handler')
                if route.get('terminal'):
                    raise ValueError('terminal site has no qualified response')
            return False

        for server in servers:
            walk(server.get('routes', []))
        if len(proxies) != 1 or len(bodies) > 1 or len(wafs) > 1:
            raise ValueError('ambiguous route')
        if bodies:
            metrics['body_bytes'] = bodies[0]
        transport = proxies[0].get('transport', {})
        if set(transport) - {'protocol', 'read_timeout', 'write_timeout', 'response_header_timeout'}:
            raise ValueError('unsupported transport limits')
        for key, target in [('read_timeout', 'read_seconds'), ('write_timeout', 'write_seconds'),
                            ('response_header_timeout', 'headers_seconds')]:
            if key in transport:
                metrics[target] = transport[key] / 1_000_000_000
        for zone in zones:
            if not _matches(zone.get('match'), path, host, mesh_enabled):
                continue
            global_zone = not zone.get('match')
            prefix = 'global' if global_zone else 'rate'
            if prefix + '_events' in metrics:
                raise ValueError('overlapping rate limits')
            metrics[prefix + '_events'] = zone['max_events']
            metrics[prefix + '_window_seconds'] = zone['window'] / 1_000_000_000
            key = zone.get('key')
            metrics[prefix + '_key'] = {'{http.request.remote.host}': 'remote_host',
                                   '{http.request.client_ip}': 'client_ip'}.get(key, 'other')
        metrics['body_inspection'] = bool(wafs)
        if wafs:
            directives = wafs[0]['directives']
            if isinstance(directives, list):
                directives = '\n'.join(directives)
            settings, exclusions, blocks = _qualify_coraza(directives)
            metrics['inspection_bytes'] = int(settings['SecRequestBodyLimit'])
            metrics['inspection_no_files_bytes'] = int(settings['SecRequestBodyNoFilesLimit'])
            metrics['inspection_action'] = settings['SecRequestBodyLimitAction']
            # Only the complete qualified threshold action can supply scores.
            for block in blocks:
                for key, directive in [('inbound_score', 'inbound_anomaly_score_threshold'),
                                       ('outbound_score', 'outbound_anomaly_score_threshold')]:
                    found = re.search(r'tx\.' + directive + r'=(\d+)', block[0])
                    if found:
                        metrics[key] = int(found[1])
            metrics['tool_body_inspection'] = '/api/tool' not in exclusions
            if any(path.startswith(prefix) for prefix in exclusions):
                metrics['body_inspection'] = False
        result[name] = dict(enabled=name != 'mesh' or mesh_enabled, metrics=metrics)
    return result
