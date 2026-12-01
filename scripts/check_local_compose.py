#!/usr/bin/env python3
"""Validate the RESOLVED Compose configuration of the local no-auth profile.

LOCAL-1 (#755): the local mode is confined by the host publication, which the
process cannot observe. Compose appends ``ports`` lists across files, so an
override fragment proves nothing; this checker reads the output of

    docker compose -f docker-compose.yml -f docker-compose.local.yml \
        config --format json

and fails unless the only host publication is the WAF on 127.0.0.1, no service
uses host networking, no service runs a bundled object-storage server (#823),
the core runs the container local profile with Mesh off on the published port,
embedded Graph mounts only the private binding directory from Core, and the
WAF mounts the rate-limit selector that loads no zone (#2883), which is refused
on any profile that is not local.

Usage: check_local_compose.py <resolved-config.json | ->
"""

from __future__ import annotations

import json
import sys

_PUBLISHED_SERVICE = "waf"
_WAF_TARGET = 8080
# #2883: the WAF loads its rate-limit zones through this selector file. The
# base Compose file binds the enforcing selector; only the local overlay binds
# the one that loads no zone.
_RATE_LIMIT_TARGET = '/etc/caddy/rate-limits.caddy'
_ENFORCING_SELECTOR = 'waf/rate-limits.caddy'
_LOCAL_SELECTOR = 'waf/rate-limits.local.caddy'
_GRAPH_BINDING_DIR = '/run/hivemind-graph'
_CORE_VOLUME = 'hivemind_core_data'
_CORE_PRIVATE_VOLUMES = {_CORE_VOLUME, 'hivemind_operational', 'hivemind_secrets'}
_CORE_CREDENTIAL_FILE = '/data/core/secrets/long_embedded_token'
# #823: storage is an operator-supplied external S3 service. These are the
# repositories of S3 servers that were bundled or considered; a match means a
# packaged object store crept back into the resolved topology.
_OBJECT_STORE_REPOSITORIES = (
    "minio/", "quay.io/minio/", "dxflrs/garage", "chrislusf/seaweedfs",
    "rustfs/", "localstack/", "zenko/cloudserver", "scality/cloudserver",
)


def _object_store_image(image) -> bool:
    if not isinstance(image, str):
        return False
    name = image.strip().lower()
    for registry in ("docker.io/library/", "docker.io/", "index.docker.io/"):
        if name.startswith(registry):
            name = name[len(registry):]
            break
    return name.startswith(_OBJECT_STORE_REPOSITORIES)


def _environment(service: dict) -> dict:
    env = service.get("environment") or {}
    if isinstance(env, list):  # Defensive: resolved JSON uses a mapping.
        env = dict(item.split("=", 1) if "=" in item else (item, None) for item in env)
    return env


def rate_limit_selector(waf: dict) -> str | None:
    """Return which selector the WAF mounts: 'enforcing', 'local', 'other' or None."""
    mounts = [mount for mount in waf.get('volumes') or [] if mount.get('target') == _RATE_LIMIT_TARGET]
    if not mounts:
        return None
    if len(mounts) != 1:
        return 'other'
    source = str(mounts[0].get('source', '')).replace('\\', '/')
    if mounts[0].get('type') != 'bind' or mounts[0].get('read_only') is not True:
        return 'other'
    if source.endswith('/' + _LOCAL_SELECTOR):
        return 'local'
    if source.endswith('/' + _ENFORCING_SELECTOR):
        return 'enforcing'
    return 'other'


