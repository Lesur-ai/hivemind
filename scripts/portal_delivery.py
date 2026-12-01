#!/usr/bin/env python3
"""Verify or serve the installed Python package's compiled Portal assets.

The server uses production StaticFilesMiddleware, no storage/API/session stub.
It never opens an external listener unless the caller explicitly selects one.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path

import live_mem


FILES = frozenset({
    "probe.html", "portal.js", "portal.css", "shell.js", "shell-react.js", "shell-ui.js", "shell-runtime.js", "shell-space.js", "shell.css",
    "InstrumentSans.woff2", "InstrumentSans-Italic.woff2", "THIRD_PARTY_NOTICES.txt",
})


def verify_assets() -> dict:
    root = Path(live_mem.__file__).resolve().parent / "static" / "portal"
    manifest = json.loads((root / "manifest.json").read_text())
    if manifest.get("schema") != 1 or set(manifest.get("files", {})) != FILES:
        raise ValueError("invalid portal hash manifest")
    if {p.name for p in root.iterdir()} != FILES | {"manifest.json"}:
        raise ValueError("portal inventory mismatch")
    for name, expected in manifest["files"].items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"portal integrity mismatch: {name}")
    if manifest.get("copies") != {"react": 1, "react-dom": 1, "@base-ui/react": 1}:
        raise ValueError("portal runtime copy count mismatch")
    for name in ("react", "react-dom", "scheduler", "@base-ui/react", "@floating-ui/dom"):
        if name not in manifest.get("dependencies", {}):
            raise ValueError(f"missing runtime provenance: {name}")
    return manifest


async def verify_routes() -> None:
    from live_mem.auth.middleware import AuthMiddleware, StaticFilesMiddleware

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    static = StaticFilesMiddleware(None)
    middleware = AuthMiddleware(static)
    probe = static._portal_probe_enabled
    routes = [(f"/static/portal/{name}", name) for name in sorted(FILES | {"manifest.json"})]
    routes += [("/admin/portal-probe", "probe.html"), ("/admin/portal-probe/", "probe.html")]
    for route, name in routes:
        messages = []

        async def send(message):
            messages.append(message)

        await middleware({"type": "http", "method": "GET", "path": route, "headers": []}, receive, send)
        enabled = (probe if name in {"probe.html", "portal.js", "portal.css"}
                   else True)
        if messages[0]["status"] != (200 if enabled else 404):
            raise ValueError(f"incorrect portal route gate: {name}")
        if enabled:
            headers = dict(messages[0]["headers"])
            if headers[b"cache-control"] != b"no-cache":
                raise ValueError(f"incorrect fixed-name asset cache policy: {name}")
            if name.endswith(".woff2") and headers[b"content-type"] != b"font/woff2":
                raise ValueError(f"incorrect font MIME: {name}")
    # The HTTP server decodes ASGI path; request spelling must not own the gate.
    from urllib.parse import unquote
    for route in (
        "/static/./portal/probe.html", "/static/%2e/portal/portal.js",
        "/static/.%2Fportal/manifest.json", "/static/.//portal/portal.js",
        "/static/portal//portal.js", "/static/Portal/probe.html",
    ):
        messages = []

        async def send(message):
            messages.append(message)

        await middleware({"type": "http", "method": "GET", "path": unquote(route),
                          "raw_path": route.encode(), "headers": []}, receive, send)
        if messages[0]["status"] != 404:
            raise ValueError(f"noncanonical portal alias escaped its gate: {route}")
    # The React shell is served at root; the retired legacy shell stays absent.
    for route, status in (("/", 200), ("/admin", 301), ("/admin/", 301),
                          ("/static/admin-react.html", 200), ("/static/admin.html", 404)):
        messages = []

        async def send(message):
            messages.append(message)

        await middleware({"type": "http", "method": "GET", "path": route, "headers": []}, receive, send)
        if messages[0]["status"] != status:
            raise ValueError(f"incorrect admin entry gate: {route}")
        if route == "/" and b"/static/portal/shell.js" not in messages[-1]["body"]:
            raise ValueError("incorrect Portal root document")
        if route.startswith("/admin") and dict(messages[0]["headers"]).get(b"location") != b"/":
            raise ValueError("incorrect legacy Portal redirect")
    print(f"Portal installed-package verification passed (probe enabled: {probe})")


async def missing(scope, receive, send):
    await send({"type": "http.response.start", "status": 404, "headers": []})
    await send({"type": "http.response.body", "body": b"Not found"})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("verify", "serve"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    verify_assets()
    if args.command == "verify":
        asyncio.run(verify_routes())
    else:
        import uvicorn
        from live_mem.auth.middleware import AuthMiddleware, StaticFilesMiddleware
        from live_mem.auth.browser import BrowserRouter
        # Match production dispatch for the shell's native-session probes. With
        # no runtime configured, the real router returns its explicit refusal.
        app = AuthMiddleware(BrowserRouter(StaticFilesMiddleware(missing)))
        uvicorn.run(app, host=args.host, port=args.port, lifespan="off")


if __name__ == "__main__":
    main()
