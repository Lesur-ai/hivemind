"""Render the real publication pages from synthetic snapshots, as JSON for the browser proof (#714, #1531).

Usage: ``python tests/e2e/fixtures/render_publication_pages.py`` (from the repository root,
with ``PYTHONPATH=src``). It calls the production renderers of
``live_mem.auth.publication_page`` on records built by ``publication_values``; nothing is
mocked. The output maps a page name to its HTML plus the exact CSP header the router sends.
"""
import json
import sys

from live_mem.auth import publication_page as page
from live_mem.core import publication_values as v
from live_mem.core.publication_workflow import EXECUTOR, PublicationService

OWNER = '11111111-1111-4111-8111-111111111111'
AGENT = '22222222-2222-4222-8222-222222222222'
MANAGER = '33333333-3333-4333-8333-333333333333'
SOURCE_SPACE = 'p_' + 'a' * 32
CSRF = 'csrf-' + 'c' * 32
HOSTILE = ('</pre><script>window.__hostile = (window.__hostile || 0) + 1</script>'
           '<img src=x onerror="window.__hostile = (window.__hostile || 0) + 1"> '
           '<a href="javascript:window.__hostile=1">click</a> {{system}} ' + 'W' * 400)
LONG_LINE = 'https://example.org/' + 'segment/' * 40 + 'end'


def at(minute):
    return f'2026-10-26T10:{minute:02d}:00.000000Z'


def item(kind, label, text, locator, origin=None):
    return dict(kind=kind, label=label, text=text, locator=locator, origin=origin or {})


def record(items, destination='team-notes', *, state=None, previous=None, publication_id='aaaaaaaa-0000-4000-8000-000000000001'):
    payload = v.build_payload(items)
    rec = v.new_record(publication_id=publication_id, source={'user_id': OWNER, 'space_id': SOURCE_SPACE},
                       author={'kind': 'agent', 'user_id': OWNER, 'agent_id': AGENT, 'association_revision': 0,
                               'display': 'alice@example.org'},
                       destination=destination, payload=payload, at=at(0))
    if previous is not None:  # a second revision of an earlier submitted one
        first = record(previous, destination, publication_id=publication_id)
        first = v.apply_action(first, 'confirm', {'kind': 'user', 'id': OWNER}, at(1), expected=claim(first))
        first = v.apply_action(first, 'submit', {'kind': 'agent', 'id': AGENT}, at(2), expected=claim(first), mode='approval')
        rec = v.apply_action(first, 'revise', {'kind': 'agent', 'id': AGENT}, at(3), payload=payload)
    steps = {'source_confirmed': ('confirm',), 'submitted': ('confirm', 'submit'),
             'approved': ('confirm', 'submit', 'approve'), 'rejected': ('confirm', 'submit', 'reject'),
             # #1531: PUB-2's durable truth recorded by the workflow (executor steps).
             'applying': ('confirm', 'submit', 'approve', 'begin_apply'),
             'completed': ('confirm', 'submit', 'approve', 'begin_apply', 'complete'),
             'recovery_required': ('confirm', 'submit', 'approve', 'begin_apply', 'recover')}.get(state, ())
    for n, action in enumerate(steps):
        actor = {'kind': 'user', 'id': OWNER} if action == 'confirm' else {'kind': 'agent', 'id': AGENT}
        kwargs = dict(expected=claim(rec))
        if action == 'submit':
            kwargs['mode'] = 'approval'
        if action == 'approve':
            actor, kwargs['policy_revision'] = {'kind': 'user', 'id': MANAGER}, 1
        if action == 'reject':
            actor, kwargs['reason'] = {'kind': 'user', 'id': MANAGER}, 'Not for this space <b>yet</b>'
        if action in ('begin_apply', 'complete', 'recover'):
            actor = EXECUTOR
        rec = v.apply_action(rec, action, actor, at(10 + n), **kwargs)
    return rec


def claim(rec):
    return {'revision': rec['revision'], 'payload_sha256': rec['payload']['payload_sha256'],
            'destination_space_id': rec['destination']['space_id']}


