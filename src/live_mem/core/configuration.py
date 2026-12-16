"""Explicit, secret-free operator inventory of the running Core process."""
from hivemind_inference.operator_config import (
    DraftRefused, field_rows, profile_rows, prepare_changes, serialize_changes, spec, origin,
)


CORE_FIELDS = {
    'mcp_server_name': spec('Service name', 'Server', 'Name advertised by this service.'),
    'mcp_server_host': spec('Listen address', 'Server', 'Address consumed by the server launcher.'),
    'mcp_server_port': spec('Listen port', 'Server', 'TCP port consumed by the server launcher.'),
    'mcp_server_debug': spec('Debug mode', 'Server', 'Diagnostic verbosity; may affect error detail.', kind='switch'),
    'hivemind_mesh_enabled': spec('Project Mesh', 'Mesh', 'Strict true/false startup gate; requires qualified peer identity configuration.', kind='switch', editable=False),
    'hivemind_auth': spec('Authentication mode', 'Security', 'Strict on/off startup mode; off requires a qualified local ingress.'),
    'hivemind_local_ingress': spec('Local ingress profile', 'Security', 'Qualified ingress profile used only with authentication off.'),
    'hivemind_local_port': spec('Local ingress port', 'Security', 'Declared local ingress port used with authentication off.'),
    'admin_bootstrap_key': spec('Bootstrap credential', 'Security', 'Only configured presence is reported.', secret=True),
    'auth_runtime_install_file': spec('Native installation descriptor', 'Security', 'Path only; installation content and credentials are never read by this view.'),
    'auth_runtime_oidc_install_file': spec('OIDC installation descriptor', 'Security', 'Path only; identity-provider credentials remain private.'),
    'auth_runtime_oauth_policy_file': spec('OAuth policy descriptor', 'Security', 'Path only; OAuth policy content remains under its existing authority.'),
    'auth_browser_session_seconds': spec('Browser inactivity timeout', 'Security', 'Activity-renewed session window; cannot exceed the absolute cap.', unit='seconds', kind='expiry'),
    'auth_browser_session_absolute_seconds': spec('Browser absolute session cap', 'Security', 'Fresh authentication required at this immutable bound; limits stale access without SCIM.', unit='seconds', kind='expiry'),
    'auth_browser_trusted_proxies': spec('Trusted browser proxies', 'Security', 'Explicit proxy networks allowed to attest HTTPS.'),
    'auth_browser_sessions_per_user': spec('Browser sessions per user', 'Security', 'Must remain below instance session capacity.', unit='sessions/user', kind='capacity'),
    'auth_browser_sessions_total': spec('Browser session capacity', 'Security', 'Total admitted browser sessions.', unit='sessions', kind='capacity'),
    'auth_browser_step_up_seconds': spec('Step-up confirmation window', 'Security', 'How long a fresh confirmation covers protected identity, access and Mesh actions.', unit='seconds', kind='expiry'),
    'auth_oidc_connections_file': spec('OIDC connections file', 'Security', 'Path only; the file holds secret references, never secret values.'),
    'auth_oidc_standard_sso_connections': spec('Standard SSO connections', 'Security', 'OIDC connections whose existing provider session may confirm identity; not fresh authentication or MFA. Others stay strict.'),
    # Authority identity and recovery inputs are startup-only. Paths can
    # expose deployment details, so report their configured presence only.
    'authority_backend': spec('Authority backend', 'Storage', 'Selected authority store backend; changing it requires an explicit migration.', editable=False),
    'authority_store_path': spec('Authority store file', 'Storage', 'Only configured presence is reported.', secret=True, editable=False),
    'authority_postgres_dsn_file': spec('Authority database credential file', 'Storage', 'Only configured presence is reported.', secret=True, editable=False),
    'authority_postgres_schema': spec('Authority database schema', 'Storage', 'Qualified authority namespace; startup-only.', editable=False),
    'authority_image_digest': spec('Authority image digest', 'Storage', 'Installed authority image identity; startup-only.', editable=False),
    'authority_audit_prefix': spec('Authority audit prefix', 'Storage', 'Durable audit namespace; startup-only.', editable=False),
    'storage_backend': spec('Object backend', 'Storage', 'Startup selection; changing it requires an explicit data transition.', editable=False),
    'sqlite_path': spec('Local object database', 'Storage', 'Private persistent file; startup-only, never a migration toggle.', editable=False),
    'sqlite_deployment_id': spec('Local deployment identity', 'Storage', 'Immutable installation ownership binding.', editable=False),
    'sqlite_create': spec('Fresh local initialization', 'Storage', 'Explicit initial creation only; not a recovery fallback.', kind='switch', editable=False),
    'sqlite_busy_timeout_ms': spec('Local storage lock wait', 'Storage', 'Bounded startup lock-wait budget.', unit='milliseconds', kind='timeout', editable=False),
    'hivemind_internal_port': spec('Machine-only Core port', 'Storage', 'Unpublished Graph authority listener opened with SQLite; never route it through the WAF.', editable=False),
    's3_endpoint_url': spec('S3 endpoint origin', 'Storage', 'Origin only; enter a complete new endpoint to prepare a change.', origin_only=True),
    's3_access_key_id': spec('S3 access credential', 'Storage', 'Only configured presence is reported.', secret=True),
    's3_secret_access_key': spec('S3 secret credential', 'Storage', 'Only configured presence is reported.', secret=True),
    's3_bucket_name': spec('S3 bucket', 'Storage', 'Bucket used by this process; changing it is not a data migration.'),
    's3_region_name': spec('S3 region', 'Storage', 'Region used for storage requests.'),
    's3_signature_mode': spec('S3 signature mode', 'Storage', 'dual for supported legacy storage or sigv4.'),
    'llmaas_api_url': spec('Legacy chat endpoint field', 'Inference', 'Compatibility field; the resolved profile below is authoritative.', origin_only=True, state='inactive'),
    'llmaas_api_key': spec('Legacy chat credential field', 'Inference', 'Compatibility field; current credential presence is reported by the resolved profile.', secret=True, state='inactive'),
    'llmaas_model': spec('Legacy chat model field', 'Inference', 'Compatibility field; the resolved profile below is authoritative.', state='inactive'),
    'llmaas_context_window': spec('Legacy context field', 'Inference', 'Compatibility field; the resolved profile below is authoritative.', state='inactive'),
    'llmaas_max_tokens': spec('Legacy output field', 'Inference', 'Compatibility field; the resolved profile below is authoritative.', state='inactive'),
    'llmaas_temperature': spec('Legacy temperature field', 'Inference', 'Compatibility field; the resolved profile below is authoritative.', state='inactive'),
    'llm_model_effort': spec('Historical effort field', 'Inference', 'The shared resolved profile uses its own explicit family selection.', state='inactive'),
    'long_embedded_url': spec('Embedded LONG origin', 'LONG', 'Internal service origin; the diagnostic never follows a draft endpoint.', origin_only=True),
    'long_embedded_token': spec('Embedded LONG environment credential', 'LONG', 'Configured environment presence only; a generated file credential is a separate source.', secret=True),
    'long_embedded_token_file': spec('Embedded LONG credential file', 'LONG', 'Deployment-owned path; canonical Compose pins this key. Used when no environment credential is provided. Contents are never exposed.', editable=False),
    'proxy_url': spec('External proxy origin', 'Server', 'External egress proxy; credentials, path, query and fragment are withheld.', origin_only=True),
    'default_rules_file': spec('Default rules file', 'Memory', 'File path selected for new ordinary spaces; personal spaces use PERSONAL_RULES_FILE. Existing rules remain space-owned.'),
    'personal_rules_file': spec('Personal rules file', 'Memory', 'File path for new personal spaces; empty selects the shipped personal template. Existing personal rules remain space-owned.'),
    'consolidation_timeout': spec('Consolidation call timeout', 'Memory', 'Deadline for one model call, not the entire queue.', unit='seconds/call', kind='timeout'),
    'consolidation_transient_retries': spec('Transient retries', 'Memory', 'Retries after the initial call, using the existing 60/120/300-second pacing.', unit='retries', kind='retry'),
    'consolidation_max_notes': spec('Exact GC selection ceiling', 'Memory', 'Applies to exact GC selections; ordinary consolidation consumes all eligible notes.', unit='notes/GC selection', kind='hard_limit'),
    'consolidation_batch_size': spec('Consolidation model batch', 'Memory', 'Notes per model request; not a total run ceiling.', unit='notes/call', kind='batch'),
    'consolidation_cooldown_seconds': spec('Consolidation cooldown', 'Memory', 'Minimum spacing for guarded admission on the same space.', unit='seconds/space', kind='cooldown'),
    'auto_consolidation_threshold': spec('Automatic consolidation trigger', 'Memory', 'Eligible note count; 0 disables admission. Space override may inherit or replace this default.', unit='eligible notes', kind='trigger'),
    'consolidation_validation_enabled': spec('Claim-attribution diagnostics', 'Memory', 'Optional deterministic observation of unattributed claims.', kind='switch'),
    'consolidation_validation_max_examples': spec('Attribution examples', 'Memory', 'Maximum diagnostic examples returned.', unit='examples', kind='capacity'),
    'mid_auto_compact': spec('Automatic MID compaction', 'Memory', 'One threshold-based pass after successful consolidation with processed notes; route guards remain.', kind='switch'),
    'mid_auto_archive': spec('Automatic LONG projection', 'Memory', 'Independent projection of retained MID captures; does not change commit authority.', kind='switch'),
    'mid_auto_archive_spaces': spec('LONG projection spaces', 'Memory', 'Exact space IDs admitted when automatic LONG projection is on. Unset admits every space; an empty list admits none. Excluded captures stay pending.'),
    'mid_archive_projection_timeout_seconds': spec('LONG projection deadline', 'Memory', 'Budget for all LONG calls of one capture in one projector pass; a pass holds the space lifecycle lock while it runs, storage reads and writes included. A manual retry keeps its fixed 60 seconds.', unit='seconds/capture', kind='timeout'),
    'operational_directory': spec('Operational state directory', 'Storage', 'Private instance volume on a durable local filesystem, provisioned once by the explicit init service; startup-only.', editable=False),
    'analytics_enabled': spec('Portal analytics', 'Storage', 'Collection of derived instance-local activity history.', kind='switch'),
    'short_trash_retention_days': spec('SHORT trash retention', 'Memory', 'Restore window for SHORT notes consumed by consolidation, from trash entry; not secure erasure.', unit='days', kind='retention'),
    'analytics_retention_days': spec('Analytics retention', 'Storage', 'Retention of derived statistics, not notes or retained MID captures.', unit='days', kind='retention'),
    'hourly_summaries_enabled': spec('Hourly space summaries', 'Inference', 'Opt-in background summaries of completed UTC hours; derived, never SHORT or MID.', kind='switch'),
    'hourly_summaries_retention_days': spec('Hourly summary retention', 'Storage', 'Serving window of derived summaries; sources are rechecked on every read.', unit='days', kind='retention'),
    'hourly_summaries_concurrency': spec('Hourly summary concurrency', 'Inference', 'Concurrent provider requests of the summary worker.', unit='requests', kind='capacity'),
    'backup_transfer_concurrency': spec('Backup transfer concurrency', 'Storage', 'Maximum simultaneous archive downloads and administrator imports in independent pools per Core process; requires restart. Disk and restore guards still apply.', unit='transfers/direction/process', kind='capacity'),
    'bank_file_max_size': spec('MID file compaction threshold', 'Memory', 'Advisory per-file persisted UTF-8 size and compaction target, not a hard write cap.', unit='UTF-8 bytes/file', kind='advisory'),
    'graph_push_volatile_files': spec('Volatile MID filenames', 'LONG', 'Basenames skipped by ordinary graph push unless the existing manage opt-in is used.'),
    's3_sse': spec('S3 encryption mode', 'Storage', 'Application-requested server-side encryption; backend policy remains separate.'),
    's3_sse_kms_key_id': spec('KMS key reference', 'Storage', 'Only configured presence is reported.', secret=True),
    'response_max_bytes': spec('Response body ceiling', 'Server', 'Maximum application response body.', unit='bytes', kind='hard_limit'),
    'mcp_request_max_bytes': spec('MCP request ceiling', 'Server', 'Raw application envelope; WAF/proxies may impose distinct bounds.', unit='bytes', kind='hard_limit'),
    'api_tool_max_body_bytes': spec('Portal tool body ceiling', 'Server', 'Maximum /api/tool request body.', unit='bytes', kind='hard_limit'),
    'admin_audit_ring_size': spec('Recent audit capacity', 'Security', 'Local in-memory ring, not durable audit retention.', unit='events', kind='capacity'),
}


