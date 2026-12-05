// #3290: the Portal's shared browser read helper and the inventory reader built on it. No other harness loads
// browserAccess.js or accessInventory.js: the e2e specs
// (admin_identity_access_713, admin_identity_routes_1682) assert the 503 wording for `control_state` only and
// run nightly. This one proves that the message follows the error code on every path, and that an inventory
// answered in grant pages is read to its end.
import assert from 'node:assert/strict';

globalThis.document = { cookie: '' };
const shell = name => new URL(`../../frontend/portal/src/shell/${name}`, import.meta.url);
const { request } = await import(process.env.BROWSER_ACCESS_MODULE || shell('browserAccess.js'));
const { readAccess, partialNotice, readAgentRights } = await import(process.env.ACCESS_INVENTORY_MODULE || shell('accessInventory.js'));

let replies = [];
const calls = [];
const unexpected = [];
globalThis.fetch = async (url, init) => {
  calls.push([url, init.method || 'GET']);
  const reply = replies.shift();
  if (!reply) { unexpected.push(url); throw new TypeError('unexpected request'); }
  if (reply.network) throw new TypeError('network');
  return { ok: reply.status === 200, status: reply.status, headers: new Headers(reply.headers || {}), json: async () => { if (reply.body === undefined) throw new SyntaxError('html'); return reply.body; } };
};
const refusal = async (path, status, body, send) => {
  replies = [{ status, body }];
  try { await request(path, send); } catch (error) { return error; }
  assert.fail(`${path} was not refused`);
};

const CAPACITY = 'This view holds more than the Portal can display at once. Nothing is broken and no recovery is needed; ask an operator to reduce what it lists.';
const RECOVERY = 'Identity administration is unavailable or requires recovery. Check with an operator before retrying.';

// A capacity refusal reads as a capacity limit on every screen that uses the shared helper.
for (const path of ['access', 'access?grants_after=abc', 'access/space', 'operations?window=7d', 'tenants', 'claude-auto-connect',
  'space-setup?q=team', 'access/agent-space?space=a&agent=b&limit=1', 'incidents']) {
  const error = await refusal(path, 503, { error: 'control_capacity' }, path === 'access/space' ? {} : undefined);
  assert.equal(error.message, CAPACITY, path);
  assert.doesNotMatch(error.message, /requires recovery|unavailable/, path);
  assert.deepEqual([error.code, error.status, error.refused, error.sessionLost], ['control_capacity', 503, false, false], path);
}
// Core's response ceiling answers an oversized read with status 200 and `{"_truncated": true}` (and a header): that
// is the same capacity refusal, on a read or a write, and never a result.
for (const reply of [{ status: 200, body: { _truncated: true, _message: 'Response exceeded 524288 bytes' } },
  { status: 200, body: { grants: [] }, headers: { 'X-Response-Truncated': 'true' } },
  { status: 503, body: { _truncated: true } }, { status: 403, body: {}, headers: { 'x-response-truncated': 'true' } }]) {
  for (const [path, send] of [['access', undefined], ['operations?window=7d', undefined], ['access/space', {}]]) {
    replies = [reply];
    const error = await request(path, send).then(() => assert.fail(`${path} returned a truncated body as data`), failure => failure);
    assert.equal(error.message, CAPACITY, path);
    assert.deepEqual([error.code, error.status, error.refused, error.sessionLost], ['control_capacity', reply.status, reply.status === 403, reply.status === 403], path);
  }
}
replies = [{ status: 200, body: { _truncated: false, grants: [] }, headers: { 'X-Response-Truncated': 'false' } }];
assert.deepEqual(await request('access'), { _truncated: false, grants: [] });
// The personal content reader keeps its own, more precise wording.
const content = await refusal('personal-space/content', 503, { error: 'control_capacity' }, { tier: 'mid' });
assert.match(content.message, /^A personal record exceeds the page capacity\./);
assert.match((await refusal('personal-space/content', 503, { error: 'control_state' }, { tier: 'mid' })).message,
  /^Personal memory is temporarily unavailable or requires recovery\./);
