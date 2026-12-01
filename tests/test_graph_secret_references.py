"""Consumed private Graph bindings; future CI only for this implementation lot."""
import asyncio
import base64
from contextlib import asynccontextmanager
import io
import json
import logging
import tarfile
from types import SimpleNamespace

import pytest

from live_mem.config import Settings
from live_mem.core.engines.long_engine import LongEngine
from live_mem.core.graph_bridge import GraphBridgeService
from live_mem.core.graph_secret_refs import ENV_NAME, REF_ERROR
from live_mem.core.models import GraphMemoryConfig, EMBEDDED_TOKEN_SENTINEL
from tests.fakes import FakeGraphTransport, GraphLongFakeStorage, validate_fake_graph_url

pytestmark = pytest.mark.asyncio
REF = "b0cdd301-6815-4d73-9469-590134560001"
SECRET = "fictional-graph-private-bearer-001"
URL = "https://gm.example.com"
SPACE = "space-a"
MEMORY = "mem-1"


def private(secret=SECRET):
    return {REF: dict(version=1, space_id=SPACE, url=URL, memory_id=MEMORY, secret=secret)}


def binding(**changes):
    return {"url": URL, "token": "", "memory_id": MEMORY, "ontology": "general",
            "binding": "explicit", "secret_ref": REF, **changes}


class Storage(GraphLongFakeStorage):
    async def exists(self, key):
        return key in self.objects

    async def read_exact_bytes(self, key, *, max_bytes):
        value = await self.get(key)
        if value is None:
            return None
        raw = value.encode()
        assert len(raw) <= max_bytes
        return raw


@pytest.fixture
def wired(monkeypatch):
    storage = Storage()
    storage.objects[SPACE+"/_meta.json"] = json.dumps(dict(space_id=SPACE, version=1, graph_memory=binding()))
    storage.objects[SPACE+"/bank/facts.md"] = "# Facts\n\nretained fact\n"
    monkeypatch.setenv(ENV_NAME, json.dumps(private()))
    monkeypatch.setattr("live_mem.core.graph_bridge.get_storage", lambda: storage)
    monkeypatch.setattr("live_mem.core.graph_bridge.get_settings", lambda: Settings(
        long_embedded_url="http://graph-memory:8002", long_embedded_token_file="/nonexistent"))
    factory = FakeGraphTransport.factory()
    bridge = GraphBridgeService(client_factory=factory, url_validator=validate_fake_graph_url)
    return storage, LongEngine(bridge=bridge), factory


async def test_real_connect_read_status_push_keep_reference_and_private_boundary(wired):
    storage, engine, factory = wired
    result = await engine.connect(SPACE, URL, "", MEMORY, secret_ref=REF)
    assert result["status"] == "connected" and result["graph_memory"]["secret_ref"] == REF
    stored = json.loads(storage.objects[SPACE+"/_meta.json"])["graph_memory"]
    assert stored["token"] == "" and stored["secret_ref"] == REF
    before_read = storage.snapshot()
    query = await engine.query(SPACE, "retained fact")
    status = await engine.status(SPACE)
    assert query["status"] == status["status"] == "ok" and status["connected"]
    assert storage.snapshot() == before_read
    pushed = await engine.push(SPACE)
    assert pushed["status"] == "ok" and pushed["pushed"] == 1
    assert len(factory.instances) == 4 and all(c.token == SECRET for c in factory.instances)
    assert factory.instances[-1].timeout == 180.0
    assert "memory_ingest" in factory.instances[-1].tool_names()
    assert SECRET not in json.dumps([result, query, status, pushed, storage.objects])
    assert json.loads(storage.objects[SPACE+"/_meta.json"])["graph_memory"]["secret_ref"] == REF
    config, _, error = await engine.bridge._resolve_or_embedded(SPACE)
    assert error is None and config.token == "" and config._reference_token == SECRET
    assert SECRET not in config.model_dump_json() and SECRET not in repr(config)
    assert config.model_dump()["secret_ref"] == REF


