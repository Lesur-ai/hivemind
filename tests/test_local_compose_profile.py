# -*- coding: utf-8 -*-
"""LOCAL-1 (#755): the local Compose profile is checked on its RESOLVED form.

The checker is exercised on a representative resolved configuration and its
mutations; when Docker Compose is available, it also runs on the real
``docker compose config`` output of the shipped files. CI runs the same
resolution in the ordinary Public export boundary audit and in publication QA.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.check_local_compose import check_local_compose, main, rate_limit_selector

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('refs,allowed', [(['example/core@sha256:' + 'a' * 64], True),
                                          ([], False),
                                          (['example/core@sha256:' + 'a' * 64,
                                            'example/other@sha256:' + 'b' * 64], False)])
def test_authority_deploy_uses_one_immutable_image_digest(tmp_path, refs, allowed):
    docker = tmp_path / 'docker'
    observed = tmp_path / 'compose-env'
    docker.write_text('#!/bin/sh\n'
        'if [ "$1" = image ]; then printf "%s\\n" "$FAKE_REFS"; exit 0; fi\n'
        'printf "%s\\n%s\\n" "$HIVEMIND_IMAGE" "$HIVEMIND_IMAGE_DIGEST" > "$FAKE_OUTPUT"\n')
    docker.chmod(0o755)
    env = dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ['PATH'], HIVEMIND_IMAGE='example/core:tag',
               FAKE_REFS='\n'.join(refs), FAKE_OUTPUT=str(observed))
    result = subprocess.run(['sh', str(REPO_ROOT / 'scripts' / 'authority-compose.sh')],
                            env=env, capture_output=True, text=True, timeout=10)
    assert (result.returncode == 0) is allowed
    if allowed:
        assert observed.read_text().splitlines() == [refs[0], 'sha256:' + 'a' * 64]
    else:
        assert not observed.exists()


def _resolved():
    return {"services": {
        "waf": {
            "ports": [{"mode": "ingress", "host_ip": "127.0.0.1", "target": 8080,
                       "published": "8080", "protocol": "tcp"}],
            "environment": {"SITE_ADDRESS": ":8080", "HIVEMIND_MESH_ENABLED": "false"},
            "volumes": [
                dict(type="bind", source="/repo/waf/Caddyfile", target="/etc/caddy/Caddyfile",
                     read_only=True, bind={}),
                dict(type="bind", source="/repo/waf/rate-limits.local.caddy",
                     target="/etc/caddy/rate-limits.caddy", read_only=True, bind={}),
            ],
        },
        "hivemind": {
            "depends_on": {"graph-memory": {"condition": "service_started"}},
            "environment": {
                "HIVEMIND_AUTH": "off", "HIVEMIND_LOCAL_INGRESS": "container-loopback-publish",
                "HIVEMIND_LOCAL_PORT": "8080", "HIVEMIND_MESH_ENABLED": "false",
                "LONG_EMBEDDED_TOKEN_FILE": "/data/core/secrets/long_embedded_token",
            },
        },
        "graph-memory": {
            "user": "hivemind-local",
            "environment": {"LOCALHOST_AUTH_BYPASS": "false", "ADMIN_BOOTSTRAP_KEY": "",
                            "HIVEMIND_AUTH_ENV_FILE": "/run/hivemind-graph/graph.env"},
            "volumes": [dict(type="volume", source="hivemind_core_data", target="/run/hivemind-graph",
                             read_only=True, volume=dict(subpath="graph", nocopy=True))],
        },
        "neo4j": {}, "qdrant": {},
    }}


def test_resolved_profile_accepted():
    assert check_local_compose(_resolved()) == []


def _mutated(mutate):
    config = copy.deepcopy(_resolved())
    mutate(config["services"])
    return check_local_compose(config)


@pytest.mark.parametrize("mutate,expected", [
    (lambda s: s["waf"]["ports"][0].update(host_ip=""), "host_ip"),
    (lambda s: s["waf"]["ports"][0].update(host_ip="0.0.0.0"), "host_ip"),
    (lambda s: s["waf"]["ports"][0].update(host_ip="::1"), "host_ip"),
    (lambda s: s["waf"]["ports"].append(dict(s["waf"]["ports"][0], host_ip="")),
     "exactly one publication"),
    (lambda s: s["waf"].pop("ports"), "exactly one publication"),
    (lambda s: s["waf"]["ports"][0].update(published="80"), "supported local port"),
    (lambda s: s["waf"]["ports"][0].update(target=8443), "unexpected publication"),
    (lambda s: s["waf"]["ports"][0].update(protocol="udp"), "unexpected publication"),
    (lambda s: s["waf"]["ports"][0].update(mode="host"), "mode"),
    (lambda s: s["neo4j"].update(ports=[{"host_ip": "", "target": 7474,
                                        "published": "7474"}]), "neo4j: publishes"),
    # #823: no packaged S3 server, whatever its registry spelling or vendor.
    (lambda s: s.update(minio={"image": "minio/minio:RELEASE.2025-09-07T16-13-09Z"}),
     "minio: bundled object-storage server"),
    (lambda s: s.update(s3={"image": "docker.io/dxflrs/garage:v2.5.0"}),
     "s3: bundled object-storage server"),
    (lambda s: s.update(s3={"image": "quay.io/minio/minio:latest"}),
     "s3: bundled object-storage server"),
    (lambda s: s["hivemind"].update(ports=[{"host_ip": "127.0.0.1", "target": 8002,
                                           "published": "8002"}]), "hivemind: publishes"),
    (lambda s: s["graph-memory"].update(network_mode="host"), "network_mode"),
    (lambda s: s["waf"].update(network_mode="host"), "network_mode"),
    (lambda s: s["graph-memory"]["environment"].update(LOCALHOST_AUTH_BYPASS="true"),
     "LOCALHOST_AUTH_BYPASS"),
    (lambda s: s["graph-memory"]["environment"].update(ADMIN_BOOTSTRAP_KEY="test-only"),
     "ADMIN_BOOTSTRAP_KEY"),
    (lambda s: s["graph-memory"]["environment"].pop("HIVEMIND_AUTH_ENV_FILE"),
     "must read the installer binding"),
    (lambda s: s["graph-memory"]["volumes"][0].update(volume={"nocopy": True}),
     "read-only Graph binding subpath"),
    (lambda s: s["graph-memory"]["volumes"][0].update(read_only=False),
     "read-only Graph binding subpath"),
    (lambda s: s["graph-memory"]["volumes"].append(
        dict(type="volume", source="hivemind_operational", target="/data/operational")),
     "read-only Graph binding subpath"),
    (lambda s: s["graph-memory"]["volumes"].append(
        dict(type="volume", source="hivemind_secrets", target="/data/secrets", read_only=True)),
     "read-only Graph binding subpath"),
    (lambda s: s["hivemind"]["depends_on"]["graph-memory"].update(condition="service_healthy"),
     "must wait for graph-memory to start"),
    (lambda s: s["hivemind"]["environment"].update(
        LONG_EMBEDDED_TOKEN_FILE="/data/secrets/long_embedded_token"),
     "hivemind: LONG_EMBEDDED_TOKEN_FILE"),
    (lambda s: s["hivemind"]["environment"].update(HIVEMIND_AUTH="on"), "HIVEMIND_AUTH"),
    (lambda s: s["hivemind"]["environment"].update(HIVEMIND_MESH_ENABLED="true"),
     "hivemind: HIVEMIND_MESH_ENABLED"),
    (lambda s: s["hivemind"]["environment"].update(HIVEMIND_LOCAL_INGRESS="loopback-bind"),
     "HIVEMIND_LOCAL_INGRESS"),
    (lambda s: s["hivemind"]["environment"].update(HIVEMIND_LOCAL_PORT="9090"),
     "equal the published WAF port"),
    (lambda s: s["waf"]["environment"].update(HIVEMIND_MESH_ENABLED="true"),
     "waf: HIVEMIND_MESH_ENABLED"),
    (lambda s: s["waf"]["environment"].update(SITE_ADDRESS="hivemind.example.com"),
     "SITE_ADDRESS"),
    # #2883: the local profile must load no WAF rate-limit zone, through its own selector.
    (lambda s: s["waf"]["volumes"].pop(), "must mount waf/rate-limits.local.caddy"),
    (lambda s: s["waf"]["volumes"][1].update(source="/repo/waf/rate-limits.caddy"),
     "must mount waf/rate-limits.local.caddy"),
    (lambda s: s["waf"]["volumes"][1].update(read_only=False), "must mount waf/rate-limits.local.caddy"),
    (lambda s: s["waf"]["volumes"][1].update(type="volume"), "must mount waf/rate-limits.local.caddy"),
    (lambda s: s["waf"]["volumes"].append(dict(s["waf"]["volumes"][1])),
     "must mount waf/rate-limits.local.caddy"),
    # The selector that lifts the limits is refused without the rest of the local profile.
    (lambda s: s["hivemind"]["environment"].update(HIVEMIND_AUTH="on"), "lifts the rate limits"),
    (lambda s: s["waf"]["ports"][0].update(host_ip="0.0.0.0"), "lifts the rate limits"),
])
def test_each_contract_violation_refused(mutate, expected):
    errors = _mutated(mutate)
    assert any(expected in error for error in errors), errors


def test_cli_exit_codes(tmp_path, capsys):
    good = tmp_path / "good.json"
    good.write_text(json.dumps(_resolved()))
    assert main(["check", str(good)]) == 0
    bad = copy.deepcopy(_resolved())
    bad["services"]["waf"]["ports"][0]["host_ip"] = ""
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(bad))
    assert main(["check", str(path)]) == 1
    assert "host_ip" in capsys.readouterr().err


def _docker_compose_config(tmp_path, *files, profile=None, sqlite=False, maintenance=False, extra_env=''):
    if shutil.which("docker") is None:
        pytest.skip("docker CLI unavailable; CI Public export boundary audit resolves the profile")
    tmp_path.mkdir(parents=True, exist_ok=True)
    # An overlay kept in a subdirectory is resolved from its basename, beside the shipped files.
    for name in set(("docker-compose.yml", "docker-compose.local.yml", *files)):
        shutil.copy(REPO_ROOT / name, tmp_path / Path(name).name)
    files = tuple(Path(name).name for name in files)
    if sqlite:
        result = subprocess.run(
            [sys.executable, str(REPO_ROOT / 'scripts' / 'configure_dev_env.py'),
             '--backend', 'sqlite', '--output', str(tmp_path / '.env')],
            capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stderr
    else:
        shutil.copy(REPO_ROOT / ".env.example", tmp_path / ".env")
    if maintenance:
        with (tmp_path / ".env").open("a") as handle:
            handle.write("\nHIVEMIND_MAINTENANCE_CONFIG=/data/maintenance/config.json\n")
    if extra_env:
        with (tmp_path / ".env").open("a") as handle:
            handle.write("\n" + extra_env + "\n")
    command =["docker", "compose", "--project-directory", str(tmp_path)]
    for name in files:
        command += ["-f", str(tmp_path / name)]
    if profile:
        command += ["--profile", profile]
    command += ["config", "--format", "json"]
    # Ambient COMPOSE_* variables (files, profiles, project) must not leak in.
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    # #1796: the store overlay resolves without any host-side install directory.
    env.pop('AUTH17_INSTALL_DIRECTORY', None)
    result = subprocess.run(command, capture_output=True, text=True, timeout=120, env=env)
    if result.returncode != 0 and (
        "is not a docker command" in result.stderr
        or "unknown flag: --project-directory" in result.stderr
    ):
        pytest.skip("docker compose plugin unavailable")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


_ENV_SOURCE_PROBE = ('AUTH_RUNTIME_OAUTH_POLICY_FILE', '/data/core/oauth-policy.json')


def _assert_worker_shares_env_source(core, worker):
    # #2919: an operator setting written to `.env` reaches Core and the worker
    # alike; the worker re-admits OAuth jobs with the same policy as Core.
    name, value = _ENV_SOURCE_PROBE
    assert core['environment'][name] == worker['environment'][name] == value


def test_authority_overlay_uses_core_volume_without_legacy_installation(tmp_path):
    config = _docker_compose_config(tmp_path, 'docker-compose.yml', 'docker-compose.auth17.yml',
                                    extra_env='='.join(_ENV_SOURCE_PROBE))
    _assert_worker_shares_env_source(config['services']['hivemind'], config['services']['hivemind-worker'])
    core = config['services']['hivemind']
    assert any(m['target'] == '/data/core' and m['type'] == 'volume' for m in core['volumes'])
    assert core['environment']['AUTHORITY_STORE_PATH'] == '/data/core/authority.sqlite'
    assert core['environment']['AUTHORITY_BACKEND'] == 'sqlite'
    worker = config['services']['hivemind-worker']
    assert worker['environment']['AUTHORITY_BACKEND'] == core['environment']['AUTHORITY_BACKEND']
    assert worker['environment']['AUTHORITY_STORE_PATH'] == core['environment']['AUTHORITY_STORE_PATH']
    assert any(m['target'] == '/data/core' and m['type'] == 'volume' for m in worker['volumes'])
    assert all('activation.env' not in str(v) and 'runtime-installation.json' not in str(v) for v in worker.values())
    graph_service = config['services']['graph-memory']
    graph = graph_service['environment']
    assert graph['ADMIN_BOOTSTRAP_KEY'] == ''
    # #1796: one Core volume. Core keeps its credential on it, Graph reads only
    # the installer's binding through a read-only subpath, nothing on the host.
    for service in (core, worker):
        assert service['environment']['LONG_EMBEDDED_TOKEN_FILE'] == '/data/core/secrets/long_embedded_token'
        assert all(m['source'] != 'hivemind_secrets' for m in service['volumes'])
    assert 'hivemind-secrets-init' not in core['depends_on']
    assert {'hivemind-secrets-init', 'hivemind-core-volume-adopt'}.isdisjoint(config['services'])
    assert not {'HIVEMIND_AUTH_CORE_URL', 'HIVEMIND_AUTH_DEPLOYMENT_ID', 'HIVEMIND_AUTH_TRANSPORT_TOKEN'} & set(graph)
    assert graph['HIVEMIND_AUTH_ENV_FILE'] == '/run/hivemind-graph/graph.env'
    assert graph_service['user'] == 'hivemind-local'
    assert graph_service['volumes'] == [dict(type='volume', source='hivemind_core_data', target='/run/hivemind-graph',
                                             read_only=True, volume=dict(subpath='graph', nocopy=True))]
    assert all('activation.env' not in str(v) and 'runtime-installation.json' not in str(v) for v in core.values())


def test_core_volume_adoption_job_follows_configured_store(tmp_path, monkeypatch):
    """#1796 R2-F1: the adoption job targets the store Core and the worker use."""
    monkeypatch.setenv('AUTHORITY_STORE_PATH', '/data/core/custom.sqlite')
    config = _docker_compose_config(tmp_path, 'docker-compose.yml', 'docker-compose.auth17.yml',
                                    profile='core-volume-adopt')
    job = config['services']['hivemind-core-volume-adopt']
    store = job['command'][job['command'].index('--store-path') + 1]
    assert store == config['services']['hivemind']['environment']['AUTHORITY_STORE_PATH'] == '/data/core/custom.sqlite'
    assert job['environment']['LONG_EMBEDDED_TOKEN_FILE'] == \
        config['services']['hivemind']['environment']['LONG_EMBEDDED_TOKEN_FILE']
    assert job['network_mode'] == 'none' and job['read_only'] is True
    assert {m['target']: m.get('read_only', False) for m in job['volumes']} == {
        '/data/core': False, '/data/legacy-secrets': True}


