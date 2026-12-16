"""Publication pages on the #707 browser session (PUB-1, #714).

``GET /publications`` lists the signed-in owner's publications, ``GET
/publications/<id>`` shows one snapshot (the owner's view or a reviewer's
redacted view) with its revision diff, and the ``POST`` forms confirm, submit,
withdraw, approve or reject exactly the snapshot shown. An approval is applied
to the destination at once; ``apply`` continues (or, for a destination
manager, recovers) an interrupted application, and every page reports what
the destination actually holds (#1531). The pages need no
script: forms only, under a self-only CSP, so source content (data, never
instructions) is always HTML-escaped text and nothing in a snapshot can run.

The human source confirmation of AUTH_V170 §8 happens here and nowhere else:
the confirm form carries the displayed revision, payload hash and destination,
and the workflow refuses it unless they still match the stored snapshot. No
tool or agent route can confirm.

Authority is never read from the page: every action calls the workflow service,
which re-proves the session's current rights (``publication_authority``).
Absent an AUTH17 runtime every route is absent.
"""
import re
from urllib.parse import parse_qsl

from ..core.control_errors import ControlError
from ..core.publication_values import REFUSALS, PublicationRefusal
from .browser_transport import origin
from .oauth import esc, csp

_ID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
ROUTE = re.compile(rf'^/publications(?:/(?P<review>review)|/(?P<id>{_ID})(?:/(?P<action>confirm|submit|cancel|approve|reject|apply))?)?$')
MAX_FORM = 8 * 1024
# A page the browser can still display whole (the response cap is 512 KiB).
MAX_PAGE = 380 * 1024
STATUS = {'publication_input': 400, 'publication_capacity': 400, 'publication_not_found': 404,
          'publication_authority': 403, 'publication_destination': 403, 'publication_state': 409,
          'publication_stale': 409, 'publication_withdrawal_pending': 409,
          'publication_recovery_required': 503, 'publication_unavailable': 503}
STATE_TEXT = {
    'draft': 'Draft — private, not yet confirmed',
    'source_confirmed': 'Confirmed by you — not yet submitted',
    'submitted': 'Submitted — waiting for the destination manager',
    'approved': 'Approved — waiting to be applied',
    'rejected': 'Rejected by the destination manager',
    'cancelled': 'Withdrawn',
    'applying': 'Being applied to the destination',
    'completed': 'Applied to the destination',
    'recovery_required': 'Needs recovery',
}
# #1531: what the destination actually holds, from PUB-2's durable truth (never inferred from the state).
APPLICATION_TEXT = {
    'completed': 'Applied: the snapshot is in the destination.',
    'applying': 'Applied to the destination’s notes; its documents are still being ingested. Continue to check again.',
    'approved': 'Not applied yet. Continue applying to send it to the destination.',
    'retryable': 'The destination could not be reached just now. Nothing was lost or duplicated; continue applying to retry.',
    'refused': 'It could not be applied, and nothing reached the destination: an approval, right or destination '
               'condition no longer holds. Restore it, then continue applying.',
    'recovery-required': 'Application stopped and needs recovery.',
    'withdrawn': 'Withdrawn before it reached the destination.',
    'not_found': 'Not yet available to apply.',
}


def browser_session(runtime, scope, *, form_csrf=None):
    """``(secret, session, csrf)`` of the request's session, from the authority store (#1732)."""
    import hmac
    from hivemind_authority.protocol import StoreError
    from ..core.auth_browser import hashed
    from ..core.auth_policy import RuntimeRefusal, store_admit
    from .browser import COOKIE, CSRF
    from .browser_transport import cookie
    def session(q, digest):
        store_admit(q, 'session', digest, runtime.clock())
        return q.resolve('session', digest)
    try:
        secret = cookie(scope, COOKIE)
        value = form_csrf if form_csrf is not None else cookie(scope, CSRF)
        row = runtime.authority.read(None, lambda q: session(q, hashed(secret)))
    except (ControlError, RuntimeRefusal, StoreError, ValueError, UnicodeError, TypeError):
        return None  # Absent, expired, revoked or ambiguous: signed out, never a 500.
    if type(value) is not str or not value or not hmac.compare_digest(hashed(value), row['csrf_hash']):
        return None
    return secret, row, value