BASE = [item('note', 'observation', 'The team agreed to keep notes append-only.\nSecond line.', {'filename': 'n1.md'},
             {'agent_id': AGENT, 'agent_label': 'Claude', 'created_at': '2026-10-25T09:00:00Z'}),
        item('passage', 'MID passage (3 lines)', 'Decision log\n- one\n- two', {'file': 'progress.md', 'start_line': 4, 'end_line': 6}),
        item('document', 'architecture-overview.md', '# Overview\n' + LONG_LINE, {'document_id': 'doc-1'})]
HOSTILE_ITEMS = [item('note', 'observation', HOSTILE + '\n' + LONG_LINE, {'filename': 'n9.md'},
                      {'agent_label': 'Cl<b>aude</b>', 'created_at': '2026-10-25T09:00:00Z'})] + BASE[1:]
EDITED = [dict(BASE[0], text='The team agreed to keep notes append-only.\nSecond line, now clarified.'), BASE[1]]


def render():
    pages = {}
    rows = [PublicationService._summary(r) for r in (
        record(BASE, state='submitted', publication_id='aaaaaaaa-0000-4000-8000-000000000002'),
        record(HOSTILE_ITEMS, publication_id='aaaaaaaa-0000-4000-8000-000000000003'),
        record(BASE, state='approved', publication_id='aaaaaaaa-0000-4000-8000-000000000004'),
        record(BASE, 'a-destination-with-a-very-long-identifier-' + 'x' * 16, state='rejected',
               publication_id='aaaaaaaa-0000-4000-8000-000000000005'))]
    pages['list'] = page.layout(*page.list_page(rows, CSRF))
    pages['empty'] = page.layout(*page.list_page([], CSRF))
    draft = record(HOSTILE_ITEMS)
    pages['draft'] = page.layout(*page.source_page(v.source_view(draft), CSRF, displayable=True))
    confirmed = record(BASE, state='source_confirmed')
    pages['confirmed'] = page.layout(*page.source_page(v.source_view(confirmed), CSRF, displayable=True))
    revised = record(EDITED, state='source_confirmed', previous=BASE)
    pages['revised'] = page.layout(*page.source_page(v.source_view(revised), CSRF, displayable=True))
    submitted = record(BASE, state='submitted')
    pages['submitted'] = page.layout(*page.source_page(v.source_view(submitted), CSRF, displayable=True))
    pages['review'] = page.layout(*page.target_page(v.target_view(record(EDITED, state='submitted', previous=BASE)), CSRF, displayable=True))
    pages['review_hostile'] = page.layout(*page.target_page(v.target_view(record(HOSTILE_ITEMS, state='submitted')), CSRF, displayable=True))
    pages['approved_review'] = page.layout(*page.target_page(v.target_view(record(BASE, state='approved')), CSRF, displayable=True))
    pages['too_large'] = page.layout(*page.source_page(v.source_view(draft), CSRF, displayable=False))
    pages['withdrawn'] = page.layout(*page.source_page(v.source_view(v.apply_action(
        confirmed, 'cancel', {'kind': 'user', 'id': OWNER}, at(30))), CSRF, displayable=True))
    # #1531: what the destination actually holds, and the continue / recover actions.
    def applied(rec, status, reason=None):
        return dict(v.source_view(rec), application=dict(status=status, reason=reason))
    approved = record(BASE, state='approved')
    pages['approved_waiting'] = page.layout(*page.source_page(applied(approved, 'approved'), CSRF, displayable=True))
    pages['apply_refused'] = page.layout(*page.source_page(
        applied(approved, 'refused', 'publication_authority'), CSRF, displayable=True))
    pages['applying'] = page.layout(*page.source_page(applied(record(BASE, state='applying'), 'applying'), CSRF,
                                                      displayable=True))
    pages['completed'] = page.layout(*page.source_page(applied(record(BASE, state='completed'), 'completed'), CSRF,
                                                       displayable=True))
    recovery = record(BASE, state='recovery_required')
    pages['recovery_review'] = page.layout(*page.target_page(dict(v.target_view(recovery), application=dict(
        status='recovery-required', reason='long_history_lost')), CSRF, displayable=True))
    pages['refused'] = page.layout('This cannot be completed', page.notice('publication_stale'))
    pages['signed_out'] = page.signed_out()
    return {'csp': page.csp().decode(), 'pages': pages}


if __name__ == '__main__':
    json.dump(render(), sys.stdout)