_BINDING_DEPLOYMENT = '00000000-0000-4000-8000-000000000001'
_BINDING_TOKEN = "synthetic$'\\token"


@pytest.mark.parametrize('case', ['exact', 'core-url-override', 'same-env', 'token-conflict',
                                  'deployment-conflict', 'mode', 'symlink', 'unknown-key',
                                  'duplicate-key', 'bad-escape', 'missing'])
def test_graph_reads_installer_binding_from_core_volume(tmp_path, monkeypatch, case):
    """#1796: Graph parses exactly the installer's graph.env (formerly Compose's job)."""
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    from live_mem.auth_install_cli import publish_graph_environment
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.config import Settings
    tmp_path.chmod(0o700)
    publish_graph_environment(tmp_path / 'authority.sqlite', _BINDING_DEPLOYMENT, _BINDING_TOKEN)
    binding = tmp_path / 'graph' / 'graph.env'
    assert binding.stat().st_mode & 0o777 == 0o600
    extra = {}
    if case == 'core-url-override':
        extra['hivemind_auth_core_url'] = 'http://core-renamed:8002'
    elif case == 'same-env':
        extra.update(hivemind_auth_deployment_id=_BINDING_DEPLOYMENT, hivemind_auth_transport_token=_BINDING_TOKEN)
    elif case == 'token-conflict':
        extra['hivemind_auth_transport_token'] = 'other'
    elif case == 'deployment-conflict':
        extra['hivemind_auth_deployment_id'] = '00000000-0000-4000-8000-000000000002'
    elif case == 'mode':
        binding.chmod(0o640)
    elif case == 'symlink':
        (tmp_path / 'link.env').symlink_to(binding)
        binding = tmp_path / 'link.env'
    elif case in ('unknown-key', 'duplicate-key', 'bad-escape'):
        lines = binding.read_text().splitlines(keepends=True)
        lines.append({'unknown-key': 'ADMIN_BOOTSTRAP_KEY=x\n', 'duplicate-key': lines[1]}.get(case, ''))
        if case == 'bad-escape':
            lines[2] = lines[2].replace('$$', '$')
        binding.chmod(0o600)
        binding.write_text(''.join(lines))
    elif case == 'missing':
        binding = tmp_path / 'graph' / 'absent.env'
    build = lambda: Settings(_env_file=None, hivemind_auth_env_file=str(binding), **extra)
    if case in ('exact', 'core-url-override', 'same-env'):
        settings = build()
        assert settings.hivemind_auth_deployment_id == _BINDING_DEPLOYMENT
        assert settings.hivemind_auth_transport_token == _BINDING_TOKEN
        assert settings.hivemind_auth_core_url == extra.get('hivemind_auth_core_url', 'http://hivemind:8002')
        return
    with pytest.raises(RuntimeError) as refused:
        build()
    assert 'synthetic' not in str(refused.value) and 'other' not in str(refused.value)


