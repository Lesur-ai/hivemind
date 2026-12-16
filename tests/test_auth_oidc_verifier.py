"""Maintained JWT/OIDC crypto and real Authlib exchange; deterministic HTTP peer."""
from copy import deepcopy
from dataclasses import asdict
import hashlib
import json

import httpx2
import pytest
from joserfc import jwt,jwk

from tests.auth_store_fixtures import exchange, secret_store


def test_signature_claims_and_recorded_connection_are_verified(exchange):
    from live_mem.core.auth_oidc_verifier import verified
    connection,key,claims,proof=exchange
    result=verified(connection,proof)
    assert result==dict(issuer=connection.issuer,subject='exact_subject',email='user@example.org',display_name=None,email_verified=True)


@pytest.mark.parametrize('attestation', ['documented', 'documented-absent', 'documented-userinfo', 'other-source', 'other-object'])
def test_email_verified_requires_attestation_for_selected_email(exchange, attestation):
    from dataclasses import replace
    from hivemind_identity.directory_values import DocumentedEmailAttestation, ClaimSelector
    from live_mem.core.auth_oidc_secrets import encoded
    from live_mem.core.auth_oidc_verifier import verified
    connection, key, claims, proof = exchange
    if attestation.startswith('documented'):
        # #3728 (owner decision 2026-12-15, "Oui, on fait ça" / "ok on part là dessus"): the operator's declared
        # provider guarantee admits the provider's address. Until then this case asserted email_verified False.
        policy = replace(connection.claims, email_attestation=DocumentedEmailAttestation('documented_provider_guarantee', 'provider policy'))
        if attestation == 'documented-absent':
            del claims['email_verified']
            proof['id_token'] = jwt.encode({'alg': 'RS256', 'kid': 'key1'}, claims, key)
        elif attestation == 'documented-userinfo':
            del claims['email_verified']
            proof['id_token'] = jwt.encode({'alg': 'RS256', 'kid': 'key1'}, claims, key)
            policy = replace(policy, email=ClaimSelector('userinfo', '/email'))
            proof['userinfo'] = {'sub': claims['sub'], 'email': 'other@example.org'}
    elif attestation == 'other-source':
        policy = replace(connection.claims, email=ClaimSelector('userinfo', '/email'))
        proof['userinfo'] = {'sub': claims['sub'], 'email': 'other@example.org'}
    else:
        policy = replace(connection.claims, email=ClaimSelector('id_token', '/other/email'))
        claims['other'] = {'email': 'other@example.org'}
        proof['id_token'] = jwt.encode({'alg': 'RS256', 'kid': 'key1'}, claims, key)
    connection = replace(connection, claims=policy)
    proof['connection_sha256'] = hashlib.sha256(encoded(asdict(connection))).hexdigest()
    result = verified(connection, proof)
    assert result['email_verified'] is attestation.startswith('documented')
    assert result['email'] == ('other@example.org' if attestation in ('other-source', 'other-object', 'documented-userinfo') else 'user@example.org')


@pytest.mark.parametrize('attestation', ['verified_claim', 'documented'])
@pytest.mark.parametrize('display', ['unmapped', 'unusable'])
@pytest.mark.parametrize('change', ['signature','nonce','issuer','sibling_issuer','audience','expiry','email_false','email_number',
                                    'email_string_false','email_null','userinfo_email_false','userinfo_subject','config_digest',
                                    'remote_key_header','email_absent'])
