#!/usr/bin/env python3
"""Real-network probe of the HIVEMIND_AUTH=off ingress (LOCAL-1, #755).

Stdlib only, so it runs on the host, inside a throwaway container or in a
separate network namespace. Two modes:

  local_ingress_probe.py matrix --connect 127.0.0.1:8080 --local-port 8080
      Sends crafted HTTP/1.1 requests (Host, Origin, Sec-Fetch-Site,
      credentials, forwarded headers, content types, methods) to an address
      that IS supposed to reach the ingress and checks each status/error.

  local_ingress_probe.py unreachable --connect 192.168.1.20:8080 [--connect ...]
      Asserts that each address can NOT complete an HTTP exchange (connection
      refused, reset or timeout). Used from a distinct network client.

Exit status 0 only when every expectation holds; results are printed as JSON.

"Admitted" cases expect the request to reach the wired MCP transport: a response
below 500 whose body is a JSON-RPC 2.0 envelope (``{"jsonrpc": "2.0", ...}``), which
only the MCP transport emits. Since LOCAL-2 a JSON-only POST reaches the MCP SDK,
which answers with a JSON-RPC error itself; the LOCAL-1 catch-all
``503 local_mode_unavailable`` no longer exists. Ingress refusals (``local_*``) and
generic proxy, authentication or routing answers (401, 403, 404, redirects) carry no
JSON-RPC envelope and therefore never count as admission.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys


def _split(address: str) -> tuple[str, int]:
    host, _, port = address.rpartition(":")
    return host.strip("[]"), int(port)


def _exchange(address: str, request: bytes, timeout: float) -> tuple[int, dict]:
    host, port = _split(address)
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect((host, port))
        sock.sendall(request)
        data = b""
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
            head, sep, body = data.partition(b"\r\n\r\n")
            if sep and b"content-length:" in head.lower():
                length = int(head.lower().split(b"content-length:")[1].split(b"\r\n")[0])
                if len(body) >= length:
                    break
    head, _, body = data.partition(b"\r\n\r\n")
    status = int(head.split(b" ", 2)[1])
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        payload = {"raw": body[:120].decode("latin-1")}
    return status, payload


def _request(method, path, host, headers=(), body=b""):
    lines = [f"{method} {path} HTTP/1.1"]
    if host is not None:
        lines.append(f"Host: {host}")
    lines += list(headers)
    if body or method in {"POST"}:
        lines.append(f"Content-Length: {len(body)}")
    lines.append("Connection: close")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body


ADMITTED = "admitted"  # sentinel: a JSON-RPC envelope from the MCP transport, status < 500
# sentinel: refused by whichever layer answers first (the WAF may refuse before the
# ingress); never a 2xx, a redirect or a server error. #2914 process tests pin the ingress code.
REFUSED = "refused"


def matrix_cases(port: int):
    good = f"localhost:{port}"
    json_body = (["Content-Type: application/json"], b"{}")
    archive = "/api/backups/archive?backup_id=probe-absent/full-" + "0" * 32
    return [
        ("health admitted", _request("GET", "/health", good), 200, None),
        ("mcp admitted", _request("POST", "/mcp", good, *json_body), None, ADMITTED),
        ("ipv4 literal host admitted", _request("POST", "/mcp", f"127.0.0.1:{port}",
                                                *json_body), None, ADMITTED),
        ("oauth discovery absent", _request("GET", "/.well-known/oauth-protected-resource",
                                            good), 404, "not_found"),
        ("hostile host / DNS rebinding", _request("GET", "/mcp", f"evil.example:{port}"),
         421, "local_host_rejected"),
        ("other port", _request("GET", "/mcp", f"localhost:{port + 1}"), 421,
         "local_host_rejected"),
        ("ipv6 host not qualified", _request("GET", "/mcp", f"[::1]:{port}"), 421,
         "local_host_rejected"),
        ("ipv4-mapped host", _request("GET", "/mcp", f"[::ffff:127.0.0.1]:{port}"), 421,
         "local_host_rejected"),
        ("spoofed XFF with hostile host",
         _request("GET", "/mcp", f"evil.example:{port}",
                  ["X-Forwarded-For: 127.0.0.1", "X-Real-IP: 127.0.0.1",
                   "Forwarded: for=127.0.0.1"]), 421, "local_host_rejected"),
        ("chained XFF is not an authority",
         _request("POST", "/mcp", good, ["X-Forwarded-For: 127.0.0.1, 10.0.0.9",
                                         "Content-Type: application/json"], b"{}"),
         None, ADMITTED),
        ("absolute-form target", _request("GET", f"http://evil.example:{port}/mcp", good),
         421, "local_host_rejected"),
        ("origin null", _request("POST", "/mcp", good, ["Origin: null",
                                                        "Content-Type: application/json"],
                                 b"{}"), 403, "local_origin_rejected"),
        ("foreign origin", _request("POST", "/mcp", good,
                                    ["Origin: http://evil.example",
                                     "Content-Type: application/json"], b"{}"),
         403, "local_origin_rejected"),
        ("cross-site fetch", _request("GET", "/mcp", good, ["Sec-Fetch-Site: cross-site"]),
         403, "local_origin_rejected"),
        ("form post", _request("POST", "/api/tool", good,
                               ["Content-Type: application/x-www-form-urlencoded"], b"a=1"),
         415, "local_content_type_rejected"),
        ("text/plain post", _request("POST", "/mcp", good, ["Content-Type: text/plain"],
                                     b"{}"), 415, "local_content_type_rejected"),
        ("bearer credential", _request("GET", "/health", good,
                                       ["Authorization: Bearer probe"]),
         400, "local_mode_rejects_credentials"),
        ("query credential", _request("GET", "/health?token=probe", good), 400,
         "local_mode_rejects_credentials"),
        ("method PUT", _request("PUT", "/mcp", good, *json_body), 405,
         "local_method_rejected"),
        # #2914: complete-archive download/import route. Ingress refusals come
        # first; an admitted request reaches the tool funnel, which answers 409
        # for an absent space (never an ingress code).
        ("archive route admitted", _request("GET", archive, good), 409, None),
        ("archive hostile host", _request("GET", archive, f"evil.example:{port}"), 421,
         "local_host_rejected"),
        ("archive foreign origin", _request("POST", archive, good,
                                            ["Origin: http://evil.example", "X-Hivemind-Archive: 1",
                                             "Content-Type: application/gzip"], b"\x1f\x8b"),
         403, "local_origin_rejected"),
        ("archive cross-site fetch", _request("GET", archive, good, ["Sec-Fetch-Site: cross-site"]),
         403, "local_origin_rejected"),
        ("archive bearer credential", _request("GET", archive, good, ["Authorization: Bearer probe"]),
         400, "local_mode_rejects_credentials"),
        ("archive query credential", _request("GET", archive + "&token=probe", good), 400,
         "local_mode_rejects_credentials"),
        ("archive multipart import", _request("POST", archive, good,
                                              ["X-Hivemind-Archive: 1",
                                               "Content-Type: multipart/form-data; boundary=x"], b"--x--"),
         415, "local_content_type_rejected"),
        ("archive binary body elsewhere", _request("POST", "/api/tool", good,
                                                   ["Content-Type: application/gzip"], b"\x1f\x8b"),
         None, REFUSED),
        ("archive method DELETE", _request("DELETE", archive, good), None, REFUSED),
    ]


def run_matrix(address: str, port: int, timeout: float) -> list[dict]:
    results = []
    for name, request, status, error in matrix_cases(port):
        try:
            got, payload = _exchange(address, request, timeout)
            if error == ADMITTED:
                ok = got < 500 and payload.get("jsonrpc") == "2.0"
            elif error == REFUSED:
                ok = 400 <= got < 500 and payload.get("jsonrpc") is None
            else:
                ok = got == status and (error is None or payload.get("error") == error)
            results.append({"case": name, "ok": ok, "status": got,
                            "error": payload.get("error"), "expected": [status, error]})
        except (OSError, ValueError, IndexError) as exc:
            results.append({"case": name, "ok": False, "exception": repr(exc)})
    return results


def run_unreachable(addresses: list[str], port: int, timeout: float) -> list[dict]:
    results = []
    for address in addresses:
        request = _request("GET", "/health", f"localhost:{port}")
        try:
            status, _ = _exchange(address, request, timeout)
            results.append({"case": f"unreachable {address}", "ok": False, "status": status})
        except (OSError, ValueError, IndexError) as exc:
            results.append({"case": f"unreachable {address}", "ok": True,
                            "outcome": type(exc).__name__})
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=("matrix", "unreachable"))
    parser.add_argument("--connect", action="append", required=True)
    parser.add_argument("--local-port", type=int, default=8080)
    parser.add_argument("--timeout", type=float, default=5.0)
    args = parser.parse_args(argv)
    if args.mode == "matrix":
        results = []
        for address in args.connect:
            results += run_matrix(address, args.local_port, args.timeout)
    else:
        results = run_unreachable(args.connect, args.local_port, args.timeout)
    print(json.dumps(results, indent=1))
    return 0 if results and all(item["ok"] for item in results) else 1


if __name__ == "__main__":
    sys.exit(main())
