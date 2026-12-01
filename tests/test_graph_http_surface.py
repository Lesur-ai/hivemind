"""The embedded Graph backend exposes no legacy browser surface."""

from unittest.mock import AsyncMock, patch

import httpx
import pytest


@pytest.mark.parametrize("method,path", [
    ("GET", "/graph"),
    ("GET", "/admin/"),
    ("GET", "/static/vendor/marked.min.js"),
    ("POST", "/api/login"),
    ("POST", "/api/logout"),
    ("POST", "/api/tool"),
    ("GET", "/api/memories"),
    ("GET", "/api/graph/example"),
    ("POST", "/api/query"),
    ("POST", "/api/ask"),
])
async def test_retired_browser_routes_never_reach_auth_storage_or_mcp(monkeypatch, method, path):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.auth.middleware import AuthMiddleware

    async def mcp_fallback(scope, receive, send):
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    downstream = AsyncMock(side_effect=mcp_fallback)
    app = AuthMiddleware(downstream)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://graph.test") as client:
        with patch("builtins.open", wraps=open) as opened:
            response = await client.request(method, path, content=b"{}")
        assert response.status_code == 404
        assert response.json() == {"error": "Not found"}
        assert "set-cookie" not in response.headers
        downstream.assert_not_awaited()
        opened.assert_not_called()
