"""Configuration values only: no transport, credentials or authority activation."""

from uuid import UUID
import pytest

from hivemind_identity import parse_identity_set, IdentityValidationError


def uid(n):
    return str(UUID(int=(4 << 76) | (2 << 62) | n))


USER, AGENT, DOMAIN, OIDC, SCIM, JIT = map(uid, range(1, 7))
UTC = "2026-10-09T00:00:00.000000Z"


def common():
    return {"display_name": "directory", "status": "active", "revision": 0,
            "created_at_utc": UTC, "updated_at_utc": UTC,
            "provenance": {"origin": "operator_configured",
                           "created_by": {"kind": "user", "user_id": USER},
                           "updated_by": {"kind": "bootstrap", "capability_id": uid(8)},
                           "creation_operation_id": uid(9), "last_operation_id": uid(9),
                           "purpose": "explicit operator configuration"}}


def fixture(jit=False):
    selector = {"source": "id_token", "pointer": "/email"}
    domain = dict(common(), trust_domain_id=DOMAIN,
                  email_policy={"version": 1, "provider_guarantee": None},
                  oidc_allowlist=[{"oidc_connection_id": OIDC, "issuer": "https://id.example/realm"}],
                  lifecycle_source={"kind": "scim", "scim_connection_id": SCIM})
    oidc = dict(common(), oidc_connection_id=OIDC, trust_domain_id=DOMAIN,
                issuer="https://id.example/realm",
                configured_token_issuers=[{"value": "https://id.example/realm",
                                          "conformance": "discovery_exact", "evidence": None}],
                endpoint_source={"kind": "discovery", "discovery_url": "https://id.example/realm/.well-known/openid-configuration"},
                network_policy={"allowed_origins": ["https://id.example:443"],
                                "allowed_private_networks": [], "redirect_limit": 0,
                                "timeout_seconds": 10, "max_response_bytes": 1048576},
                client={"client_id": "hivemind-rp", "redirect_uri": "https://memory.example/callback",
                        "token_endpoint_auth_method": "none", "authentication_secret": None,
                        "client_assertion_alg": None, "client_assertion_kid": None,
                        "id_token_symmetric_secret": None, "scopes": ["openid", "email"],
                        "response_type": "code", "pkce_method": "S256",
                        "id_token_signing_algorithms": ["RS256"]},
                claims={"email": selector, "display_name": None,
                        "email_attestation": {"kind": "verified_claim", "selector": {"source": "id_token", "pointer": "/email_verified"}, "encoding": "boolean_true"},
                        "required_claims": []})
    scim = dict(common(), scim_connection_id=SCIM, integration_agent_id=AGENT,
                governed_trust_domain_ids=[DOMAIN],
                user_policy={"email_source": "emails_primary_else_single", "email_source_evidence": None,
                             "missing_active_on_create": "pending", "delete_policy": "tombstone", "oidc_profile_updates": "forbidden"},
                group_policy={"management": "directory_users", "group_admission": "provisioned_groups",
                              "membership": "flat_user_resources_only", "existing_group_adoption": "forbidden",
                              "local_agent_rows": "preserve", "delete_policy": "tombstone_disable_all_group_grants"})
    if jit:
        domain["lifecycle_source"] = {"kind": "jit", "policy": {
            "jit_policy_id": JIT, "revision": 0, "status": "active",
            "admission_mode": "verified_email_domains", "admitted_email_domains": ["xn--bcher-kva.example"],
            "provider_population_evidence": None, "not_before_utc": UTC,
            "not_after_utc": "2027-10-09T00:00:00.000000Z",
            "initial_user_status": "active", "default_resource_authority": "none"}}
    return {"trust_domains": [domain], "oidc_connections": [oidc], "scim_connections": [] if jit else [scim]}