@pytest.mark.parametrize("profile", [None, "dev", "operational-init"])
def test_shipped_local_profile_resolves_loopback_only(tmp_path, profile):
    # "dev" stays as a witness: the retired profile must not add any service.
    config = _docker_compose_config(
        tmp_path, "docker-compose.yml", "docker-compose.local.yml", profile=profile)
    services = config['services']
    graph = services['graph-memory']
    assert graph['environment']['HIVEMIND_AUTH_ENV_FILE'] == '/run/hivemind-graph/graph.env'
    assert graph['environment']['ADMIN_BOOTSTRAP_KEY'] == ''
    assert graph['user'] == 'hivemind-local'
    assert [mount for mount in graph['volumes'] if mount['source'] == 'hivemind_core_data'] == [
        dict(type='volume', source='hivemind_core_data', target='/run/hivemind-graph',
             read_only=True, volume=dict(subpath='graph', nocopy=True)),
    ]
    assert services['hivemind']['depends_on']['graph-memory']['condition'] == 'service_started'
    # #2883: the overlay replaces the base selector by target; the Caddyfile bind stays.
    assert rate_limit_selector(services['waf']) == 'local'
    assert [m['target'] for m in services['waf']['volumes']] == [
        '/etc/caddy/Caddyfile', '/etc/caddy/rate-limits.caddy']
    assert check_local_compose(config) == []
    expected = {"waf", "hivemind", "hivemind-worker", "graph-memory", "neo4j", "qdrant"}
    if profile == 'operational-init':
        expected.add('hivemind-operational-init')
    assert set(config['services']) == expected


