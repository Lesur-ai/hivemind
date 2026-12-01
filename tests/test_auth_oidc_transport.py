"""Actual HTTPX2/httpcore2 request framing over a deterministic network stream."""
import asyncio

import httpx2
import pytest

from hivemind_identity.directory_values import NetworkFetchPolicy


def policy():
    return NetworkFetchPolicy(('https://idp.example:443',),(),3,30,1024)


class Wire:
    def __init__(self,peer=('8.8.8.8',443)):
        self.peer=peer;self.writes=[];self.tls=[];self.closed=False
        self.replies=[b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}']
    async def write(self,data,timeout=None):self.writes.append(data)
    async def read(self,max_bytes,timeout=None):return self.replies.pop(0) if self.replies else b''
    async def aclose(self):self.closed=True
    async def start_tls(self,ssl_context,server_hostname=None,timeout=None):
        self.tls.append(server_hostname);return self
    def get_extra_info(self,name):
        return self.peer if name=='server_addr' else False if name=='is_readable' else None


@pytest.fixture
def network(monkeypatch):
    from live_mem.core import auth_oidc_transport as m
    from httpcore2._backends.anyio import AnyIOBackend
    calls=[];wire=Wire()
    async def dns(host,port):return ('8.8.8.8',) if host=='idp.example' else ('127.0.0.1',)
    async def connect(self,host,port,**kw):calls.append((host,port));return wire
    monkeypatch.setattr(m,'resolved',dns);monkeypatch.setattr(AnyIOBackend,'connect_tcp',connect)
    return m,calls,wire


async def test_direct_dns_is_pinned_peer_checked_before_bearer_and_original_tls_preserved(network):
    m,calls,wire=network
    async with httpx2.AsyncClient(transport=m.OidcTransport(policy()),trust_env=False) as client:
        response=await client.get('https://idp.example/keys',headers={'authorization':'Bearer sensitive'})
        assert response.json()=={}
    assert calls==[('8.8.8.8',443)]
    assert wire.tls==['idp.example']
    assert b'Host: idp.example' in b''.join(wire.writes)
    assert b'Bearer sensitive' in b''.join(wire.writes)
    assert wire.closed


async def test_rebound_peer_refused_before_http_credentials(network):
    m,calls,wire=network;wire.peer=('127.0.0.1',443)
    async with httpx2.AsyncClient(transport=m.OidcTransport(policy()),trust_env=False) as client:
        with pytest.raises(m.FetchRefusal,match='^oidc_network_refused$'):
            await client.post('https://idp.example/token',content=b'client_secret=secret')
    assert calls==[('8.8.8.8',443)] and wire.writes==[] and wire.closed


async def test_proxy_connect_pins_destination_and_keeps_target_sni_without_direct_fallback(network):
    m,calls,wire=network;wire.peer=('127.0.0.1',8080)
    wire.replies.insert(0,b'HTTP/1.1 200 Connection established\r\n\r\n')
    async with httpx2.AsyncClient(transport=m.OidcTransport(policy(),'http://proxy.example:8080'),trust_env=False) as client:
        assert (await client.post('https://idp.example/token',content=b'client_secret=secret')).json()=={}
    assert calls==[('127.0.0.1',8080)]
    assert b'CONNECT 8.8.8.8:443 HTTP/1.1' in wire.writes[0]
    assert b'client_secret' not in wire.writes[0]
    assert wire.tls==['idp.example']
    assert b'Host: idp.example' in b''.join(wire.writes)
    assert wire.closed


async def test_mixed_private_dns_and_foreign_origin_refuse_before_connection(network,monkeypatch):
    m,calls,wire=network
    async def dns(host,port):return ('8.8.8.8','127.0.0.1')
    monkeypatch.setattr(m,'resolved',dns)
    async with httpx2.AsyncClient(transport=m.OidcTransport(policy()),trust_env=False) as client:
        for url in ('https://idp.example/token','https://foreign.example/token'):
            with pytest.raises(m.FetchRefusal):await client.post(url,content=b'secret')
    assert calls==[] and wire.writes==[]


async def test_https_proxy_retains_proxy_and_destination_tls_names(network):
    m,calls,wire=network;wire.peer=('127.0.0.1',443)
    wire.replies.insert(0,b'HTTP/1.1 200 Connection established\r\n\r\n')
    async with httpx2.AsyncClient(transport=m.OidcTransport(policy(),'https://proxy.example'),trust_env=False) as client:
        assert (await client.get('https://idp.example/keys')).json()=={}
    assert calls==[('127.0.0.1',443)]
    assert wire.tls==['proxy.example','idp.example']
    assert b'CONNECT 8.8.8.8:443' in wire.writes[0]


@pytest.mark.parametrize('reply',[
    b'HTTP/1.1 302 Found\r\nLocation: https://foreign.example/token\r\nContent-Length: 0\r\n\r\n',
    b'HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 2\r\n\r\n{}',
    b'HTTP/1.1 200 OK\r\nContent-Length: 1025\r\n\r\n'+b'x'*1025,
])
async def test_secret_redirect_encoding_and_body_bounds_are_closed(network,reply):
    m,calls,wire=network;wire.replies=[reply]
    async with httpx2.AsyncClient(transport=m.OidcTransport(policy()),trust_env=False) as client:
        with pytest.raises(m.FetchRefusal):await client.post('https://idp.example/token',content=b'secret')
    assert calls==[('8.8.8.8',443)] and wire.closed


async def test_proxy_peer_mismatch_never_sends_connect_auth_or_direct_request(network):
    m,calls,wire=network;wire.peer=('8.8.4.4',8080)
    async with httpx2.AsyncClient(transport=m.OidcTransport(policy(),'http://name:secret@proxy.example:8080'),trust_env=False) as client:
        with pytest.raises(m.FetchRefusal) as error:await client.post('https://idp.example/token',content=b'secret')
    assert str(error.value)=='oidc_network_refused'
    assert calls==[('127.0.0.1',8080)] and wire.writes==[] and wire.closed


async def test_caller_cancel_retains_exchange_and_shutdown_drains_before_close(network,monkeypatch):
    m,calls,wire=network;entered=asyncio.Event();release=asyncio.Event();original=wire.read
    async def held_read(*args,**kwargs):
        entered.set();await release.wait();return await original(*args,**kwargs)
    monkeypatch.setattr(wire,'read',held_read)
    transport=m.OidcTransport(policy());client=httpx2.AsyncClient(transport=transport,trust_env=False)
    caller=asyncio.create_task(client.get('https://idp.example/keys'))
    await entered.wait();caller.cancel()
    with pytest.raises(asyncio.CancelledError):await caller
    closer=asyncio.create_task(client.aclose());await asyncio.sleep(0)
    try:
        assert transport.closed and transport.tasks and not closer.done() and not wire.closed
        with pytest.raises(m.FetchRefusal):await transport.handle_async_request(httpx2.Request('GET','https://idp.example/keys'))
    finally:
        release.set();await closer
    assert not transport.tasks and wire.closed
