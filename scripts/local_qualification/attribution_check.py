#!/usr/bin/env python3
"""Attribution and capability checks of a running HIVEMIND_AUTH=off deployment (#758).

Stdlib only. Drives the real `/api/tool` gate (the same gate as `/mcp`) with the
declaration header `X-Hivemind-Agent` and prints one JSON object per check:

  attribution_check.py --base http://localhost:8080 --space qual-attribution-1

Exit status is 0 only when every expectation holds. The script creates the named
space and writes two short notes; run it on a disposable deployment. It proves the
deployed behavior of LOCAL-2 (contract §4, §5); the in-process equivalents are
`tests/test_local_declared.py`. Real Claude Code / Codex journeys are separate.
"""

from __future__ import annotations

import argparse
import http.client
import json
import sys
import time
import urllib.parse

HEADER = "X-Hivemind-Agent"


def call(base: str, tool: str, arguments: dict | None = None, declarations=(),
         origin: str | None = None) -> tuple[int, dict]:
    """POST one tool call; `declarations` may repeat the header (a duplicate must refuse)."""
    url = urllib.parse.urlsplit(base)
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=15)
    body = json.dumps({"tool": tool, "arguments": arguments or {}}).encode()
    conn.putrequest("POST", "/api/tool")
    conn.putheader("Content-Type", "application/json")
    conn.putheader("Content-Length", str(len(body)))
    for value in declarations:
        conn.putheader(HEADER, value)
    if origin:
        conn.putheader("Origin", origin)
    conn.endheaders(body)
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    try:
        return response.status, json.loads(raw or b"{}")
    except ValueError:
        return response.status, {"raw": raw[:200].decode("latin-1")}


def run(base: str, space: str) -> list[dict]:
    results: list[dict] = []

    def check(name: str, ok: bool, **detail) -> None:
        results.append({"check": name, "ok": bool(ok), **detail})

    def whoami(*declarations):
        return call(base, "system_whoami", declarations=declarations)

    _, alpha1 = whoami("qual-alpha")
    _, alpha2 = whoami("qual-alpha")
    _, upper = whoami("QUAL-ALPHA")
    _, beta = whoami("qual-beta")
    _, underscore = whoami("qual_alpha")
    _, anonymous = whoami()
    ids = {k: v.get("local_actor_id") for k, v in (
        ("alpha", alpha1), ("alpha-again", alpha2), ("alpha-upper", upper),
        ("beta", beta), ("alpha-underscore", underscore), ("none", anonymous))}

    check("same header = same actor (restart-stable name-based id)",
          ids["alpha"] and ids["alpha"] == ids["alpha-again"] == ids["alpha-upper"], ids=ids)
    check("two headers = two distinct actors",
          len({ids["alpha"], ids["beta"], ids["alpha-underscore"]}) == 3, ids=ids)
    check("header absent = shared actor `local`",
          anonymous.get("declared_agent") == "local" and ids["none"] not in
          {ids["alpha"], ids["beta"]}, declared=anonymous.get("declared_agent"))
    check("caller is unauthenticated common scope",
          all(r.get("authenticated") is False and r.get("scope") == "local-common"
              and r.get("caller_kind") == "local_declared"
              for r in (alpha1, beta, anonymous)))

    for label, declarations in (("empty", ("",)), ("space inside", ("bad name",)),
                                ("65 chars", ("a" * 65,)),
                                ("duplicate header", ("qual-alpha", "qual-beta"))):
        status, payload = whoami(*declarations)
        check(f"invalid declaration refused ({label})",
              status == 400 and payload.get("error") == "invalid_local_agent_declaration",
              status=status, error=payload.get("error"))

    # A declaration equal to a privileged-sounding name grants nothing (§4.2).
    for name in ("admin", "operator"):
        status, payload = call(base, "admin_list_tokens", declarations=(name,))
        check(f"declaration `{name}` gains no IAM authority",
              payload.get("code") == "not_applicable_in_local_mode",
              status=status, code=payload.get("code"))
    status, payload = call(base, "token_create", {"agent": "x", "permissions": "admin"},
                           declarations=("qual-alpha",))
    check("credential tools refused for every declaration",
          payload.get("code") == "not_applicable_in_local_mode", status=status,
          code=payload.get("code"))

    status, created = call(base, "space_create", {"space_id": space,
                                                    "description": "LOCAL-4 attribution check"},
                           declarations=("qual-alpha",))
    check("space created without invitation or credential",
          created.get("status") == "created", status=status,
          result=created.get("status"), code=created.get("code"))
    for who in ("qual-alpha", "qual-beta"):
        call(base, "short_note", {"space_id": space, "category": "observation",
                                  "content": f"note by {who}"}, declarations=(who,))
    _, notes = call(base, "short_read", {"space_id": space}, declarations=("qual-beta",))
    by_declared = {n["declared_agent"]: n for n in notes.get("notes", [])
                   if n.get("declared_agent") in ("qual-alpha", "qual-beta")}
    check("notes keep separate closed provenance per declaration",
          set(by_declared) == {"qual-alpha", "qual-beta"}
          and by_declared["qual-alpha"]["local_actor_id"] == ids["alpha"]
          and by_declared["qual-beta"]["local_actor_id"] == ids["beta"]
          and all(n["authorship_kind"] == "local_declared" and n["auth_mode"] == "off"
                  and "agent_id" not in n for n in by_declared.values()),
          declared=sorted(by_declared))

    # Rejected browser-style requests never create content (§3.3).
    status, payload = call(base, "space_create", {"space_id": f"{space}-evil",
                                                    "description": "must not exist"},
                           origin="http://evil.example")
    _, listing = call(base, "space_list")
    check("hostile Origin refused and creates nothing",
          status == 403 and f"{space}-evil" not in json.dumps(listing), status=status)
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True, help="e.g. http://localhost:8080")
    # A fresh space per run: "created" is then the only acceptable creation outcome.
    parser.add_argument("--space", default=f"qual-attribution-{int(time.time())}")
    args = parser.parse_args(argv)
    results = run(args.base, args.space)
    print(json.dumps(results, indent=1))
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