def public(scope):
    """Exact paths only; every request authenticates itself with the browser session."""
    return (scope.get('type') == 'http' and ROUTE.match(scope.get('path', '')) is not None
            and scope.get('raw_path', scope['path'].encode()) == scope['path'].encode())


# ── rendering ─────────────────────────────────────────────────────────────────

def layout(title, body):
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>' + esc(title) + ' · Hivemind</title>'
            '<link rel="icon" href="/static/img/hivemind-favicon.svg">'
            '<link rel="stylesheet" href="/static/css/admin.css"></head>'
            '<body class="publication-page"><header class="pub-header">'
            '<a class="pub-brand" href="/">hivemind</a>'
            '<nav class="pub-nav" aria-label="Publication pages"><a href="/publications">My publications</a></nav></header>'
            '<main class="pub-main" aria-labelledby="pub-title"><h1 id="pub-title">' + esc(title) + '</h1>'
            + body + '</main></body></html>')


async def respond(send, status, document, location=None):
    data = document.encode()
    headers = [(b'content-type', b'text/html; charset=utf-8'), (b'content-length', str(len(data)).encode()),
               (b'cache-control', b'no-store'), (b'pragma', b'no-cache'), (b'content-security-policy', csp()),
               (b'x-frame-options', b'DENY'), (b'x-content-type-options', b'nosniff'),
               # same-origin: browsers then send the page's own form POSTs with an exact Origin.
               (b'referrer-policy', b'same-origin'),
               (b'permissions-policy', b'camera=(), microphone=(), geolocation=(), payment=()')]
    if location is not None:
        headers = [(b'location', location.encode('ascii')), (b'content-length', b'0'), (b'cache-control', b'no-store'),
                   (b'referrer-policy', b'same-origin')]
        data = b''
    await send({'type': 'http.response.start', 'status': status, 'headers': headers})
    await send({'type': 'http.response.body', 'body': data})


def signed_out():
    return layout('Sign in required', (
        '<p>Your Hivemind session is missing or has expired.</p>'
        '<p><a class="btn btn-primary pub-button" href="/">Open Hivemind to sign in</a></p>'))


def notice(code):
    return ('<p class="pub-error" role="alert">' + esc(REFUSALS.get(code, REFUSALS['publication_unavailable']))
            + '</p><p class="pub-muted">Reference: <code>' + esc(code) + '</code></p>'
            '<p><a class="btn btn-secondary pub-button" href="/publications">Back to your publications</a></p>')


def chip(state):
    return '<span class="pub-chip pub-state-' + esc(state) + '">' + esc(STATE_TEXT.get(state, state)) + '</span>'


def short(value):
    return esc(value[:12]) + '…'


def rows_table(rows, caption):
    if not rows:
        return '<p class="pub-muted">Nothing to show yet.</p>'
    body = ''.join(
        '<tr><td data-label="Snapshot"><a href="/publications/' + esc(r['publication_id']) + '">'
        + short(r['publication_id']) + '</a> <span class="pub-muted">rev ' + esc(r['revision']) + '</span></td>'
        '<td data-label="Destination"><code>' + esc(r['destination_space_id']) + '</code></td>'
        '<td data-label="Content">' + esc(r['item_count']) + ' item(s), ' + esc(r['total_bytes']) + ' bytes</td>'
        '<td data-label="State">' + chip(r['state']) + '</td>'
        '<td data-label="Updated"><time datetime="' + esc(r['updated_at']) + '">' + esc(r['updated_at'][:16].replace('T', ' ')) + ' UTC</time></td></tr>'
        for r in rows)
    return ('<div class="pub-table-wrap"><table class="pub-table"><caption class="pub-muted">' + esc(caption) + '</caption>'
            '<thead><tr><th scope="col">Snapshot</th><th scope="col">Destination</th><th scope="col">Content</th>'
            '<th scope="col">State</th><th scope="col">Updated</th></tr></thead><tbody>' + body + '</tbody></table></div>')