def test_base_file_alone_is_not_a_local_profile(tmp_path, monkeypatch):
    monkeypatch.setenv('HIVEMIND_IMAGE_DIGEST', 'sha256:' + 'a' * 64)
    # #2776: a key present in the operator's shell must not reach Graph either.
    monkeypatch.setenv('ADMIN_BOOTSTRAP_KEY', 'operator-bootstrap-key-must-not-reach-graph')
    config = _docker_compose_config(tmp_path, "docker-compose.yml")
    core = {mount['target']: mount['source'] for mount in config['services']['hivemind']['volumes']}
    assert core['/data/core'] == 'hivemind_core_data'
    assert config['services']['hivemind']['environment']['AUTHORITY_IMAGE_DIGEST'] == 'sha256:' + 'a' * 64
    # #2776: the base file alone gives Graph neither the bootstrap key nor a
    # binding, so Graph refuses to start instead of serving 1.6 authentication.
    graph = config['services']['graph-memory']['environment']
    assert graph['ADMIN_BOOTSTRAP_KEY'] == '' and graph['LOCALHOST_AUTH_BYPASS'] == 'false'
    assert not {key for key in graph if key.startswith('HIVEMIND_AUTH_') or key == 'GRAPH_AUTH_MODE'}
    # The explicit empty entry is what wins over the shared env_file: it must stay in the file.
    declared = (REPO_ROOT / 'docker-compose.yml').read_text().split('\n  graph-memory:\n')[1].split('\n  neo4j:\n')[0]
    assert '\n      - ADMIN_BOOTSTRAP_KEY=\n' in declared and 'env_file: .env' in declared
    errors = check_local_compose(config)
    assert any("host_ip" in error for error in errors)
    # #2883: the base file enforces the WAF rate limits, and the checker names the
    # coupling if the selector that lifts them is mounted without the local profile.
    waf = config['services']['waf']
    assert rate_limit_selector(waf) == 'enforcing'
    for mount in waf['volumes']:
        if mount['target'] == '/etc/caddy/rate-limits.caddy':
            mount['source'] = mount['source'].replace('rate-limits.caddy', 'rate-limits.local.caddy')
    assert rate_limit_selector(waf) == 'local'
    assert any('lifts the rate limits' in error for error in check_local_compose(config))


