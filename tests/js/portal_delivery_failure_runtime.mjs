import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';

const source = await readFile(new URL('../../frontend/portal/verify-browser.mjs', import.meta.url), 'utf8');
const start = source.indexOf('async function verifyShell(');
const end = source.indexOf('\ntry {\n  for (', start);
assert(start >= 0 && end > start, 'actual shell verifier must be located');

for (const failure of ['navigation', 'bootstrap']) {
  const expected = new Error(`${failure} failed`);
  const pending = [];
  let closed = false;
  const page = {
    on() {},
    async addInitScript() {},
    waitForResponse() {
      return new Promise((resolve, reject) => pending.push(reject));
    },
    async goto() {
      if (failure === 'navigation') throw expected;
      pending[0](expected);
      return {};
    },
  };
  const context = {
    async newPage() { return page; },
    async close() {
      closed = true;
      // Playwright rejects outstanding response waits when their page closes.
      for (const reject of pending) reject(new Error('page closed'));
    },
  };
  const sandbox = { browser: { async newContext() { return context; } }, URL, assert };
  vm.createContext(sandbox);
  vm.runInContext(`${source.slice(start, end)}\nglobalThis.verifyShell = verifyShell;`, sandbox);
  await assert.rejects(sandbox.verifyShell('http://127.0.0.1:8765', 'light', 1440, 900), error => error === expected);
  assert(closed, 'context must close on failure');
  // Give Node a full turn to surface any unowned rejection, as in the real CLI.
  await new Promise(resolve => setImmediate(resolve));
}
console.log('navigation and bootstrap failures: owned');
