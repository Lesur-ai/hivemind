"""Controlled installation, correlated enrollment callback and explicit human setup."""
from urllib.parse import urlsplit, parse_qsl
from hivemind_authority.protocol import StoreError
from hivemind_identity.strict_json import _decode_registry_document
from hivemind_identity.values import IdentityValidationError
from ..core.auth_policy import RuntimeRefusal
from ..core.control_errors import ControlError
from ..core.auth_oidc_secrets import SecretRefusal
from ..core.auth_oidc_transport import FetchRefusal
from ..core.auth_oidc_reasons import record
from .graph_read import respond

INSTALL = '/api/auth17/oidc/install'
BEGIN = '/api/auth17/enroll/begin'
SETUP = '/api/auth17/human/setup'
CLEANUP = '/api/auth17/oidc/cleanup'
CONTEXT = '/api/auth17/oidc/install-context'


def public_callback(scope):
    from ..core.auth_runtime import get_auth_runtime
    runtime = get_auth_runtime()
    if runtime is None or runtime.state!='ready' or runtime.native.human is None:
        return False
    hosts = [v for k,v in scope.get('headers',[]) if k==b'host']
    from .browser_transport import secure
    try:tls=secure(scope)
    except ControlError:return False
    if len(hosts)!=1 or not tls:
        return False
    # Never raises: this runs for every HTTPS request, so a runtime that
    # cannot serve must not turn unrelated requests into uncaught errors. The
    # callback itself then answers with a controlled unavailable refusal.
    locations = ((u.netloc, u.path) for u in
                 (urlsplit(c.client.redirect_uri) for c in getattr(runtime, 'oidc_connections', {}).values()))
    return any(hosts[0]==host.encode('ascii') and scope.get('path')==path
        and scope.get('raw_path',b'')==path.encode('ascii')
        for host,path in locations)


async def refused(send,status,error,exc,route,default='unclassified'):
    """Fixed public error plus the opaque reference logged with its private reason."""
    return await respond(send,status,{'error':error,'reference':record(route,exc,default)})


def protect_access_queries():
    import logging
    class PathOnly(logging.Filter):
        def filter(self,record):
            if type(record.args) is tuple and len(record.args)==5 and type(record.args[2]) is str:
                record.args=(*record.args[:2],record.args[2].split('?',1)[0],*record.args[3:])
            return True
    logger=logging.getLogger('uvicorn.access')
    if not any(type(f).__name__=='PathOnly' for f in logger.filters):
        logger.addFilter(PathOnly())


# #1572: what a person sees when a sign-in does not complete. The kind is chosen
# from the refusal the callback already took, never from account state, so one
# message covers every admission refusal and no account is enumerated. Provider
# text and internal codes are never echoed; the reference ties the page to a log line.
CALLBACK_FAILURES={
    'cancelled':('Sign-in cancelled','You cancelled the sign-in before it finished. Nothing was changed.',
                 ('Try again',)),
    'expired':('This sign-in cannot be completed','This sign-in attempt can no longer be used. It may have '
               'expired, been used already, or been replaced by a newer sign-in in another tab.',
               ('Try again','Choose another account')),
    'unavailable':('Sign-in is unavailable','Hivemind could not complete the sign-in with your identity '
                   'provider right now. Wait a moment, then try again.',('Try again',)),
    'inaccessible':('This account cannot be used here','This account cannot sign in to this Hivemind '
                    'server. Choose another account, or ask your Hivemind operator for access.',
                    ('Choose another account',)),
}


def wants_document(scope):
    """True for a browser page navigation; API callers keep their JSON contract."""
    headers=dict(scope.get('headers',[]))
    return (b'text/html' in headers.get(b'accept',b'')
            and headers.get(b'sec-fetch-dest',b'document') in (b'document',b'iframe'))


async def callback_failure(send,scope,kind,status,reference):
    from .oauth import page,esc
    from .browser import RETURN,decode_return
    from .browser_transport import cookie
    try:
        retry=decode_return(cookie(scope,RETURN,required=False))
    except (ControlError,ValueError):
        retry=None
    title,message,actions=CALLBACK_FAILURES[kind]
    links=''.join('<a class="btn btn-%s oauth-consent-button" href="%s">%s</a>'
                  %('primary' if i==0 else 'secondary',esc(retry or '/'),esc(label))
                  for i,label in enumerate(actions))
    # Cancelling is the person's own choice: a calm status, not an error alert.
    lead=('<p role="status">' if kind=='cancelled' else '<p class="oauth-consent-error" role="alert">')+esc(message)+'</p>'
    body=('<div data-kind="'+kind+'">'+lead+
          '<p class="oauth-consent-muted">Reference: <code>'+reference+'</code></p>'
          '<div class="oauth-consent-actions">'+links+
          '<a class="btn btn-ghost btn-sm" href="/">Return to Hivemind</a></div></div>')
    # The correlation cookie is left alone: a refusal does not prove it belongs to this attempt,
    # and it may be a newer tab's live attempt (R1-F4). It expires by itself after five minutes.
    await page(send,status,title,body)


