// #2915: the real local-profile presentation hint (`toolCapabilityHint` of the legacy host, fed by the
// generated tool registry), loaded from the shipped files, never a stub. Runtimes that judge a guard for
// the caller of a local deployment (caller_kind local_declared) install it as the page does.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const STATIC_JS = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../src/live_mem/static/js');

/** Source text that defines HIVEMIND_TOOL_CAPABILITIES and toolCapabilityHint in a script context. */
export function localProfileHintSource() {
  const registry = fs.readFileSync(path.join(STATIC_JS, 'admin-tool-capabilities.generated.js'), 'utf8');
  const host = fs.readFileSync(path.join(STATIC_JS, 'admin/legacy-host.js'), 'utf8');
  const start = host.indexOf('function toolCapabilityHint(');
  assert.ok(start >= 0, 'the legacy host defines toolCapabilityHint');
  const hint = host.slice(start, host.indexOf('\n}\n', start) + 3);
  assert.match(hint, /local_declared/, 'the legacy host still mirrors the local profile');
  return `${registry}\n${hint}\nthis.toolCapabilityHint = toolCapabilityHint;`;
}

/** The hint as a callable, evaluated in its own context with the default identity `{}`. */
export function localProfileHint() {
  const context = vm.createContext({ _currentIdentity: {} });
  vm.runInContext(localProfileHintSource(), context);
  return context.toolCapabilityHint;
}

/** The descriptor `system_whoami` returns to the caller of a local deployment (no permission entry). */
export const LOCAL_CALLER = Object.freeze({ status: 'ok', caller_kind: 'local_declared', authenticated: false,
  scope: 'local-common', auth_mode: 'off', mode_epoch: 1, declared_agent: 'local', client_name: 'local' });