def effective_rows(entries, settings, inference):
    """#3742: the configured value stays; add what the running process really does and why."""
    from .hourly.state import hourly_effective_state
    from .local_mode import local_mode_active
    hourly, reason = hourly_effective_state(settings, local_mode=local_mode_active(),
                                            chat_configured=inference.chat is not None)
    effective = {'HOURLY_SUMMARIES_ENABLED': (hourly, reason),
                 'ANALYTICS_ENABLED': ('running' if settings.analytics_enabled else 'off', None)}
    for row in entries:
        if row['key'] in effective:
            row['effective_state'], row['effective_reason'] = effective[row['key']]
            if row['effective_reason']:
                row['help'] += f" Effective state: {row['effective_state']} ({row['effective_reason']})."


def configuration_snapshot(settings, inference):
    entries = field_rows(settings, CORE_FIELDS, 'core')
    # Resolved legacy rows deliberately replace compatibility rows sharing the
    # same environment key; inactive defaults never masquerade as active values.
    active = profile_rows(inference, 'core')
    active_keys = {row['key'] for row in active}
    entries = [row for row in entries if row['key'] not in active_keys] + active
    effective_rows(entries, settings, inference)
    return dict(status='ok', service='core', entries=entries)


# Published only by create_app from the object it actually consumed. No .env
# reload, identity file read or private signing capability enters this view.
_mesh_config = None
_portal_config = None