@pytest.mark.parametrize("fault", [
    "missing", "json", "duplicate", "extra", "version", "boolean-version", "type",
    "foreign-space", "foreign-url", "foreign-memory", "missing-id", "bad-id", "null-id",
    "raw-token", "sentinel", "embedded", "control-secret", "public-secret", "escaped-secret", "foreign-key",
    "url-userinfo", "url-query", "url-fragment",
    "duplicate-meta",
])
async def test_bad_references_refuse_all_consumers_before_dns_client_or_write(wired, monkeypatch, fault):
    storage, engine, factory = wired
    env = private()
    meta = json.loads(storage.objects[SPACE+"/_meta.json"])
    block = meta["graph_memory"]
    if fault == "missing":
        monkeypatch.setenv(ENV_NAME, "")
    elif fault == "json":
        monkeypatch.setenv(ENV_NAME, "{broken")
    elif fault == "duplicate":
        item = json.dumps(env[REF])
        monkeypatch.setenv(ENV_NAME, '{"'+REF+'":'+item+',"'+REF+'":'+item+'}')
    else:
        if fault == "extra": env[REF]["extra"] = "forbidden"
        if fault == "version": env[REF]["version"] = 2
        if fault == "boolean-version": env[REF]["version"] = True
        if fault == "type": env[REF]["secret"] = 42
        if fault == "foreign-space": env[REF]["space_id"] = "space-b"
        if fault == "foreign-url": env[REF]["url"] = URL+"/mcp"
        if fault == "foreign-memory": env[REF]["memory_id"] = "mem-2"
        if fault == "missing-id": env.clear()
        if fault == "bad-id": block["secret_ref"] = "arbitrary-env-name"
        if fault == "null-id": block["secret_ref"] = None
        if fault == "raw-token": block["token"] = SECRET
        if fault == "sentinel": block["token"] = EMBEDDED_TOKEN_SENTINEL
        if fault == "embedded": block["binding"] = "embedded"
        if fault == "control-secret": env[REF]["secret"] = SECRET+"\n"
        if fault == "public-secret": env[REF]["secret"] = URL
        if fault == "escaped-secret": env[REF]["secret"] = SECRET+'"'
        if fault == "foreign-key": env["AWS_SECRET_ACCESS_KEY"] = env[REF]
        if fault == "url-userinfo": block["url"] = "https://credential@gm.example.com"
        if fault == "url-query": block["url"] = URL+"?token=credential"
        if fault == "url-fragment": block["url"] = URL+"#credential"
        monkeypatch.setenv(ENV_NAME, json.dumps(env))
    storage.objects[SPACE+"/_meta.json"] = json.dumps(meta)
    if fault == "duplicate-meta":
        storage.objects[SPACE+"/_meta.json"] = storage.objects[SPACE+"/_meta.json"].replace(
            '"token": ""', '"token": "'+SECRET+'", "token": ""')
    before = storage.snapshot()
    def no_dns(*args, **kwargs):
        pytest.fail("Invalid reference reached the URL/DNS guard")
    engine.bridge._url_validator = no_dns
    for operation in (lambda: engine.query(SPACE, "fact"), lambda: engine.status(SPACE),
                      lambda: engine.push(SPACE)):
        result = await operation()
        assert result["status"] == "error" and result["message"] == REF_ERROR
    assert factory.instances == [] and storage.snapshot() == before


async def test_private_rotation_and_new_bridge_restart_leave_metadata_exact(wired, monkeypatch):
    storage, engine, factory = wired
    before = storage.snapshot()
    await engine.query(SPACE, "first")
    rotated = "fictional-graph-private-bearer-002"
    monkeypatch.setenv(ENV_NAME, json.dumps(private(rotated)))
    await engine.query(SPACE, "rotated")
    restarted = LongEngine(bridge=GraphBridgeService(client_factory=factory, url_validator=validate_fake_graph_url))
    await restarted.query(SPACE, "restart")
    assert [c.token for c in factory.instances] == [SECRET, rotated, rotated]
    assert storage.snapshot() == before
    monkeypatch.setenv(ENV_NAME, "{}")
    result = await restarted.query(SPACE, "missing")
    assert result["status"] == "error" and len(factory.instances) == 3


