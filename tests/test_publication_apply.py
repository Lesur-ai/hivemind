"""PUB-2 (#715): apply and resume an approved personal publication.

Actual AuthRuntime, B1 lane, SHORT commit tickets, conditional SDK effects and
native consolidation selection (``personal_app``); only the Graph LONG engine
is a fake, as protocol tests require. Approved revisions use PUB-1's agreed
canonical bytes, exactly as #714 writes them.
"""
import asyncio
import json
from hashlib import sha256
from uuid import uuid4

import pytest

from live_mem.core import publication as pub

TARGET = 'ordinary'


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf8')


def item(kind, label, text, **origin):
    data = text.encode('utf8')
    return dict(kind=kind, label=label, text=text, text_sha256=sha256(data).hexdigest(), size=len(data),
                origin=origin)


def approved_bytes(publication_id, user, *, by, mode='approval', agent=None, items=None, target=TARGET,
                   revision=1, at='2026-10-26T12:00:00.000000Z'):
    items = items if items is not None else [item('note', 'Decision', 'Use the shared queue.'),
                                             item('passage', 'Context', 'Passage from MID.')]
    kind = 'manager_approval' if mode == 'approval' else 'direct_policy'
    submitter = by if mode == 'direct' else dict(kind='user', id=user)
    return canonical(dict(version=1, publication_id=publication_id, revision=revision,
        destination_space_id=target, payload_sha256=sha256(canonical(dict(version=1, items=items))).hexdigest(),
        items=items, publisher=dict(user_id=user, agent_id=agent, display='Owner'),
        submission=dict(by=submitter, at=at, mode=mode),
        authorization=dict(kind=kind, by=by, at=at, policy_revision=1), approved_at=at))


def objects(p, prefix):
    return {k: v for k, v in p['f'].backend.objects.items() if k.startswith(prefix)}


@pytest.mark.parametrize('mutate', [
    lambda v: v.update(extra=1),
    lambda v: v['items'][0].update(size=1),
    lambda v: v['items'][0].update(text_sha256='0' * 64),
    lambda v: v['items'][0].update(text='a\x00b'),
    lambda v: v['items'][0].update(kind='bank'),
    lambda v: v['items'][0]['origin'].update(path='/private'),
    lambda v: v['submission'].update(mode='direct'),
    lambda v: v.update(approved_at='2026-10-26T12:00:01.000000Z'),
    lambda v: v.update(destination_space_id='_publications'),
    lambda v: v.update(items=[]),
])
def test_approved_codec_is_closed_and_hash_bound(mutate):
    pid, user = str(uuid4()), str(uuid4())
    value = json.loads(approved_bytes(pid, user, by=dict(kind='user', id=user)))
    pub.parse_approved(canonical(value), pid, 1)
    mutate(value)
    with pytest.raises(pub.PublicationError):
        pub.parse_approved(canonical(value), pid, 1)


def test_approved_codec_size_limits_and_canonical_bytes():
    pid, user = str(uuid4()), str(uuid4())
    by = dict(kind='user', id=user)
    raw = approved_bytes(pid, user, by=by)
    with pytest.raises(pub.PublicationError):
        pub.parse_approved(json.dumps(json.loads(raw), indent=1).encode(), pid, 1)
    with pytest.raises(pub.PublicationError):
        pub.parse_approved(raw.replace(b'"revision":1', b'"revision":1.0'), pid, 1)
    with pytest.raises(pub.PublicationError):
        pub.parse_approved(raw, pid, 2)
    with pytest.raises(pub.PublicationError):
        pub.parse_approved(approved_bytes(pid, user, by=by, items=[item('note', 'n', 'x' * (64 * 1024 + 1))]), pid, 1)
    document = item('document', 'd', 'x' * (200 * 1024))
    assert pub.parse_approved(approved_bytes(pid, user, by=by, items=[document]), pid, 1).documents == (0,)
    with pytest.raises(pub.PublicationError):
        pub.parse_approved(approved_bytes(pid, user, by=by, items=[document, item('document', 'e', 'y' * 60 * 1024)]),
                           pid, 1)


