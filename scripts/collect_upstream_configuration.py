#!/usr/bin/env python3
"""Operator-side Caddy collector. Run after deploy/reload and every minute.

Only this host-side command has Docker access. The application reads a filtered
report through a read-only directory mount. Never emit raw configuration/errors.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from live_mem.core.upstream_configuration import extract_routes, fingerprint, read_report  # noqa: E402


def command(*args):
    result = subprocess.run(args, capture_output=True, timeout=20, check=True)
    if len(result.stdout) > 4 * 1024 * 1024:
        raise ValueError('oversized configuration')
    return result.stdout.decode()


def inspect_container(name):
    value = json.loads(command('docker', 'inspect', name))
    if len(value) != 1 or not value[0]['State']['Running']:
        raise ValueError('container not running')
    return value[0]


def collect_hop(service, name, host, *, mesh_enabled, listener_port=None):
    if not name:
        return dict(service=service, status='not_observed')
    try:
        before = inspect_container(name)
        # Pin every read to the immutable container ID, not a replaceable name.
        container = before['Id']
        version = command('docker', 'exec', container, 'caddy', 'version').split()[0]
        try:
            active = json.loads(command('docker', 'exec', container, 'wget', '-qO-',
                                        'http://127.0.0.1:2019/config/'))
            proof = 'active_api'
        except (subprocess.SubprocessError, ValueError, IndexError):
            # With admin off, Caddy cannot hot-reload through its admin API.
            # Verify the startup autosave against the adapted current file/env.
            active = json.loads(command('docker', 'exec', container, 'cat', '/config/caddy/autosave.json'))
            if active.get('admin', {}).get('disabled') is not True:
                raise ValueError('runtime not verified')
            adapted = json.loads(command('docker', 'exec', container, 'caddy', 'adapt',
                                          '--config', '/etc/caddy/Caddyfile', '--adapter', 'caddyfile'))
            if fingerprint(active) != fingerprint(adapted):
                raise ValueError('startup drift')
            proof = 'startup_match'
        after = inspect_container(name)
        if (before['Id'], before['State']['StartedAt']) != (after['Id'], after['State']['StartedAt']):
            raise ValueError('container changed during observation')
        return dict(service=service, status='ok', version=version, proof=proof,
                    config_sha256=fingerprint(active), started_at=before['State']['StartedAt'],
                    routes=extract_routes(active, host=host, mesh_enabled=mesh_enabled, listener_port=listener_port))
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError, IndexError):
        return dict(service=service, status='not_observed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--core-container', required=True)
    parser.add_argument('--waf-container', required=True)
    parser.add_argument('--proxy-container')
    parser.add_argument('--origin', required=True, help='Exact public HTTP(S) origin being observed')
    parser.add_argument('--output', type=Path, required=True, help='Host directory mounted at /data/operator read-only')
    args = parser.parse_args()
    origin = urlsplit(args.origin)
    if (origin.scheme not in {'http', 'https'} or not origin.hostname or origin.username is not None
            or origin.password is not None or origin.path not in {'', '/'} or origin.query or origin.fragment):
        parser.error('an HTTP(S) origin without credentials/path/query/fragment is required')
    try:
        core = inspect_container(args.core_container)
        waf = inspect_container(args.waf_container)
        env = dict(item.split('=', 1) for item in waf['Config']['Env'] if '=' in item)
        mesh_enabled = env.get('HIVEMIND_MESH_ENABLED', 'true') == 'true'
        site = env.get('SITE_ADDRESS', ':8080')
        waf_port = int(site.rsplit(':', 1)[-1]) if site.rsplit(':', 1)[-1].isdigit() else 443
        # No environment/config contents leave the collector.
        ticks = command('docker', 'exec', core['Id'], 'cat', '/proc/1/stat').rsplit(')', 1)[1].split()[19]
        report = dict(schema=1, observed_at=datetime.now(timezone.utc).isoformat(),
                      consumer=core['Config']['Hostname'] + ':' + ticks, hops=[
            collect_hop('waf', args.waf_container, origin.hostname, mesh_enabled=mesh_enabled, listener_port=waf_port),
            collect_hop('proxy', args.proxy_container, origin.hostname, mesh_enabled=mesh_enabled, listener_port=origin.port or (443 if origin.scheme == 'https' else 80))])
        final = inspect_container(args.core_container)
        final_ticks = command('docker', 'exec', final['Id'], 'cat', '/proc/1/stat').rsplit(')', 1)[1].split()[19]
        if (core['Id'], core['State']['StartedAt'], ticks) != (final['Id'], final['State']['StartedAt'], final_ticks):
            raise ValueError('consumer changed during collection')
        # Observation time is completion time: never claim a future start.
        report['observed_at'] = datetime.now(timezone.utc).isoformat()
        args.output.mkdir(mode=0o755, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=args.output, mode='w', delete=False) as stream:
            temporary = Path(stream.name)
            try:
                json.dump(report, stream, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
                if read_report(temporary, consumer=report['consumer'])['status'] == 'not_observed':
                    raise ValueError('unqualified report')
                os.chmod(temporary, 0o644)
                os.replace(temporary, args.output / 'upstream.json')
            finally:
                temporary.unlink(missing_ok=True)
        print(json.dumps({'status':'ok', 'hops':{h['service']:h['status'] for h in report['hops']}}))
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError):
        print('Upstream collection failed; the previous report will expire.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
