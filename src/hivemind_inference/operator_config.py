"""Stateless operator projections used by Core and its embedded LONG process.

Only explicitly classified fields cross this boundary. These helpers neither
install settings nor construct provider transports.
"""
import json
import math
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from pydantic import TypeAdapter
from pydantic_core import PydanticUndefined


class DraftRefused(ValueError):
    """Closed, value-free diagnostics, including when startup validation fails."""


def spec(label, group, help, *, unit='', kind='setting', secret=False,
         editable=True, origin_only=False, state='active'):
    return dict(label=label, group=group, help=help, unit=unit, kind=kind,
                secret=secret, editable=editable, origin_only=origin_only, state=state)


def origin(value):
    if not value:
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme not in ('http', 'https', 'bolt', 'neo4j', 'neo4j+s', 'bolt+s') or not parts.hostname:
            return None
        host = parts.hostname
        if ':' in host:
            host = '[' + host + ']'
        return f'{parts.scheme}://{host}' + (f':{parts.port}' if parts.port else '')
    except (ValueError, TypeError):
        return None


def field_rows(settings, definitions, service):
    fields = type(settings).model_fields
    if set(fields) != set(definitions):
        raise DraftRefused('unclassified_settings')
    rows = []
    for name, definition in definitions.items():
        field = fields[name]
        value = getattr(settings, name)
        default = field.get_default(call_default_factory=True)
        row = dict(definition, key=name.upper(), service=service,
                   source='process_settings', scope='instance',
                   default_known=default is not PydanticUndefined,
                   value=None, default=None,
                   value_type=str(field.annotation).replace('typing.', ''))
        if definition['secret']:
            row.update(presence=bool(value), editable=False, default_known=False)
        elif definition['state'] != 'active':
            row.update(editable=False, default_known=False)
        else:
            row['value'] = origin(value) if definition['origin_only'] else value
            if row['default_known']:
                row['default'] = origin(default) if definition['origin_only'] else default
        rows.append(row)
    return rows


def validate_settings_changes(settings, definitions, changes):
    if type(changes) is not dict:
        raise DraftRefused('invalid_changes')
    fields = type(settings).model_fields
    if set(fields) != set(definitions):
        raise DraftRefused('unclassified_settings')
    prospective = {name: getattr(settings, name) for name in fields}
    changed, removals = {}, []
    for key, value in changes.items():
        name = key.lower() if type(key) is str else ''
        definition = definitions.get(name)
        if (definition is None or key != name.upper() or definition['secret']
                or not definition['editable'] or definition['state'] != 'active'):
            raise DraftRefused('setting_not_editable')
        field = fields[name]
        if value is None:
            value = field.get_default(call_default_factory=True)
            if value is PydanticUndefined:
                raise DraftRefused('required_setting')
            removals.append(key)
        else:
            try:
                value = TypeAdapter(field.annotation).validate_python(value, strict=True)
                if isinstance(value, float) and not math.isfinite(value):
                    raise ValueError
                if definition['origin_only'] and value:
                    parts = urlsplit(value)
                    if parts.username or parts.password or parts.query or parts.fragment or origin(value) is None:
                        raise ValueError
            except Exception:
                raise DraftRefused('invalid_setting_value') from None
            changed[key] = name
        prospective[name] = value
    try:
        # model_validate preserves current secrets internally, does not reload
        # .env/process values, and reuses the owning service's startup rules.
        validated = type(settings).model_validate(prospective)
    except Exception:
        # Pydantic/custom validators may retain secret input or URLs in errors.
        raise DraftRefused('startup_constraints_failed') from None
    return {key: getattr(validated, name) for key, name in changed.items()}, removals


def serialize_changes(assignments):
    """Use python-dotenv's existing writer and verify its reader round trip.

    The private scratch file is never the operator's deployment .env. There is
    no arbitrary key-count cap or alternate handwritten quoting implementation.
    """
    from dotenv import dotenv_values, set_key

    expected = {}
    for key, value in assignments.items():
        if type(key) is not str or not re.fullmatch('[A-Z][A-Z0-9_]*', key) or value is None:
            raise DraftRefused('invalid_export')
        if type(value) is bool:
            text = 'true' if value else 'false'
        elif type(value) is str:
            text = value
        else:
            try:
                text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
            except (ValueError, TypeError):
                raise DraftRefused('invalid_export') from None
        if '\x00' in text:
            raise DraftRefused('invalid_export')
        expected[key] = text
    with TemporaryDirectory(prefix='hivemind-config-preview-') as directory:
        path = Path(directory) / 'preview.env'
        path.touch(mode=0o600)
        for key, value in expected.items():
            set_key(path, key, value, quote_mode='always')
        if dict(dotenv_values(path, encoding='utf-8', interpolate=True)) != expected:
            raise DraftRefused('dotenv_roundtrip_failed')
        return path.read_text(encoding='utf-8')


