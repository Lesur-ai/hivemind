"""Plain-process actual Core lifecycle with the existing conditional SDK fake semantics.

Only SDK transport is synthetic. No factory/owner/observation/closure is replaced.
The shared pickle contains synthetic test objects, never real deployment data.
"""
import asyncio
from io import BytesIO
import json
import os
from pathlib import Path
import pickle
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from botocore.exceptions import ClientError
from botocore.response import StreamingBody


async def main(spec_path, mode):
    spec = json.loads(Path(spec_path).read_text())
    os.environ['HIVEMIND_MAINTENANCE_CONFIG'] = spec['owner_config']
    from live_mem.config import Settings
    settings = Settings.model_validate(spec['settings'])
    from live_mem.core.operational import initialize
    operational = Path(settings.operational_directory)
    if not operational.exists():
        operational.mkdir(mode=0o700)
        initialize(settings)
    store = Path(spec['store'])
    lock = threading.RLock()
    lost = [mode == 'sticky']
    def load():return pickle.loads(store.read_bytes())
    def save(value):
        pending = store.with_suffix('.pending')
        pending.write_bytes(pickle.dumps(value)); pending.chmod(0o600); pending.replace(store)
    def absent(operation):raise ClientError({'Error': {'Code': 'NoSuchKey'}}, operation)
    class Client:
        def __init__(self, **kwargs):
            self.meta = SimpleNamespace(config=kwargs['config'], events=Mock())
        def get_object(self, **kwargs):
            with lock:
                state = load(); key = kwargs['Key']
                if key not in state['objects']:absent('GetObject')
                wire = state['objects'][key]
                return dict(Body=StreamingBody(BytesIO(wire), len(wire)), ContentLength=len(wire), ETag=state['etag'])
        def head_object(self, **kwargs):
            with lock:
                state = load(); key = kwargs['Key']
                if key not in state['objects']:absent('HeadObject')
                return dict(ContentLength=len(state['objects'][key]))
        def list_objects_v2(self, **kwargs):
            with lock:
                keys = sorted(k for k in load()['objects'] if k.startswith(kwargs['Prefix']))
                if kwargs.get('Delimiter'):
                    return dict(IsTruncated=False, CommonPrefixes=[dict(Prefix=p) for p in sorted({k.split('/')[0]+'/' for k in keys})])
                start = int(kwargs.get('ContinuationToken', '0')); end = start+kwargs.get('MaxKeys', 1000)
                objects = load()['objects']
                result = dict(IsTruncated=end<len(keys), Contents=[dict(Key=k, Size=len(objects[k])) for k in keys[start:end]])
                if result['IsTruncated']:result['NextContinuationToken'] = str(end)
                return result
        def put_object(self, **kwargs):
            with lock:
                state = load(); key = kwargs['Key']
                if (('IfMatch' in kwargs and kwargs['IfMatch'] != state['etag'])
                        or (kwargs.get('IfNoneMatch') == '*' and key in state['objects'])):
                    raise ClientError({'Error': {'Code': 'PreconditionFailed'}}, 'PutObject')
                state['objects'][key] = kwargs['Body']
                if key == '_system/tokens.json':
                    state['sequence'] += 1; state['etag'] = f'"revision-{state["sequence"]}"'
                save(state)
                if key == '_system/tokens.json' and lost[0]:
                    lost[0] = False
                    raise TimeoutError('test-only lost Root reply after application')
                return {}
        def close(self):pass
    from live_mem import config, server
    from live_mem.core import storage, tokens, space, live, auth_runtime
    for module in (config, storage, tokens, space, live):module.get_settings = lambda:settings
    storage.boto3.client = lambda *a, **kw:Client(**kw)
    server.settings = settings
    original = auth_runtime.AuthRuntime.__init__
    def clocked(self, settings, storage, locks, installed, clock, *, serving_owner=None):
        original(self, settings, storage, locks, installed, lambda:spec['clock'], serving_owner=serving_owner)
    auth_runtime.AuthRuntime.__init__ = clocked
    async def unrelated():pass
    for name in ('_validate_inference_startup', '_start_mid_archive_projection',
                 '_stop_mid_archive_projection', '_close_inference_runtime'):
        setattr(server, name, unrelated)
    from tests.test_asgi_lifespan_integration import _lifespan
    life = _lifespan(server.create_app()); await life.startup()
    assert not life.should_exit, 'actual native factory refused startup'
    runtime = auth_runtime.get_auth_runtime(); gate = runtime.root_invocations.gate
    assert runtime.state == 'ready'
    if mode == 'sticky':
        from tests.test_auth_native_vertical import mint
        try:await mint(runtime, SimpleNamespace(**spec['caller']))
        except Exception:pass
        assert gate._failed and runtime.io._unknown
        await life.shutdown()
        assert life.shutdown_failed
        print(json.dumps(dict(event='sticky', owner=gate.owner.owner_id, epoch=gate.epoch_id)), flush=True)
    else:
        assert (await runtime.authenticate(spec['caller']['bootstrap'])).mode == 'bootstrap'
        print(json.dumps(dict(event='ready', owner=gate.owner.owner_id, epoch=gate.epoch_id,
            inherited=gate.owner.unclean_owner)), flush=True)
    command = await asyncio.to_thread(sys.stdin.readline)
    if command.strip() == 'stop':
        await life.shutdown()
        assert not life.shutdown_failed and not gate.owner.leases and not gate.owner.window.owns()
        print(json.dumps(dict(event='stopped')), flush=True)


if __name__ == '__main__':asyncio.run(main(*sys.argv[1:]))
