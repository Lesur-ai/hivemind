"""Maintained OIDC verification; returned private evidence is never authority."""
from dataclasses import asdict
import hashlib
import json
import math
from urllib.parse import urljoin

from authlib.integrations.httpx_client import AsyncOAuth2Client
from authlib.oidc.core import CodeIDToken
from authlib.oauth2.rfc7523 import ClientSecretJWT,PrivateKeyJWT
from joserfc import jwt,jwk
from joserfc.jws import JWSRegistry
from joserfc.errors import InvalidKeyIdError
from hivemind_identity.directory_values import DocumentedEmailAttestation,VerifiedEmailAttestation,DiscoveryEndpoints
from hivemind_identity._directory_validation import text
from hivemind_identity.strict_json import _scan_depth
from hivemind_identity.values import IdentityValidationError
from hivemind_inference.maintenance import closed_pairs, MaintenanceError
from .auth_oidc_transport import OidcTransport,FetchRefusal
from .auth_oidc_secrets import encoded


def finite_number(value):
    result = float(value)
    if not math.isfinite(result):
        raise FetchRefusal()
    return result


class StrictClaims(json.JSONDecoder):
    def __init__(self,**kwargs):
        super().__init__(object_pairs_hook=closed_pairs, parse_float=finite_number,
                         parse_constant=lambda value:(_ for _ in ()).throw(FetchRefusal()),**kwargs)


def decode_oidc(data, maximum):
    try:
        if type(data) is not bytes or len(data)>maximum:
            raise FetchRefusal()
        source = data.decode('utf8',errors='strict')
        _scan_depth(source)
        value = json.loads(source,cls=StrictClaims)
        if type(value) is not dict:
            raise FetchRefusal()
        return value
    except (ValueError,RecursionError,IdentityValidationError,MaintenanceError):
        raise FetchRefusal() from None


def selected(selector,claims,userinfo):
    value = claims if selector.source=='id_token' else userinfo
    for key in selector.pointer.split('/')[1:]:
        value = value[key.replace('~1','/').replace('~0','~')]
    return value


def display_name(selector,claims,userinfo):
    """A mapped name is display-only and best-effort (#3310): absent or unusable is no name, never a refusal.

    Only this lookup and its own text check are relaxed; every other selector keeps its own call.
    """
    try:
        return text(selected(selector,claims,userinfo),256)
    except (KeyError,TypeError,IdentityValidationError):
        return None


def verified(connection,proof,symmetric=None,*,fresh_since=None):
    try:
        return _verified(connection,proof,symmetric,fresh_since=fresh_since)
    except FetchRefusal as error:
        raise FetchRefusal(error.reason or 'proof_invalid') from None
    except Exception:
        raise FetchRefusal('proof_invalid') from None