def bind_mesh_config(config):
    global _mesh_config
    _mesh_config = config


def bind_portal_config(probe):
    global _portal_config
    _portal_config = probe


def process_flag_rows():
    rows = []
    for key, label, default in (('HIVEMIND_PORTAL_PROBE', 'Isolated Portal probe', False),):
        rows.append(dict(spec(label, 'Server', 'Consumed by the running static-file middleware; requires restart.', kind='switch', editable=False),
            key=key, service='core', source='middleware_startup', scope='instance',
            state='active' if _portal_config is not None else 'not_observed', value=_portal_config,
            default=default, default_known=True, value_type='bool'))
    return rows


def mesh_rows():
    from ..mesh import config as mesh
    fields = (
        ('PUBLIC_URL', 'public_url', 'Peer origin', '', None),
        ('DISPLAY_NAME', 'display_name', 'Peer display name', '', None),
        ('PRIVATE_KEY', None, 'Peer signing credential', '', None),
        ('CONTROL_MAX_BYTES', 'control_max_bytes', 'Control request ceiling', 'bytes', mesh.DEFAULT_MESH_CONTROL_MAX_BYTES),
        ('BOOTSTRAP_MAX_BYTES', 'bootstrap_max_bytes', 'Bootstrap byte ceiling', 'bytes', mesh.DEFAULT_MESH_BOOTSTRAP_MAX_BYTES),
        ('BOOTSTRAP_MAX_OBJECTS', 'bootstrap_max_objects', 'Bootstrap object ceiling', 'objects', mesh.DEFAULT_MESH_BOOTSTRAP_MAX_OBJECTS),
    )
    rows = []
    for suffix, attribute, label, unit, default in fields:
        value = getattr(_mesh_config, attribute) if _mesh_config and attribute else None
        row = dict(spec(label, 'Mesh', 'Consumed startup Mesh configuration; disabled values are not observed.',
            unit=unit, editable=False, secret=attribute is None),
            key='HIVEMIND_MESH_' + suffix, service='core', source='mesh_startup', scope='instance',
            state='active' if _mesh_config else 'not_observed', value=origin(value) if suffix == 'PUBLIC_URL' else value,
            default=default, default_known=default is not None, value_type='str')
        if attribute is None and _mesh_config:
            row['presence'] = True
        rows.append(row)
    return rows


