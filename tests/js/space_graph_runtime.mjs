// #1512 gap: the Space graph's pure snapshot model. Existing graph oracles
// cover the legacy LONG page and the Graph Memory page, not this module; the
// browser spec owns layout, animation and explorer interaction.
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { VAULT_READER, documentCount, findTarget, graphState, nodeDetails, placeLabels, placeExplorerLabels, searchNodes, selectedCaption } from '../../frontend/portal/src/shell/space-base/graph/model.js';
import { askGraphs, clearQuestionHistory, forgetHistory, historyKey, historyOwner, questionAnswer, questionInput, readHistory,
  recentQuestions, rememberQuestion, suggestions, writeHistory } from '../../frontend/portal/src/shell/space-base/graph/questions.js';

const HOSTILE = '<img src=x onerror="window.__graphXss=1">';
const projection = (extra = {}) => ({ status: 'ok', graph_stats: { entity_count: 9, relation_count: 4, document_count: 2 },
  graph_view: { status: 'ok', truncated: true, total_node_count: 300, total_edge_count: 900,
    nodes: [{ id: 'n1', label: 'Hivemind', type: 'Project', mentions: 9, node_type: 'entity' },
      { id: 'n2', label: HOSTILE, type: 'Concept', mentions: 2, node_type: 'entity' },
      { id: 'n3', label: 'architecture.md', type: 'Document', node_type: 'document' },
      ...Array.from({ length: 30 }, (_, i) => ({ id: `c${i}`, label: `Concept ${i}`, type: 'Concept', mentions: 1, node_type: 'entity' }))],
    edges: [{ from: 'n1', to: 'n2', type: 'USES' }, { from: 'n3', to: 'n1', type: 'MENTIONS' },
      { from: 'n1', to: 'hidden-entity', type: 'USES' }] }, ...extra });
const section = (status, data) => ({ status, data, updatedAt: 1, error: null });
const META = section('ready', { status: 'ok', space_id: 'billing-api' });