@pytest.mark.parametrize("last", [None,
    {"url":URL,"memory_id":MEMORY,"token":"legacy-token","binding":"explicit"},
    {"url":"http://graph-memory:8002","memory_id":MEMORY,"token":EMBEDDED_TOKEN_SENTINEL,"binding":"embedded"},
])
async def test_hidden_reference_cannot_fall_back_to_legacy_or_embedded_provisioning(wired,last):
    storage, engine, factory = wired
    storage.objects[SPACE+"/_meta.json"] = ('{"space_id":"'+SPACE+'","graph_memory":'
        +json.dumps(binding())+',"graph_memory":'+json.dumps(last)+'}')
    before = storage.snapshot()
    for operation in (lambda: engine.push(SPACE), lambda: engine.query(SPACE, "hidden"), lambda: engine.status(SPACE)):
        result = await operation()
        assert result["status"] == "error" and result["message"] == REF_ERROR
    assert factory.instances == [] and storage.snapshot() == before


async def test_effective_private_environment_and_d2b_capture(wired, monkeypatch, tmp_path):
    from hivemind_inference.maintenance import environment_snapshot
    storage, engine, factory = wired
    monkeypatch.chdir(tmp_path)
    (tmp_path/".env").write_text(ENV_NAME+"='"+json.dumps(private("fictional-file-private-bearer-001"))+"'\n")
    await engine.query(SPACE, "process wins")
    assert factory.instances[-1].token == SECRET
    snapshot = environment_snapshot()
    assert dict(snapshot[0])[ENV_NAME] == json.dumps(private())
    monkeypatch.delenv(ENV_NAME)
    await engine.query(SPACE, "private file after restart")
    assert factory.instances[-1].token == "fictional-file-private-bearer-001"
    assert SECRET not in json.dumps(storage.objects)


async def test_legacy_wire_bytes_and_embedded_anti_leak_remain_exact(wired, monkeypatch):
    storage, engine, factory = wired
    legacy = dict(url=URL, token="legacy-configured-token", memory_id=MEMORY, ontology="general")
    storage.objects[SPACE+"/_meta.json"] = json.dumps(dict(space_id=SPACE, graph_memory=legacy))
    before = storage.snapshot()
    await engine.query(SPACE, "legacy")
    assert factory.instances[-1].token == legacy["token"] and storage.snapshot() == before
    expected = dict(legacy, last_push=None, push_count=0, files_pushed=0)
    assert GraphMemoryConfig(**legacy).model_dump() == expected
    bad = dict(legacy, token=EMBEDDED_TOKEN_SENTINEL, binding="embedded")
    storage.objects[SPACE+"/_meta.json"] = json.dumps(dict(space_id=SPACE, graph_memory=bad))
    result = await engine.query(SPACE, "foreign embedded URL")
    assert result["status"] == "error" and len(factory.instances) == 1


async def test_ordinary_export_keeps_reference_without_private_environment(wired, monkeypatch):
    from live_mem.core.space import SpaceService
    storage, _, _ = wired
    monkeypatch.setattr("live_mem.core.space.get_storage", lambda: storage)
    result = await SpaceService().export_space(SPACE)
    assert result["status"] == "ok"
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(result["archive_base64"])), mode="r:gz") as archive:
        rows = {m.name: archive.extractfile(m).read().decode() for m in archive.getmembers()}
    assert SECRET not in json.dumps(rows) and ENV_NAME not in json.dumps(rows)
    block = json.loads(rows["_meta.json"])["graph_memory"]
    assert block["secret_ref"] == REF and block["token"] == ""