def _verified(connection,proof,symmetric=None,*,fresh_since=None):
    """Recheck a retained exact proof with its recorded connection and time."""
    if set(proof)!={'connection_sha256','id_token','access_token','jwks','userinfo','nonce','at'}:
        raise FetchRefusal()
    if proof['connection_sha256']!=hashlib.sha256(encoded(asdict(connection))).hexdigest():
        raise FetchRefusal()
    text(proof['nonce'],128)
    if proof['userinfo'] is not None and type(proof['userinfo']) is not dict:raise FetchRefusal()
    keys = proof['jwks']
    if (type(keys) is not dict or set(keys)!={'keys'} or not 0<len(keys['keys'])<=64
            or any(set(k)&{'d','p','q','dp','dq','qi','k'} for k in keys['keys'])
            or len({k.get('kid') for k in keys['keys']})!=len(keys['keys'])):
        raise FetchRefusal()
    keyset = jwk.KeySet.import_key_set(keys)
    def choose(guest):
        header = guest.headers()
        if set(header)&{'jku','x5u','jwk','x5c'}:
            raise FetchRefusal()
        if header['alg'].startswith('HS'):
            if symmetric is None:raise FetchRefusal()
            return jwk.OctKey.import_key(symmetric)
        return keyset.get_by_kid(header.get('kid'))
    limit = connection.network_policy.max_response_bytes
    text(proof['id_token'],limit)
    registry = JWSRegistry(algorithms=connection.client.id_token_signing_algorithms)
    registry.max_header_length = registry.max_payload_length = limit
    token = jwt.decode(proof['id_token'],choose,registry=registry,decoder_cls=StrictClaims)
    claims = token.claims
    if (type(proof['at']) is not int or any(type(claims.get(k)) not in (int,float) for k in ('iat','exp'))
            or ('nbf' in claims and type(claims['nbf']) not in (int,float))
            or any(type(claims[k]) is float and not math.isfinite(claims[k]) for k in ('iat','exp','nbf') if k in claims)):
        raise FetchRefusal()
    CodeIDToken(claims,token.header,options={
        'iss':{'essential':True,'values':[r.value for r in connection.configured_token_issuers]},
        'aud':{'essential':True,'value':connection.client.client_id}},
        params=dict(client_id=connection.client.client_id,nonce=proof['nonce'],
                    access_token=proof['access_token'])).validate(now=proof['at'],leeway=30)
    text(claims['sub'],255)
    if not claims['sub'].isascii():raise FetchRefusal()
    userinfo = proof['userinfo']
    if userinfo is not None and userinfo.get('sub')!=claims['sub']:
        raise FetchRefusal()
    if any(source.get('email_verified') is False for source in (claims,userinfo or {})):
        raise FetchRefusal()
    policy = connection.claims;attestation = policy.email_attestation
    if type(attestation) is VerifiedEmailAttestation:
        value = selected(attestation.selector,claims,userinfo)
        if not (value is True if attestation.encoding=='boolean_true' else type(value) is str and value=='true'):
            raise FetchRefusal()
        email_verified = (attestation.selector.source == policy.email.source
                          and attestation.selector.pointer.rsplit('/', 1)[0] == policy.email.pointer.rsplit('/', 1)[0])
    elif type(attestation) is DocumentedEmailAttestation:
        # #3728: the operator declared that this provider guarantees the
        # addresses it issues, so its address counts as verified without a
        # signed proof field. A statement the provider does make still wins:
        # any email_verified it sends must say true in one of the two known
        # encodings (explicit false is refused above).
        if any('email_verified' in source and not (source['email_verified'] is True
                                                   or type(source['email_verified']) is str and source['email_verified']=='true')
               for source in (claims,userinfo or {})):
            raise FetchRefusal()
        email_verified = True
    else:
        raise FetchRefusal()
    # Workspace membership comes from the signed ID token, never a UserInfo
    # mapping or an email-domain hint. Other generic selectors retain their
    # configured source.
    if connection.issuer=='https://accounts.google.com' and any(
            r.selector.pointer=='/hd' and r.selector.source!='id_token' for r in policy.required_claims):
        raise FetchRefusal()
    if any(selected(r.selector,claims,userinfo) not in r.permitted_values for r in policy.required_claims):
        raise FetchRefusal()
    email = selected(policy.email,claims,userinfo);text(email,4096)
    display = display_name(policy.display_name,claims,userinfo) if policy.display_name else None
    result = dict(issuer=claims['iss'],subject=claims['sub'],email=email,display_name=display,
                  email_verified=email_verified)
    if fresh_since is not None:
        auth = claims.get('auth_time')
        if auth is None:
            raise FetchRefusal('auth_time_missing')
        if type(auth) is not int:
            raise FetchRefusal('proof_invalid')
        if not fresh_since-30 <= auth <= proof['at']+30:
            raise FetchRefusal('auth_time_stale')
        result['auth_time'] = auth
    return result