export function verifySpaceGraph() {
  // Honest states: refusals and failures never look like an empty graph.
  assert.equal(graphState(section('ready', projection()), section('unauthorized', null)).kind, 'unauthorized');
  // PR #1561 R2-F1: a refusal stays latched through the recheck (loading) and
  // a failed recheck (error); only a successful metadata read shows the graph.
  assert.equal(graphState(section('ready', projection()), section('loading', null)).kind, 'loading');
  assert.equal(graphState(section('ready', projection()), section('error', null)).kind, 'error');
  assert.equal(graphState(section('unauthorized', null), META).kind, 'unauthorized');
  assert.equal(graphState(undefined, META).kind, 'loading');
  assert.equal(graphState(section('error', null), META).kind, 'error');
  assert.equal(graphState(section('ready', { status: 'ok', connected: false, bound: false, embedded: true }), META).kind, 'unbound');
  assert.equal(graphState(section('ready', { status: 'ok', connected: false }), META).kind, 'unconfigured');
  assert.equal(graphState(section('ready', { status: 'ok', connected: true, reachable: false }), META).kind, 'unreachable');
  assert.equal(graphState(section('ready', projection({ graph_view: { status: 'unavailable' } })), META).kind, 'unavailable');
  const stale = graphState(section('stale', projection()), META);
  assert.equal(stale.kind, 'ready'); assert.equal(stale.stale, true);
  // A retry after a failed read keeps the warning until a read answers; reading a confirmed graph again does not.
  assert.equal(graphState({ ...section('loading', projection()), unconfirmed: true }, META).stale, true);
  assert.equal(graphState({ ...section('loading', { status: 'ok', connected: true, reachable: false }), unconfirmed: true }, META).stale, true);
  assert.equal(graphState(section('loading', projection()), META).stale, false);
  const ready = graphState(section('ready', projection({ graph_stats: { entity_count: -3, relation_count: 4 } })), META);
  assert.equal(ready.entities, null); assert.equal(ready.relations, 4); assert.equal(ready.view.truncated, true);
  assert.equal(ready.view.totalNodes, 300); assert.equal(ready.view.totalEdges, 900);
  const invalidTotals = projection();
  invalidTotals.graph_view.total_node_count = -1; invalidTotals.graph_view.total_edge_count = '900';
  const unknownTotals = graphState(section('ready', invalidTotals), META).view;
  assert.equal(unknownTotals.totalNodes, null); assert.equal(unknownTotals.totalEdges, null);
  const namedSource = projection();
  namedSource.graph_view.nodes[2].label = 'Unstable projection label';
  namedSource.graph_view.nodes[2].filename = 'architecture.md';
  assert.equal(graphState(section('ready', namedSource), META).view.nodes[2].label, 'architecture.md');
  // An incident edge whose neighbor is absent remains inspectable as unknown,
  // but never creates an entity outside the received snapshot.
  assert.deepEqual(ready.view.edges.map(edge => edge.to), ['n2', 'n1', 'hidden-entity']);
  // Header count comes from the same read and is never invented.
  const snapshot = (status, data) => ({ sections: { graph: section(status, data) } });
  assert.equal(documentCount(snapshot('ready', projection())), 2);
  assert.equal(documentCount(snapshot('stale', projection())), null);
  assert.equal(documentCount(snapshot('ready', projection({ graph_stats: { document_count: -1 } }))), null);
  // Search and details stay inside the received snapshot; text stays data.
  const view = ready.view;
  assert.equal(searchNodes(view, '  '), null);
  assert.deepEqual(searchNodes(view, 'hidden'), { total: 0, shown: [] });
  assert.equal(searchNodes(view, 'onerror').shown[0].label, HOSTILE);
  const many = searchNodes(view, 'concept');
  assert.equal(many.total, 31); assert.equal(many.shown.length, 20);
  verifyFindTarget();
  assert.equal(nodeDetails(view, 'hidden-entity'), null);
  const hub = nodeDetails(view, 'n1');
  assert.deepEqual(hub.outgoing.map(item => item.other?.id ?? null), ['n2', null]);
  assert.deepEqual(hub.incoming.map(item => item.other.id), ['n3']);
  assert.deepEqual(hub.documents.map(item => item.id), ['n3']);
  assert.deepEqual(nodeDetails(view, 'n3').documents, []);
  // Placed labels never overlap; the dropped one keeps its node title.
  const labels = placeLabels([{ id: 'a', label: 'Alpha', x: 50, y: 50, r: 4 }, { id: 'b', label: 'Bravo', x: 52, y: 52, r: 4 },
    { id: 'c', label: 'Charlie', x: 46, y: 51, r: 4 }, { id: 'd', label: 'Delta', x: 200, y: 50, r: 4 }], 12, { W: 400, H: 120 });
  assert.deepEqual(labels.map(label => label.id), ['a', 'b', 'd']);
  assert.deepEqual(labels.map(label => label.anchor), ['start', 'end', 'start']);
  verifyHeaderLabelBounds();
  const shapes = [{ id: 'a', x: 80, y: 50, r: 8 }, { id: 'b', x: 100, y: 50, r: 8 }];
  const caption = selectedCaption(shapes[0], shapes, { W: 180, H: 120 });
  assert(caption && caption.x >= 0 && caption.y >= 0 && caption.x + caption.w <= 180 && caption.y + caption.h <= 120);
  assert(shapes.every(p => caption.x + caption.w <= p.x - p.r || caption.x >= p.x + p.r || caption.y + caption.h <= p.y - p.r || caption.y >= p.y + p.r));
  assert.equal(selectedCaption({ ...shapes[0], label: 'Alpha' }, shapes, { W: 180, H: 120 }).text, 'Alpha');
  assert.equal(selectedCaption({ ...shapes[0], label: 'A'.repeat(100) }, shapes, { W: 180, H: 120 }).text, 'Selected');
  assert.equal(selectedCaption({ ...shapes[0], x: -1 }, shapes, { W: 180, H: 120 }), null);
  const bounded = placeExplorerLabels([{ id: 'a', label: 'Alpha', x: 50, y: 50, r: 4 },
    { id: 'off', label: 'Outside', x: -1, y: 50, r: 4 }], [{ id: 'a', x: 50, y: 50, r: 4 }], 12, { W: 200, H: 120 });
  assert.deepEqual(bounded.map(label => label.id), ['a']);
  assert(bounded.every(label => label.bounds.x >= 0 && label.bounds.x + label.bounds.w <= 200));
}
// #3103: a header name is painted wholly inside the drawing area, never on the caption or past the screen edge.
function verifyHeaderLabelBounds() {
  const measure = value => value.length * 6;
  const place = (node, area = { W: 300, H: 200 }) => placeLabels([{ id: 'n', r: 4, y: 100, ...node }], 12, area, measure)
    .map(({ label, anchor }) => [label, anchor]);
  // A name too long for the preview ends with "…", never with a missing last letter.
  assert.deepEqual(place({ label: 'Lantern staging cluster', x: 20 }), [['Lantern staging clust…', 'start']]);
  // No room on the right: the left side. No full-name room on either side: the longest shortening that fits.
  assert.deepEqual(place({ label: 'Lantern', x: 270 }), [['Lantern', 'end']]);
  assert.deepEqual(place({ label: 'Lantern staging cluster', x: 60 }, { W: 120, H: 200 }), [['Lantern…', 'start']]);
  // A node outside the area keeps its name only if the name itself lies inside.
  assert.deepEqual(place({ label: 'Lantern', x: 320 }), []);
  // Neither side can hold even "L…": left out. So is a name that would reach above or below the area.
  assert.deepEqual(place({ label: 'Lantern', x: 12 }, { W: 24, H: 200 }), []);
  assert.deepEqual(place({ label: 'Lantern', x: 20, y: 8 }), []);
  assert.deepEqual(place({ label: 'Lantern', x: 20, y: 192 }), []);
  assert.deepEqual(place({ label: 'Lantern', x: 20, y: 9 }), [['Lantern', 'start']]);
  assert.deepEqual(place({ label: 'Lantern', x: 20, y: 191 }), [['Lantern', 'start']]);
  // Both edges keep the same 2 px margin: "Lyon" is 24 px wide, 8 px from its node's centre.
  assert.deepEqual(place({ label: 'Lyon', x: 266 }), [['Lyon', 'start']]);
  assert.deepEqual(place({ label: 'Lyon', x: 267 }), [['Lyon', 'end']]);
  assert.deepEqual(place({ label: 'Lyon', x: 34 }, { W: 60, H: 200 }), [['Lyon', 'end']]);
  assert.deepEqual(place({ label: 'Lyon', x: 33 }, { W: 60, H: 200 }), [['Ly…', 'end']]);
  // A one-letter name is still shown.
  assert.deepEqual(place({ label: 'X', x: 20 }), [['X', 'start']]);
}
// #2702: a LONG reader opens the header graph on an entity or a file. The graph finds the target in its own view, by
// document_id for a file, else by label and type; an id from another read is never looked up.
function verifyFindTarget() {
  const view = { nodes: [
    { id: 'd1', node_type: 'document', label: 'Alex', type: 'Document', document_id: 'doc-1' },
    { id: 'd2', node_type: 'document', label: 'plan.md', type: 'Document', document_id: 'doc-2' },
    { id: 'd3', node_type: 'document', label: 'same.md', type: 'Document' },
    { id: 'p1', node_type: 'entity', label: 'Alex', type: 'Person', mentions: 4 },
    { id: 's1', node_type: 'entity', label: 'Alex', type: 'System', mentions: 2 },
    { id: 'c1', node_type: 'entity', label: HOSTILE, type: 'Concept', mentions: 1 },
    { id: 't1', label: 'Untyped node', type: 'Team' }] };
  // A file is found by its document_id only, never by name; an entity or a node without a link never matches.
  assert.equal(findTarget(view, { documentId: 'doc-2' }).id, 'd2');
  assert.equal(findTarget(view, { documentId: 'doc-1' }).id, 'd1');
  assert.equal(findTarget(view, { documentId: 'plan.md' }), undefined);
  assert.equal(findTarget(view, { documentId: 'doc-9' }), undefined);
  assert.equal(findTarget(view, { documentId: 'doc-2', label: 'Alex', type: 'Person' }).id, 'd2');
  assert.equal(findTarget(view, { documentId: 'p1' }), undefined);
  // An entity is found by label and type; a document that bears the same label is never the entity.
  assert.equal(findTarget(view, { label: 'Alex', type: 'Person' }).id, 'p1');
  assert.equal(findTarget(view, { label: 'Alex', type: 'System' }).id, 's1');
  assert.equal(findTarget(view, { label: 'Alex' }).id, 'p1');
  assert.equal(findTarget(view, { label: 'Alex', type: 'Document' }).id, 'p1');
  assert.equal(findTarget(view, { label: 'plan.md', type: 'Document' }), undefined);
  assert.equal(findTarget(view, { label: 'Alex', type: 'Team' }).id, 'p1');
  assert.equal(findTarget(view, { label: HOSTILE, type: 'Concept' }).id, 'c1');
  assert.equal(findTarget(view, { label: 'Untyped node', type: 'Team' }).id, 't1');
  assert.equal(findTarget(view, { label: 'Absent', type: 'Person' }), undefined);
  assert.equal(findTarget(view, { label: 'alex', type: 'Person' }), undefined);
  // A view that holds nothing readable finds nothing, and never throws.
  for (const empty of [null, undefined, {}, { nodes: null }, { nodes: [] }, 'nodes']) {
    assert.equal(findTarget(empty, { label: 'Alex', type: 'Person' }), undefined);
    assert.equal(findTarget(empty, { documentId: 'doc-1' }), undefined);
  }
}
export async function verifyGraphQuestions() {
  const payload = scopes => ({ status: 'ok', space_id: 'billing-api',
    corpora: scopes.map(scope => ({ scope, status: 'ok' })),
    sources: scopes.map((scope, index) => ({ number: index + 1, scope, filename: 'same-name.md',
      path: '', capturedAt: '', ingestedAt: '', passage: HOSTILE })),
    answer: { status: 'ok', text: HOSTILE, citations: scopes.map((_, index) => index + 1) } });
  let current = true;
  const calls = [];
  const context = { identity: { spaceId: 'billing-api' }, route: { tab: 'memory', tier: 'long' },
    isCurrent: () => current, call: async (tool, args) => { calls.push({ tool, ...args }); return payload(args.answer_scopes); } };
  for (const scopes of [[], ['all'], ['document', 'document'], ['mid_archive', 'bogus'], null]) {
    assert.equal(questionInput({ query: 'question', scopes }), null);
    assert.equal((await askGraphs(context, { query: 'question', scopes })).status, 'invalid');
  }
  assert.equal(calls.length, 0);
  assert.equal(questionInput({ query: 'x'.repeat(4001), scopes: ['document'] }), null);
  for (const scopes of [['document'], ['mid_archive'], ['document', 'mid_archive']]) {
    calls.length = 0;
    const result = await askGraphs(context, { query: '  actual question  ', scopes });
    assert.equal(result.status, 'ok');
    assert.equal(calls.length, 1);
    assert.deepEqual(new Set(calls[0].answer_scopes), new Set(scopes));
    assert.equal(calls[0].tool, 'long_query');
    assert.equal(calls[0].query, 'actual question');
    assert(!Object.hasOwn(calls[0], 'memory_id'));
    assert.deepEqual(result.sources.map(row => row.scope), calls[0].answer_scopes);
    assert(result.sources.every(row => row.passage === HOSTILE && row.filename === 'same-name.md'));
    assert.equal(result.answer.text, HOSTILE);
  }
  const single = payload(['document']);
  for (const patch of [{ corpora: [{ scope: 'mid_archive' }] }, { space_id: 'another-space' },
    { sources: [{ ...single.sources[0], scope: 'mid_archive' }] }, { sources: null },
    { sources: [{ ...single.sources[0], passage: null }] },
    { answer: { ...single.answer, citations: [2] } }, { status: 'forbidden' }]) {
    assert.equal(questionAnswer({ ...single, ...patch }, ['document'], 'billing-api'), null);
  }
  // #2230: the provider-window fitter owns the evidence budget; the client
  // must accept complete rendered context above the former 4000 sublimit.
  for (const length of [4000, 4001, 5250]) {
    assert(questionAnswer({ ...single, sources: [{ ...single.sources[0], passage: 'x'.repeat(length) }] }, ['document'], 'billing-api'));
  }
  const partial = await askGraphs({ ...context, call: async () => ({
    ...single, corpora: [{ scope: 'mid_archive', status: 'unavailable' }, ...single.corpora],
  }) }, { query: 'question', scopes: ['mid_archive', 'document'] });
  assert.deepEqual(partial.corpora.map(row => row.status), ['unavailable', 'ok']);
  assert.deepEqual(partial.sources.map(row => row.scope), ['document']);
  const denied = await askGraphs({ ...context, call: async () => ({ status: 'access_denied' }) },
    { query: 'question', scopes: ['document'] });
  assert.equal(denied.status, 'unauthorized');
  const pending = askGraphs({ ...context, call: async (_, args) => { current = false; return payload(args.answer_scopes); } },
    { query: 'question', scopes: ['document'] });
  assert.equal((await pending).status, 'stale');
  current = true; calls.length = 0;
  // #2701: the header asks the whole space from every tab; only identity and currency gate it.
  for (const route of [{ tab: 'overview' }, { tab: 'memory', tier: 'short' }, { tab: 'memory', tier: 'mid' },
    { tab: 'memory', tier: 'long' }, { tab: 'documents' }, { tab: 'activity' }, { tab: 'access' }, { tab: 'settings' }]) {
    calls.length = 0;
    const result = await askGraphs({ ...context, route }, { query: 'question', scopes: ['document'] });
    assert.equal(result.status, 'ok', JSON.stringify(route));
    assert.equal(calls.length, 1, JSON.stringify(route));
  }
  current = false; calls.length = 0;
  assert.equal((await askGraphs({ ...context, route: { tab: 'settings' } }, { query: 'question', scopes: ['document'] })).status, 'invalid');
  assert.equal(calls.length, 0);
  current = true;
  verifyAskSuggestions();
  verifyAskHistory();
}