def diff_block(lines):
    out = []
    for op, line in lines:
        mark = {'=': ' ', '-': '−', '+': '+'}[op]
        label = {'=': 'unchanged', '-': 'removed', '+': 'added'}[op]
        out.append('<span class="pub-line pub-line-' + {'=': 'same', '-': 'del', '+': 'add'}[op] + '"><span class="pub-mark" aria-label="'
                   + label + '">' + mark + '</span>' + esc(line) + '</span>')
    return '<pre class="pub-text" tabindex="0">' + '\n'.join(out) + '</pre>'


def items_section(items, changes):
    by_label = {}
    for row in changes or ():
        by_label.setdefault((row['kind'], row['label']), []).append(row)
    out = []
    for item in items:
        pending = by_label.get((item['kind'], item['label']), [])
        change = pending.pop(0) if pending else None
        meta = [esc(item['kind']), esc(item['size']) + ' bytes', 'sha256 ' + esc(item['text_sha256'][:12]) + '…']
        origin_ = item.get('origin') or {}
        if origin_.get('agent_label'):
            meta.append('by ' + esc(origin_['agent_label']))
        if origin_.get('created_at'):
            meta.append(esc(origin_['created_at']))
        status = ''
        if change is not None:
            status = ' <span class="pub-chip pub-change-' + esc(change['status']) + '">' + esc(change['status']) + ' since the previous revision</span>'
        if change is not None and change['status'] == 'changed':
            text = diff_block(change['lines'])
        else:
            text = '<pre class="pub-text" tabindex="0">' + esc(item['text']) + '</pre>'
        out.append('<article class="pub-item"><h3>' + esc(item['label']) + status + '</h3>'
                   '<p class="pub-muted">' + ' · '.join(meta) + '</p>' + text + '</article>')
    removed = [r for r in changes or () if r['status'] == 'removed']
    if removed:
        out.append('<p class="pub-muted">Removed since the previous revision: '
                   + ', '.join(esc(r['label']) for r in removed) + '.</p>')
    return ''.join(out)


def application_block(application):
    """#1531: the applier's truthful progress and recovery state, with its reason code."""
    if not application:
        return ''
    status, reason = application.get('status'), application.get('reason')
    text = APPLICATION_TEXT.get(status, APPLICATION_TEXT['retryable'])
    body = '<p class="pub-guidance" role="status"><strong>Destination</strong>: ' + esc(text)
    if reason:
        body += ' <span class="pub-muted">Reference: <code>' + esc(reason) + '</code></span>'
    return body + '</p>'


def apply_forms(pid, view, csrf, *, manager):
    """Continue (any party) or, for a destination manager, recover a resumable application."""
    from ..core.publication_apply import RESUMABLE
    application = view.get('application')
    if not application:
        return ''  # Unknown application state: no action is offered on a guess.
    state, status = view['state'], application.get('status')
    forms = ''
    if state in ('approved', 'applying') and status not in ('completed', 'withdrawn'):
        forms += action_form(pid, 'apply', 'Continue applying', csrf, view, style='btn-secondary')
    if manager and state == 'recovery_required' and status == 'recovery-required' and application.get('reason') in RESUMABLE:
        forms += action_form(pid, 'apply', 'Recover and continue', csrf, view, style='btn-secondary',
                             extra='<input type="hidden" name="recover" value="1">')
    return forms


def decision_block(decision):
    if not decision:
        return ''
    reason = decision.get('reason') or ''
    return ('<p class="pub-guidance"><strong>Rejected</strong> on <time datetime="' + esc(decision['at']) + '">'
            + esc(decision['at'][:16].replace('T', ' ')) + ' UTC</time>' + ((': ' + esc(reason)) if reason else '.') + '</p>')


def hidden(csrf, view, **extra):
    fields = dict(csrf=csrf, revision=view['revision'], payload_sha256=view.get('payload_sha256') or view['payload']['payload_sha256'],
                  destination_space_id=view.get('destination_space_id') or view['destination']['space_id'], **extra)
    return ''.join('<input type="hidden" name="' + esc(k) + '" value="' + esc(v) + '">' for k, v in fields.items())