def test_authenticated_profiles_enforce_waf_rate_limits(tmp_path):
    """#2883: no shipped profile other than the local overlay names the selector that lifts them."""
    config = _docker_compose_config(tmp_path, 'docker-compose.yml', 'docker-compose.auth17.yml')
    assert rate_limit_selector(config['services']['waf']) == 'enforcing'
    shipped = sorted(REPO_ROOT.glob('docker-compose*.yml')) + sorted(
        (REPO_ROOT / 'scripts' / 'local_qualification').glob('*.yml'))
    naming = [path.name for path in shipped if 'rate-limits.local.caddy' in path.read_text(encoding='utf-8')]
    assert naming == ['docker-compose.local.yml']


def test_sqlite_profile_resolves_private_separate_volumes_and_explicit_initializers(tmp_path):
    config = _docker_compose_config(
        tmp_path, 'docker-compose.yml', 'docker-compose.local.yml', profile='sqlite-init', sqlite=True)
    services = config['services']
    assert check_local_compose(config) == []
    # Graph uses the same UID for SQLite and for the read-only binding file.
    assert services['graph-memory']['user'] == 'hivemind-local'
    assert services['graph-sqlite-init']['user'] == 'hivemind-local'
    for role in ('hivemind', 'graph-memory'):
        mounts = services[role]['volumes']
        assert any(m['source'] == 'hivemind_maintenance' and m['target'] == '/data/maintenance' for m in mounts)
        assert services[role]['environment']['HIVEMIND_MAINTENANCE_CONFIG'] == ''
    for runtime, initializer, volume, path, identity in (
        ('hivemind', 'hivemind-sqlite-init', 'hivemind_core_data', '/data/core', 'SQLITE_DEPLOYMENT_ID'),
        ('graph-memory', 'graph-sqlite-init', 'hivemind_graph_data', '/data/graph', 'GRAPH_SQLITE_DEPLOYMENT_ID'),
    ):
        app, init = services[runtime], services[initializer]
        app_mounts = {m['target']: m['source'] for m in app['volumes']}
        assert app_mounts[path] == volume
        assert init['network_mode'] == 'none' and init['read_only'] is True
        assert init['cap_drop'] == ['ALL'] and not init.get('cap_add')
        assert [(m['source'], m['target']) for m in init['volumes']] == [(volume, path)]
        assert init['environment'][identity] == app['environment'][identity]
        assert identity in app['environment'] and app['environment'][identity]
    assert services['hivemind']['environment']['SQLITE_CREATE'] == 'false'
    assert services['graph-memory']['environment']['GRAPH_SQLITE_CREATE'] == 'false'
    assert not any(k.startswith('S3_') for k in services['hivemind']['environment'])
    assert not any(k.startswith('S3_') for k in services['graph-memory']['environment'])
    broken = copy.deepcopy(config)
    broken['services']['graph-sqlite-init']['network_mode'] = 'host'
    assert any('graph-sqlite-init' in e for e in check_local_compose(broken))
    broken = copy.deepcopy(config)
    broken['services']['graph-memory']['volumes'].append(
        {'type': 'volume', 'source': 'hivemind_core_data', 'target': '/data/core'})
    assert any('graph-memory' in e and 'Core' in e for e in check_local_compose(broken))
    broken = copy.deepcopy(config)
    broken['services']['graph-memory']['user'] = 'mcp'
    assert any('shared operator UID' in e for e in check_local_compose(broken))
    broken = copy.deepcopy(config)
    broken['services']['hivemind']['environment']['HIVEMIND_MAINTENANCE_CONFIG'] = '/data/maintenance/config.json'
    assert any('maintenance' in e for e in check_local_compose(broken))