// #2701: the header palette's "Try asking" list. Three general questions always; two more only from a readable
// Memory Vault, people, teams and systems before more-mentioned concepts, documents and long labels never.
const GENERIC = ['What changed recently?', 'Which decisions were made?', 'What is still open?'];
function verifyAskSuggestions() {
  const vault = (status, nodes, metadata = META) => ({ sections: { metadata,
    [VAULT_READER]: section(status, { status: 'ok', graph_view: { status: 'ok', nodes, edges: [] } }) } });
  const nodes = [
    { id: 'c1', label: 'Retention policy', type: 'Concept', mentions: 99, node_type: 'entity' },
    { id: 'd1', label: 'roadmap.md', type: 'Person', mentions: 500, node_type: 'document' },
    { id: 'p1', label: '  Ada Lovelace  ', type: 'Person', mentions: 3, node_type: 'entity' },
    { id: 't1', label: 'Platform', type: 'Team', mentions: 7, node_type: 'entity' },
    { id: 'l1', label: 'x'.repeat(41), type: 'Person', mentions: 900, node_type: 'entity' },
    { id: 'b1', label: '   ', type: 'Person', mentions: 800, node_type: 'entity' },
  ];
  assert.deepEqual(suggestions(vault('ready', nodes)), [...GENERIC, 'What does Platform own?', 'What is Ada Lovelace working on?']);
  // Without a named kind, the most mentioned concepts are asked about; an unknown count ranks last.
  assert.deepEqual(suggestions(vault('ready', [{ id: 'a', label: 'Alpha', type: 'Concept' },
    { id: 'b', label: '<b onclick=x>Beta</b>', type: 7, mentions: 2 }, { id: 'c', label: 'Gamma', type: 'Concept', mentions: 1 }])),
  [...GENERIC, 'What do we know about <b onclick=x>Beta</b>?', 'What do we know about Gamma?']);
  // A refused, unread or failed Vault never names its entities.
  for (const snapshot of [vault('ready', nodes, section('unauthorized', null)), vault('loading', null), vault('error', nodes),
    { sections: { metadata: META } }]) assert.deepEqual(suggestions(snapshot), GENERIC);
  assert.deepEqual(suggestions(vault('ready', [])), GENERIC);
}