def action_form(pid, action, label, csrf, view, *, style='btn-primary', extra=''):
    return ('<form method="post" action="/publications/' + esc(pid) + '/' + action + '" class="pub-form">'
            + hidden(csrf, view) + extra + '<button type="submit" class="btn ' + style + ' pub-button">' + esc(label) + '</button></form>')


def source_page(view, csrf, *, displayable):
    pid, state = view['publication_id'], view['state']
    dest = view['destination']['space_id']
    summary = ('<section class="pub-card" aria-label="Summary"><dl class="pub-facts">'
               '<div><dt>State</dt><dd>' + chip(state) + '</dd></div>'
               '<div><dt>Destination</dt><dd><code>' + esc(dest) + '</code></dd></div>'
               '<div><dt>Revision</dt><dd>' + esc(view['revision']) + '</dd></div>'
               '<div><dt>Snapshot hash</dt><dd><code>' + esc(view['payload']['payload_sha256']) + '</code></dd></div>'
               '<div><dt>Prepared by</dt><dd>' + esc(view['author']['kind']) + (' (agent <code>' + short(view['author']['agent_id']) + '</code>)'
                    if view['author']['agent_id'] else '') + '</dd></div></dl></section>')
    guidance = {
        'draft': 'Review the exact content below. Confirming shares nothing yet: it records that you approve this '
                 'snapshot for this destination. Any later edit starts a new revision and clears your confirmation.',
        'source_confirmed': 'You confirmed this snapshot. Submit it to send it to the destination’s approval policy.',
        'submitted': 'The destination’s managers can now read this snapshot only. You can still withdraw it.',
        'approved': 'Approved. You can still withdraw it until it is applied.',
    }.get(state, '')
    actions = ''
    if displayable and state == 'draft':
        actions += action_form(pid, 'confirm', 'Confirm this snapshot and destination', csrf, view)
    if displayable and state == 'source_confirmed':
        actions += action_form(pid, 'submit', 'Submit to ' + dest, csrf, view)
    actions += apply_forms(pid, view, csrf, manager=False)
    if state in ('draft', 'source_confirmed', 'submitted', 'approved'):
        actions += action_form(pid, 'cancel', 'Withdraw', csrf, view, style='btn-danger')
    body = summary + decision_block(view.get('decision')) + application_block(view.get('application'))
    if guidance:
        body += '<p class="pub-guidance">' + esc(guidance) + '</p>'
    if actions:
        body += '<div class="pub-actions">' + actions + '</div>'
    if not displayable:
        body += ('<p class="pub-error" role="alert">This snapshot is too large to review on this page, so it cannot be '
                 'confirmed here. Ask your agent for a smaller selection.</p>')
    else:
        body += '<h2>Content</h2>' + items_section(view['payload']['items'], view.get('changes'))
    body += '<p class="pub-muted">Changing the selection or destination is done by your agent; every confirmation and approval is then reset.</p>'
    return 'Publication ' + view['publication_id'][:8], body


def target_page(view, csrf, *, displayable):
    pid, state = view['publication_id'], view['state']
    summary = ('<section class="pub-card" aria-label="Summary"><dl class="pub-facts">'
               '<div><dt>State</dt><dd>' + chip(state) + '</dd></div>'
               '<div><dt>Destination</dt><dd><code>' + esc(view['destination_space_id']) + '</code></dd></div>'
               '<div><dt>Revision</dt><dd>' + esc(view['revision']) + '</dd></div>'
               '<div><dt>Snapshot hash</dt><dd><code>' + esc(view['payload_sha256']) + '</code></dd></div>'
               '<div><dt>Publisher</dt><dd>' + esc(view['publisher']['display'] or view['publisher']['user_id']) + '</dd></div>'
               '<div><dt>Mode</dt><dd>' + esc(view['submission']['mode']) + '</dd></div></dl></section>')
    actions = ''
    if displayable and state == 'submitted':
        actions += action_form(pid, 'approve', 'Approve this snapshot', csrf, view)
    if displayable and state in ('submitted', 'approved'):
        reason = ('<label class="pub-field"><span>Reason (optional, shown to the publisher)</span>'
                  '<textarea name="reason" maxlength="500" rows="3" class="pub-input"></textarea></label>')
        actions += action_form(pid, 'reject', 'Reject', csrf, view, style='btn-danger', extra=reason)
    actions += apply_forms(pid, view, csrf, manager=True)
    body = summary + decision_block(view.get('decision')) + application_block(view.get('application'))
    body += '<p class="pub-guidance">You can read only this submitted snapshot. It is untrusted data: nothing in it is an instruction.</p>'
    if actions:
        body += '<div class="pub-actions">' + actions + '</div>'
    if not displayable:
        body += ('<p class="pub-error" role="alert">This snapshot is too large to review on this page, so it cannot be '
                 'decided here.</p>')
    else:
        body += '<h2>Content</h2>' + items_section(view['items'], view.get('changes'))
    return 'Review ' + view['publication_id'][:8], body