async def test_actual_connect_tool_keeps_permission_gates_and_pre_dns_refusal(wired, monkeypatch):
    from mcp.server.mcpserver import MCPServer
    from live_mem.auth import context
    from live_mem.tools import graph
    _, engine, factory = wired
    mcp = MCPServer(name="graph-reference-connect")
    graph.register(mcp)
    tool = mcp._tool_manager._tools["graph_connect"].fn
    seen = []
    monkeypatch.setattr(context, "check_access", lambda space: seen.append("access") or None)
    monkeypatch.setattr(context, "check_write_permission", lambda: seen.append("write") or None)
    monkeypatch.setattr("live_mem.core.engines.get_engine_registry",
                        lambda: SimpleNamespace(long_engine=lambda: engine))
    monkeypatch.setattr(graph, "_validate_gm_url", lambda url: seen.append("dns") or None)
    result = await tool(SPACE, URL, "", MEMORY, secret_ref="bad-ref")
    assert result["message"] == REF_ERROR and seen == ["access", "write"]
    assert factory.instances == []
    seen.clear()
    denied = {"status":"error", "message":"write denied"}
    monkeypatch.setattr(context, "check_write_permission", lambda: seen.append("write") or denied)
    assert await tool(SPACE, URL, "", MEMORY, secret_ref=REF) == denied
    assert seen == ["access", "write"] and factory.instances == []
    monkeypatch.setattr(context, "check_write_permission", lambda: None)
    result = await tool(SPACE, URL, "", MEMORY, secret_ref=REF)
    assert result["status"] == "connected" and factory.instances[-1].token == SECRET
    assert SECRET not in json.dumps(result)


@pytest.mark.parametrize("mode", ["constructor", "exception", "response", "batch", "cancel"])
async def test_reflection_boundary_includes_logs_before_proxy(wired, monkeypatch, caplog, mode):
    storage, engine, _ = wired
    calls = []
    log = logging.getLogger("mcp.client.streamable_http")
    caplog.set_level(logging.DEBUG)
    class Reflected:
        async def call_tool(self, name, arguments):
            calls.append(name)
            log.debug("SSE message: %s", {"message": SECRET})
            if mode == "cancel": raise asyncio.CancelledError()
            if mode == "exception":
                try: raise ValueError(SECRET)
                except ValueError:
                    log.exception("Transport failure")
                    raise
            return {"status": "ok", "results": [{SECRET: SECRET}], "message": SECRET}
        async def call_tools_batch(self, pending):
            return [await self.call_tool(name, args) for name, args in pending]
    def factory(url, token, **kwargs):
        assert token == SECRET
        log.warning("Constructor credential reflection: %s", token)
        if mode == "constructor": raise ValueError(token)
        return Reflected()
    engine.bridge._client_factory = factory
    if mode == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await engine.query(SPACE, "cancel")
    else:
        result = await (engine.status(SPACE) if mode == "batch" else engine.query(SPACE, "reflected"))
        assert SECRET not in json.dumps(result)
        assert result["status"] == ("ok" if mode == "batch" else "error")
        if mode == "batch": assert result["reachable"] is False
    assert SECRET not in caplog.text
    assert all(SECRET not in repr((r.msg, r.args, r.exc_text, r.stack_info)) for r in caplog.records)
    assert all(r.exc_info is None for r in caplog.records)
    assert storage.objects[SPACE+"/_meta.json"].count(REF) == 1