async def continue_page(send,target,cookies):
    import html
    href=html.escape(target,quote=True)
    body=('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
          '<meta http-equiv="refresh" content="0;url='+href+'"><title>Signed in · Hivemind</title></head>'
          '<body><p>Signed in. <a href="'+href+'">Continue to Hivemind</a></p></body></html>').encode()
    await send({'type':'http.response.start','status':200,'headers':[
        (b'content-type',b'text/html; charset=utf-8'),(b'content-length',str(len(body)).encode()),
        (b'cache-control',b'no-store'),(b'referrer-policy',b'same-origin'),
        (b'content-security-policy',b"default-src 'none'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'"),
        (b'x-frame-options',b'DENY'),(b'x-content-type-options',b'nosniff'),*cookies]})
    await send({'type':'http.response.body','body':body})


def public_begin(scope):
    return scope.get('path')==BEGIN and scope.get('raw_path',BEGIN.encode())==BEGIN.encode()


class HumanRouter:
    def __init__(self,app):
        self.app = app

    async def __call__(self,scope,receive,send):
        path = scope.get('path','')
        callback = scope['type']=='http' and public_callback(scope)
        if callback:
            return await self.callback(scope,receive,send)
        if scope['type']!='http' or not path.startswith('/api/auth17/'):
            return await self.app(scope,receive,send)
        if path not in (INSTALL,BEGIN,SETUP,CLEANUP,CONTEXT) or scope.get('raw_path',path.encode())!=path.encode():
            return await respond(send,404,{'error':'auth_runtime_route'})
        if scope.get('method')!=('GET' if path==CONTEXT else 'POST'):
            return await respond(send,405,{'error':'auth_runtime_route'})
        from ..core.auth_runtime import get_auth_runtime
        runtime = get_auth_runtime()
        async def fail(status,error,exc):
            # Only install (and the callback) carry the correlation reference; every
            # other route keeps its exact public body.
            if path!=INSTALL:return await respond(send,status,{'error':error})
            # An install refused for its shape or content is a definition problem.
            return await refused(send,status,error,exc,'install',
                'install_definition_invalid' if error in ('control_input','auth_runtime_input') else 'unclassified')
        if runtime is None or runtime.state!='ready' or runtime.native.human is None:
            return await fail(503,'auth_runtime_state',RuntimeRefusal('auth_runtime_state'))
        if path!=BEGIN:
            # #1731: installation, setup and cleanup belonged to the retired v3 runtime. The
            # authority store reads its OIDC connections from AUTH_OIDC_CONNECTIONS_FILE.
            return await fail(503,'auth_runtime_adapter',RuntimeRefusal('auth_runtime_adapter'))
        try:
            headers = dict(scope.get('headers',[]))
            form = headers.get(b'content-type')==b'application/x-www-form-urlencoded'
            from .browser_transport import secure
            if not secure(scope) or (not form and headers.get(b'content-type')!=b'application/json'):
                raise ControlError('control_input')
            body = bytearray()
            while True:
                message = await receive()
                if message['type']!='http.request':
                    raise ControlError('control_input')
                body.extend(message.get('body',b''))
                if len(body)>(4096 if form else 4*1024*1024):
                    raise ControlError('control_input')
                if not message.get('more_body',False):break
            if form:
                pairs=parse_qsl(body.decode('ascii'),keep_blank_values=True,strict_parsing=True)
                value=dict(pairs)
                if len(pairs)!=len(value):raise ControlError('control_input')
                if b'origin' not in headers:raise ControlError('control_input')
            else:
                value = _decode_registry_document(bytes(body))
            if type(value) is not dict:
                raise ControlError('control_input')
            if (set(value)!={'connection_id'} or type(value['connection_id']) is not str
                    or not 1 <= len(value['connection_id']) <= 128):
                raise ControlError('control_input')
            connection = getattr(runtime, 'oidc_connections', {}).get(value['connection_id'])
            if connection is None:
                raise ControlError('control_authority')
            host = headers.get(b'host',b'').decode('ascii')
            if (sum(k==b'host' for k,_ in scope.get('headers',[]))!=1
                    or host!=urlsplit(connection.client.redirect_uri).netloc
                    or headers.get(b'origin',('https://'+host).encode())!=('https://'+host).encode()):
                raise ControlError('control_input')
            from ..core.auth_oidc_flows import store_flow_begin, store_flow_owned
            from .browser import FLOW_COOKIE
            result = await store_flow_owned(runtime.native.human, store_flow_begin(runtime.native.human, value['connection_id']))
            await send({'type':'http.response.start','status':303,'headers':[
                (b'location',result['redirect'].encode()),(b'cache-control',b'no-store'),
                (b'set-cookie',(FLOW_COOKIE+'='+result['browser']+
                    '; Secure; HttpOnly; SameSite='+('Lax' if form else 'Strict')+'; Path=/; Max-Age=300').encode())]})
            return await send({'type':'http.response.body','body':b''})
        except (ValueError,IdentityValidationError) as exc:
            return await fail(400,'auth_runtime_input',exc)
        except ControlError as exc:
            status = 400 if str(exc)=='control_input' else 403 if str(exc)=='control_authority' else 503
            return await fail(status,str(exc),exc)
        except (RuntimeRefusal,SecretRefusal,FetchRefusal,StoreError) as exc:
            return await fail(503,'auth_runtime_state',exc)

    async def callback(self,scope,receive,send):
        if scope.get('method')!='GET':
            return await respond(send,405,{'error':'auth_runtime_route'})
        from ..core.auth_runtime import get_auth_runtime
        runtime=get_auth_runtime()
        values,stage={},'input'
        async def refuse(status,code,kind,exc):
            # A page navigation gets the branded page; everyone else keeps the #1570 JSON with its
            # reference. Both carry the same opaque reference logged with its private reason.
            if wants_document(scope):
                return await callback_failure(send,scope,kind,status,record('callback',exc,'callback_refused'))
            return await refused(send,status,code,exc,'callback','callback_refused')
        try:
            query=scope.get('query_string',b'')
            if len(query)>8192:
                raise ControlError('control_input')
            pairs=parse_qsl(query.decode('ascii'),keep_blank_values=True,strict_parsing=True,max_num_fields=32)
            values=dict(pairs)
            from .browser import FLOW_COOKIE
            cookies=[v.decode('ascii') for k,v in scope.get('headers',[]) if k==b'cookie']
            browser=[item.strip().split('=',1)[1] for header in cookies for item in header.split(';')
                     if item.strip().startswith(FLOW_COOKIE+'=')]
            # Provider metadata is bounded and ignored, never identity or session
            # authority. A mixed error/success response or duplicate stays invalid.
            if (len(values)!=len(pairs) or not {'code','state'} <= values.keys()
                    or {'error','error_description','error_uri'} & values.keys()
                    or len(browser)!=1 or len(browser[0])!=43
                    or any(not values[k] for k in ('code','state','iss') if k in values)):
                raise ControlError('control_input')
            stage='admission'
            headers=dict(scope['headers'])
            uri='https://'+headers[b'host'].decode('ascii')+scope['path']
            from ..core.auth_oidc_flows import store_flow_callback, store_flow_owned
            human = runtime.native.human
            result = await store_flow_owned(human, store_flow_callback(human, values['state'], browser[0], values['code'], uri, values.get('iss')))
            if result.get('step_up')=='confirmed':
                # This ID correlates a successful return with the initiating tab;
                # neither the OAuth state nor any session credential is exposed.
                from .browser import response
                target = '/?step_up_return=' + result['flow_id']
                return await response(send,303,{},[(b'location',target.encode('ascii'))])
            delivery=result if 'cookie' in result else None
            if delivery is not None:
                from .browser import response,session_cookies,RETURN,decode_return
                from .browser_transport import cookie
                try:
                    # #1264: a login started from the OAuth consent page goes back to it.
                    target=decode_return(cookie(scope,RETURN,required=False))
                except (ControlError,ValueError):
                    target=None
                # The correlation cookie is never cleared here (R1-F4): by the time this response
                # lands, a newer tab may own it. This attempt is consumed and cannot be replayed;
                # the cookie expires by itself after five minutes.
                cookies=[*session_cookies(delivery),
                    (b'set-cookie',(RETURN+'=; Secure; HttpOnly; SameSite=Lax; Path=/; Max-Age=0').encode()),
                    (b'set-cookie',b'livemem_auth=; Secure; HttpOnly; SameSite=Strict; Path=/; Max-Age=0')]
                if target is None:
                    await response(send,303,{},[(b'location',b'/'),*cookies])
                else:
                    # A same-origin document navigation carries the new Strict cookie.
                    await continue_page(send,target,cookies)
                from ..core.auth_oidc_flows import store_schedule_personal
                if scope.get('_auth17_defer_post_response'):
                    scope['_auth17_post_response'] = lambda: store_schedule_personal(runtime.native.human, delivery)
                else:
                    store_schedule_personal(runtime.native.human, delivery)
                return
            return await respond(send,200,result)
        except (ValueError,IdentityValidationError) as exc:
            return await refuse(400,'auth_runtime_input','expired' if stage=='input' else 'inaccessible',exc)
        except ControlError as exc:
            from ..core.auth_oidc_flows import TenantMembershipRequired
            if isinstance(exc, TenantMembershipRequired):
                return await refuse(403, 'tenant_membership_required', 'inaccessible', exc)
            code=str(exc)
            status=400 if code=='control_input' else 403 if code=='control_authority' else 503
            reported=values.get('error')
            kind=('cancelled' if reported=='access_denied' else 'unavailable' if reported else
                  'expired' if code in ('control_input','control_authority') else 'unavailable')
            return await refuse(status,code,kind,exc)
        except RuntimeRefusal as exc:
            if str(exc) == 'auth_runtime_authority':
                return await refuse(403,'control_authority','inaccessible',exc)
            return await refuse(503,'auth_runtime_state','unavailable',exc)
        except (SecretRefusal,FetchRefusal,StoreError) as exc:
            return await refuse(503,'auth_runtime_state','unavailable',exc)
