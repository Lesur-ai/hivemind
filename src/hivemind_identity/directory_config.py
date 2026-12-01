"""Exact-field parsing of one store-mode OIDC connection table; no reader or state."""

from dataclasses import fields

from ._directory_validation import deny, tree_budget
from . import directory_values as v


def _record(model, raw, conversions=None):
    """Same exact-field construction as #729; explicit nested conversions below."""
    if type(raw) is not dict or set(raw) != {f.name for f in fields(model)}:
        deny("fields")
    converted = dict(raw)
    for key, convert in (conversions or {}).items():
        converted[key] = convert(raw[key])
    return model(**converted)


def _list(raw, convert):
    if type(raw) is not list:
        deny("list")
    return tuple(convert(item) for item in raw)


def _nullable(raw, convert):
    return None if raw is None else convert(raw)


def _kind(raw):
    if type(raw) is not dict or type(raw.get("kind")) is not str:
        deny("variant")
    return raw["kind"]


def _endpoints(raw):
    kind = _kind(raw)
    if kind not in ("discovery", "static"):
        deny("endpoint_kind")
    return _record(v.DiscoveryEndpoints if kind == "discovery" else v.StaticEndpoints, raw)


def _selector(raw):
    return _record(v.ClaimSelector, raw)


def _attestation(raw):
    kind = _kind(raw)
    if kind == "verified_claim":
        return _record(v.VerifiedEmailAttestation, raw, {"selector": _selector})
    if kind == "documented_provider_guarantee":
        return _record(v.DocumentedEmailAttestation, raw)
    deny("attestation_kind")


def _restriction(raw):
    return _record(v.ClaimRestriction, raw, {"selector": _selector,
                   "permitted_values": lambda x: _list(x, lambda s: s)})


def _claims(raw):
    return _record(v.OidcClaimPolicy, raw, {"email": _selector,
                   "display_name": lambda x: _nullable(x, _selector),
                   "email_attestation": _attestation,
                   "required_claims": lambda x: _list(x, _restriction)})


def _network(raw):
    return _record(v.NetworkFetchPolicy, raw, {"allowed_origins": lambda x: _list(x, lambda s: s),
                   "allowed_private_networks": lambda x: _list(x, lambda s: s)})


def _optional(raw, *names):
    """TOML has no null: a documented optional key may be absent, never unknown."""
    if type(raw) is not dict:
        deny("fields")
    return {name: None for name in names} | raw


def parse_standalone_oidc_connection(connection_id, raw, authentication_secret, id_token_symmetric_secret):
    """#1760 store-mode connection from one configuration-file table.

    Same exact-field conversions as v3 for network, endpoints, issuers, client
    and claims. The caller supplies the typed secret references; the record has
    no provenance and no trust domain, and is active by construction.
    """
    tree_budget(raw)
    data = _optional(raw)
    if {"oidc_connection_id", "status", "provenance", "trust_domain_id"} & set(data):
        deny("fields")
    data = dict(data, oidc_connection_id=connection_id, status="active", provenance=None, trust_domain_id=None)
    if type(data.get("configured_token_issuers")) is list:
        data["configured_token_issuers"] = [_optional(r, "evidence") for r in data["configured_token_issuers"]]
    endpoints = data.get("endpoint_source")
    if type(endpoints) is dict and endpoints.get("kind") == "static":
        data["endpoint_source"] = _optional(endpoints, "userinfo_endpoint")
    if type(data.get("claims")) is dict:
        data["claims"] = _optional(data["claims"], "display_name")
    client = _optional(data.get("client"), "client_assertion_alg", "client_assertion_kid")
    if {"authentication_secret", "id_token_symmetric_secret"} & set(client):
        deny("fields")
    data["client"] = dict(client, authentication_secret=authentication_secret,
                          id_token_symmetric_secret=id_token_symmetric_secret)
    client = lambda x: _record(v.OidcRelyingPartyClient, x, {
        "scopes": lambda s: _list(s, lambda i: i), "id_token_signing_algorithms": lambda s: _list(s, lambda i: i)})
    return _record(v.OidcConnectionConfiguration, data, {
        "configured_token_issuers": lambda x: _list(x, lambda r: _record(v.TokenIssuerRule, r)),
        "endpoint_source": _endpoints, "network_policy": _network, "client": client, "claims": _claims})
