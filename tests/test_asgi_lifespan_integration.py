# -*- coding: utf-8 -*-
"""#306 integration proofs for the two process ASGI stacks."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
from types import SimpleNamespace
import shutil
import subprocess
import sys
import textwrap
import warnings
from unittest.mock import AsyncMock

import pytest
import uvicorn
from uvicorn.lifespan.on import LifespanOn

from hivemind_inference.asgi_lifespan import LifespanGuard

_REPO_ROOT = Path(__file__).resolve().parents[1]
_GRAPH_ENVIRONMENT = {
    "S3_ENDPOINT_URL": "http://s3.test.invalid:9000",
    "S3_ACCESS_KEY_ID": "test-access-key",
    "S3_SECRET_ACCESS_KEY": "test-secret-key",
    "S3_BUCKET_NAME": "test-bucket",
    "S3_REGION_NAME": "fr1",
    "LLMAAS_API_KEY": "test-llm-key",
    "LLMAAS_API_URL": "http://llm.test.invalid/v1",
    "LLMAAS_EMBEDDING_MAX_INPUT_BYTES": "256",
    "NEO4J_PASSWORD": "test-neo4j-password",
}


from live_mem.core.operational_backup import verify_binding as REAL_VERIFY_BINDING


@pytest.fixture(autouse=True)
def _offline_mid_archive_scan(monkeypatch, tmp_path, request):
    # Exercise the real process-owned startup/shutdown without contacting S3.
    # Storage/Graph behavior is covered by test_mid_archive_projection.py.
    from live_mem import server
    from live_mem.core.operational import initialize
    from hivemind_authority.install import bootstrap
    from hivemind_authority.protocol import Audit
    from hivemind_authority.sqlite import SQLiteAuthority
    monkeypatch.setattr(server.settings, 'operational_directory', str(tmp_path))
    initialize(server.settings)
    authority_path = tmp_path / 'authority.sqlite'
    deployment = '00000000-0000-4000-8000-000000001487'
    stamp = '2026-11-02T20:00:00.000000Z'
    mode = getattr(getattr(request.node, 'callspec', None), 'params', {}).get('auth', 'on')
    authority = SQLiteAuthority(authority_path, deployment)
    bootstrap(authority, deployment_id=deployment,
              tenant_id='00000000-0000-4000-8000-000000001488',
              user_id='00000000-0000-4000-8000-000000001489', owner_email='owner@example.org',
              now=stamp, auth_mode=mode,
              audit=Audit('00000000-0000-4000-8000-000000001490', stamp, 'system', deployment,
                          'system', deployment, 'install', 'deployment', deployment, 'success'))
    authority.close()
    monkeypatch.setattr(server.settings, 'authority_backend', 'sqlite')
    monkeypatch.setattr(server.settings, 'authority_store_path', str(authority_path))
    from live_mem.core.mid_archive_projection import MidArchiveProjector
    from live_mem.core import storage
    from tests.test_write_sink import LifecycleStorage, ProcessLifecycleStorage

    # Keep the real accessor: modules imported during a test can retain it.
    monkeypatch.setattr(storage, "_storage", ProcessLifecycleStorage())
    from live_mem.core import mid_automation
    monkeypatch.setattr(mid_automation, 'get_storage', lambda: LifecycleStorage())
    monkeypatch.setattr(MidArchiveProjector, "run_once", AsyncMock())
    # The new startup reader remains real; supply the exact legacy S3 bytes
    # instead of letting these lifecycle-only tests contact external storage.
    from mcp_memory.auth.s3_token_validator import S3TokenValidator
    monkeypatch.setattr(S3TokenValidator, "_read_tokens_json_from_s3",
                        AsyncMock(return_value='{"version":2,"tokens":[]}'))


class _RecordingLifespanOn(LifespanOn):
    def __init__(self, config):
        super().__init__(config)
        self.sent = []
        self.main_coroutine = None
        self.main_task = None

    def main(self):
        # Passive observation only: Uvicorn still creates and controls its Task.
        async def recorded():
            self.main_task = asyncio.current_task()
            return await super(_RecordingLifespanOn, self).main()
        self.main_coroutine = recorded()
        return self.main_coroutine

    async def send(self, message):
        self.sent.append(dict(message))
        await super().send(message)


def _lifespan(app) -> _RecordingLifespanOn:
    return _RecordingLifespanOn(
        uvicorn.Config(app, lifespan="auto", log_config=None)
    )


def _inner_app(**_transport):
    async def inner(scope, receive, send):
        while True:
            message = await receive()
            phase = message["type"].rsplit(".", 1)[-1]
            await send({"type": f"lifespan.{phase}.complete"})
            if phase == "shutdown":
                return

    return inner


def _set_graph_memory_environment(monkeypatch) -> None:
    for key, value in _GRAPH_ENVIRONMENT.items():
        monkeypatch.setenv(key, value)


def _prepare_core_session_preflight(monkeypatch):
    from live_mem import server
    from live_mem.core import auth_runtime
    from live_mem.core import embedded_secret
    from live_mem.core import space as space_module
    from live_mem.core import tokens as tokens_module

    # Authority mode is admitted against the real isolated store; unrelated
    # AuthRuntime boot is covered by its own integration suite.
    monkeypatch.setattr(server, '_start_auth_runtime', AsyncMock())
    runtime = SimpleNamespace(_store_only=True, state='not_ready', authenticate=AsyncMock())
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)

    class Spaces:
        async def list_spaces(self):
            return {"status": "ok", "spaces": []}

    class Tokens:
        async def migrate_empty_space_ids(self, ids):
            return {
                "status": "ok",
                "migrated": 0,
                "already_migrated": True,
            }

        async def register_internal_long_token(self, token):
            return {
                "status": "ok",
                "registered": False,
                "current_active": True,
                "rotated_out": 0,
            }

    monkeypatch.setattr(space_module, "get_space_service", lambda: Spaces())
    monkeypatch.setattr(tokens_module, "get_token_service", lambda: Tokens())
    monkeypatch.setattr(
        embedded_secret,
        "resolve_embedded_token",
        lambda *_args, **_kwargs: "durable-test-token",
    )
    return runtime


class TestCoreProcessScope:
    async def test_n_mcp_sessions_do_not_close_process_resource(
        self,
        monkeypatch,
    ):
        from live_mem import server

        auth_runtime = _prepare_core_session_preflight(monkeypatch)
        closes = []
        process_phases = []

        async def close_process_resource():
            closes.append("process-close")

        async def process_inner(scope, receive, send):
            while True:
                message = await receive()
                phase = message["type"].rsplit(".", 1)[-1]
                process_phases.append(phase)
                await send({"type": f"lifespan.{phase}.complete"})
                if phase == "shutdown":
                    return

        monkeypatch.setattr(
            server,
            "_close_core_process_resources",
            close_process_resource,
        )
        monkeypatch.setattr(
            server,
            "_reject_weak_bootstrap_key",
            lambda key: None,
        )
        monkeypatch.setattr(
            server.mcp,
            "streamable_http_app",
            lambda **_transport: process_inner,
        )
        monkeypatch.setattr(
            server.settings,
            "hivemind_mesh_enabled",
            "false",
        )

        app = server.create_app()
        assert isinstance(app, LifespanGuard)
        assert app._redact is server.redact_proxy_secrets
        assert app._report is server._report_lifespan

        process = _lifespan(app)
        await asyncio.wait_for(process.startup(), timeout=2.0)
        assert closes == []
        from hivemind_storage.operational import PersistenceState
        from live_mem.core.operational import get_operational_runtime
        operational = get_operational_runtime()
        from live_mem.core import storage
        process_storage = storage._storage
        assert operational.store.status.state is PersistenceState.READY
        assert operational.status.state is PersistenceState.RECONCILING
        from live_mem.core import mid_archive_projection
        projector = mid_archive_projection._projector_task
        assert projector is not None and not projector.done()
        from live_mem.core import mid_automation
        producer = mid_automation.get_auto_consolidation_service()._task
        assert producer is not None and not producer.done()

        # Re-entering the MCP preflight must never close process-owned resources.
        # SDK 2 normally owns this context once for the HTTP app lifespan.
        for _ in range(3):
            async with server._lifespan(None):
                assert closes == []
                assert mid_archive_projection._projector_task is projector
                assert mid_automation.get_auto_consolidation_service()._task is producer
        assert auth_runtime.authenticate.await_count == 3
        auth_runtime.authenticate.assert_awaited_with('durable-test-token', internal=True)

        await asyncio.wait_for(process.shutdown(), timeout=2.0)
        assert closes == ["process-close"]
        assert process_storage.close_calls == ['exact', 'legacy']
        assert operational.status.code == 'store_closed'
        assert projector.done()
        assert mid_archive_projection._projector_task is None
        assert producer.done() and mid_automation.get_auto_consolidation_service()._task is None
        from live_mem.core import consolidation_queue
        assert consolidation_queue._queue_service is None
        assert process_phases == ["startup", "shutdown"]
        assert not process.shutdown_failed

    def test_three_in_process_mcp_sessions_share_one_process_close(
        self,
        monkeypatch,
    ):
        """Three real MCP sessions share the SDK 2 app lifespan; process-owned
        resources close exactly once at ASGI shutdown."""

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            from starlette.testclient import TestClient

        from mcp.server.transport_security import TransportSecuritySettings
        import live_mem.auth.middleware as auth_middleware
        import live_mem.core.consolidator as consolidator_module
        from live_mem import server
        from live_mem.tools.exposure import HivemindMCPServer

        _prepare_core_session_preflight(monkeypatch)
        session_events = []
        process_closes = []

        @asynccontextmanager
        async def counted_session_lifespan(app):
            session_events.append("open")
            try:
                async with server._lifespan(app):
                    yield
            finally:
                session_events.append("close")

        async def close_process_resource():
            process_closes.append("process-close")

        fresh_mcp = HivemindMCPServer(
            name="issue-306-real-sessions",
            lifespan=counted_session_lifespan,
        )
        monkeypatch.setattr(
            consolidator_module,
            "close_consolidator_if_initialized",
            close_process_resource,
        )
        sdk_factory = fresh_mcp.streamable_http_app

        def sdk_app(**transport):
            return sdk_factory(
                **transport, json_response=True,
                transport_security=TransportSecuritySettings(allowed_hosts=["testserver"]),
            )

        monkeypatch.setattr(fresh_mcp, "streamable_http_app", sdk_app)
        monkeypatch.setattr(server, "mcp", fresh_mcp)
        monkeypatch.setattr(
            server,
            "_reject_weak_bootstrap_key",
            lambda _key: None,
        )
        monkeypatch.setattr(server.settings, "hivemind_mesh_enabled", "false")
        monkeypatch.setattr(
            auth_middleware,
            "AuthMiddleware",
            lambda inner, **_kwargs: inner,
        )
        app = server.create_app()
        assert isinstance(app, LifespanGuard)
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }

        with TestClient(app) as client:
            for request_id in range(1, 4):
                response = client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {},
                            "clientInfo": {
                                "name": f"issue-306-{request_id}",
                                "version": "1",
                            },
                        },
                    },
                )
                assert response.status_code == 200
                assert "mcp-session-id" in response.headers

                session_headers = {
                    **headers,
                    "mcp-session-id": response.headers["mcp-session-id"],
                    "mcp-protocol-version": "2025-06-18",
                }
                terminated = client.delete("/mcp", headers=session_headers)
                assert terminated.status_code == 200

                assert session_events == ["open"]
                assert process_closes == []

            assert session_events == ["open"]

        assert session_events == ["open", "close"]
        assert process_closes == ["process-close"]


class TestGraphMemoryProcessScope:
    def test_docker_layout_imports_the_shared_guard(self, tmp_path):
        """Recreate the Dockerfile's /app COPY layout and import its entrypoint.

        This is the faithful local packaging proof when the Docker daemon is
        unavailable; CI still performs the actual image build.
        """

        app_root = tmp_path / "app"
        shutil.copytree(
            _REPO_ROOT / "services" / "graph-memory" / "src",
            app_root / "src",
        )
        shutil.copytree(
            _REPO_ROOT / "src" / "hivemind_inference",
            app_root / "hivemind_inference",
        )
        shutil.copytree(
            _REPO_ROOT / "src" / "hivemind_identity",
            app_root / "hivemind_identity",
        )
        shutil.copytree(
            _REPO_ROOT / "src" / "hivemind_storage",
            app_root / "hivemind_storage",
        )
        shutil.copytree(
            _REPO_ROOT / "services" / "graph-memory" / "ONTOLOGIES",
            app_root / "ONTOLOGIES",
        )
        for filename in ("VERSION", "requirements.txt", "requirements.lock"):
            shutil.copy2(
                _REPO_ROOT / "services" / "graph-memory" / filename,
                app_root / filename,
            )
        program = textwrap.dedent(
            """
            import json
            from pathlib import Path

            import hivemind_inference.asgi_lifespan as shared
            import hivemind_identity.strict_json as identity
            import hivemind_storage.references as storage
            import src.mcp_memory.server as graph

            app = graph._create_app()
            payload = {
                "guard_module": str(Path(shared.__file__).resolve()),
                "identity_module": str(Path(identity.__file__).resolve()),
                "storage_module": str(Path(storage.__file__).resolve()),
                "graph_module": str(Path(graph.__file__).resolve()),
                "same_guard": isinstance(app, shared.LifespanGuard),
            }
            print(json.dumps(payload))
            if not payload["same_guard"]:
                raise SystemExit(17)
            """
        )
        environment = os.environ.copy()
        environment.update(_GRAPH_ENVIRONMENT)
        environment.update(
            {
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONPATH": str(app_root),
            }
        )
        completed = subprocess.run(
            [sys.executable, "-c", program],
            cwd=app_root,
            env=environment,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr
        payload = json.loads(completed.stdout.splitlines()[-1])
        assert payload == {
            "guard_module": str(
                (app_root / "hivemind_inference" / "asgi_lifespan.py").resolve()
            ),
            "identity_module": str(
                (app_root / "hivemind_identity" / "strict_json.py").resolve()
            ),
            "storage_module": str(
                (app_root / "hivemind_storage" / "references.py").resolve()
            ),
            "graph_module": str(
                (app_root / "src" / "mcp_memory" / "server.py").resolve()
            ),
            "same_guard": True,
        }

    async def test_module_and_server_singleton_aliases_close_once_by_identity(
        self,
        monkeypatch,
    ):
        _set_graph_memory_environment(monkeypatch)
        import mcp_memory.core.embedder as embedder_module
        import mcp_memory.core.extractor as extractor_module
        import mcp_memory.server as server

        events = []

        class Service:
            def __init__(self, name):
                self.name = name
                self.close_calls = 0

            async def close(self):
                self.close_calls += 1
                events.append(self.name)

        extractor = Service("extractor")
        embedder = Service("embedder")
        monkeypatch.setattr(extractor_module, "_extractor_service", extractor)
        monkeypatch.setattr(embedder_module, "_embedding_service", embedder)
        monkeypatch.setattr(server, "_extractor_service", extractor)
        monkeypatch.setattr(server, "_embedding_service", embedder)

        await server._close_llm_singletons()
        await server._close_llm_singletons()

        assert events == ["extractor", "embedder"]
        assert extractor.close_calls == 1
        assert embedder.close_calls == 1
        assert extractor_module._extractor_service is None
        assert embedder_module._embedding_service is None
        assert server._extractor_service is None
        assert server._embedding_service is None

    async def test_equal_but_distinct_singletons_each_close_once(self, monkeypatch):
        _set_graph_memory_environment(monkeypatch)
        import mcp_memory.core.embedder as embedder_module
        import mcp_memory.core.extractor as extractor_module
        import mcp_memory.server as server

        events = []

        class EqualService:
            def __init__(self, name):
                self.name = name
                self.close_calls = 0

            def __eq__(self, other):
                return isinstance(other, EqualService)

            async def close(self):
                self.close_calls += 1
                events.append(self.name)

        module_service = EqualService("module")
        local_service = EqualService("local")
        monkeypatch.setattr(
            extractor_module,
            "_extractor_service",
            module_service,
        )
        monkeypatch.setattr(embedder_module, "_embedding_service", None)
        monkeypatch.setattr(server, "_extractor_service", local_service)
        monkeypatch.setattr(server, "_embedding_service", None)

        await server._close_llm_singletons()

        assert events == ["module", "local"]
        assert module_service.close_calls == 1
        assert local_service.close_calls == 1

    @pytest.mark.parametrize(
        ("first_outcome", "failure_type"),
        [
            ("error", RuntimeError),
            ("cancel", asyncio.CancelledError),
        ],
    )
    async def test_distinct_singleton_registries_all_close_once_after_failure(
        self,
        monkeypatch,
        first_outcome,
        failure_type,
    ):
        _set_graph_memory_environment(monkeypatch)
        import mcp_memory.core.embedder as embedder_module
        import mcp_memory.core.extractor as extractor_module
        import mcp_memory.server as server

        events = []

        class Service:
            def __init__(self, name, outcome="ok"):
                self.name = name
                self.outcome = outcome
                self.close_calls = 0

            async def close(self):
                self.close_calls += 1
                events.append(self.name)
                if self.outcome == "error":
                    raise RuntimeError("first close failed")
                if self.outcome == "cancel":
                    raise asyncio.CancelledError()

        services = (
            Service("module-extractor", first_outcome),
            Service("module-embedder"),
            Service("local-extractor"),
            Service("local-embedder"),
        )
        monkeypatch.setattr(
            extractor_module,
            "_extractor_service",
            services[0],
        )
        monkeypatch.setattr(
            embedder_module,
            "_embedding_service",
            services[1],
        )
        monkeypatch.setattr(server, "_extractor_service", services[2])
        monkeypatch.setattr(server, "_embedding_service", services[3])

        with pytest.raises(failure_type):
            await server._close_llm_singletons()
        assert events == [
            "module-extractor",
            "module-embedder",
            "local-extractor",
            "local-embedder",
        ]
        assert [service.close_calls for service in services] == [1, 1, 1, 1]
        assert extractor_module._extractor_service is None
        assert embedder_module._embedding_service is None
        assert server._extractor_service is None
        assert server._embedding_service is None

    async def test_real_graph_stack_reports_cleanup_failure(
        self,
        monkeypatch,
        capsys,
        request,
    ):
        _set_graph_memory_environment(monkeypatch)
        import mcp_memory.server as server

        # The test deliberately drives a terminal shutdown failure, which
        # correctly retains process ownership.  Register restoration here as
        # well as in the session-wide fixture because this may be the first
        # test that lazily imports ``mcp_memory.server`` after that fixture took
        # its startup snapshot.
        process_window_snapshot = server._process_window.snapshot_for_tests()
        request.addfinalizer(
            lambda: server._process_window.restore_for_tests(
                process_window_snapshot
            )
        )

        async def failed_close():
            raise RuntimeError("proxy://user:secret@example.invalid")

        monkeypatch.setattr(server, "_close_llm_singletons", failed_close)
        # #1506 class: Graph pins the mode record before admitting the legacy
        # registry. This lifecycle-only store has no mode record (canonical
        # on/epoch 0); the actual registry reader stays real.
        monkeypatch.setattr(
            "mcp_memory.auth.local_mode_gate.read_transport_bundle", lambda: None
        )
        # #2776: that 1.6 store is a declared mode, never the meaning of a
        # missing Core binding. Both settings objects a test can meet: the
        # server module's and the accessor's (distinct after a cache clear).
        from mcp_memory.config import get_settings as graph_settings
        for current in {id(v): v for v in (server.settings, graph_settings())}.values():
            monkeypatch.setattr(current, "graph_auth_mode", "legacy")
        # This test owns the shutdown-failure contract, not the independent
        # Neo4j schema-startup contract.  The top-level/public test environment
        # intentionally omits Graph Memory's service-only dependencies.
        monkeypatch.setattr(
            server,
            "_initialize_graph_document_schema",
            lambda: None,
        )
        monkeypatch.setattr(server.mcp, "streamable_http_app", _inner_app)
        app = server._create_app()

        assert isinstance(app, LifespanGuard)
        assert app._redact is server.redact_proxy_secrets
        assert app._report is server._report_egress_lifespan

        process = _lifespan(app)
        await asyncio.wait_for(process.startup(), timeout=2.0)
        await asyncio.wait_for(process.shutdown(), timeout=2.0)
        assert process.shutdown_failed
        assert process.should_exit
        shutdown = [
            message
            for message in process.sent
            if message["type"].startswith("lifespan.shutdown.")
        ]
        assert [message["type"] for message in shutdown] == [
            "lifespan.shutdown.failed"
        ]
        captured = capsys.readouterr()
        assert "⚠️ [Egress]" in captured.err

    def test_graph_shutdown_failure_keeps_uvicorn_process_exit_zero(self):
        program = textwrap.dedent(
            """
            import asyncio
            import json
            import mcp_memory.server as graph
            import uvicorn
            from mcp_memory.auth.s3_token_validator import S3TokenValidator

            async def exact_legacy_root(self):
                return '{"version":2,"tokens":[]}'

            S3TokenValidator._read_tokens_json_from_s3 = exact_legacy_root
            # #2776: the 1.6 store is a declared mode, never a missing binding.
            graph.settings.graph_auth_mode = "legacy"
            # #1506 class: no mode record on this legacy store (on/epoch 0).
            import mcp_memory.auth.local_mode_gate as local_mode_gate
            local_mode_gate.read_transport_bundle = lambda: None

            closed = 0

            async def failed_close():
                global closed
                closed += 1
                raise RuntimeError("close failed")

            async def initialize_schema():
                return None

            async def inner(scope, receive, send):
                while True:
                    message = await receive()
                    phase = message["type"].rsplit(".", 1)[-1]
                    await send({"type": f"lifespan.{phase}.complete"})
                    if phase == "shutdown":
                        return

            async def main():
                graph._close_llm_singletons = failed_close
                graph._initialize_graph_document_schema = initialize_schema
                graph.mcp.streamable_http_app = lambda **_transport: inner
                app = graph._create_app()
                server = uvicorn.Server(
                    uvicorn.Config(
                        app,
                        host="127.0.0.1",
                        port=0,
                        lifespan="on",
                        log_config=None,
                        access_log=False,
                    )
                )

                async def request_stop():
                    for _ in range(1000):
                        if server.started:
                            server.should_exit = True
                            return
                        await asyncio.sleep(0.001)
                    raise RuntimeError("server did not start")

                stopper = asyncio.create_task(request_stop())
                await asyncio.wait_for(server.serve(), timeout=10.0)
                await stopper
                payload = {"closed": closed, "started": server.started}
                print(json.dumps(payload))
                if payload != {"closed": 1, "started": True}:
                    raise SystemExit(9)

            asyncio.run(main())
            """
        )
        environment = os.environ.copy()
        environment.update(_GRAPH_ENVIRONMENT)
        environment["PYTHONPATH"] = os.pathsep.join(
            [
                str(_REPO_ROOT / "src"),
                str(_REPO_ROOT / "services/graph-memory/src"),
            ]
        )
        completed = subprocess.run(
            [sys.executable, "-c", program],
            cwd=_REPO_ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr
        assert json.loads(completed.stdout.splitlines()[-1]) == {
            "closed": 1,
            "started": True,
        }


class TestOperatorLifecycleContract:
    def test_production_docs_name_fail_closed_modes_and_recovery(self):
        deployment = (
            _REPO_ROOT / "docs" / "DEPLOYMENT.md"
        ).read_text(encoding="utf-8")
        lifecycle_start = deployment.index("### ASGI process lifecycle")
        lifecycle_end = deployment.index("\n## WAF route table", lifecycle_start)
        lifecycle = " ".join(
            deployment[lifecycle_start:lifecycle_end].split()
        )
        mesh_start = deployment.index("\n## Project Mesh deployment")

        assert lifecycle_start < lifecycle_end < mesh_start
        for required in (
            "`uvicorn --lifespan off`",
            "refuses every route",
            "MCP, health, and metrics",
            "`lifespan.shutdown.failed`",
            "status zero",
            "may remain listening",
            "`restart: unless-stopped`",
            "restart/recreate",
            "health-aware external supervisor",
        ):
            assert required in lifecycle

        security = (
            _REPO_ROOT / "docs" / "SECURITY.md"
        ).read_text(encoding="utf-8")
        section_start = security.index(
            "### 3.12 Process lifecycle failures are fail-closed, "
            "not self-healing"
        )
        section_end = security.index("\n---", section_start)
        lifecycle_security = " ".join(
            security[section_start:section_end].split()
        )
        assert "known, documented availability residual" in lifecycle_security
        assert "requires explicit deployment acceptance" in lifecycle_security
        assert "pending the explicit human merge decision" not in lifecycle_security
        assert "availability loss is accepted" not in lifecycle_security

    def test_release_notes_name_operator_visible_lifecycle_change(self):
        changelogs = [_REPO_ROOT / "CHANGELOG.md"]
        private_overlay = (
            _REPO_ROOT / "release" / "public-overlay" / "CHANGELOG.md"
        )
        if private_overlay.exists():
            changelogs.append(private_overlay)

        for changelog_path in changelogs:
            changelog = changelog_path.read_text(encoding="utf-8")
            lifecycle_heading = "## [1.4.0] — 2026-08-07"
            section_start = changelog.index(lifecycle_heading)
            section_end = changelog.index("\n## [", section_start + 1)
            current = " ".join(
                changelog[section_start:section_end].split()
            )
            for required in (
                "Process-scoped ASGI lifecycle is now explicit and fail-closed",
                "`lifespan.shutdown.failed`",
                "refuse every request",
                "may remain listening",
                "health-aware supervisor",
            ):
                assert required in current


async def test_core_operational_validation_failure_refuses_before_auth_and_analytics(monkeypatch, tmp_path):
    """Distinct from shared guard tests: the real OP volume blocks serving."""
    from live_mem import server
    from live_mem.core.operational import DATABASE, get_operational_runtime
    from hivemind_storage.sqlite import StoreError
    _prepare_core_session_preflight(monkeypatch)
    monkeypatch.setattr(server, '_reject_weak_bootstrap_key', lambda key: None)
    monkeypatch.setattr(server.settings, 'hivemind_mesh_enabled', 'false')
    monkeypatch.setattr(server.settings, 'analytics_enabled', False)
    monkeypatch.setattr(server.mcp, 'streamable_http_app', _inner_app)
    auth, analytics = AsyncMock(), AsyncMock()
    monkeypatch.setattr(server, '_start_auth_runtime', auth)
    monkeypatch.setattr(server, '_start_analytics', analytics)
    (tmp_path / DATABASE).write_bytes(b'corrupt retained operational database')
    process = _lifespan(server.create_app())
    await asyncio.wait_for(process.startup(), timeout=2)
    assert process.should_exit
    assert any(m['type'] == 'lifespan.startup.failed' for m in process.sent)
    auth.assert_not_awaited()
    analytics.assert_not_awaited()
    with pytest.raises(StoreError, match='^operational_not_started$'):
        get_operational_runtime()
    assert (tmp_path / DATABASE).read_bytes() == b'corrupt retained operational database'


@pytest.mark.parametrize('backend,auth', [('s3','on'), ('s3','off'), ('sqlite','on'), ('sqlite','off')])
async def test_operational_store_is_owned_by_real_core_in_every_mode(monkeypatch, tmp_path, backend, auth):
    from live_mem import server
    from live_mem.core import storage as storage_module, local_mode
    from live_mem.core.operational import get_operational_runtime
    from hivemind_storage.operational import CatalogRecord, PersistenceState
    from tests.test_local_declared import ExactMemoryStorage
    _prepare_core_session_preflight(monkeypatch)
    # OP7: the binding gate runs inside auth startup, once Core's lease is held.
    lease_checks = []
    async def start_auth(**options):
        await options['after_lease'](SimpleNamespace(check=lambda: lease_checks.append('check')))
    cfg = server.settings.model_copy(update=dict(storage_backend=backend,
        hivemind_auth=auth, hivemind_mesh_enabled='false', analytics_enabled=False,
        mcp_server_host='127.0.0.1', mcp_server_port=8002,
        hivemind_local_ingress='loopback-bind' if auth=='off' else '',
        hivemind_local_port='8002' if auth=='off' else ''))
    if backend == 'sqlite':
        directory = tmp_path / 'objects'; directory.mkdir(mode=0o700)
        cfg = cfg.model_copy(update=dict(sqlite_path=str(directory/'core.db'),
            sqlite_deployment_id='00000000-0000-4000-8000-000000001487',
            sqlite_create=True, s3_endpoint_url='', s3_access_key_id='', s3_secret_access_key='',
            s3_sse=None, s3_sse_kms_key_id=None))
        canonical = storage_module.SQLiteStorageService(cfg)
    else:
        # No remote provider call: same canonical S3 seam double used by LOCAL-2.
        canonical = ExactMemoryStorage()
    monkeypatch.setattr(server, 'settings', cfg)
    monkeypatch.setattr(storage_module, 'get_storage', lambda: canonical)
    monkeypatch.setattr(local_mode, '_state', None)
    monkeypatch.setattr(server, '_reject_weak_bootstrap_key', lambda key: None)
    monkeypatch.setattr(server, '_start_auth_runtime', start_auth)
    monkeypatch.setattr(server.mcp, 'streamable_http_app', _inner_app)
    # #804: the actual outer Core lifecycle owns one nonblocking heartbeat.
    # Keep its first probe pending so startup cannot accidentally await it.
    from live_mem.core import service_health
    probe_entered, probe_cancelled = asyncio.Event(), asyncio.Event()
    async def pending_probe():
        probe_entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            probe_cancelled.set()
            raise
    monkeypatch.setattr(service_health, '_collect', pending_probe)
    monkeypatch.setattr(server, '_start_service_health', service_health._heartbeat.start)
    # OP7 (#1493): the real binding gate runs on both object backends here.
    from live_mem.core import operational_backup
    monkeypatch.setattr(operational_backup, 'verify_binding', REAL_VERIFY_BINDING)
    process = _lifespan(server.create_app())
    await asyncio.wait_for(process.startup(), 2)
    assert not process.should_exit
    binding = await operational_backup.read_binding(canonical)
    assert binding is not None and binding.instance_id == get_operational_runtime().status.instance_id
    recorded = await get_operational_runtime().begin('checkpoint', operational_backup.BINDING).wait()
    assert recorded.revision == binding.generation and not recorded.reset
    assert lease_checks  # binding creation and record were fenced
    await asyncio.wait_for(probe_entered.wait(), 1)
    assert service_health._heartbeat._task is not None
    assert service_health.service_health_snapshot()['freshness'] == 'unavailable'
    owner = get_operational_runtime()
    from live_mem.core.core_catalog import get_core_catalog
    catalog = get_core_catalog()
    assert catalog is not None and catalog.runtime is owner
    assert catalog._task is not None and not catalog._task.done()
    try:
        assert owner.store.status.state is PersistenceState.READY
        value = CatalogRecord('space','incarnation','r1','Space','')
        # Hold the worker flight while testing the persistence seam: an absent
        # canonical marker must otherwise remove this synthetic catalog row.
        async with catalog._flight:
            await owner.begin('put_catalog', value, expected=None).wait()
            assert await owner.begin('catalog', 'space').wait() == value
            assert (await catalog.query()).rows[0].freshness == 'unknown'
    finally:
        await process.shutdown()
        if backend == 'sqlite':
            await canonical.close_legacy_io()
    assert not process.shutdown_failed
    assert probe_cancelled.is_set() and service_health._heartbeat._task is None
    assert get_core_catalog() is None and catalog._task is None
    assert owner.status.state is PersistenceState.DEGRADED