def oauth_rows():
    from .auth_runtime import get_auth_runtime
    runtime = get_auth_runtime()
    oauth = runtime.native.oauth if runtime else None
    policy = oauth.policy if oauth else None
    fields = (
        ('issuer', 'OAuth issuer origin', '', 'setting'),
        ('code_lifetime_seconds', 'OAuth code lifetime', 'seconds', 'expiry'),
        ('access_lifetime_seconds', 'OAuth access lifetime', 'seconds', 'expiry'),
        ('family_lifetime_seconds', 'OAuth family lifetime', 'seconds', 'expiry'),
        ('max_active_families', 'OAuth family capacity', 'families', 'capacity'),
        ('max_active_families_per_agent', 'OAuth families per agent', 'families/agent', 'capacity'),
        ('static_clients', 'Static OAuth clients', '', 'switch'),
    )
    rows = []
    for name, label, unit, kind in fields:
        value = getattr(policy, name) if policy else None
        rows.append(dict(spec(label, 'Security', 'Consumed native OAuth policy; managed by its installation file, not an invented .env key.',
            unit=unit, kind=kind, editable=False), key='auth.oauth.policy.' + name,
            service='core', source='runtime_policy', scope='instance',
            state='active' if policy else 'not_configured', value=origin(value) if name == 'issuer' else value,
            default=None, default_known=False, value_type=type(value).__name__))
    return rows