def profile_rows(config, service):
    rows = []
    for role, profile in (('chat', config.chat), ('embedding', config.embedding)):
        if profile is None:
            rows.append(dict(key=f'INFERENCE_{role.upper()}_PROFILE', service=service,
                group='Inference', label=f'{role.title()} profile', help='No resolved profile is configured.',
                unit='', kind='profile', source='resolved_profile', scope='instance',
                state='not_configured', value=None, default=None, default_known=False,
                editable=False, secret=False, origin_only=False, value_type='str'))
            continue
        legacy = profile.source == 'legacy'
        prefix = 'LLMAAS_' if legacy else f'INFERENCE_{role.upper()}_'
        attributes = [('provider_id', 'PROVIDER', 'Provider', ''),
                      ('endpoint', 'API_URL', 'Endpoint origin', ''),
                      ('api_key', 'API_KEY', 'API credential', ''),
                      ('configured_model', 'MODEL', 'Model', '')]
        if role == 'chat':
            attributes += [('context_window', 'CONTEXT_WINDOW', 'Context window', 'tokens'),
                ('max_output_tokens', 'MAX_TOKENS' if legacy else 'MAX_OUTPUT_TOKENS', 'Maximum output', 'tokens'),
                ('temperature', 'TEMPERATURE', 'Temperature', ''),
                ('reasoning_effort', 'EFFORT', 'Reasoning effort', '')]
        else:
            attributes += [('expected_dimensions', 'EMBEDDING_DIMENSIONS' if legacy else 'DIMENSIONS', 'Vector dimensions', 'dimensions')]
        for attribute, suffix, label, unit in attributes:
            if legacy and attribute == 'provider_id':
                key = f'LEGACY_{role.upper()}_PROVIDER'
            elif legacy and role == 'embedding' and suffix == 'MODEL':
                key = 'LLMAAS_EMBEDDING_MODEL'
            else:
                key = prefix + suffix
            # The legacy embedding role shares its endpoint/credential with
            # chat; use one row per actual environment key below.
            value = getattr(profile, attribute)
            secret = attribute == 'api_key'
            row = dict(key=key, service=service, group='Inference', label=f'{role.title()} · {label}',
                help='Frozen resolved profile consumed by this process; requires service restart after deployment changes.',
                unit=unit, kind='profile', source='resolved_profile', scope='instance',
                state='active', value=None if secret else origin(value) if attribute == 'endpoint' else value,
                default=None, default_known=False, editable=not secret and not (legacy and attribute == 'provider_id'),
                secret=secret, origin_only=attribute == 'endpoint', value_type='str' if attribute not in ('context_window','max_output_tokens','expected_dimensions','temperature') else 'float' if attribute == 'temperature' else 'int')
            if secret:
                row['presence'] = bool(value)
            rows.append(row)
    return list({row['key']: row for row in rows}.values())


def validate_profile_changes(config, changes):
    """Validate the prospective active family without rereading .env or probing it."""
    from .config import resolve_inference_config

    rows = {row['key']: row for row in profile_rows(config, '')}
    environment = {}
    for role, profile in (('chat', config.chat), ('embedding', config.embedding)):
        if profile is None:
            continue
        role_rows = profile_rows(type(config)(profile if role == 'chat' else None,
            profile if role == 'embedding' else None, config.legacy_active), '')
        for row in role_rows:
            key = row['key']
            if key.startswith('LEGACY_') or row['state'] != 'active':
                continue
            value = row['value']
            if row['secret']:
                value = profile.api_key
            elif row['origin_only']:
                value = profile.endpoint
            if value is not None:
                environment[key] = str(value)
    assignments, removals = {}, []
    for key, value in changes.items():
        row = rows.get(key)
        if row is None or not row['editable'] or row['state'] != 'active':
            raise DraftRefused('profile_not_editable')
        if value is None:
            environment.pop(key, None)
            removals.append(key)
            continue
        expected = {'str': str, 'int': int, 'float': (int, float)}[row['value_type']]
        if isinstance(value, bool) or not isinstance(value, expected):
            raise DraftRefused('invalid_profile_value')
        if row['origin_only']:
            parts = urlsplit(value)
            if parts.username or parts.password or parts.query or parts.fragment or origin(value) is None:
                raise DraftRefused('invalid_profile_value')
        environment[key] = str(value)
        assignments[key] = value
    try:
        resolve_inference_config(environment)
    except Exception:
        raise DraftRefused('profile_constraints_failed') from None
    return assignments, removals


def prepare_changes(settings, definitions, inference, changes):
    if type(changes) is not dict:
        raise DraftRefused('invalid_changes')
    active = {row['key'] for row in profile_rows(inference, '') if row['state'] == 'active'}
    profile = {key: value for key, value in changes.items() if key in active}
    ordinary = {key: value for key, value in changes.items() if key not in active}
    assignments, removals = validate_settings_changes(settings, definitions, ordinary)
    if profile:
        values, resets = validate_profile_changes(inference, profile)
        assignments.update(values)
        removals.extend(resets)
    return dict(assignments=assignments, removals=removals)


def constant_rows(inventory, service):
    from importlib import import_module
    rows = []
    for module, fields in inventory.items():
        owner = import_module(module)
        for name, (label, unit, kind) in fields.items():
            value = getattr(owner, name)
            if type(value) not in (int, float):
                raise ValueError('operating_limit_inventory_drift')
            rows.append(dict(spec(label, 'Fixed limits',
                'Version constant from ' + module + '.' + name + '; cannot be changed through .env.',
                unit=unit, kind=kind, editable=False), key=module + '.' + name,
                service=service, source='version_constant', scope='instance',
                value=value, default=None, default_known=False, value_type=type(value).__name__))
    return rows
