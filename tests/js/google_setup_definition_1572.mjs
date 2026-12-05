// #1572: print the definitions the guided Google setup generates, for
// tests/test_google_setup_definition_1572.py. Deterministic ids.
import assert from 'node:assert/strict';
import {
  buildGoogleDefinition, parseGoogleClient, parseWorkspaceDomain, callbackRegistered, installFailure,
} from '../../frontend/portal/src/shell/googleSetup.js';

const id = n => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
let counter = 100;
const uuid = () => id(counter++);
const origin = 'https://memory.example';
const clientId = '123456789-abc.apps.googleusercontent.com';
const web = { client_id: clientId, client_secret: 'GOCSPX-test-only', redirect_uris: [`${origin}/auth/oidc/google/callback`] };

const files = {
  web: JSON.stringify({ web }),
  desktop: JSON.stringify({ installed: web }),
  serviceAccount: JSON.stringify({ type: 'service_account', private_key: `${'-'.repeat(5)}BEGIN PRIVATE KEY${'-'.repeat(5)}` }),
  hivemind: JSON.stringify({ domain: {}, connection: {} }),
  noSecret: JSON.stringify({ web: { ...web, client_secret: '' } }),
  foreignId: JSON.stringify({ web: { ...web, client_id: 'evil.example' } }),
  notJson: '{nope',
  huge: ' '.repeat(70000),
};
const parsed = Object.fromEntries(Object.entries(files).map(([name, text]) => [name, parseGoogleClient(text)]));

const actors = [
  { kind: 'bootstrap', capability_id: id(1) },
  { kind: 'user', user_id: id(2) },
  { kind: 'legacy_operator', token_hash: 'a'.repeat(64) },
];
const definitions = actors.map(actor => buildGoogleDefinition({
  clientId, domain: 'example.org', origin, storeId: id(50), actor, now: new Date('2026-10-31T12:00:00.123Z'), uuid,
}));
// #3312: the definition asks the provider for the person's name and maps it.
for (const { connection } of definitions) {
  assert.deepEqual(connection.client.scopes, ['openid', 'email', 'profile']);
  assert.deepEqual(connection.claims.display_name, { source: 'id_token', pointer: '/name' });
}

console.log(JSON.stringify({
  parsed, definitions,
  domains: ['Example.ORG', ' example.org ', 'gmail.com', 'googlemail.com', 'a@b.org', 'example', '', 'x.org/path', 'bücher.example']
    .map(value => [value, parseWorkspaceDomain(value)]),
  registered: [callbackRegistered(web.redirect_uris, origin), callbackRegistered(web.redirect_uris, 'https://other.example')],
  failures: [0, 400, 401, 403, 404, 500, 503].map(status => [status, installFailure(status)]),
}));