def check_local_compose(config: dict) -> list[str]:
    """Return every violation of the local profile contract (empty = valid)."""
    errors: list[str] = []
    services = config.get("services")
    if not isinstance(services, dict) or not services:
        return ["resolved configuration has no services"]

    for name, service in sorted(services.items()):
        mode = service.get("network_mode")
        if mode not in (None, "none"):
            errors.append(f"{name}: network_mode {mode!r} is not allowed")
        if name != _PUBLISHED_SERVICE and service.get("ports"):
            errors.append(f"{name}: publishes host ports {service['ports']!r}")
        if _object_store_image(service.get("image")):
            errors.append(f"{name}: bundled object-storage server image {service['image']!r}")

    operational = services.get('hivemind-operational-init')
    if operational is not None:
        mounts = operational.get('volumes') or []
        if (operational.get('network_mode') != 'none'
                or operational.get('read_only') is not True
                or operational.get('cap_drop') != ['ALL']
                or operational.get('cap_add')
                or _environment(operational) != {'OPERATIONAL_DIRECTORY': '/data/operational'}
                or len(mounts) != 1 or mounts[0].get('source') != 'hivemind_operational'
                or mounts[0].get('target') != '/data/operational'):
            errors.append('hivemind-operational-init: unsafe provisioning boundary')
    if 'hivemind-operational-init' in (services.get('hivemind', {}).get('depends_on') or {}):
        errors.append('hivemind: operational provisioning must be explicit')

    waf = services.get(_PUBLISHED_SERVICE) or {}
    ports = waf.get("ports") or []
    published = None
    if len(ports) != 1:
        errors.append(f"waf: expected exactly one publication, got {ports!r}")
    else:
        port = ports[0]
        published = str(port.get("published", ""))
        if port.get("host_ip") != "127.0.0.1":
            errors.append(f"waf: publication host_ip {port.get('host_ip')!r} is not 127.0.0.1")
        if port.get("target") != _WAF_TARGET or port.get("protocol", "tcp") != "tcp":
            errors.append(f"waf: unexpected publication {port!r}")
        if not published.isdigit() or published == "80" or not 1 <= int(published) <= 65535:
            errors.append(f"waf: published port {published!r} is not a supported local port")
        if port.get("mode", "ingress") != "ingress":
            errors.append(f"waf: publication mode {port.get('mode')!r} is not ingress")

    waf_env = _environment(waf)
    if waf_env.get("HIVEMIND_MESH_ENABLED") != "false":
        errors.append("waf: HIVEMIND_MESH_ENABLED must be false")
    if waf_env.get("SITE_ADDRESS") != ":8080":
        errors.append("waf: SITE_ADDRESS must be :8080")

    core = services.get('hivemind') or {}
    core_env = _environment(core)

    # #2883: the local profile loads no WAF rate-limit zone, and only it may.
    selector = rate_limit_selector(waf)
    loopback_only = (len(ports) == 1 and ports[0].get("host_ip") == "127.0.0.1")
    if selector == 'local' and not (core_env.get("HIVEMIND_AUTH") == "off" and loopback_only):
        errors.append(f"waf: {_LOCAL_SELECTOR} lifts the rate limits and requires the local "
                      "profile (HIVEMIND_AUTH=off and loopback-only publication)")
    elif selector != 'local':
        errors.append(f"waf: the local profile must mount {_LOCAL_SELECTOR} read-only "
                      f"at {_RATE_LIMIT_TARGET}")

    expected = {
        "HIVEMIND_AUTH": "off",
        "HIVEMIND_LOCAL_INGRESS": "container-loopback-publish",
        "HIVEMIND_MESH_ENABLED": "false",
        "LONG_EMBEDDED_TOKEN_FILE": _CORE_CREDENTIAL_FILE,
    }
    for key, value in expected.items():
        if core_env.get(key) != value:
            errors.append(f"hivemind: {key} must be {value!r}")
    if published is not None and core_env.get("HIVEMIND_LOCAL_PORT") != published:
        errors.append("hivemind: HIVEMIND_LOCAL_PORT must equal the published WAF port")

    graph_dependency = (core.get('depends_on') or {}).get('graph-memory') or {}
    if graph_dependency.get('condition') != 'service_started':
        errors.append('hivemind: must wait for graph-memory to start without waiting for readiness')

    worker = services.get('hivemind-worker')
    if worker is not None:
        worker_env = _environment(worker)
        for key in ('HIVEMIND_AUTH', 'HIVEMIND_LOCAL_INGRESS', 'HIVEMIND_LOCAL_PORT',
                    'HIVEMIND_MESH_ENABLED', 'HIVEMIND_MAINTENANCE_CONFIG', 'LONG_EMBEDDED_TOKEN_FILE'):
            if worker_env.get(key, '') != core_env.get(key, ''):
                errors.append(f'hivemind-worker: {key} must match hivemind')
        core_mounts = {row.get('target'): (row.get('source'), row.get('read_only', False))
                       for row in core.get('volumes', [])}
        worker_mounts = {row.get('target'): (row.get('source'), row.get('read_only', False))
                         for row in worker.get('volumes', [])}
        for target in ('/data/core', '/data/maintenance'):
            if target not in core_mounts or worker_mounts.get(target) != core_mounts[target]:
                errors.append(f'hivemind-worker: {target} must match hivemind')

    graph = services.get('graph-memory') or {}
    graph_env = _environment(graph)
    if graph_env.get("LOCALHOST_AUTH_BYPASS") != "false":
        errors.append("graph-memory: LOCALHOST_AUTH_BYPASS must stay false")
    if graph_env.get('ADMIN_BOOTSTRAP_KEY') != '':
        errors.append('graph-memory: ADMIN_BOOTSTRAP_KEY must be empty')
    if graph.get('user') != 'hivemind-local':
        errors.append('graph-memory: local profile requires the shared operator UID')
    if graph_env.get('HIVEMIND_AUTH_ENV_FILE') != f'{_GRAPH_BINDING_DIR}/graph.env':
        errors.append('graph-memory: must read the installer binding file')
    core_mounts = [mount for mount in graph.get('volumes') or []
                   if mount.get('source') in _CORE_PRIVATE_VOLUMES
                   or mount.get('target', '') == _GRAPH_BINDING_DIR
                   or mount.get('target', '').startswith('/data/core')]
    if core_mounts != [dict(type='volume', source=_CORE_VOLUME, target=_GRAPH_BINDING_DIR,
                            read_only=True, volume=dict(subpath='graph', nocopy=True))]:
        errors.append('graph-memory: Core storage mount must be the read-only Graph binding subpath')

    if core_env.get('STORAGE_BACKEND') == 'sqlite':
        if graph_env.get('GRAPH_STORAGE_BACKEND') != 'sqlite':
            errors.append('graph-memory: local profile requires SQLite document storage')
        core_maintenance = core_env.get('HIVEMIND_MAINTENANCE_CONFIG') or ''
        graph_maintenance = graph_env.get('HIVEMIND_MAINTENANCE_CONFIG') or ''
        if (core_maintenance != graph_maintenance
                or core_maintenance not in ('', '/data/maintenance/config.json')):
            errors.append('hivemind/graph-memory: maintenance configuration must match')
        for service, role, volume, path, identity in (
            (core, 'hivemind', 'hivemind_core_data', '/data/core', 'SQLITE_DEPLOYMENT_ID'),
            (graph, 'graph-memory', 'hivemind_graph_data', '/data/graph', 'GRAPH_SQLITE_DEPLOYMENT_ID'),
        ):
            mounts = service.get('volumes') or []
            if not any(m.get('type') == 'volume' and m.get('source') == volume and m.get('target') == path
                       for m in mounts):
                errors.append(f'{role}: missing local persistent volume')
            if not any(m.get('type') == 'volume' and m.get('source') == 'hivemind_maintenance'
                       and m.get('target') == '/data/maintenance' for m in mounts):
                errors.append(f'{role}: missing maintenance volume')
            env = _environment(service)
            if not env.get(identity) or env.get('SQLITE_CREATE' if role == 'hivemind' else 'GRAPH_SQLITE_CREATE') != 'false':
                errors.append(f'{role}: local identity or explicit-creation setting invalid')
            if any(k.startswith('S3_') and v for k, v in env.items()):
                errors.append(f'{role}: SQLite cannot use S3 configuration')
        for name, role, volume, path, identity in (
            ('hivemind-sqlite-init', 'core', 'hivemind_core_data', '/data/core', 'SQLITE_DEPLOYMENT_ID'),
            ('graph-sqlite-init', 'graph', 'hivemind_graph_data', '/data/graph', 'GRAPH_SQLITE_DEPLOYMENT_ID'),
        ):
            init = services.get(name)
            if init is None:
                continue  # Opt-in profile is absent during ordinary startup.
            mounts = init.get('volumes') or []
            env = _environment(init)
            if (init.get('network_mode') != 'none' or init.get('read_only') is not True
                    or init.get('cap_drop') != ['ALL'] or init.get('cap_add')
                    or init.get('entrypoint') != ['python', '-m', 'hivemind_storage.initialize', role]
                    or (role == 'graph' and init.get('user') != 'hivemind-local')
                    or init.get('command') != [] or set(env) != {identity}
                    or env.get(identity) != _environment(core if role == 'core' else graph).get(identity)
                    or len(mounts) != 1 or mounts[0].get('type') != 'volume'
                    or mounts[0].get('source') != volume or mounts[0].get('target') != path):
                errors.append(f'{name}: unsafe initialization boundary')
        # The ledger-era local backup/restore operator services were retired (#1731).
        for name in ('hivemind-local-operator', 'hivemind-local-restore', 'hivemind-maintenance-init'):
            if name in services:
                errors.append(f'{name}: retired operator service')
    return errors


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    if argv[1] == "-":
        config = json.load(sys.stdin)
    else:
        with open(argv[1], encoding="utf-8") as stream:
            config = json.load(stream)
    errors = check_local_compose(config)
    for error in errors:
        print(f"local compose profile: {error}", file=sys.stderr)
    if not errors:
        print("local compose profile: OK")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