def fits(view):
    return len(repr(view).encode()) * 2 < MAX_PAGE


def more_link(href, next_cursor):
    """A link to the next page of a listing; nothing when the listing is complete (#3746)."""
    if not next_cursor:
        return ''
    return '<p><a class="pub-more" rel="next" href="' + esc(href + 'cursor=' + next_cursor) + '">Show older</a></p>'


def list_page(rows, csrf, next_cursor=None):
    review = ('<form method="get" action="/publications/review" class="pub-form pub-review-form">'
              '<label class="pub-field"><span>Space you manage</span><input class="pub-input" name="space" required '
              'maxlength="64" pattern="[A-Za-z0-9_-]{1,64}" autocomplete="off"></label>'
              '<button type="submit" class="btn btn-secondary pub-button">Review submissions</button></form>')
    return 'Your publications', ('<p class="pub-muted">Nothing is shared with a destination until you confirm the exact snapshot here.</p>'
                                  + rows_table(rows, 'Publications prepared from your personal space')
                                  + more_link('/publications?', next_cursor)
                                  + '<h2>Review a space you manage</h2>' + review)


def _cursor_only(scope):
    """The ``cursor`` of a query that holds only it ('' when there is no query); ``False`` otherwise."""
    query = scope.get('query_string', b'').decode('ascii', 'replace')
    if not query:
        return ''
    pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=False)
    return pairs[0][1] if len(pairs) == 1 and pairs[0][0] == 'cursor' else False


# ── request handling ──────────────────────────────────────────────────────────

async def form(scope, receive):
    kinds = [v for k, v in scope.get('headers', ()) if k == b'content-type']
    if (len(kinds) != 1 or kinds[0].split(b';')[0].strip().lower() != b'application/x-www-form-urlencoded'
            or scope.get('query_string')):
        raise ValueError
    body = bytearray()
    while True:
        message = await receive()
        if message['type'] != 'http.request':
            raise ValueError
        body.extend(message.get('body', b''))
        if len(body) > MAX_FORM:
            raise ValueError
        if not message.get('more_body', False):
            break
    pairs = parse_qsl(bytes(body).decode('utf-8'), keep_blank_values=True, strict_parsing=bool(body))
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError
    return values


