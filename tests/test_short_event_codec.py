"""P3-A (#1348): pure codecs of the durable SHORT event receipt lifecycle.

No storage, runtime or clock: the service tests live in
``test_short_event_receipts.py``. Closure cases are parametrized so each
record kind shares one oracle.
"""
import json
import re
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from live_mem.core import short_event as ev

AGENT = '7a1e2c3d-4b5f-4a6b-8c7d-9e0f1a2b3c4d'
DEPLOYMENT = '0b9f2e10-5a3c-4d7e-9f01-2a3b4c5d6e7f'
SPACE = 'ordinary'
STAMP = 1_790_000_000_000  # 2026-09 in ms; any value inside the grammar
UUID4 = '3f2504e0-4f89-4d3d-9a0c-0305e82c3301'


def event_id(ms=STAMP, uuid=UUID4):
    return f'v1:{ms}:{uuid}'


def payload(**kw):
    values = dict(category='observation', content='Use the shared queue.', tags='a, b')
    values.update(kw)
    return ev.parse_payload(**values)


# --- Event grammar -------------------------------------------------------------

def test_a_well_formed_event_id_binds_its_fixed_timestamp_and_digest():
    parsed = ev.parse_event_id(event_id())
    assert parsed.ms == STAMP and parsed.uuid == UUID4 and parsed.text == event_id()
    assert parsed.digest == sha256(event_id().encode()).hexdigest()