class OidcVerifier:
    def __init__(self,connection,client_secret=None,symmetric=None,proxy_url=None,*,discovery_only=False):
        connection.__post_init__();self.connection,self.symmetric = connection,symmetric
        c = connection.client
        secret = client_secret
        if c.token_endpoint_auth_method=='private_key_jwt' and not discovery_only:
            secret = jwk.import_key(client_secret,{'RS256':'RSA','PS256':'RSA','ES256':'EC','EdDSA':'OKP'}[c.client_assertion_alg])
        self.client = AsyncOAuth2Client(c.client_id,secret,token_endpoint_auth_method=c.token_endpoint_auth_method,
            scope=' '.join(c.scopes),redirect_uri=c.redirect_uri,code_challenge_method='S256',
            transport=OidcTransport(connection.network_policy,proxy_url),trust_env=False,follow_redirects=False)
        if c.token_endpoint_auth_method in ('client_secret_jwt','private_key_jwt'):
            adapter = PrivateKeyJWT if c.token_endpoint_auth_method=='private_key_jwt' else ClientSecretJWT
            self.client.register_client_auth_method(adapter(alg=c.client_assertion_alg,
                headers={'kid':c.client_assertion_kid} if c.client_assertion_kid else None))

    async def get(self,url,**kwargs):
        for hop in range(self.connection.network_policy.redirect_limit+1):
            response = await self.client.request('GET',url,withhold_token=True,**kwargs)
            if response.is_redirect:
                if hop==self.connection.network_policy.redirect_limit:raise FetchRefusal()
                url = urljoin(url,response.headers['location']);continue
            response.raise_for_status()
            return decode_oidc(response.content,self.connection.network_policy.max_response_bytes)
        raise FetchRefusal()

    async def endpoints(self):
        source = self.connection.endpoint_source
        if type(source) is DiscoveryEndpoints:
            data = await self.get(source.discovery_url)
            if data.get('issuer')!=self.connection.issuer:raise FetchRefusal()
            result = {k:data.get(k) for k in ('authorization_endpoint','token_endpoint','jwks_uri','userinfo_endpoint')}
        else:
            result = {k:getattr(source,k) for k in ('authorization_endpoint','token_endpoint','jwks_uri','userinfo_endpoint')}
        from hivemind_identity._directory_validation import endpoint_origin
        if any(url is not None and endpoint_origin(url) not in self.connection.network_policy.allowed_origins
               for url in result.values()):raise FetchRefusal()
        if any(not result[k] for k in ('authorization_endpoint','token_endpoint','jwks_uri')):raise FetchRefusal()
        supported = data.get('authorization_response_iss_parameter_supported',False) if type(source) is DiscoveryEndpoints else False
        if type(supported) is not bool:
            raise FetchRefusal()
        result['authorization_response_iss_parameter_supported']=supported
        return result

    async def exchange(self,endpoints,code,nonce,verifier,at):
        # Every failure is the same fixed refusal; only its private reason differs.
        # Provider I/O defaults to transport, checking what it returned to the proof.
        step = 'provider_transport'
        try:
            token = await self.client.fetch_token(endpoints['token_endpoint'],code=code,code_verifier=verifier)
            if 'id_token' not in token:raise FetchRefusal('proof_invalid')
            proof = dict(connection_sha256=hashlib.sha256(encoded(asdict(self.connection))).hexdigest(),
                id_token=token['id_token'],access_token=token.get('access_token'),nonce=nonce,at=at,
                jwks=await self.get(endpoints['jwks_uri']),userinfo=None)
            if endpoints['userinfo_endpoint']:
                if not token.get('access_token'):raise FetchRefusal('proof_invalid')
                proof['userinfo'] = await self.get(endpoints['userinfo_endpoint'],
                    headers={'Authorization':'Bearer '+token['access_token']})
            proof['at'] = at() if callable(at) else at
            step = 'proof_invalid'
            try:_verified(self.connection,proof,self.symmetric)
            except InvalidKeyIdError:
                step = 'provider_transport'
                proof['jwks'] = await self.get(endpoints['jwks_uri'])
                proof['at'] = at() if callable(at) else at
                step = 'proof_invalid'
                verified(self.connection,proof,self.symmetric)
            return encoded(proof)
        except FetchRefusal as error:
            raise FetchRefusal(error.reason or step) from None
        except Exception:
            raise FetchRefusal(step) from None

    async def close(self):
        await self.client.aclose()