async def read_long(settings, changes=None):
    """Fixed internal destination, existing credential, direct bounded transport."""
    import asyncio
    import json
    import httpx2
    from .embedded_secret import resolve_embedded_token
    from .graph_bridge import get_graph_bridge, GraphMemoryClient
    token = resolve_embedded_token(settings, generate=False)
    url = settings.long_embedded_url
    if not url or not token or get_graph_bridge()._guard_url(url) is not None:
        raise DraftRefused('long_unavailable')
    async with asyncio.timeout(10):
        async with httpx2.AsyncClient(trust_env=False, follow_redirects=False,
                verify=httpx2.create_ssl_context(trust_env=True), timeout=10) as client:
            async with client.stream('GET' if changes is None else 'POST',
                    GraphMemoryClient(url, token)._base_url + '/internal/operator-configuration',
                    headers={'Authorization': 'Bearer ' + token},
                    **({} if changes is None else {'json': changes})) as response:
                if response.status_code != 200:
                    raise DraftRefused('long_unavailable')
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > settings.response_max_bytes:
                        raise DraftRefused('long_unavailable')
    result = json.loads(body)
    if (type(result) is not dict or result.get('status') != 'ok'
            or result.get('service') != 'long' or type(result.get('entries')) is not list):
        raise DraftRefused('long_unavailable')
    return result


async def missing_settings(settings):
    """Report only requirements confirmed against Core's effective settings."""
    from ..auth.context import read_authority
    from .auth_runtime import get_auth_runtime

    if settings.auth_oidc_connections_file is not None or settings.hivemind_auth == 'off':
        return []
    runtime = get_auth_runtime()
    if runtime is None or runtime.state != 'ready':
        return []
    try:
        active = await read_authority(runtime.authority.read, None,
            lambda q: any(row['status'] == 'active' for row in q.scan('oidc_connections')))
    except Exception:
        # Unavailable authority cannot establish that configuration is required.
        return []
    if not active:
        return []
    return [{
        'key': 'AUTH_OIDC_CONNECTIONS_FILE',
        'service': 'Core',
        'impact': 'Active OIDC connections cannot be used to sign in.',
        'action': 'Set the path to the private OIDC connections file and restart Core.',
    }]