def test_forged_or_wrong_claims_never_produce_a_verified_identity(exchange,change,display,attestation):
    from live_mem.core.auth_oidc_verifier import verified
    connection,key,claims,proof=exchange;header={'alg':'RS256','kid':'key1'}
    if attestation=='documented':
        # #3728: a guaranteed connection receives a token without email_verified; every refusal still holds.
        if change=='email_absent':pytest.skip('admitted on a guaranteed connection: test_email_verified_requires_attestation_for_selected_email')
        from hivemind_identity.directory_values import DocumentedEmailAttestation
        connection=remap(connection,proof,email_attestation=DocumentedEmailAttestation('documented_provider_guarantee','provider policy'))
        del claims['email_verified']
    # #3310: an unusable mapped display name never relaxes these refusals.
    if display=='unusable':connection=with_display_name(connection,key,claims,proof,'id_token','/name','')
    if change=='signature':key=jwk.RSAKey.generate_key(2048,parameters={'kid':'key1'})
    elif change=='nonce':claims['nonce']='foreign'
    elif change=='issuer':claims['iss']='https://foreign.example'
    # Another organization of the same provider: same origin, another tenant path, another exact issuer.
    elif change=='sibling_issuer':claims['iss']=connection.issuer.rsplit('/',1)[0]+'/other-organization'
    elif change=='audience':claims['aud']='foreign'
    elif change=='expiry':proof['at']=3000
    elif change=='email_false':claims['email_verified']=False
    elif change=='email_number':claims['email_verified']=1
    elif change=='email_string_false':claims['email_verified']='false'
    elif change=='email_null':claims['email_verified']=None
    elif change=='userinfo_email_false':proof['userinfo']={'sub':claims['sub'],'email_verified':False}
    elif change=='userinfo_subject':proof['userinfo']={'sub':'foreign'}
    elif change=='config_digest':proof['connection_sha256']='f'*64
    elif change=='remote_key_header':header['jku']='https://foreign.example/keys'
    elif change=='email_absent':claims.pop('email_verified')
    proof['id_token']=jwt.encode(header,claims,key)
    from joserfc.errors import JoseError
    from live_mem.core.auth_oidc_transport import FetchRefusal
    with pytest.raises((JoseError,FetchRefusal)):verified(connection,proof)


async def test_real_authlib_code_exchange_includes_pkce_and_no_session_is_issued(exchange,monkeypatch):
    from live_mem.core.auth_oidc_verifier import OidcVerifier,verified
    from live_mem.core.auth_oidc_secrets import encoded
    connection,key,claims,proof=exchange;calls=[]
    discovery=dict(issuer=connection.issuer,authorization_endpoint='https://id.example/authorize',
                   token_endpoint='https://id.example/token',jwks_uri='https://id.example/keys',userinfo_endpoint=None)
    def respond(request):
        calls.append(request)
        if request.url.path.endswith('openid-configuration'):return httpx2.Response(200,json=discovery)
        if request.url.path=='/keys':return httpx2.Response(200,json=proof['jwks'])
        assert request.url.path=='/token' and request.method=='POST'
        assert b'code=one_use_code' in request.content
        assert b'code_verifier=private_pkce' in request.content
        assert b'grant_type=authorization_code' in request.content
        return httpx2.Response(200,json={'token_type':'Bearer','id_token':proof['id_token']})
    verifier=OidcVerifier(connection)
    await verifier.client.aclose()
    # Use the actual Authlib client methods; only the HTTP peer is deterministic.
    from authlib.integrations.httpx_client import AsyncOAuth2Client
    verifier.client=AsyncOAuth2Client(connection.client.client_id,
        token_endpoint_auth_method='none',redirect_uri=connection.client.redirect_uri,
        transport=httpx2.MockTransport(respond),trust_env=False,follow_redirects=False)
    try:
        endpoints=await verifier.endpoints()
        retained=await verifier.exchange(endpoints,'one_use_code','private_nonce','private_pkce',1100)
        parsed=json.loads(retained)
        assert verified(connection,parsed)['subject']=='exact_subject'
        assert set(parsed)==set(proof)
        assert not any('session' in k or 'cookie' in k for k in parsed)
        assert len(calls)==3
    finally:await verifier.close()


@pytest.mark.parametrize('field,value',[('exp','1e999'),('iat','-1e999'),('nbf','-1e999')])
def test_signed_numeric_overflow_dates_are_not_valid_authority(exchange,field,value):
    from live_mem.core.auth_oidc_verifier import verified
    from live_mem.core.auth_oidc_transport import FetchRefusal
    connection,key,claims,proof=exchange
    claims[field]='numeric_overflow'
    class NumericOverflow(json.JSONEncoder):
        def encode(self,obj):
            return super().encode(obj).replace('"numeric_overflow"',value)
    proof['id_token']=jwt.encode({'alg':'RS256','kid':'key1'},claims,key,encoder_cls=NumericOverflow)
    with pytest.raises(FetchRefusal):verified(connection,proof)


def test_fetched_empty_userinfo_is_not_an_absent_endpoint(exchange):
    from live_mem.core.auth_oidc_verifier import verified
    from live_mem.core.auth_oidc_transport import FetchRefusal
    connection,key,claims,proof=exchange
    proof['userinfo']={}
    with pytest.raises(FetchRefusal):verified(connection,proof)