@pytest.mark.parametrize('value', [
    'v2:%d:%s' % (STAMP, UUID4),                      # unknown version
    'v1:%d:%s' % (STAMP // 10, UUID4),                # 12 digits
    'v1:%d0:%s' % (STAMP, UUID4),                     # 14 digits
    'v1:%d:%s' % (STAMP, UUID4.upper()),              # not canonical lowercase
    'v1:%d:%s' % (STAMP, '3f2504e0-4f89-1d3d-9a0c-0305e82c3301'),  # UUID version 1
    'v1:%d:%s' % (STAMP, '3f2504e0-4f89-4d3d-ca0c-0305e82c3301'),  # not RFC 4122 variant
    'v1:%d:%s\n' % (STAMP, UUID4),                    # trailing newline
    ' v1:%d:%s' % (STAMP, UUID4),
    'v1:%d:%s' % (10 ** 12 - 1, UUID4),               # below the 13-digit range
    'v1:0000000000000:%s' % UUID4,
    '', 'v1', None, 7, b'v1:%d:%s' % (STAMP, UUID4.encode()),
])
def test_a_malformed_event_id_is_refused_before_anything_else(value):
    with pytest.raises(ev.ReceiptError) as raised:
        ev.parse_event_id(value)
    assert str(raised.value) == 'invalid_request'


# --- Payload -----------------------------------------------------------------

def test_tags_use_the_existing_trim_and_drop_empty_rules_and_keep_order():
    assert payload(tags=' a, b ,, a ,').tags == ('a', 'b', 'a')
    assert payload(tags='').tags == () and payload(tags=',,').tags == ()


def test_content_whitespace_is_preserved_exactly():
    assert payload(content='  keep\n\ttabs \n').content == '  keep\n\ttabs \n'


@pytest.mark.parametrize('kw', [
    dict(category='unknown'), dict(category=''), dict(category=None), dict(category='Observation'),
    dict(content=None), dict(content=b'bytes'), dict(content='lone \ud800 surrogate'),
    dict(content='x' * 100_001),
    dict(tags=None), dict(tags=['a']), dict(tags=','.join('t%d' % i for i in range(65))),
    dict(tags='x' * 257),
])
def test_invalid_payloads_are_refused_before_admission(kw):
    with pytest.raises(ev.ReceiptError) as raised:
        payload(**kw)
    assert str(raised.value) == 'invalid_request'


def test_payload_limits_are_inclusive():
    assert len(payload(content='x' * 100_000).content) == 100_000
    assert len(payload(tags=','.join('t%d' % i for i in range(64))).tags) == 64
    assert payload(tags='x' * 256).tags == ('x' * 256,)


def test_the_request_digest_is_recomputed_and_binds_every_semantic_field():
    base = ev.request_digest(SPACE, event_id(), payload())
    assert base == ev.request_digest(SPACE, event_id(), payload())
    other_event = event_id(uuid=str(uuid4()))
    variants = {
        ev.request_digest('other', event_id(), payload()),
        ev.request_digest(SPACE, other_event, payload()),
        ev.request_digest(SPACE, event_id(), payload(category='decision')),
        ev.request_digest(SPACE, event_id(), payload(content='Use the shared queue. ')),
        ev.request_digest(SPACE, event_id(), payload(tags='b, a')),
    }
    assert base not in variants and len(variants) == 5
    assert re.fullmatch('[0-9a-f]{64}', base)


# --- Addresses -----------------------------------------------------------------

INCARNATION = sha256(b'incarnation').hexdigest()


def test_the_request_digest_equals_the_vectors_the_claude_code_plugin_checks_in_node():
    """P3-C (#1350): the plugin recomputes this digest in JavaScript before it trusts a receipt.

    The vectors were produced by this codec; ``integrations/claude-code/test/operations.test.mjs``
    checks the same file from the other side, so neither implementation can drift alone.
    """
    root = Path(__file__).resolve().parents[1]
    vectors_path = 'integrations/claude-code/test/fixtures/short-event-digest-vectors.json'
    # #3090: the plugin and its vectors are excluded from the public export. The
    # overlay's absence identifies that tree, so missing vectors still fail here.
    if not (root / 'release/public-overlay').is_dir():
        pytest.skip(f'{vectors_path} is private-only (absent from the public release tree)')
    vectors = json.loads((root / vectors_path).read_text('utf8'))
    assert len(vectors['cases']) >= 8
    for case in vectors['cases']:
        parsed = ev.parse_payload(case['category'], case['content'], case['tags'])
        assert list(parsed.tags) == case['normalized_tags'], case['name']
        assert ev.request_digest(case['space_id'], case['event_id'], parsed) == case['request_sha256'], case['name']
        canonical = ev.encode(dict(version=1, operation=ev.OPERATION, space_id=case['space_id'], event_id=case['event_id'],
                                   category=parsed.category, content=parsed.content, tags=list(parsed.tags)))
        assert canonical.decode('utf8') == case['canonical_json'], case['name']


def test_addresses_are_server_derived_under_the_incarnation_and_agent():
    digest = ev.parse_event_id(event_id()).digest
    prefix = f'{SPACE}/_short_write_receipts/v1/{INCARNATION}/'
    assert ev.namespace(SPACE) == f'{SPACE}/_short_write_receipts/'
    assert ev.root(SPACE, INCARNATION) == prefix
    assert ev.admission_key(SPACE, INCARNATION, AGENT, digest) == f'{prefix}{AGENT}/{digest}/admission.json'
    assert ev.terminal_key(SPACE, INCARNATION, AGENT, digest) == f'{prefix}{AGENT}/{digest}/terminal.json'
    assert ev.fence_key(SPACE, INCARNATION) == prefix + 'fence.json'


def test_inventory_keys_are_classified_and_anything_else_is_unrecognized():
    digest = sha256(b'e').hexdigest()
    root = ev.root(SPACE, INCARNATION)
    assert ev.classify(root, root + 'fence.json') == ('fence',)
    assert ev.classify(root, f'{root}{AGENT}/{digest}/admission.json') == ('admission', AGENT, digest)
    assert ev.classify(root, f'{root}{AGENT}/{digest}/terminal.json') == ('terminal', AGENT, digest)
    for key in (root + 'other.json', f'{root}{AGENT}/{digest}/note.md', f'{root}not-a-uuid/{digest}/admission.json',
                f'{root}{AGENT}/short/admission.json', f'{root}{AGENT}/{digest}/x/admission.json', root):
        assert ev.classify(root, key) is None


def test_the_note_id_and_key_are_deterministic_and_look_like_a_native_note():
    from live_mem.core.gc import _LIVE_NOTE_FILENAME_RE
    identifier = ev.note_id(DEPLOYMENT, SPACE, INCARNATION, AGENT, event_id())
    assert identifier == ev.note_id(DEPLOYMENT, SPACE, INCARNATION, AGENT, event_id())
    assert identifier != ev.note_id(DEPLOYMENT, SPACE, INCARNATION, AGENT, event_id(uuid=str(uuid4())))
    assert identifier != ev.note_id(DEPLOYMENT, SPACE, sha256(b'new').hexdigest(), AGENT, event_id())
    key = ev.note_key(SPACE, AGENT, 'observation', STAMP, identifier)
    assert re.fullmatch(_LIVE_NOTE_FILENAME_RE, key.removeprefix(f'{SPACE}/live/'))
    assert key.endswith(f'_{identifier}.md') and key.startswith(f'{SPACE}/live/2026')


# --- Note rendering --------------------------------------------------------------

def rendered(**kw):
    values = dict(space_id=SPACE, agent_id=AGENT, parsed=payload(), admitted_ms=STAMP,
                  marker=ev.marker_value(AGENT, ev.parse_event_id(event_id()).digest, INCARNATION))
    values.update(kw)
    return ev.render_note(**values)


def test_the_note_front_matter_matches_the_native_live_note_format():
    from live_mem.core.live_note_format import split_live_note_front_matter
    text = rendered()
    header, body = split_live_note_front_matter(text)
    lines = header.split('\n')
    assert lines[0].startswith('timestamp: "2026-') and lines[0].endswith('+00:00"')
    assert lines[1:5] == [f'agent: "{AGENT}"', 'category: "observation"', 'tags: ["a", "b"]', f'space_id: "{SPACE}"']
    assert lines[5].startswith('short_event: {') and len(lines) == 6
    assert body == 'Use the shared queue.'
    assert text.endswith('\n---\n\nUse the shared queue.')


def test_rendering_is_deterministic_and_exact_for_content():
    assert rendered() == rendered()
    assert rendered(parsed=payload(content=' a \n')).endswith('---\n\n a \n')
    assert rendered(admitted_ms=STAMP + 1) != rendered()


def test_the_rendered_note_can_be_labelled_natively_without_a_marker_clash():
    from types import SimpleNamespace
    from live_mem.core.auth_authorship import NoteAuthor, label_note, read_author
    agent = SimpleNamespace(agent_id=AGENT, association_kind='none', associated_principal_id=None,
                            association_revision=3, display_name='Claude')
    note_identifier = ev.note_id(DEPLOYMENT, SPACE, INCARNATION, AGENT, event_id())

    def author_for(agent, instance_id, note_id):  # Copy of the removed ledger helper (#1731).
        return NoteAuthor(2, note_id, agent.agent_id, 'agent', agent.agent_id, instance_id,
                          agent.association_kind, agent.associated_principal_id,
                          agent.association_revision, agent.display_name)
    labelled = label_note(rendered(), author_for(agent, DEPLOYMENT, note_identifier))
    assert read_author(labelled).note_id == note_identifier
    assert ev.note_marker(labelled) == ev.marker_value(AGENT, ev.parse_event_id(event_id()).digest, INCARNATION)
    assert ev.body_digest(labelled) == ev.body_digest(rendered())


# --- Marker --------------------------------------------------------------------

def test_an_ordinary_note_has_no_marker_and_a_marked_note_round_trips():
    ordinary = '---\ntimestamp: "2026-10-26T00:00:00+00:00"\nagent: "x"\ncategory: "todo"\ntags: []\nspace_id: "s"\n---\n\nbody'
    assert ev.note_marker(ordinary) is None and ev.note_marker('not a note') is None and ev.note_marker(None) is None
    digest = sha256(b'e').hexdigest()
    assert ev.note_marker(rendered(marker=ev.marker_value(AGENT, digest, INCARNATION))) == dict(
        v=1, agent_id=AGENT, event_sha256=digest, incarnation_sha256=INCARNATION)


@pytest.mark.parametrize('line', [
    'short_event: not json',
    'short_event: {"v":1}',
    'short_event: {"v":2,"agent_id":"%s","event_sha256":"%s","incarnation_sha256":"%s"}' % (AGENT, '0' * 64, INCARNATION),
    'short_event: {"v":1,"agent_id":"nope","event_sha256":"%s","incarnation_sha256":"%s"}' % ('0' * 64, INCARNATION),
    'short_event: {"v":1,"agent_id":"%s","event_sha256":"zz","incarnation_sha256":"%s"}' % (AGENT, INCARNATION),
    'short_event: {"v":1,"agent_id":"%s","event_sha256":"%s","incarnation_sha256":"%s","x":1}' % (AGENT, '0' * 64, INCARNATION),
    # Not the canonical byte form (spacing, key order).
    'short_event: {"v": 1, "agent_id":"%s","event_sha256":"%s","incarnation_sha256":"%s"}' % (AGENT, '0' * 64, INCARNATION),
    'short_event: {"agent_id":"%s","v":1,"event_sha256":"%s","incarnation_sha256":"%s"}' % (AGENT, '0' * 64, INCARNATION),
])
def test_a_malformed_marker_is_invalid_never_an_ordinary_note(line):
    text = f'---\ntimestamp: "t"\nagent: "x"\ncategory: "todo"\ntags: []\nspace_id: "s"\n{line}\n---\n\nbody'
    assert ev.note_marker(text) is ev.INVALID


def test_a_duplicated_marker_is_invalid():
    digest = sha256(b'e').hexdigest()
    line = ev.MARKER_LINE + ev.marker_text(ev.marker_value(AGENT, digest, INCARNATION))
    text = f'---\ntimestamp: "t"\nagent: "x"\ncategory: "todo"\ntags: []\nspace_id: "s"\n{line}\n{line}\n---\n\nbody'
    assert ev.note_marker(text) is ev.INVALID


# --- Records -------------------------------------------------------------------

def admission(**kw):
    parsed_event = ev.parse_event_id(event_id())
    values = dict(deployment_id=DEPLOYMENT, space_id=SPACE, incarnation=INCARNATION, agent_id=AGENT,
                  association_revision=2, event=parsed_event, request_sha256=sha256(b'r').hexdigest(),
                  note=dict(key=ev.note_key(SPACE, AGENT, 'observation', STAMP + 5,
                                            ev.note_id(DEPLOYMENT, SPACE, INCARNATION, AGENT, event_id())),
                            id=ev.note_id(DEPLOYMENT, SPACE, INCARNATION, AGENT, event_id()),
                            sha256=sha256(b'note').hexdigest(), body_sha256=sha256(b'body').hexdigest(), size=321),
                  admitted_ms=STAMP + 5)
    values.update(kw)
    return ev.admission_record(**values)


def expect(**kw):
    values = dict(deployment_id=DEPLOYMENT, space_id=SPACE, incarnation=INCARNATION, agent_id=AGENT,
                  event=ev.parse_event_id(event_id()))
    values.update(kw)
    return values


def test_an_admission_round_trips_with_its_derived_deadline_and_retention():
    record = admission()
    parsed = ev.parse_admission(ev.encode(record), **expect())
    assert parsed == record
    assert parsed['submit_deadline_ms'] == STAMP + ev.ADMISSION_WINDOW_MS
    assert parsed['terminal_min_ms'] == ev.MIN_RETENTION_MS
    assert len(ev.encode(record)) <= ev.MAX_ADMISSION_BYTES


@pytest.mark.parametrize('field', sorted(admission()))
def test_an_admission_must_carry_exactly_its_fields(field):
    record = admission()
    del record[field]
    with pytest.raises(ev.ReceiptError):
        ev.parse_admission(ev.encode(record), **expect())
    extra = dict(admission(), unexpected=1)
    with pytest.raises(ev.ReceiptError):
        ev.parse_admission(ev.encode(extra), **expect())


@pytest.mark.parametrize('mutate', [
    lambda r: r.update(version=2),
    lambda r: r.update(kind='hivemind.publication.prepared'),
    lambda r: r.update(operation='short_note_once/v2'),
    lambda r: r.update(deployment_id=str(uuid4())),
    lambda r: r.update(space_id='other'),
    lambda r: r.update(incarnation_sha256=sha256(b'x').hexdigest()),
    lambda r: r.update(agent_id=str(uuid4())),
    lambda r: r.update(event_id=event_id(uuid=str(uuid4()))),
    lambda r: r.update(event_sha256=sha256(b'x').hexdigest()),
    lambda r: r.update(association_revision=-1),
    lambda r: r.update(association_revision=True),
    lambda r: r.update(submit_deadline_ms=STAMP + 1),
    lambda r: r.update(terminal_min_ms=1),
    lambda r: r.update(request_sha256='short'),
    lambda r: r['note'].update(key=f'{SPACE}/live/x.md'),
    lambda r: r['note'].update(id=str(uuid4())),
    lambda r: r['note'].update(size=-1),
    lambda r: r['note'].update(extra=1),
    lambda r: r.update(admitted_at_ms=1.5),
], ids=lambda f: getattr(f, '__name__', 'case'))
def test_a_tampered_admission_is_refused(mutate):
    record = admission()
    mutate(record)
    with pytest.raises(ev.ReceiptError):
        ev.parse_admission(ev.encode(record), **expect())


def test_an_admission_copied_under_another_identity_is_refused():
    raw = ev.encode(admission())
    for kw in (dict(agent_id=str(uuid4())), dict(space_id='other'), dict(deployment_id=str(uuid4())),
               dict(incarnation=sha256(b'new').hexdigest()), dict(event=ev.parse_event_id(event_id(uuid=str(uuid4()))))):
        with pytest.raises(ev.ReceiptError):
            ev.parse_admission(raw, **expect(**kw))


def test_non_canonical_or_oversized_record_bytes_are_refused():
    raw = ev.encode(admission())
    pretty = json.dumps(json.loads(raw), indent=1).encode()
    for bad in (pretty, raw + b'\n', raw[:-1], b'', b'[]', raw.replace(b'"version":1', b'"version":1,"version":1')):
        with pytest.raises(ev.ReceiptError):
            ev.parse_admission(bad, **expect())
    with pytest.raises(ev.ReceiptError):
        ev.encode_bounded(dict(admission(), pad='x' * 5000), ev.MAX_ADMISSION_BYTES)


def committed(**kw):
    values = dict(admission_bytes=ev.encode(admission()), event=ev.parse_event_id(event_id()),
                  outcome='committed', settled_ms=STAMP + 9,
                  note=dict(key=admission()['note']['key'], sha256=sha256(b'note').hexdigest(),
                            body_sha256=sha256(b'body').hexdigest()),
                  evidence=dict(kind='note', etag='"abc123"'))
    values.update(kw)
    return ev.terminal_record(**values)


def test_a_committed_terminal_binds_its_admission_and_retains_for_the_minimum_period():
    record = committed()
    assert record['retention_until_ms'] == max(STAMP + 9 + ev.MIN_RETENTION_MS, STAMP + ev.ADMISSION_WINDOW_MS)
    assert record['admission_sha256'] == sha256(ev.encode(admission())).hexdigest()
    assert ev.parse_terminal(ev.encode(record), event=ev.parse_event_id(event_id())) == record
    assert len(ev.encode(record)) <= ev.MAX_TERMINAL_BYTES


def test_retention_never_ends_before_the_admission_window_closes():
    # Settled instantly after an event that is only just admitted: the window dominates only if longer.
    record = committed(settled_ms=STAMP)
    assert record['retention_until_ms'] == STAMP + ev.MIN_RETENTION_MS  # 30 days > 24 h window


def test_a_rejected_terminal_carries_no_note():
    record = ev.terminal_record(admission_bytes=ev.encode(admission()), event=ev.parse_event_id(event_id()),
                                outcome='rejected', settled_ms=STAMP + ev.ADMISSION_WINDOW_MS + 1,
                                note=None, evidence=dict(kind='no_effect'))
    assert 'note' not in record and record['outcome'] == 'rejected'
    assert ev.parse_terminal(ev.encode(record), event=ev.parse_event_id(event_id())) == record


@pytest.mark.parametrize('mutate', [
    lambda r: r.update(outcome='committed', evidence=dict(kind='no_effect')),
    lambda r: r.update(outcome='rejected'),                        # rejected must not carry a note
    lambda r: r.pop('note'),                                       # committed needs its note
    lambda r: r.update(evidence=dict(kind='note')),                # note evidence needs an etag
    lambda r: r.update(evidence=dict(kind='proof', ticket_id=str(uuid4()))),  # proof needs the ack digest
    lambda r: r.update(evidence=dict(kind='other')),
    lambda r: r.update(event_sha256='f' * 64),
    lambda r: r.update(retention_until_ms=1),
    lambda r: r.update(outcome='expired'),
    lambda r: r['note'].update(key='bad'),
])
def test_a_tampered_terminal_is_refused(mutate):
    record = committed()
    mutate(record)
    with pytest.raises(ev.ReceiptError):
        ev.parse_terminal(ev.encode(record), event=ev.parse_event_id(event_id()))


def test_proof_evidence_names_the_committed_ticket_and_its_ack():
    record = committed(evidence=dict(kind='proof', ticket_id=str(uuid4()), ack_sha256=sha256(b'ack').hexdigest()))
    assert ev.parse_terminal(ev.encode(record), event=ev.parse_event_id(event_id()))['evidence']['kind'] == 'proof'


def test_the_fence_round_trips_and_is_closed():
    record = ev.fence_record(DEPLOYMENT, STAMP)
    assert ev.parse_fence(ev.encode(record), DEPLOYMENT) == record
    for bad in (dict(record, max_observed_ms=-1), dict(record, extra=1), dict(record, kind='x'),
                dict(record, deployment_id=str(uuid4()))):
        with pytest.raises(ev.ReceiptError):
            ev.parse_fence(ev.encode(bad), DEPLOYMENT)


def test_the_time_helpers_round_trip_the_runtime_clock_spelling():
    for ms in (STAMP, STAMP + 1, 10 ** 12, 9_999_999_999_999):
        text = ev.stamp_text(ms)
        assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z', text) and ev.milliseconds(text) == ms
    assert ev.milliseconds('2026-10-26T12:00:00.123456Z') == 1_793_016_000_123  # Sub-millisecond digits truncate.


@pytest.mark.parametrize('relative, blocks', [
    (f'v1/{INCARNATION}/fence.json', False),                       # The monotone fence holds no event.
    (f'v1/{INCARNATION}/{AGENT}/{"b" * 64}/admission.json', True),
    (f'v1/{INCARNATION}/{AGENT}/{"b" * 64}/terminal.json', True),
    (f'v1/{INCARNATION}/stray.bin', True),                          # Anything unrecognized is critical.
    (f'v2/{INCARNATION}/fence.json', True), (f'v1/short/fence.json', True), ('fence.json', True), ('', True),
])
def test_only_event_records_and_unrecognized_objects_block_restore_and_mesh(relative, blocks):
    assert ev.blocks_restore(relative) is blocks