// Every other 503 keeps the recovery wording: only a named code changes the message.
for (const body of [{ error: 'control_state' }, { error: 'auth_runtime_state' }, {}, undefined]) {
  assert.equal((await refusal('access', 503, body)).message, RECOVERY);
}
// The status rules around it are unchanged.
const denied = await refusal('access', 403, { error: 'control_authority' });
assert.match(denied.message, /^Your current session does not authorize this action\./);
assert.deepEqual([denied.refused, denied.sessionLost], [true, true]);
assert.match((await refusal('access/actions', 400, { error: 'control_input' }, {})).message, /^Check the fields\./);
const edge = await refusal('access/actions', 403, undefined, {});
assert.match(edge.message, /blocked before reaching Hivemind/);
assert.equal(edge.sessionLost, false);
assert.match((await refusal('access', 500, {})).message, /^The result could not be confirmed\./);
// #3124: a 429 (the edge's rate limit, empty body) ran nothing. A write is refused, with its own wording and the
// wait the edge names; a read stays unavailable, since a refused read means the session may not read it.
const LIMITED = /^Too many requests were sent in a short time, so this request was not run\. /;
for (const [headers, wait] of [[{}, 'Wait a moment, then try again.'], [{ 'Retry-After': '30' }, 'Try again in 30 seconds.'],
  [{ 'Retry-After': '1' }, 'Try again in 1 second.'], [{ 'Retry-After': 'Wed, 21 Oct 2026 07:28:00 GMT' }, 'Wait a moment, then try again.']]) {
  replies = [{ status: 429, headers }];
  const limited = await request('access/actions', { route: 'self.credentials' }).then(() => assert.fail('429 returned data'), failure => failure);
  assert.match(limited.message, LIMITED);
  assert.ok(limited.message.endsWith(wait), limited.message);
  assert.deepEqual([limited.status, limited.refused, limited.rateLimited, limited.sessionLost], [429, true, true, false]);
}
const limitedRead = await refusal('operations?window=7d', 429, undefined);
assert.match(limitedRead.message, LIMITED);
assert.deepEqual([limitedRead.refused, limitedRead.rateLimited, limitedRead.sessionLost], [false, true, false]);
// Unknown outcomes of a write stay unconfirmed, never refused.
for (const status of [500, 502, 503, 504]) {
  const unknown = await refusal('access/actions', status, undefined, {});
  assert.deepEqual([unknown.refused, unknown.rateLimited, unknown.sessionLost], [false, false, false], String(status));
}

// A complete inventory is one read, returned as received.
const complete = { operator: true, grants: [{ grant_id: 'a' }], agents: [{ agent_id: 'x', effective_rights: [] }] };
replies = [{ status: 200, body: complete }];
calls.length = 0;
assert.deepEqual(await readAccess(), complete);
assert.deepEqual(calls, [['/api/auth17/browser/access', 'GET']]);

// A paged inventory is followed to its end; what stays reduced is still named.
const omitted = { collection: 'agents', reduction: 'effective_rights_omitted' };
const first = () => ({ status: 200, body: { operator: true, agents: [{ agent_id: 'x' }], grants: [{ grant_id: 'a/1' }],
  partial: { cap_bytes: 450000, reduced: [omitted, { collection: 'grants', reduction: 'paged', returned: 1, total: 4, next: 'a/1' }] } } });
replies = [first(), { status: 200, body: { grants: [{ grant_id: 'b' }, { grant_id: 'c' }], grants_next: 'c' } },
  { status: 200, body: { grants: [{ grant_id: 'd' }], grants_next: null } }];
calls.length = 0;
const merged = await readAccess();
assert.deepEqual(merged.grants.map(row => row.grant_id), ['a/1', 'b', 'c', 'd']);
assert.deepEqual(merged.partial, { cap_bytes: 450000, reduced: [omitted] });
assert.deepEqual(calls.map(call => call[0]), ['/api/auth17/browser/access', '/api/auth17/browser/access?grants_after=a%2F1',
  '/api/auth17/browser/access?grants_after=c']);