def test_sqlite_isolation_overlay_shares_no_name_with_another_stack(tmp_path):
    """#758: a qualification stack must not reuse the names or image tags of a Hivemind on the same host."""
    shipped = ('docker-compose.yml', 'docker-compose.local.yml')
    plain = _docker_compose_config(tmp_path / 'plain', *shipped, profile='sqlite-init', sqlite=True)
    config = _docker_compose_config(
        tmp_path / 'isolated', *shipped, 'scripts/local_qualification/compose.isolation.sqlite.yml',
        profile='sqlite-init', sqlite=True)

    def shared(resolved):
        """Fixed container names and locally built image tags another stack would collide with."""
        project = resolved['name'] + '-'
        return sorted(
            [f"{name}: container {service['container_name']}" for name, service in resolved['services'].items()
             if not service.get('container_name', project).startswith(project)]
            + [f"{name}: image {service['image']}" for name, service in resolved['services'].items()
               if 'build' in service and not service.get('image', project).startswith(project)])

    # The shipped files alone do collide: the oracle below is not vacuous.
    assert any('container hivemind' in row for row in shared(plain))
    assert any('image hivemind' in row for row in shared(plain))
    assert config['name'] == 'hmqual'
    assert shared(config) == []
    # Renames only: the profile contract and the service set are those of the shipped files.
    assert check_local_compose(config) == []
    assert set(config['services']) == set(plain['services'])
    for name, service in plain['services'].items():
        isolated = config['services'][name]
        for key in ('ports', 'user', 'network_mode', 'read_only', 'cap_drop', 'cap_add', 'security_opt'):
            assert isolated.get(key) == service.get(key), (name, key)
        # Bind sources differ only by the two resolution directories of this test.
        mounts = [[(m['type'], m['target'], m.get('read_only', False), m['source'] if m['type'] == 'volume' else None)
                   for m in row.get('volumes') or []] for row in (isolated, service)]
        assert mounts[0] == mounts[1], name
        assert set(isolated.get('environment') or {}) == set(service.get('environment') or {}), name


