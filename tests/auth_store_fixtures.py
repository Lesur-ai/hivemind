"""Shared private-store fixture for OIDC and local authority tests."""
import json
from contextlib import contextmanager
from uuid import UUID

import pytest


@pytest.fixture
def exchange():
    from dataclasses import asdict
    from hashlib import sha256
    from joserfc import jwt, jwk
    from hivemind_identity.directory_values import (BootstrapOperatorReference, ClaimSelector, ConfigurationProvenance,
        DiscoveryEndpoints, NetworkFetchPolicy, OidcClaimPolicy, OidcConnectionConfiguration,
        OidcRelyingPartyClient, TokenIssuerRule, UserOperatorReference, VerifiedEmailAttestation)
    from live_mem.core.auth_oidc_secrets import encoded
    uid = lambda n: str(UUID(int=(4 << 76) | (2 << 62) | n))
    stamp = '2026-10-09T00:00:00.000000Z'
    issuer = 'https://id.example/realm'
    provenance = ConfigurationProvenance('operator_configured', UserOperatorReference('user', uid(1)),
        BootstrapOperatorReference('bootstrap', uid(8)), uid(9), uid(9), 'explicit operator configuration')
    client = OidcRelyingPartyClient('hivemind-rp', 'https://memory.example/callback', 'none', None, None, None,
        None, ('openid', 'email'), 'code', 'S256', ('RS256',))
    policy = OidcClaimPolicy(ClaimSelector('id_token', '/email'), None,
        VerifiedEmailAttestation('verified_claim', ClaimSelector('id_token', '/email_verified'), 'boolean_true'), ())
    connection = OidcConnectionConfiguration('directory', 'active', 0, stamp, stamp, provenance, uid(4), uid(3), issuer,
        (TokenIssuerRule(issuer, 'discovery_exact', None),), DiscoveryEndpoints('discovery', issuer + '/.well-known/openid-configuration'),
        NetworkFetchPolicy(('https://id.example:443',), (), 0, 10, 1048576), client, policy)
    key = jwk.RSAKey.generate_key(2048, parameters={'kid': 'key1'})
    claims = dict(iss=issuer, sub='exact_subject', aud=client.client_id, exp=2000, iat=1000,
                  nonce='private_nonce', email='user@example.org', email_verified=True)
    token = jwt.encode({'alg': 'RS256', 'kid': 'key1'}, claims, key)
    proof = dict(connection_sha256=sha256(encoded(asdict(connection))).hexdigest(), id_token=token, access_token=None,
                 jwks={'keys': [key.as_dict(private=False)]}, userinfo=None, nonce='private_nonce', at=1100)
    return connection, key, claims, proof


@contextmanager
def private_oidc_store(tmp_path):
    """Open one private OIDC store under tmp_path; the fixture below wraps it."""
    from live_mem.core.auth_oidc_secrets import PrivateOidcStore
    uid = lambda n: str(UUID(int=(4 << 76) | (2 << 62) | n))
    directory = tmp_path / 'store'
    directory.mkdir(mode=0o700)
    key = tmp_path / 'key'
    key.write_bytes(b'k' * 32)
    key.chmod(0o600)
    lock = directory / 'owner.lock'
    lock.write_bytes(b'')
    lock.chmod(0o600)
    config = dict(version=1, deployment_id=uid(800), store_id=uid(801), directory=str(directory),
                  directory_device=directory.stat().st_dev, directory_inode=directory.stat().st_ino, key_file=str(key))
    path = tmp_path / 'install.json'
    path.write_text(json.dumps(config))
    path.chmod(0o600)
    store = PrivateOidcStore(path, uid(800))
    try:
        yield store, path
    finally:
        store.close()


@pytest.fixture
def secret_store(tmp_path):
    with private_oidc_store(tmp_path) as value:
        yield value
