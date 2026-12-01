"""Owned HTTPX2 exchange: pin DNS/CONNECT and check TCP peer before HTTP."""
import asyncio
from ipaddress import ip_address
import socket

import httpx2
from httpcore2._backends.anyio import AnyIOBackend
from hivemind_identity._directory_validation import endpoint_origin,origin


class FetchRefusal(RuntimeError):
    """``reason`` is a private ``auth_oidc_reasons`` tag; the message stays fixed."""

    def __init__(self, reason=None):
        super().__init__('oidc_network_refused')
        self.reason = reason


async def resolved(host,port):
    rows = await asyncio.get_running_loop().getaddrinfo(host,port,type=socket.SOCK_STREAM)
    values = tuple(dict.fromkeys(str(ip_address(row[4][0])) for row in rows))
    if not 0<len(values)<=16:
        raise FetchRefusal()
    return values


class PinnedBackend(AnyIOBackend):
    def __init__(self,host,port,address):
        self.host,self.port,self.address = host,port,address

    async def connect_tcp(self,host,port,**kwargs):
        if (host,port)!=(self.host,self.port):
            raise FetchRefusal()
        stream = await super().connect_tcp(self.address,port,**kwargs)
        peer = stream.get_extra_info('server_addr')
        if not peer or (str(ip_address(peer[0])),peer[1])!=(self.address,port):
            await stream.aclose()
            raise FetchRefusal()
        return stream


class OidcTransport(httpx2.AsyncBaseTransport):
    def __init__(self,policy,proxy_url=None):
        policy.__post_init__()
        self.policy,self.proxy_url = policy,proxy_url
        self.tasks = set();self.closed = False
        if proxy_url and httpx2.Proxy(proxy_url).url.scheme not in ('http','https'):
            raise FetchRefusal()

    async def handle_async_request(self,request):
        if self.closed or len(self.tasks)>=16:
            raise FetchRefusal()
        task = asyncio.create_task(self._request(request));self.tasks.add(task)
        def finished(value):
            self.tasks.discard(value)
            if not value.cancelled():
                value.exception()
        task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def _request(self,request):
        try:
            async with asyncio.timeout(self.policy.timeout_seconds):
                return await self._exchange(request)
        except Exception:
            raise FetchRefusal() from None

    async def _exchange(self,request):
        if endpoint_origin(str(request.url)) not in self.policy.allowed_origins:
            raise FetchRefusal()
        request.headers['Accept-Encoding'] = 'identity'
        host,port = request.url.host,request.url.port or 443
        addresses = await resolved(host,port)
        for address in addresses:
            literal = '['+address+']' if ':' in address else address
            origin('https://'+literal+':'+str(port),self.policy.allowed_private_networks)
        pinned = addresses[0]
        proxy = httpx2.Proxy(self.proxy_url) if self.proxy_url else None
        if proxy:
            peer_host,peer_port = proxy.url.host,proxy.url.port or (443 if proxy.url.scheme=='https' else 80)
            peer_address = (await resolved(peer_host,peer_port))[0]
            # CONNECT uses the numeric destination; TLS retains the original name.
            request = httpx2.Request(request.method,request.url.copy_with(host=pinned),
                headers=request.headers,stream=request.stream,
                extensions=dict(request.extensions,sni_hostname=host))
        else:
            peer_host,peer_port,peer_address = host,port,pinned
        # Version-pinned HTTPX2 pool seam; no pooled DNS/readiness cache.
        async with httpx2.AsyncHTTPTransport(proxy=proxy,trust_env=False,retries=0) as transport:
            transport._pool._network_backend = PinnedBackend(peer_host,peer_port,peer_address)
            response = await transport.handle_async_request(request)
            try:
                if 300<=response.status_code<400:
                    # Discovery can explicitly follow only a fresh GET after policy validation.
                    if (request.method!='GET' or 'authorization' in request.headers
                            or not response.headers.get('location')):
                        raise FetchRefusal()
                if response.headers.get('content-encoding','identity').lower()!='identity':
                    raise FetchRefusal()
                content = bytearray()
                async for chunk in response.aiter_raw():
                    if len(content)+len(chunk)>self.policy.max_response_bytes:
                        raise FetchRefusal()
                    content.extend(chunk)
                return httpx2.Response(response.status_code,headers=response.headers,content=bytes(content))
            finally:
                await response.aclose()

    async def aclose(self):
        self.closed = True
        await asyncio.gather(*(asyncio.shield(task) for task in tuple(self.tasks)),return_exceptions=True)