async def operator_configuration(changes=None):
    from ..auth.context import check_admin_permission
    from ..config import get_settings
    from .inference_runtime import get_inference_runtime
    from .operating_limits import fixed_rows
    denied = check_admin_permission()
    if denied:
        return denied
    settings = get_settings()
    inference = get_inference_runtime().config
    try:
        core = configuration_snapshot(settings, inference)
        core['entries'] += mesh_rows() + oauth_rows() + process_flag_rows() + fixed_rows('core')
        requirements = await missing_settings(settings)
        try:
            long = await read_long(settings)
        except Exception:
            long = dict(status='unavailable', service='long', entries=[], reason='long_unavailable')
        denied = check_admin_permission()
        if denied:
            return denied
        from .upstream_configuration import read_report
        sections = [core, long, read_report()]
        # One environment assignment may feed multiple service consumers. A
        # consumer without a qualified preview keeps that shared key read-only.
        readonly = {row['key'] for section in (core, long) for row in section['entries']
                    if row['state'] in ('active', 'not_observed') and not row['editable']}
        for section in (core, long):
            for row in section['entries']:
                if row['key'] in readonly:
                    if row['editable']:
                        row['help'] += ' Shared key: not all consumers support this .env preview.'
                    row['editable'] = False
        result = dict(status='ok' if long['status'] == 'ok' else 'partial', sections=sections,
                      missing_settings=requirements)
        if changes is not None:
            if type(changes) is not dict:
                raise DraftRefused('invalid_changes')
            if long['status'] != 'ok':
                raise DraftRefused('long_inventory_required_for_preview')
            candidates = core['entries'] + long['entries']
            for key in changes:
                matched = [row for row in candidates if row['key'] == key and row['state'] == 'active']
                if not matched or any(not row['editable'] or row['secret'] for row in matched):
                    raise DraftRefused('setting_not_editable')
            core_keys = {row['key'] for row in core['entries'] if row['editable']}
            long_keys = {row['key'] for row in long['entries'] if row['editable']}
            core_profiles = {row['key'] for row in core['entries'] if row['kind'] == 'profile' and row['editable']}
            long_profiles = {row['key'] for row in long['entries'] if row['kind'] == 'profile' and row['editable']}
            if any(key in (core_profiles | long_profiles) and key not in (core_profiles & long_profiles) for key in changes):
                raise DraftRefused('inference_families_disagree')
            local = {key: value for key, value in changes.items() if key in core_keys}
            remote = {key: value for key, value in changes.items() if key in long_keys}
            draft = prepare_changes(settings, CORE_FIELDS, inference, local)
            if remote:
                validated = await read_long(settings, remote)
                other = validated['draft']
                if (set(other) != {'assignments', 'removals'}
                        or set(other['assignments']) != {key for key, value in remote.items() if value is not None}
                        or set(other['removals']) != {key for key, value in remote.items() if value is None}):
                    raise DraftRefused('long_preview_unverified')
                for key in draft['assignments'].keys() & other['assignments'].keys():
                    if draft['assignments'][key] != other['assignments'][key]:
                        raise DraftRefused('service_constraints_disagree')
                draft['assignments'].update(other['assignments'])
                draft['removals'] = sorted(set(draft['removals'] + other['removals']))
            denied = check_admin_permission()
            if denied:
                return denied
            env = serialize_changes(draft['assignments'])
            # python-dotenv escapes backslashes inside its quoted values;
            # Compose preserves them. Do not offer a shared-file snippet with
            # this known consumer divergence. Quote escapes alone are safe.
            if r'\\' in env:
                raise DraftRefused('dotenv_consumer_semantics_unqualified')
            result['draft'] = dict(draft, env=env,
                services=([ 'core' ] if local else []) + ([ 'long' ] if remote else []),
                message='Preview only. Replace these assignments in the correct service environment; remove listed keys to restore defaults. Process environment takes precedence over .env. Restart affected services after deployment; no change was applied.')
        return result
    except DraftRefused as error:
        messages = {
            'long_inventory_required_for_preview': 'LONG must be available to validate a shared .env draft. Refresh after restoring its internal diagnostic.',
            'inference_families_disagree': 'Core and LONG use different inference families. A shared .env change cannot be validated safely.',
            'service_constraints_disagree': 'Core and LONG normalize this assignment differently. Prepare their deployment environments separately.',
            'dotenv_consumer_semantics_unqualified': 'This draft requires backslash escapes that Python and Docker Compose parse differently. No shared .env preview was generated; prepare those values through your deployment procedure.',
        }
        return dict(status='error', reason=str(error), message=messages.get(str(error),
            'Configuration preview refused; active settings are unchanged.'))
    except Exception:
        return dict(status='error', reason='configuration_unavailable', message='Configuration could not be verified.')
