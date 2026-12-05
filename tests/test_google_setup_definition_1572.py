"""#1572: the guided Google setup generates exactly what the server installs.

The browser module is run under Node; its import and guidance helpers are checked.
No secret value may appear in any refusal text.
"""
import json
import subprocess
from pathlib import Path

import pytest

from hivemind_identity.directory_config import parse_standalone_oidc_connection
from hivemind_identity.directory_values import SecretReference

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests" / "js" / "google_setup_definition_1572.mjs"
INSTALL_SCRIPT = ROOT / "tests" / "js" / "google_setup_install_1572.mjs"


@pytest.fixture(scope="module")
def generated():
    done = subprocess.run(["node", str(SCRIPT)], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_import_rejections_are_specific_and_never_echo_the_file(generated):
    parsed = generated["parsed"]
    assert parsed["web"]["ok"] is True and parsed["web"]["clientId"].endswith(".apps.googleusercontent.com")
    expected = {"desktop": "desktop", "serviceAccount": "service_account", "hivemind": "hivemind_definition",
                "noSecret": "client_secret", "foreignId": "client_id", "notJson": "invalid", "huge": "too_large"}
    for name, reason in expected.items():
        assert parsed[name]["ok"] is False and parsed[name]["reason"] == reason, name
        text = json.dumps(parsed[name])
        assert "GOCSPX" not in text and "PRIVATE KEY" not in text and "evil.example" not in text, name


def test_workspace_domain_and_callback_and_failure_guidance(generated):
    domains = {value: result for value, result in generated["domains"]}
    assert domains["Example.ORG"] == {"ok": True, "domain": "example.org"} and domains[" example.org "]["ok"]
    for refused in ("gmail.com", "googlemail.com", "a@b.org", "example", "", "x.org/path", "bücher.example"):
        assert domains[refused]["ok"] is False, refused
    assert generated["registered"] == [True, False]
    failures = {status: result for status, result in generated["failures"]}
    # Only a definitive refusal releases the prepared request; an unknown outcome keeps it for exact retry.
    for status in (0, 500, 503):
        assert failures[status]["retain"] is True, status
    for status in (400, 401, 403, 404):
        assert failures[status]["retain"] is False, status
    assert "docs/AUTH17_OIDC_INSTALL.md" in failures[503]["message"]


def test_server_connection_types_accept_the_generated_connection():
    request = {"storeId": "00000000-0000-4000-8000-000000000050", "domain": "example.org",
               "actor": {"kind": "user", "user_id": "00000000-0000-4000-8000-000000000002"},
               "origin": "https://memory.example", "clientId": "123456789-abc.apps.googleusercontent.com"}
    done = subprocess.run(["node", str(INSTALL_SCRIPT)], input=json.dumps(request), capture_output=True,
                          text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    table = json.loads(done.stdout)["connection"]
    # The connections file holds the same table without these record fields (#1760).
    connection_id = table.pop("oidc_connection_id")
    for name in ("status", "provenance", "trust_domain_id"):
        del table[name]
    secret = SecretReference(**table["client"].pop("authentication_secret"))
    symmetric = table["client"].pop("id_token_symmetric_secret")
    parsed = parse_standalone_oidc_connection(connection_id, table, secret, symmetric)
    assert parsed.client.scopes == ("openid", "email", "profile")
    assert (parsed.claims.display_name.source, parsed.claims.display_name.pointer) == ("id_token", "/name")