async def test_three_maximum_response_documents_fit_the_retained_proof_frame(exchange,secret_store):
    from hivemind_identity.resource_values import SoftwareSecretReference
    from live_mem.core.auth_oidc_verifier import OidcVerifier,verified
    from live_mem.core.auth_oidc_secrets import encoded,MAX_PROOF,MAX_FRAME
    from tests.test_auth_directory_config import uid
    from authlib.integrations.httpx_client import AsyncOAuth2Client
    connection,key,claims,proof=exchange
    bound=connection.network_policy.max_response_bytes
    # Token is signed by the maintained library; its complete JSON response is
    # <=1MiB. The other complete replies use non-ASCII UTF-8, not escaped inflation.
    claims['padding']='t'*(3*(bound-4096)//4)
    id_token=jwt.encode({'alg':'RS256','kid':'key1'},claims,key)
    replies={'/token':dict(token_type='Bearer',access_token='access',id_token=id_token),
             '/keys':dict(proof['jwks'],padding='é'*((bound-4096)//2)),
             '/userinfo':dict(sub=claims['sub'],padding='é'*((bound-4096)//2))}
    # JWKS admits only keys: pad a key extension rather than the root namespace.
    replies['/keys']['keys'][0]['padding']=replies['/keys'].pop('padding')
    bodies={path:encoded(value) for path,value in replies.items()}
    assert all(bound-8192<=len(body)<=bound for body in bodies.values())
    verifier=OidcVerifier(connection)
    await verifier.client.aclose()
    verifier.client=AsyncOAuth2Client(connection.client.client_id,token_endpoint_auth_method='none',
        redirect_uri=connection.client.redirect_uri,trust_env=False,
        transport=httpx2.MockTransport(lambda r:httpx2.Response(200,content=bodies[r.url.path])),follow_redirects=False)
    try:
        data=await verifier.exchange(dict(token_endpoint='https://id.example/token',
            jwks_uri='https://id.example/keys',userinfo_endpoint='https://id.example/userinfo'),
            'one_use_code','private_nonce','private_pkce',1100)
        assert 3*bound-32768<=len(data)<=MAX_PROOF
        assert verified(connection,json.loads(data))['subject']=='exact_subject'
        store,_=secret_store
        ref=SoftwareSecretReference('encrypted_storage',uid(801),uid(920),uid(921),'oidc_admission_proof')
        frame=store.publish(ref,uid(922),data)
        assert len(data)<len(frame)<=MAX_FRAME
        assert store.resolve(ref,uid(922))==data
    finally:await verifier.close()


async def test_unselected_oidc_extension_numbers_are_finite_json_not_registry_scalars(exchange):
    from live_mem.core.auth_oidc_verifier import OidcVerifier
    from authlib.integrations.httpx_client import AsyncOAuth2Client
    connection,_,_,_=exchange
    verifier=OidcVerifier(connection)
    await verifier.client.aclose()
    verifier.client=AsyncOAuth2Client(connection.client.client_id,trust_env=False,
        transport=httpx2.MockTransport(lambda r:httpx2.Response(200,content=b'{"sub":"exact_subject","ignored":1.5}')))
    try:
        assert await verifier.get('https://id.example/userinfo')=={'sub':'exact_subject','ignored':1.5}
    finally:await verifier.close()

ABSENT = object()


@pytest.mark.parametrize('encoding,value,accepted', [
    ('boolean_true', True, True), ('boolean_true', False, False), ('boolean_true', ABSENT, False),
    ('boolean_true', 'true', False), ('boolean_true', 1, False),
    ('string_true', 'true', True), ('string_true', True, False), ('string_true', 'True', False)])
@pytest.mark.parametrize('standard_field', ['absent', 'true'])
def test_verified_claim_reads_the_field_its_selector_names(exchange, encoding, value, accepted, standard_field):
    """A provider that proves the address under another name (Microsoft Entra ID sends `xms_edov`, never
    `email_verified`) is configured, not coded: only the selected field decides, a true `email_verified`
    does not stand in for it."""
    from hivemind_identity.directory_values import ClaimSelector, VerifiedEmailAttestation
    from live_mem.core.auth_oidc_transport import FetchRefusal
    from live_mem.core.auth_oidc_verifier import verified
    connection, key, claims, proof = exchange
    connection = remap(connection, proof, email_attestation=VerifiedEmailAttestation(
        'verified_claim', ClaimSelector('id_token', '/xms_edov'), encoding))
    if standard_field == 'absent':
        del claims['email_verified']
    if value is not ABSENT:
        claims['xms_edov'] = value
    proof['id_token'] = jwt.encode({'alg': 'RS256', 'kid': 'key1'}, claims, key)
    if accepted:
        assert verified(connection, proof) == dict(issuer=connection.issuer, subject='exact_subject',
            email='user@example.org', display_name=None, email_verified=True)
    else:
        with pytest.raises(FetchRefusal, match='^oidc_network_refused$'):
            verified(connection, proof)


@pytest.mark.parametrize('display', ['unmapped', 'unusable'])
@pytest.mark.parametrize('field', ['email','email_verified','sub'])
def test_expected_missing_claims_use_fixed_refusal(exchange,field,display):
    from live_mem.core.auth_oidc_verifier import verified
    from live_mem.core.auth_oidc_transport import FetchRefusal
    connection,key,claims,proof=exchange
    # #3310: an unusable mapped display name never relaxes these refusals.
    if display=='unusable':connection=with_display_name(connection,key,claims,proof,'userinfo','/name','no-userinfo')
    claims.pop(field)
    proof['id_token']=jwt.encode({'alg':'RS256','kid':'key1'},claims,key)
    with pytest.raises(FetchRefusal,match='^oidc_network_refused$'):
        verified(connection,proof)


def test_small_signed_clock_skew_is_bounded(exchange):
    from live_mem.core.auth_oidc_verifier import verified
    from live_mem.core.auth_oidc_transport import FetchRefusal
    connection,key,claims,proof=exchange
    claims['iat']=proof['at']+1
    proof['id_token']=jwt.encode({'alg':'RS256','kid':'key1'},claims,key)
    assert verified(connection,proof)['subject']==claims['sub']
    claims['iat']=proof['at']+31
    proof['id_token']=jwt.encode({'alg':'RS256','kid':'key1'},claims,key)
    with pytest.raises(FetchRefusal,match='^oidc_network_refused$'):
        verified(connection,proof)

@pytest.mark.parametrize('refresh_valid',[True,False])
async def test_unknown_kid_gets_one_bounded_fresh_jwks(exchange,refresh_valid):
    from live_mem.core.auth_oidc_verifier import OidcVerifier,verified
    from live_mem.core.auth_oidc_transport import FetchRefusal
    from authlib.integrations.httpx_client import AsyncOAuth2Client
    connection,key,claims,proof=exchange
    rotated=jwk.RSAKey.generate_key(2048,parameters={'kid':'rotated'})
    token=jwt.encode({'alg':'RS256','kid':'rotated'},claims,rotated)
    calls=[];reads=[]
    def respond(request):
        calls.append(request.url.path)
        if request.url.path=='/token':return httpx2.Response(200,json={'token_type':'Bearer','id_token':token})
        assert request.url.path=='/keys'
        reads.append(None)
        selected=rotated if len(reads)==2 and refresh_valid else key
        return httpx2.Response(200,json={'keys':[selected.as_dict(private=False)]})
    verifier=OidcVerifier(connection)
    await verifier.client.aclose()
    verifier.client=AsyncOAuth2Client(connection.client.client_id,token_endpoint_auth_method='none',
        redirect_uri=connection.client.redirect_uri,trust_env=False,transport=httpx2.MockTransport(respond))
    try:
        async def exchange_token():
            return await verifier.exchange(dict(token_endpoint='https://id.example/token',jwks_uri='https://id.example/keys',
                userinfo_endpoint=None),'one_use_code','private_nonce','private_pkce',1100)
        if refresh_valid:assert verified(connection,json.loads(await exchange_token()))['subject']=='exact_subject'
        else:
            with pytest.raises(FetchRefusal):await exchange_token()
        assert calls==['/token','/keys','/keys']
    finally:await verifier.close()


# The private reason separates a provider that signs no auth_time (Google) from a
# stale sign-in and from a malformed claim; the refusal itself is unchanged.
@pytest.mark.parametrize('authentication,reason',[(None,'auth_time_missing'),(False,'proof_invalid'),
                                                  (1000,'auth_time_stale'),(1200,'auth_time_stale')])
def test_browser_freshness_requires_a_signed_current_authentication_time(exchange,authentication,reason):
    from live_mem.core.auth_oidc_verifier import verified
    from live_mem.core.auth_oidc_transport import FetchRefusal
    from joserfc import jwt
    connection,key,claims,proof=exchange
    if authentication is not None:claims['auth_time']=authentication
    proof['id_token']=jwt.encode({'alg':'RS256','kid':'key1'},claims,key)
    with pytest.raises(FetchRefusal) as refused:verified(connection,proof,fresh_since=1100)
    assert refused.value.reason==reason and str(refused.value)=='oidc_network_refused'
    claims['auth_time']=1100
    proof['id_token']=jwt.encode({'alg':'RS256','kid':'key1'},claims,key)
    assert verified(connection,proof,fresh_since=1100)['auth_time']==1100


@pytest.mark.parametrize('configured,issuer,accepted',[(True,'accounts.google.com',True),
    (False,'accounts.google.com',False),(True,'evil.example',False)])
def test_documented_issuer_variant_verifies_only_when_explicitly_configured(exchange,configured,issuer,accepted):
    """#1570: Google's bare issuer coexists with the HTTPS one; nothing else is accepted."""
    from dataclasses import replace
    from hivemind_identity.directory_values import TokenIssuerRule
    from live_mem.core.auth_oidc_verifier import verified
    from live_mem.core.auth_oidc_transport import FetchRefusal
    from live_mem.core.auth_oidc_secrets import encoded
    connection,key,claims,proof=exchange
    rules=(TokenIssuerRule('https://accounts.google.com','discovery_exact',None),)
    if configured:rules+=(TokenIssuerRule('accounts.google.com','documented_provider_variant','Google documents this variant'),)
    connection=replace(connection,issuer='https://accounts.google.com',configured_token_issuers=rules)
    claims.update(iss=issuer)
    proof.update(connection_sha256=hashlib.sha256(encoded(asdict(connection))).hexdigest(),
        id_token=jwt.encode({'alg':'RS256','kid':'key1'},claims,key))
    if accepted:assert verified(connection,proof)['issuer']==issuer
    else:
        with pytest.raises(FetchRefusal) as refused:verified(connection,proof)
        assert refused.value.reason=='proof_invalid'


@pytest.mark.parametrize('source,hosted_domain,allowed',[('id_token','example.org',True),('id_token','other.example',False),('userinfo','example.org',False)])
def test_google_workspace_restriction_requires_the_signed_hosted_domain(exchange,source,hosted_domain,allowed):
    from dataclasses import replace
    from hivemind_identity.directory_values import ClaimRestriction,ClaimSelector,TokenIssuerRule
    from live_mem.core.auth_oidc_verifier import verified
    from live_mem.core.auth_oidc_transport import FetchRefusal
    from live_mem.core.auth_oidc_secrets import encoded
    connection,key,claims,proof=exchange
    connection=replace(connection,issuer='https://accounts.google.com',configured_token_issuers=(
        TokenIssuerRule('https://accounts.google.com','discovery_exact',None),))
    connection=replace(connection,claims=replace(connection.claims,required_claims=(
        ClaimRestriction(ClaimSelector(source,'/hd'),('example.org',)),)))
    claims.update(iss=connection.issuer,hd=hosted_domain)
    proof.update(connection_sha256=hashlib.sha256(encoded(asdict(connection))).hexdigest(),
        id_token=jwt.encode({'alg':'RS256','kid':'key1'},claims,key),
        userinfo=dict(sub=claims['sub'],hd=hosted_domain))
    if allowed:assert verified(connection,proof)['subject']==claims['sub']
    else:
        with pytest.raises(FetchRefusal):verified(connection,proof)


def remap(connection, proof, **claims_policy):
    """Return the connection with a changed claim policy and rebind the proof to it."""
    from dataclasses import replace
    from live_mem.core.auth_oidc_secrets import encoded
    connection = replace(connection, claims=replace(connection.claims, **claims_policy))
    proof['connection_sha256'] = hashlib.sha256(encoded(asdict(connection))).hexdigest()
    return connection


UNUSABLE_DISPLAY_NAMES = {
    'absent_id_token': ('id_token', '/name', None),
    'absent_userinfo': ('userinfo', '/name', None),
    'userinfo_missing': ('userinfo', '/name', 'no-userinfo'),
    'through_non_object': ('id_token', '/profile/name', 'Camille'),
    'number': ('id_token', '/name', 7),
    'boolean': ('id_token', '/name', True),
    'list': ('id_token', '/name', ['Camille']),
    'object': ('id_token', '/name', {'given': 'Camille'}),
    'empty': ('id_token', '/name', ''),
    'whitespace': ('userinfo', '/name', ' \t '),
    'too_long': ('id_token', '/name', 'x' * 257),
    'bell': ('id_token', '/name', 'Cam\x07ille'),
    'newline': ('userinfo', '/name', 'Camille\nDurand'),
    'delete': ('id_token', '/name', 'Camille\x7f'),
}


def with_display_name(connection, key, claims, proof, source, pointer, value):
    """Map claims.display_name and place value (None: absent) where the selector reads it."""
    from hivemind_identity.directory_values import ClaimSelector
    connection = remap(connection, proof, display_name=ClaimSelector(source, pointer))
    if value == 'no-userinfo':
        proof['userinfo'] = None
        return connection
    if source == 'userinfo':
        proof['userinfo'] = {'sub': claims['sub']} | ({} if value is None else {'name': value})
    else:
        if pointer == '/profile/name':
            claims['profile'] = value
        elif value is not None:
            claims['name'] = value
        proof['id_token'] = jwt.encode({'alg': 'RS256', 'kid': 'key1'}, claims, key)
    return connection


@pytest.mark.parametrize('case', list(UNUSABLE_DISPLAY_NAMES))
def test_mapped_display_name_without_a_usable_value_still_verifies(exchange, case):
    """#3310: a name is display-only; an absent or unusable mapped value is no name, never a refusal."""
    from live_mem.core.auth_oidc_verifier import verified
    connection, key, claims, proof = exchange
    connection = with_display_name(connection, key, claims, proof, *UNUSABLE_DISPLAY_NAMES[case])
    assert verified(connection, proof) == dict(issuer=connection.issuer, subject='exact_subject',
        email='user@example.org', display_name=None, email_verified=True)


@pytest.mark.parametrize('source,value', [('id_token', 'Camille Durand'), ('userinfo', 'Camille Durand'),
                                          ('id_token', ' é' + 'x' * 254)])
def test_mapped_usable_display_name_is_returned_unchanged(exchange, source, value):
    from live_mem.core.auth_oidc_verifier import verified
    connection, key, claims, proof = exchange
    connection = with_display_name(connection, key, claims, proof, source, '/name', value)
    assert len(value) <= 256
    assert verified(connection, proof)['display_name'] == value


@pytest.mark.parametrize('check', ['email_userinfo', 'attestation_userinfo', 'required_userinfo',
                                   'required_value', 'google_hd_userinfo'])
def test_unusable_display_name_does_not_relax_other_checks(exchange, check):
    """#3310: the best-effort name never masks a missing UserInfo or a failed check another selector needs."""
    from hivemind_identity.directory_values import (ClaimRestriction, ClaimSelector, TokenIssuerRule,
                                                    VerifiedEmailAttestation)
    from live_mem.core.auth_oidc_transport import FetchRefusal
    from live_mem.core.auth_oidc_verifier import verified
    connection, key, claims, proof = exchange
    if check == 'google_hd_userinfo':
        from dataclasses import replace
        connection = replace(connection, issuer='https://accounts.google.com', configured_token_issuers=(
            TokenIssuerRule('https://accounts.google.com', 'discovery_exact', None),))
        claims.update(iss=connection.issuer, hd='example.org')
    connection = with_display_name(connection, key, claims, proof, 'userinfo', '/name', 'no-userinfo')
    change = dict(
        email_userinfo=dict(email=ClaimSelector('userinfo', '/email')),
        attestation_userinfo=dict(email_attestation=VerifiedEmailAttestation(
            'verified_claim', ClaimSelector('userinfo', '/email_verified'), 'boolean_true')),
        required_userinfo=dict(required_claims=(ClaimRestriction(ClaimSelector('userinfo', '/groups'), ('staff',)),)),
        required_value=dict(required_claims=(ClaimRestriction(ClaimSelector('id_token', '/email'), ('other@example.org',)),)),
        google_hd_userinfo=dict(required_claims=(ClaimRestriction(ClaimSelector('userinfo', '/hd'), ('example.org',)),)),
    )[check]
    connection = remap(connection, proof, **change)
    proof['id_token'] = jwt.encode({'alg': 'RS256', 'kid': 'key1'}, claims, key)
    with pytest.raises(FetchRefusal) as refused:
        verified(connection, proof)
    assert refused.value.reason == 'proof_invalid'