async def test_consolidation_guard_defers_until_the_exact_receipt_commits():
    pid = str(uuid4())
    user = str(uuid4())
    approved = pub.parse_approved(approved_bytes(pid, user, by=dict(kind='user', id=user)), pid, 1)
    key = pub.note_key(approved)
    content = pub.render_note(approved)
    committed = pub.encode(pub.committed_record(b'prepared', dict(
        publication_id=pid, revision=1, payload_sha256=approved.payload_sha256, note_key=key,
        note_body_sha256=pub.body_digest(content)))).decode()

    class Storage:
        def __init__(self, objects):
            self.objects = objects

        async def get(self, k):
            return self.objects.get(k)

    ordinary = dict(key=TARGET + '/live/x.md', content='---\nagent: "a"\n---\n\nplain')
    marked = dict(key=key, content=content)
    moved = dict(key=TARGET + '/live/y.md', content=content)
    invalid = dict(key=TARGET + '/live/z.md', content='---\npublication: {"id":1}\n---\n\nbad')
    notes = [ordinary, marked, moved, invalid]
    assert await pub.deferred_notes(Storage({}), TARGET, notes) == {key, moved['key'], invalid['key']}
    ready = Storage({pub.committed_key(TARGET, pid, 1): committed})
    assert await pub.deferred_notes(ready, TARGET, notes) == {moved['key'], invalid['key']}
    edited = dict(key=key, content=content.replace('Use the shared queue.', 'Edited.'))
    assert await pub.deferred_notes(ready, TARGET, [edited]) == {key}


# --- R1 remediation (#1340 review 1) -----------------------------------------

def test_graph_bridge_echoes_the_publication_binding_on_every_commit_ticket(monkeypatch):
    """R1-F1, Graph side: the closed caller accepts only a write+ingest binding and echoes it."""
    from mcp_memory.auth import native_reader
    caller = dict(agent_id=str(uuid4()), credential_id=str(uuid4()), association_revision=0, space_id=TARGET,
                  memory_id='m', level='write', ingest=True)
    bound = dict(caller, publication=dict(id=str(uuid4()), revision=1))
    assert native_reader.bridge_caller(json.dumps(bound).encode()) == bound
    for bad in (dict(bound, level='manage'), dict(bound, ingest=False), dict(bound, publication={'id': 'x'}),
                dict(bound, publication=dict(id=str(uuid4()), revision=0)), dict(bound, other=1)):
        with pytest.raises(native_reader.NativeReadRefusal):
            native_reader.bridge_caller(json.dumps(bad).encode())
    calls = []

    class Reader:
        worker_instance_id = str(uuid4())

        async def ticket(self, route, body):
            calls.append((route, body))
            return (dict(ticket_id=str(uuid4()), issued_at_utc='2026-10-26T12:00:00.000000Z')
                    if route == 'register' else dict(decision='allowed'))

    monkeypatch.setattr(native_reader, '_reader', Reader())
    asyncio.run(native_reader.caller_commit(bound).open())
    assert [(r, b.get('publication')) for r, b in calls] == [('register', bound['publication']),
                                                             ('check', bound['publication'])]
    calls.clear()
    asyncio.run(native_reader.caller_commit(caller).open())
    assert all('publication' not in b for _, b in calls)


def test_text_documents_never_select_a_binary_extractor():
    """R1-F5: the final suffix is always a text parser, through Graph's real extractor."""
    from mcp_memory.server import _extract_text
    pid, user = str(uuid4()), str(uuid4())
    text = 'Quarterly report\n\nPlain UTF-8 snapshot.'
    items = [item('document', label, text) for label in ('report.pdf', 'brief.DOCX', 'notes.txt', 'plain', '../x.md')]
    approved = pub.parse_approved(approved_bytes(pid, user, by=dict(kind='user', id=user), items=items), pid, 1)
    names = [pub.document_filename(approved, i) for i in approved.documents]
    assert names == ['00-report.pdf.md', '01-brief.DOCX.md', '02-notes.txt', '03-plain.md', '04-x.md']
    for name in names:
        assert _extract_text(text.encode(), name) == text


# --- R2 remediation (#1340 review 2) -----------------------------------------

# --- R3 remediation (#1340 review 3) -----------------------------------------

# --- #1531: approval as authority, through the PUB-1 workflow ---------------