def google(raw):
    """Google's documented definition: the HTTPS issuer plus its bare variant."""
    connection = raw["oidc_connections"][0]
    connection["issuer"] = "https://accounts.google.com"
    connection["configured_token_issuers"] = [
        {"value": "https://accounts.google.com", "conformance": "discovery_exact", "evidence": None},
        {"value": "accounts.google.com", "conformance": "documented_provider_variant", "evidence": "Google OIDC documented exact token issuer variant"},
    ]
    connection["endpoint_source"] = {"kind": "static", "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
                                     "token_endpoint": "https://oauth2.googleapis.com/token",
                                     "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs",
                                     "userinfo_endpoint": "https://openidconnect.googleapis.com/v1/userinfo"}
    connection["network_policy"]["allowed_origins"] = ["https://accounts.google.com:443", "https://oauth2.googleapis.com:443",
                                                       "https://www.googleapis.com:443", "https://openidconnect.googleapis.com:443"]
    connection["claims"]["required_claims"] = [{"selector": {"source": "id_token", "pointer": "/hd"}, "permitted_values": ["example.org"]}]
    raw["trust_domains"][0]["oidc_allowlist"] = [{"oidc_connection_id": OIDC, "issuer": r["value"]} for r in connection["configured_token_issuers"]]
    return raw


@pytest.mark.parametrize("host", [
    "[::ffff:a9fe:a9fe]", "[::ffff:169.254.169.254]", "[::a9fe:a9fe]",
    "[::169.254.169.254]", "[fe80::1%eth0]", "[fe80::1%25eth0]",
    "169.254.169.254", "127.0.0.1", "[::1]", "0.0.0.0", "[::]",
    "224.0.0.1", "255.255.255.255", "100.64.0.1", "192.0.0.9",
    "192.0.2.1", "192.88.99.1", "198.18.0.1", "198.51.100.1",
    "203.0.113.1", "[ff02::1]", "[2001::1]", "[2001:db8::1]",
    "[2002::1]", "[3fff::1]", "[4000::1]",
])
def test_special_literal_origins_are_rejected_on_every_interpreter(host):
    from hivemind_identity.directory_values import NetworkFetchPolicy
    with pytest.raises(IdentityValidationError):
        NetworkFetchPolicy(("https://" + host + ":443",), (), 0, 10, 1024)


@pytest.mark.parametrize("host", ["[::ffff:a9fe:a9fe]", "[::ffff:169.254.169.254]", "[::a9fe:a9fe]"])
def test_mapped_and_compatible_url_hosts_never_reach_version_dependent_formatting(host):
    from hivemind_identity._directory_validation import https, endpoint_origin
    for parse in (https, endpoint_origin):
        with pytest.raises(IdentityValidationError, match="^directory_url_literal$"):
            parse("https://" + host + ":443/x")


@pytest.mark.parametrize("origin", ["https://8.8.8.8:443", "https://[2606:4700:4700::1111]:443"])
def test_admissible_native_literals_have_stable_canonical_origins(origin):
    from hivemind_identity.directory_values import NetworkFetchPolicy
    from hivemind_identity._directory_validation import endpoint_origin
    assert NetworkFetchPolicy((origin,), (), 0, 10, 1024).allowed_origins == (origin,)
    assert endpoint_origin(origin + "/discovery") == origin


@pytest.mark.parametrize("query", [
    "client_secret=synthetic-secret", "CLIENT_SECRET=synthetic-secret",
    "%63lient_secret=synthetic-secret", "password=synthetic-secret",
    "access_token=synthetic-secret", "id_token=synthetic-secret",
])
def test_sensitive_url_queries_keep_fixed_redacted_diagnostic(query):
    from hivemind_identity._directory_validation import https
    with pytest.raises(IdentityValidationError) as error:
        https("https://id.example/x?" + query)
    assert str(error.value) == "directory_url_secret_query"


@pytest.mark.parametrize("query", ["a=1;client_secret=synthetic-secret", "a=1%3Bclient_secret=synthetic-secret"])
def test_ambiguous_semicolon_url_queries_are_rejected(query):
    from hivemind_identity._directory_validation import https
    with pytest.raises(IdentityValidationError) as error:
        https("https://id.example/x?" + query)
    assert str(error.value) == "directory_url_query"


def test_url_domain_diagnostic_survives_parser_exception_boundary():
    from hivemind_identity._directory_validation import https
    with pytest.raises(IdentityValidationError, match="^directory_domain$"):
        https("https://bad_host.example/x")


@pytest.mark.parametrize("host", ["id.example", "123.example", "0x7f.example", "id123", "0xg"])
def test_dns_labels_with_nonnumeric_suffix_remain_representable(host):
    from hivemind_identity.directory_values import NetworkFetchPolicy
    assert NetworkFetchPolicy(("https://"+host+":443",), (), 0, 10, 1024)