// Only the grants were reduced: once they are all read nothing is partial any more.
replies = [{ status: 200, body: { grants: [], partial: { cap_bytes: 450000, reduced: [{ collection: 'grants', reduction: 'paged', returned: 0, total: 1, next: '' }] } } },
  { status: 200, body: { grants: [{ grant_id: 'a' }], grants_next: null } }];
calls.length = 0;
assert.deepEqual(await readAccess(), { grants: [{ grant_id: 'a' }] });
assert.equal(calls[1][0], '/api/auth17/browser/access?grants_after=');

// A page that fails leaves the screen with what was read, and says how much is missing.
for (const failure of [{ status: 503, body: { error: 'control_state' } }, { network: true }]) {
  replies = [first(), { status: 200, body: { grants: [{ grant_id: 'b' }], grants_next: 'b' } }, failure];
  const partial = await readAccess();
  assert.deepEqual(partial.grants.map(row => row.grant_id), ['a/1', 'b']);
  assert.deepEqual(partial.partial.reduced, [omitted, { collection: 'grants', reduction: 'paged', returned: 2, total: 4, next: 'b' }]);
}
// A page that does not advance is not followed for ever.
for (const stuck of [{ grants: [], grants_next: 'a/1' }, { grants: [{ grant_id: 'b' }], grants_next: 'a/1' }, { grants: 'no' }]) {
  replies = [first(), { status: 200, body: stuck }];
  const partial = await readAccess();
  assert.deepEqual(partial.grants.map(row => row.grant_id), ['a/1']);
  assert.deepEqual(partial.partial.reduced.at(-1), { collection: 'grants', reduction: 'paged', returned: 1, total: 4, next: 'a/1' });
  assert.equal(replies.length, 0);
}
assert.deepEqual(unexpected, []);
// The notice names what a reduced inventory leaves out; a complete one has none.
assert.equal(partialNotice(complete), null);
assert.equal(partialNotice(merged), 'This inventory is too large to show in full. Effective rights are not listed on this screen; check them from a space’s Access tab. Every action stays available.');
assert.equal(partialNotice({ partial: { reduced: [{ collection: 'grants', reduction: 'paged', returned: 2, total: 4, next: 'b' }] } }),
  'This inventory is too large to show in full. Only 2 of 4 resource grants could be loaded. Refresh to load the rest.');
// One agent's derived rights are read on demand when the inventory came without them (review R1-F1).
replies = [{ status: 200, body: { agent_id: 'a/2', effective_rights: [{ resource_kind: 'space', resource_id: 'demo', actions: ['read'] }] } }];
calls.length = 0;
assert.deepEqual(await readAgentRights('a/2'), [{ resource_kind: 'space', resource_id: 'demo', actions: ['read'] }]);
assert.deepEqual(calls, [['/api/auth17/browser/access?agent_rights=a%2F2', 'GET']]);
// An answer without a rights list is a failure, never "no access".
for (const body of [{ agent_id: 'a/2' }, { agent_id: 'a/2', effective_rights: null }, {}]) {
  replies = [{ status: 200, body }];
  await assert.rejects(readAgentRights('a/2'), /could not be read/);
}
replies = [{ status: 403, body: { error: 'control_authority' } }];
await assert.rejects(readAgentRights('a/2'), error => error.status === 403);
assert.deepEqual(unexpected, []);
// A session lost between pages is still a lost session, and an aborted read stays aborted.
replies = [first(), { status: 403, body: { error: 'control_authority' } }];
await assert.rejects(readAccess(), error => error.sessionLost === true);
const controller = new AbortController();
globalThis.fetch = async () => { controller.abort(); throw new DOMException('aborted', 'AbortError'); };
replies = [];
await assert.rejects(readAccess(controller.signal), error => error.name === 'AbortError');

console.log('browser access runtime: ok');