// #2701: the last ten questions of a space, newest first and without duplicates, for this browser tab and its
// owner only: another user, tenant or token reads nothing, and sign-out or a new owner removes them.
function verifyAskHistory() {
  const saved = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  const store = new Map();
  const install = storage => Object.defineProperty(globalThis, 'sessionStorage', { value: storage, configurable: true });
  const memory = () => ({ getItem: key => store.has(key) ? store.get(key) : null, setItem: (key, value) => store.set(key, String(value)),
    removeItem: key => store.delete(key), key: index => [...store.keys()][index] ?? null, get length() { return store.size; } });
  try {
    install(memory());
    // The owner is the signed-in user within its tenant, or the token; nothing identifies an empty identity.
    const ada = historyOwner({ auth_mode: 'browser', user_id: 'u-ada', tenant_id: 't-1' });
    const adaElsewhere = historyOwner({ auth_mode: 'browser', user_id: 'u-ada', tenant_id: 't-2' });
    const bob = historyOwner({ auth_mode: 'browser', user_id: 'u-bob', tenant_id: 't-1' });
    const token = historyOwner({ client_name: 'ops-lesur', auth_type: 'token' });
    assert.equal(new Set([ada, adaElsewhere, bob, token]).size, 4);
    assert.equal(historyOwner({ auth_mode: 'browser', user_id: 'u-ada' }), historyOwner({ auth_mode: 'browser', user_id: 'u-ada', tenant_id: null }));
    for (const identity of [null, {}, { auth_mode: 'browser', client_name: 'ada@example.org' }, { auth_mode: 'browser', user_id: '' },
      { client_name: '' }, { client_name: 7 }]) assert.equal(historyOwner(identity), null, JSON.stringify(identity));
    assert.equal(historyKey('billing-api'), 'hm-space-ask-history:billing-api');
    assert.deepEqual(readHistory(ada, 'billing-api'), []);
    let list = [];
    for (let index = 0; index < 12; index++) list = rememberQuestion(list, `Question ${index}`);
    list = rememberQuestion(list, 'Question 5');
    assert.deepEqual(list, ['Question 5', 'Question 11', 'Question 10', 'Question 9', 'Question 8', 'Question 7',
      'Question 6', 'Question 4', 'Question 3', 'Question 2']);
    writeHistory(ada, 'billing-api', list);
    assert.deepEqual(JSON.parse(store.get('hm-space-ask-history:billing-api')), { owner: ada, list });
    assert.deepEqual(readHistory(ada, 'billing-api'), list);
    assert.deepEqual(readHistory(ada, 'other-space'), []);
    // Another user, the same user in another tenant, a token or no owner reads nothing.
    for (const other of [bob, adaElsewhere, token, null]) assert.deepEqual(readHistory(other, 'billing-api'), []);
    // No owner writes nothing.
    writeHistory(null, 'other-space', ['orphan']); assert(!store.has(historyKey('other-space')));
    // A tampered entry is read as data, bounded and filtered; a corrupt, ownerless or bare one is an empty list.
    store.set(historyKey('billing-api'), JSON.stringify({ owner: ada, list: [HOSTILE, 3, null, ...Array.from({ length: 12 }, (_, i) => `Old ${i}`)] }));
    assert.deepEqual(readHistory(ada, 'billing-api'), [HOSTILE, ...Array.from({ length: 9 }, (_, i) => `Old ${i}`)]);
    for (const raw of ['{not json', '{"0":"a"}', JSON.stringify(['bare']), JSON.stringify({ list: ['ownerless'] }),
      JSON.stringify({ owner: ada, list: 'a' }), 'null']) {
      store.set(historyKey('billing-api'), raw); assert.deepEqual(readHistory(ada, 'billing-api'), [], raw);
    }
    // Lost access forgets one space; a new owner keeps only its own lists; sign-out removes every list, and
    // nothing else in the tab's storage.
    writeHistory(ada, 'billing-api', ['a']); writeHistory(ada, 'ops', ['b']); writeHistory(bob, 'docs', ['c']);
    store.set(historyKey('broken'), '{not json'); store.set('hivemind.portal.space-text-drafts.v1', '{}');
    forgetHistory('billing-api');
    assert(!store.has(historyKey('billing-api'))); assert.deepEqual(readHistory(ada, 'ops'), ['b']);
    clearQuestionHistory(bob);
    assert.deepEqual([...store.keys()].sort(), ['hivemind.portal.space-text-drafts.v1', historyKey('docs')]);
    writeHistory(ada, 'ops', ['b']);
    clearQuestionHistory();
    assert.deepEqual([...store.keys()], ['hivemind.portal.space-text-drafts.v1']);
    // Typing filters the list, case-insensitively; spaces alone filter nothing.
    assert.deepEqual(recentQuestions(['What changed?', 'Who owns billing?', 'what CHANGED in March'], '  changed '),
      ['What changed?', 'what CHANGED in March']);
    assert.deepEqual(recentQuestions(['a', 'b'], '   '), ['a', 'b']);
    assert.deepEqual(recentQuestions(['a', 'b'], 'zzz'), []);
    // Storage that refuses (private mode, quota) keeps the list in memory without failing.
    const deny = () => { throw new Error('denied'); };
    install({ getItem: deny, setItem: deny, removeItem: deny, key: deny, get length() { return deny(); } });
    assert.deepEqual(readHistory(ada, 'billing-api'), []);
    assert.doesNotThrow(() => writeHistory(ada, 'billing-api', ['kept']));
    assert.doesNotThrow(() => forgetHistory('billing-api'));
    assert.doesNotThrow(() => clearQuestionHistory());
  } finally {
    if (saved) Object.defineProperty(globalThis, 'sessionStorage', saved); else delete globalThis.sessionStorage;
  }
}
if (process.argv[1] === fileURLToPath(import.meta.url)) {
  verifySpaceGraph();
  await verifyGraphQuestions();
  console.log('Space graph model: ok');
}