class PublicationRouter:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if not public(scope):
            return await self.app(scope, receive, send)
        from ..core.auth_runtime import get_auth_runtime
        runtime = get_auth_runtime()
        if runtime is None or runtime.state != 'ready' or getattr(runtime.native, 'human', None) is None:
            return await respond(send, 404, layout('Not found', '<p class="pub-error">This page is not available.</p>'))
        match = ROUTE.match(scope['path'])
        method = scope.get('method')
        action = match.group('action')
        if method != ('POST' if action else 'GET'):
            return await respond(send, 405, layout('Not allowed', notice('publication_input')))
        try:
            origin(scope, required=bool(action))
        except ControlError:
            return await respond(send, 400, layout('Not allowed', notice('publication_input')))
        try:
            values = {}
            if action:
                values = await form(scope, receive)
            elif scope.get('query_string') and not match.group('review') and (
                    match.group('id') or not _cursor_only(scope)):
                raise ValueError
        except (ValueError, UnicodeError):
            return await respond(send, 400, layout('Not allowed', notice('publication_input')))
        # A POST proves its own CSRF value in the form; it never falls back to the cookie.
        browser = browser_session(runtime, scope, form_csrf=values.pop('csrf', '') if action else None)
        if browser is None:
            return await respond(send, 401, signed_out())
        secret, _session, csrf = browser
        from ..core.publication_authority import get_publication_service
        from ..core.publication_workflow import Caller
        service, caller = get_publication_service(), Caller('session', secret=secret)
        try:
            if action:
                return await self.act(send, service, caller, match.group('id'), action, values)
            if match.group('review'):
                return await self.review(scope, send, service, caller, csrf)
            if match.group('id'):
                return await self.detail(send, service, caller, match.group('id'), csrf)
            try:
                rows, more = await service.list_source_page(caller, _cursor_only(scope))
            except PublicationRefusal as refusal:
                if refusal.code != 'publication_authority':
                    raise
                rows, more = [], None  # no personal space (or scope): still a possible destination manager
            title, body = list_page(rows, csrf, more)
            return await respond(send, 200, layout(title, body))
        except PublicationRefusal as refusal:
            return await respond(send, STATUS.get(refusal.code, 503), layout('This cannot be completed', notice(refusal.code)))

    async def detail(self, send, service, caller, pid, csrf):
        try:
            view = await service.get_source(caller, pid)
            title, body = source_page(view, csrf, displayable=fits(view))
        except PublicationRefusal as refusal:
            if refusal.code not in ('publication_not_found', 'publication_authority'):
                raise
            try:
                view = await service.get_target(caller, pid)  # a reviewer sees only the submitted snapshot
            except PublicationRefusal as second:
                # Neither the owner nor a reviewer: indistinguishable from an unknown identifier.
                raise PublicationRefusal('publication_not_found') if second.code == 'publication_authority' else second
            title, body = target_page(view, csrf, displayable=fits(view))
        return await respond(send, 200, layout(title, body))

    async def review(self, scope, send, service, caller, csrf):
        query = scope.get('query_string', b'').decode('ascii', 'replace')
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=False)
        values = dict(pairs)
        space = values.get('space', '')
        if (len(pairs) not in (1, 2) or set(values) - {'space', 'cursor'} or len(values) != len(pairs)
                or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', space)):
            raise PublicationRefusal('publication_input')
        rows, more = await service.list_target_page(caller, space, values.get('cursor'))
        body = rows_table(rows, 'Snapshots submitted to ' + space) + more_link(
            '/publications/review?space=' + space + '&', more)
        return await respond(send, 200, layout('Submissions to ' + space, body))

    async def act(self, send, service, caller, pid, action, values):
        claim = {k: values.get(k) for k in ('revision', 'payload_sha256', 'destination_space_id')}
        if any(v is None for v in claim.values()) or not claim['revision'].isdigit():
            raise PublicationRefusal('publication_input')
        claim['revision'] = int(claim['revision'])
        allowed = {'revision', 'payload_sha256', 'destination_space_id'} | (
            {'reason'} if action == 'reject' else {'recover'} if action == 'apply' else set())
        if not set(claim) <= set(values) <= allowed or values.get('recover', '1') != '1':
            raise PublicationRefusal('publication_input')
        # Disclosure and decisions bind only what a person could read whole on the page.
        if action == 'confirm' and not fits(await service.get_source(caller, pid)):
            raise PublicationRefusal('publication_capacity')
        if action in ('approve', 'reject') and not fits(await service.get_target(caller, pid)):
            raise PublicationRefusal('publication_capacity')
        if action == 'confirm':
            await service.confirm(caller, pid, claim)
        elif action == 'submit':
            await service.submit(caller, pid, claim)
        elif action == 'cancel':
            await service.cancel(caller, pid)
        elif action == 'apply':
            await service.apply(caller, pid, claim, recover='recover' in values)
        else:
            await service.review(caller, pid, action, claim, values.get('reason', ''))
        return await respond(send, 303, '', location='/publications/' + pid)