@pytest.mark.parametrize('change', [
    {'network_mode': 'host'}, {'read_only': False}, {'cap_add': ['CHOWN']},
    {'environment': {'OPERATIONAL_DIRECTORY': '/data/operational', 'S3_SECRET_ACCESS_KEY': 'test-only'}},
    {'volumes': []},
])
def test_operational_provisioning_hardening_refuses_mutations(change):
    config = _resolved()
    service = dict(network_mode='none', read_only=True, cap_drop=['ALL'],
        environment={'OPERATIONAL_DIRECTORY':'/data/operational'},
        volumes=[dict(source='hivemind_operational', target='/data/operational')])
    config['services']['hivemind-operational-init'] = service
    assert check_local_compose(config) == []
    service.update(change)
    assert 'hivemind-operational-init: unsafe provisioning boundary' in check_local_compose(config)


@pytest.mark.parametrize('local', [False, True])
def test_worker_shares_authority_without_publishing_a_port(tmp_path, local):
    files = ('docker-compose.yml', 'docker-compose.local.yml') if local else ('docker-compose.yml',)
    config = _docker_compose_config(tmp_path, *files, extra_env='='.join(_ENV_SOURCE_PROBE))
    core, worker = config['services']['hivemind'], config['services']['hivemind-worker']
    _assert_worker_shares_env_source(core, worker)
    assert worker['command'] == ['hivemind-worker'] and not worker.get('ports')
    from live_mem.core.job_fence import WORKER_REQUEST_TIMEOUT_SECONDS
    grace = worker.get('stop_grace_period', '10s')
    assert grace.endswith('s') and float(grace[:-1]) > WORKER_REQUEST_TIMEOUT_SECONDS
    core_mounts = {row['target']: row['source'] for row in core['volumes']}
    worker_mounts = {row['target']: row['source'] for row in worker['volumes']}
    assert core_mounts['/data/core'] == worker_mounts['/data/core'] == 'hivemind_core_data'
    if local:
        assert '/data/secrets' not in core_mounts and '/data/secrets' not in worker_mounts
        assert core['environment']['LONG_EMBEDDED_TOKEN_FILE'] == '/data/core/secrets/long_embedded_token'
        assert worker['environment']['LONG_EMBEDDED_TOKEN_FILE'] == '/data/core/secrets/long_embedded_token'
    else:
        assert core_mounts['/data/secrets'] == worker_mounts['/data/secrets'] == 'hivemind_secrets'
    assert worker['healthcheck']['disable'] is True
    assert worker['security_opt'] == ['no-new-privileges:true'] and worker['cap_drop'] == ['ALL']
    if local:
        assert worker['environment']['HIVEMIND_AUTH'] == 'off'
        assert worker_mounts['/data/maintenance'] == core_mounts['/data/maintenance']


def test_local_checker_rejects_worker_mode_and_volume_mismatch(tmp_path):
    config = _docker_compose_config(tmp_path, 'docker-compose.yml', 'docker-compose.local.yml')
    for mutate in (
        lambda w: w['environment'].update(HIVEMIND_AUTH='on'),
        lambda w: w['environment'].update(LONG_EMBEDDED_TOKEN_FILE='/data/secrets/long_embedded_token'),
        lambda w: w['volumes'].__setitem__(slice(None), [m for m in w['volumes'] if m['target'] != '/data/core']),
        lambda w: w['volumes'].__setitem__(slice(None), [m for m in w['volumes'] if m['target'] != '/data/maintenance']),
    ):
        broken = copy.deepcopy(config)
        mutate(broken['services']['hivemind-worker'])
        assert any('hivemind-worker' in error for error in check_local_compose(broken))