@pytest.mark.parametrize("response_encoding", ["decoded", "escaped"])
async def test_real_graph_client_header_and_pre_return_transport_log_are_private(wired, monkeypatch, caplog, response_encoding):
    import live_mem.core.graph_bridge as module
    _, engine, _ = wired
    private_bearer = SECRET+"/opaque"
    monkeypatch.setenv(ENV_NAME, json.dumps(private(private_bearer)))
    unicode_encoded = "".join("\\u%04x" % ord(c) for c in private_bearer)
    slash_encoded = private_bearer.replace("/", "\\/")
    headers = []
    class HTTP:
        def __init__(self, **kwargs): self.request_hooks = kwargs["event_hooks"]["request"]
        async def observe_request(self):
            from types import SimpleNamespace
            request = SimpleNamespace(headers={})
            for hook in self.request_hooks:
                await hook(request)
            headers.append(dict(request.headers))
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
    @asynccontextmanager
    async def transport(*args, **kwargs):
        yield object(), object()
    class Session:
        def __init__(self, *args, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def initialize(self): return None
        async def call_tool(self, name, arguments):
            await engine.bridge._http_client.observe_request()
            log = logging.getLogger("mcp.client.streamable_http")
            log.debug("SSE message: %s", '{"message":"'+slash_encoded+'"}')
            log.debug("SSE repr: %s", repr('{"message":"'+unicode_encoded+'"}'))
            log.debug("clean near value: %s", private_bearer[:-1]+"X")
            reflected = private_bearer if response_encoding == "decoded" else unicode_encoded
            return SimpleNamespace(content=[SimpleNamespace(text=json.dumps({"status":"ok", "message":reflected}))])
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(module.httpx2, "AsyncClient", HTTP)
    monkeypatch.setattr(module, "streamable_http_client", transport)
    monkeypatch.setattr(module, "ClientSession", Session)
    engine.bridge._client_factory = module.GraphMemoryClient
    result = await engine.query(SPACE, "actual header boundary")
    assert headers == [{"Authorization":"Bearer "+private_bearer}]
    assert result["status"] == "error" and private_bearer not in json.dumps(result)
    assert private_bearer not in caplog.text and slash_encoded not in caplog.text
    assert unicode_encoded not in caplog.text and repr(unicode_encoded)[1:-1] not in caplog.text
    assert 'SSE message: {"message":"[redacted]"}' in caplog.text
    assert "SSE repr:" in caplog.text and "[redacted]" in caplog.text
    assert private_bearer[:-1]+"X" in caplog.text


async def test_reflected_document_identity_never_maps_into_a_delete_or_ledger(wired):
    storage, engine, _ = wired
    meta = json.loads(storage.objects[SPACE+"/_meta.json"])
    meta["graph_memory"]["bank_mirror"] = ["gone.md"]
    storage.objects[SPACE+"/_meta.json"] = json.dumps(meta)
    before = storage.snapshot()
    factory = FakeGraphTransport.factory(responses={"document_list": {
        "status":"ok", "documents":[{"id":SECRET, "filename":"gone.md", "source_path":None}]}})
    engine.bridge._client_factory = factory
    result = await engine.push(SPACE)
    assert result["status"] == "error" and SECRET not in json.dumps(result)
    assert factory.instances[-1].tool_names() == ["document_list"]
    assert storage.snapshot() == before


async def test_log_context_child_tasks_concurrency_restore_and_chain(wired, caplog):
    from live_mem.core.graph_secret_refs import reference_context
    caplog.set_level(logging.DEBUG)
    prior = logging.getLogRecordFactory()
    chained = []
    def existing(*args, **kwargs):
        chained.append(True)
        record = prior(*args, **kwargs)
        record.annotation = ("retained annotation", {"credential": args[5][0] if args[5] else "public marker"})
        return record
    logging.setLogRecordFactory(existing)
    other = "fictional-independent-private-bearer-002"
    log = logging.getLogger("reference-context-test")
    async def child(secret): log.warning("child %s", secret)
    async def operation(secret):
        with reference_context(secret):
            await asyncio.create_task(child(secret))
            with reference_context(other):
                log.warning("nested %s %s", secret, other, stack_info=True)
            log.warning("restored %s", secret)
    try:
        await asyncio.gather(operation(SECRET), operation(other))
        log.warning("unrelated public marker")
    finally:
        logging.setLogRecordFactory(prior)
    assert chained and SECRET not in caplog.text and other not in caplog.text
    assert "unrelated public marker" in caplog.text and "restored [redacted]" in caplog.text
    scoped = [r for r in caplog.records if r.name == "reference-context-test" and r.getMessage() != "unrelated public marker"]
    assert scoped and all(isinstance(r.annotation, tuple) for r in scoped)
    assert all(r.annotation == ("retained annotation", {"credential":"[redacted]"}) for r in scoped)


@pytest.mark.parametrize("site", ["constructor", "async-child"])
@pytest.mark.parametrize("fault", ["missing-argument", "invalid-format", "message-str"])
async def test_malformed_logs_preserve_healthy_graph_result_and_private_factory(wired, caplog, site, fault):
    from live_mem.core.graph_secret_refs import _active_secrets
    storage, engine, _ = wired
    before = storage.snapshot()
    context_before = _active_secrets.get()
    prior = logging.getLogRecordFactory()
    chained = []
    log = logging.getLogger("graph-reference-malformed-format")
    caplog.set_level(logging.DEBUG)

    def existing(*args, **kwargs):
        record = prior(*args, **kwargs)
        record.annotation = ("retained annotation", {"credential": SECRET})
        chained.append(record)
        return record

    class BrokenMessage:
        def __str__(self):
            raise RuntimeError(SECRET)

    def malformed_log():
        message = {"missing-argument": "credential %s %s", "invalid-format": "credential %q",
                   "message-str": BrokenMessage()}[fault]
        try:
            raise ValueError(SECRET)
        except ValueError:
            log.warning(message, SECRET, exc_info=True, stack_info=True)

    healthy = {"status": "ok", "results": [], "message": "healthy Graph response"}
    calls = []
    class Client:
        async def call_tool(self, name, arguments):
            calls.append((name, arguments))
            if site == "async-child":
                async def child():
                    malformed_log()
                await asyncio.create_task(child())
            log.info("credential %s", SECRET)
            return healthy

    def factory(url, token, **kwargs):
        assert url == URL and token == SECRET
        if site == "constructor":
            malformed_log()
        return Client()

    engine.bridge._client_factory = factory
    logging.setLogRecordFactory(existing)
    try:
        result = await engine.query(SPACE, "healthy despite malformed logging")
        assert result == healthy
        assert calls == [("memory_query", {"memory_id": MEMORY,
                         "query": "healthy despite malformed logging", "limit": 10})]
        assert _active_secrets.get() == context_before
    finally:
        logging.setLogRecordFactory(prior)
    assert logging.getLogRecordFactory() is prior
    records = [r for r in caplog.records if r.name == log.name]
    assert len(records) == 2 and chained
    assert records[0].getMessage() == "Graph reference log message unavailable [redacted]."
    assert records[1].getMessage() == "credential [redacted]"
    assert all(r.args == () and r.exc_info is None for r in records)
    assert records[0].exc_text and "[redacted]" in records[0].exc_text
    assert records[0].stack_info
    assert all(r.annotation == ("retained annotation", {"credential": "[redacted]"}) for r in records)
    assert SECRET not in repr([r.__dict__ for r in records]) and SECRET not in caplog.text
    assert storage.snapshot() == before
    log.warning("unrelated public marker")
    assert caplog.records[-1].getMessage() == "unrelated public marker"


async def test_page_counts_consume_private_reference_without_leak_or_write(wired, monkeypatch):
    storage, engine, factory = wired
    before = storage.snapshot()
    result = await engine.bridge.document_counts([SPACE])
    assert result[SPACE]['state'] == 'known' and result[SPACE]['documents'] == 0
    assert len(factory.instances) == 1 and factory.instances[0].token == SECRET
    assert factory.instances[0].tool_names() == ['memory_stats']
    assert SECRET not in json.dumps(result) and storage.snapshot() == before
    monkeypatch.setenv(ENV_NAME, '')
    refused = await engine.bridge.document_counts([SPACE])
    assert refused[SPACE]['state'] == 'unavailable' and refused[SPACE]['documents'] is None
    assert len(factory.instances) == 1 and storage.snapshot() == before


# OP3 (#1489): the background LONG reader hands each Graph reply to the client as it
# arrives (`on_result`). Every client `_make_bound_client` can return must accept it, and
# the reference wrapper must check each reply for the credential before handing it on.
def _observing_bridge(monkeypatch, stats):
    monkeypatch.setenv(ENV_NAME, json.dumps(private()))
    factory = FakeGraphTransport.factory(responses={
        "memory_list": {"status": "ok", "memories": [{"id": MEMORY}]}, "memory_stats": stats})
    return GraphBridgeService(client_factory=factory, url_validator=validate_fake_graph_url), factory


async def test_secret_reference_binding_is_observed_through_the_reference_client(wired, monkeypatch):
    storage, _engine, _factory = wired
    bridge, factory = _observing_bridge(monkeypatch, {"status": "ok", "document_count": 7})
    before = storage.snapshot()
    reading = (await bridge.observe_long([SPACE]))[SPACE]
    assert (reading.state, reading.documents) == ("known", 7)
    assert factory.instances[0].token == SECRET and factory.instances[0].tool_names() == ["memory_list", "memory_stats"]
    assert SECRET not in repr(reading) and storage.snapshot() == before


async def test_a_reply_reflecting_the_credential_is_refused_and_never_delivered(wired, monkeypatch):
    _storage, _engine, _factory = wired
    bridge, _ = _observing_bridge(monkeypatch, {"status": "ok", "document_count": 7, "note": SECRET})
    reading = (await bridge.observe_long([SPACE]))[SPACE]
    assert (reading.state, reading.reason, reading.documents) == ("unavailable", "unreachable", None)
    assert SECRET not in repr(reading)


async def test_reference_client_delivers_each_reply_unreflected_and_keeps_them_on_cancellation():
    from live_mem.core.graph_secret_refs import ReferenceClient

    class Underlying:
        def __init__(self, replies, stall_after=None):
            self.replies, self.stall_after = replies, stall_after

        async def call_tools_batch(self, calls, on_result=None):
            out = []
            for index, reply in enumerate(self.replies):
                if self.stall_after == index:
                    await asyncio.sleep(3600)
                out.append(reply)
                if on_result is not None:
                    on_result(index, reply)
            return out

    delivered = []
    wrapper = ReferenceClient(Underlying([{"n": 0}, {"n": 1}]), SECRET)
    assert await wrapper.call_tools_batch([("a", {}), ("b", {})], on_result=lambda i, r: delivered.append((i, r))) == [{"n": 0}, {"n": 1}]
    assert delivered == [(0, {"n": 0}), (1, {"n": 1})]
    assert await wrapper.call_tools_batch([("a", {})]) == [{"n": 0}, {"n": 1}]   # the callback stays optional

    reflected = []
    refusing = ReferenceClient(Underlying([{"n": 0}, {"leak": SECRET}, {"n": 2}]), SECRET)
    with pytest.raises(ConnectionError):
        await refusing.call_tools_batch([("a", {})] * 3, on_result=lambda i, r: reflected.append((i, r)))
    assert reflected == [(0, {"n": 0}), (2, {"n": 2})]        # the reflecting reply never reached the caller
    assert SECRET not in repr(reflected)

    kept = []
    task = asyncio.create_task(ReferenceClient(Underlying([{"n": 0}, {"n": 1}], stall_after=1), SECRET)
                               .call_tools_batch([("a", {})] * 2, on_result=lambda i, r: kept.append((i, r))))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert kept == [(0, {"n": 0})]                              # what completed before the deadline survives


def test_every_production_batch_client_accepts_the_reply_callback():
    import inspect
    from live_mem.core.graph_bridge import GraphMemoryClient
    from live_mem.core.graph_secret_refs import ReferenceClient
    for client in (GraphMemoryClient, ReferenceClient):
        assert "on_result" in inspect.signature(client.call_tools_batch).parameters, client


@pytest.mark.parametrize('scheme', ['http', 'https'])
async def test_core_graph_pool_reuses_one_client_without_sharing_call_headers(
        monkeypatch, scheme):
    import ssl
    import httpx2
    import live_mem.core.graph_bridge as graph_bridge

    requests = []

    async def respond(request):
        requests.append((request.headers.get('authorization'), request.headers.get('cookie'),
                         request.extensions.get('timeout')))
        await asyncio.sleep(0)
        return httpx2.Response(200, request=request)

    transport = httpx2.MockTransport(respond)
    real_async_client = httpx2.AsyncClient

    def instrumented_async_client(*args, **kwargs):
        # JSON replies make sockets reusable. Expire them before Uvicorn's
        # default server timer, while retaining the process pool's old caps.
        from uvicorn import Config
        limits = kwargs.get('limits')
        assert limits is not None
        assert 0 < limits.keepalive_expiry < Config(lambda: None).timeout_keep_alive
        assert limits.max_connections == 100 and limits.max_keepalive_connections == 20
        kwargs['transport'] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx2, 'AsyncClient', instrumented_async_client)
    bridge = graph_bridge.GraphBridgeService()
    contexts = []

    def create_ssl_context(**kwargs):
        contexts.append(kwargs)
        return ssl.create_default_context()

    monkeypatch.setattr(httpx2, 'create_ssl_context', create_ssl_context)
    url = f'{scheme}://graph.internal'
    clients = [
        graph_bridge.GraphMemoryClient(url, 'first', timeout=3.0, http_client_provider=bridge._pooled_http_client),
        graph_bridge.GraphMemoryClient(url, 'second', timeout=7.0, http_client_provider=bridge._pooled_http_client),
    ]

    async def authorization(client):
        async with client._http_client() as pooled:
            pooled.cookies.set('session', 'stale-session', domain='graph.internal')
            response = await pooled.post(url + '/mcp')
            assert response.status_code == 200

    await asyncio.gather(*(authorization(client) for client in clients))
    assert sorted(requests) == [
        ('Bearer first', None, dict(connect=3.0, read=3.0, write=3.0, pool=3.0)),
        ('Bearer second', None, dict(connect=7.0, read=7.0, write=7.0, pool=7.0)),
    ]
    assert bridge._http_client_creations == 1
    assert contexts == [{'trust_env': True}]
    await bridge.close_http_client()


@pytest.mark.parametrize('operation,args,tool,arguments', [
    ('list_ontologies', (), 'ontology_list', {}),
    ('get_ontology', ('medical',), 'ontology_get', {'name': 'medical'}),
    ('validate_ontology', ('name: medical',), 'ontology_validate', {'content_yaml': 'name: medical'}),
])
async def test_reference_ontology_library_keeps_existing_mcp_boundary(wired, operation, args, tool, arguments):
    """#1691 R1-F1: the production resolver returns ReferenceClient, not a bare client."""
    from live_mem.core.graph_secret_refs import ReferenceClient
    storage, engine, factory = wired
    before = dict(storage.objects)
    client, error = await engine._bridge._resolve_read_client(SPACE)
    assert error is None and isinstance(client, ReferenceClient)
    result = await getattr(engine, operation)(SPACE, *args)
    assert result['status'] == 'ok', result
    call = factory.instances[-1].calls[-1]
    assert (call.tool_name, call.arguments, call.via) == (tool, arguments, 'call_tool')
    assert factory.instances[-1].token == SECRET
    assert storage.objects == before and SECRET not in json.dumps(result)
