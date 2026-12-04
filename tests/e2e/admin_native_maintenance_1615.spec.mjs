import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { serveSpace, ORIGIN } from './fixtures/space-frame-781.mjs';
import { smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';
const PROOF = process.env.HIVEMIND_QA1615_DIR;
const SESSION = { status: 'ok', client_name: 'user@example.org', auth_type: 'auth17', auth_mode: 'browser', user_id: 'u-1', permissions: ['read'], allowed_spaces: ['billing-api'] };
async function open(page, rights = ['manage', 'read', 'write'], { session = SESSION, hash = '#/spaces/billing-api/settings' } = {}) {
  const state = await serveSpace(page, { entry: 'admin-react.html', permissions: ['read', 'write', 'manage'] });
  state.responses.system_whoami = session;
  state.handlers = {
    space_info: async a => ({ status: 'ok', space_id: a.space_id, description: 'Maintenance space', created_at: '2026-09-01T10:00:00Z',
      live: { notes_count: 2 }, bank: { files_count: 1 }, hive_status_label: 'local_only', session_actions: rights }),
    bank_compact: async a => ({ status: 'ok', dry_run: a.dry_run, files_total: 1, files_over_limit: 1, total_size_before: 20000, total_size_after: a.dry_run ? 20000 : 1000 }),
    bank_repair: async a => ({ status: 'ok', dry_run: a.dry_run, repairs: [{ original_relpath: 'MEMORY_BANK/facts.md', sanitized: 'facts.md', status: a.dry_run ? 'would_repair' : 'repaired' }], duplicates: [], message: a.dry_run ? 'Preview' : 'Repairs applied.' }),
    short_trash_list: async () => ({ status: 'ok', entries: [{ entry_id: 'entry-one', preview: 'Original retained decision', agent: 'original-agent' }] }),
    short_trash_restore: async () => ({ status: 'ok', results: [{ entry_id: 'entry-one', status: 'restored' }] }),
  };
  await page.goto(`${ORIGIN}/${hash}`);
  await expect(page.locator('[data-space-settings]')).toBeVisible();
  return state;
}
// #1874: orphan SHORT note cleanup moved from the retired operator page. The server
// runs admin_gc_notes for an admin token (legacy journal) or a managed operator
// credential (native store); it refuses every signed-in browser session, operators
// included, so those sessions get an explanation instead of controls.
const OPERATOR = { ...SESSION, operator_scope: 'deployment_operator' };
const ADMIN = { status: 'ok', client_name: 'ops-lesur', auth_type: 'token', permissions: ['read', 'write', 'manage', 'admin'] };
const chooseAction = async (page, dialog, name) => {
  await dialog.getByRole('combobox', { name: 'Action', exact: true }).click();
  await page.getByRole('option', { name, exact: true }).click();
};
// The native store answer: a proposal without age echo, its sources listed without content.
const gcNative = (count = 2, token = 'native-proof-A') => ({ status: 'ok', mode: 'dry-run', eligible_set_token: token, proposal_id: 'proposal-1',
  total_old_notes: count, selected_sources: Array.from({ length: count }, (_, i) => ({ key: `billing-api/short/old-${i}.md`, content_sha256: 'a'.repeat(64), kind: i ? 'unclaimed' : 'note', author: i ? null : 'orphan-agent' })) });
const gcDry = (args, token = 'opaque-proof-A', count = 2) => ({ status: 'ok', max_age_days: args.max_age_days, cutoff_date: '2026-10-29T00:00:00Z',
  total_old_notes: count, total_old_size: 42, eligible_set_token: token, message: 'scan <b>verbatim</b>',
  spaces: { 'billing-api': { total_notes: count + 1, old_notes: count, old_notes_size: 42, by_agent: { 'orphan-agent': count }, oldest: '2026-10-01T00:00:00Z', keys_count: count } } });
const calls = (s, tool) => s.calls.filter(c => c.tool === tool);

test('native maintenance routes compact, repair and original-note restoration results', async ({ page }) => {
  const s = await open(page);
  await page.getByRole('button', { name: 'Check size', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('1 files over the limit');
  expect(calls(s, 'bank_compact')).toHaveLength(1);
  expect(calls(s, 'bank_compact')[0].arguments.dry_run).toBe(true);
  await page.getByRole('button', { name: 'Compact bank', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('20000 B → 1000 B');
  expect(calls(s, 'bank_compact')[1].arguments).toEqual({ space_id: 'billing-api', dry_run: false });
  await page.getByRole('button', { name: 'Close', exact: true }).last().click();
  await page.getByRole('button', { name: 'Check files', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('MEMORY_BANK/facts.md → facts.md');
  expect(calls(s, 'bank_repair')).toHaveLength(1);
  await page.getByRole('button', { name: 'Apply repairs', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('Repairs applied.');
  await page.getByRole('button', { name: 'Close', exact: true }).last().click();
  await page.getByRole('button', { name: 'Review trash', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('original-agent');
  expect(calls(s, 'short_trash_restore')).toHaveLength(0);
  await page.getByRole('button', { name: 'Select note', exact: true }).click();
  await page.getByRole('button', { name: 'Restore original note', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('Original note restored.');
  expect(calls(s, 'short_trash_restore')[0].arguments).toEqual({ space_id: 'billing-api', entry_ids: 'entry-one' });
  expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

test('accepted durable compaction links to its job in Activity and blocks a second apply', async ({ page }) => {
  const s = await open(page);
  const scan = s.handlers.bank_compact;
  const info = s.handlers.space_info;
  const queued = { job_id: 'compact_0123456789abcdef0123456789abcdef', kind: 'manual_compaction', space_id: 'billing-api', status: 'queued', state: 'queued', guarantee: 'durable' };
  const running = { ...queued, status: 'running', state: 'running' };
  const succeeded = { ...queued, kind: 'compaction', status: 'succeeded', state: 'succeeded', result: { status: 'ok', total_size_before: 20000, total_size_after: 1000 } };
  let active;
  s.handlers.space_info = async a => ({ ...await info(a), consolidation_queue: {
    space_id: a.space_id, running_job: active?.status === 'running' ? active : null,
    queued_jobs: active?.status === 'queued' ? [active] : [], latest_jobs: [],
  } });
  s.handlers.bank_compact = async a => {
    if (a.dry_run) return scan(a);
    active = running;
    return queued;
  };
  s.handlers.bank_consolidation_status = async ({ job_id }) => job_id === queued.job_id ? succeeded : { status: 'not_found' };
  const dialog = page.getByRole('dialog', { name: 'Memory Bank size' });
  const check = page.getByRole('button', { name: 'Check size', exact: true });
  const apply = dialog.getByRole('button', { name: 'Compact bank', exact: true });
  const link = dialog.getByRole('link', { name: 'View in Activity' });
  await check.click();
  await apply.click();
  await expect(dialog).toContainText('Compaction queued');
  await expect(dialog).toContainText(queued.job_id);
  await expect(dialog).not.toContainText(/refused or failed|Operation not confirmed|Maintenance complete|Final size could not be verified/i);
  await expect(dialog.locator('[data-status="danger"]')).toHaveCount(0);
  await expect(apply).toHaveCount(0);
  const href = `#/spaces/billing-api/activity?family=compaction&job=${queued.job_id}`;
  await expect(link).toHaveAttribute('href', href);
  for (const job of [queued, running]) {
    active = job;
    await dialog.getByRole('button', { name: 'Close', exact: true }).last().click();
    await check.click();
    await apply.click();
    await expect(dialog).toContainText(`Compaction already ${job.status}`);
    await expect(dialog).toContainText(queued.job_id);
  }
  expect(calls(s, 'bank_compact').map(c => c.arguments.dry_run)).toEqual([true, false, true, true]);
  active = null;
  await link.click();
  await expect(page).toHaveURL(ORIGIN + '/' + href);
  await expect(page.getByRole('dialog', { name: 'Compaction', exact: true })).toContainText('Succeeded · MID files');
  expect(calls(s, 'bank_consolidation_status').at(-1)?.arguments).toEqual({ job_id: queued.job_id });
  expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

test('compaction distinguishes running and terminal durable replies from refusals', async ({ page }) => {
  const s = await open(page);
  const scan = s.handlers.bank_compact;
  const job = { job_id: 'compact_2024', kind: 'compaction' };
  const cases = [
    [{ ...job, status: 'running' }, 'Compaction running'],
    [{ ...job, status: 'succeeded', result: { status: 'ok', total_size_before: 20000, total_size_after: 1000 } }, '20000 B → 1000 B'],
    [{ ...job, status: 'failed', error: 'compaction_failed' }, 'Compaction refused or failed (failed)', 'Failure reason: compaction_failed'],
    [{ ...job, status: 'dead_letter', error: 'worker_interrupted' }, 'Compaction refused or failed (dead_letter)', 'Failure reason: worker_interrupted'],
    [{ ...job, status: 'failed', result: { status: 'partial', recovery_required: true, rollback_outcome: 'unverified', failure_reason: 'compaction_apply_recovery_unverified' } }, 'Compaction recovery required', 'Recovery: unverified'],
    [{ status: 'conflict' }, 'Consolidation in progress'],
    [{ status: 'error', failure_reason: 'compaction_prepare_failed' }, 'Compaction refused or failed (error)', 'Failure reason: compaction_prepare_failed'],
  ];
  const dialog = page.getByRole('dialog', { name: 'Memory Bank size' });
  for (const [reply, title, detail] of cases) {
    s.handlers.bank_compact = async a => a.dry_run ? scan(a) : reply;
    await page.getByRole('button', { name: 'Check size', exact: true }).click();
    await dialog.getByRole('button', { name: 'Compact bank', exact: true }).click();
    await expect(dialog).toContainText(title);
    if (detail) await expect(dialog).toContainText(detail);
    await dialog.getByRole('button', { name: 'Close', exact: true }).last().click();
  }
  expect(calls(s, 'bank_compact').filter(c => !c.arguments.dry_run)).toHaveLength(cases.length);
});

test('repair distinguishes duplicate removal and incomplete per-file results', async ({ page }) => {
  const s = await open(page);
  s.handlers.bank_repair = async a => ({ status: 'ok', dry_run: a.dry_run,
    repairs: [{ original_relpath: 'MEMORY_BANK/facts.md', sanitized: 'facts.md', status: a.dry_run ? 'would_repair' : 'error_read' }],
    duplicates: [{ relpath: 'old-facts.md', canonical: 'facts.md', status: a.dry_run ? 'would_delete' : 'deleted' }], message: 'Repairs applied.' });
  await page.getByRole('button', { name: 'Check files', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('Remove duplicate: old-facts.md (keep facts.md)');
  await expect(page.getByRole('dialog')).not.toContainText('old-facts.md →');
  await page.getByRole('button', { name: 'Apply repairs', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('Operation incomplete');
  await expect(page.getByRole('dialog')).toContainText('MEMORY_BANK/facts.md: error_read');
  await expect(page.getByRole('dialog')).toContainText('old-facts.md: deleted');
  await expect(page.getByRole('dialog')).not.toContainText('Maintenance complete');
  expect(calls(s, 'bank_repair')).toHaveLength(2);
});

test('native maintenance distinguishes denied rights and unavailable qualification', async ({ page }) => {
  const s = await open(page);
  s.handlers.bank_compact = async () => ({ status: 'error', code: 'access_denied' });
  await page.getByRole('button', { name: 'Check size', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('You no longer have permission');
  await page.getByRole('button', { name: 'Close', exact: true }).last().click();
  s.handlers.bank_compact = async () => ({ status: 'error', code: 'auth17_commit_unqualified' });
  await page.getByRole('button', { name: 'Check size', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('unavailable on this deployment');
  await expect(page.getByRole('dialog')).not.toContainText(/token|sign in again/i);
  await page.getByRole('button', { name: 'Close', exact: true }).last().click();
  s.handlers.bank_compact = async () => ({ status: 'error', failure_reason: 'compaction_preimage_capacity' });
  await page.getByRole('button', { name: 'Check size', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('operator must inspect retained ticket/history capacity');
  await expect(page.getByRole('dialog')).not.toContainText('Maintenance complete');
});


test('an incomplete compaction keeps recovery facts and never resends itself', async ({ page }) => {
  const s = await open(page);
  const scan = s.handlers.bank_compact;
  s.handlers.bank_compact = async a => a.dry_run ? scan(a) : ({ status: 'partial', preimage_id: 'billing-api/retained-preimage', rollback_outcome: 'unverified', message: 'Recovery requires attention.' });
  await page.getByRole('button', { name: 'Check size', exact: true }).click();
  await page.getByRole('button', { name: 'Compact bank', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('Operation incomplete');
  await expect(page.getByRole('dialog')).toContainText('Retained preimage: billing-api/retained-preimage');
  await expect(page.getByRole('dialog')).toContainText('Recovery: unverified');
  await expect(page.getByRole('dialog')).not.toContainText('Maintenance complete');
  expect(calls(s, 'bank_compact')).toHaveLength(2);
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Check size', exact: true })).toBeFocused();
});

test('old SHORT notes: exact check, typed deletion bound to its proof, honest receipts', async ({ page }) => {
  const s = await open(page, ['manage', 'read', 'write'], { session: ADMIN });
  let token = 'opaque-proof-A';
  s.handlers.admin_gc_notes = async a => a.confirm === false ? gcDry(a, token)
    : a.delete_only ? { status: 'deleted', deleted: 2, delete_requested: 2, delete_failed: 0, message: 'supprimées <script>bad()</script>' }
      : { status: 'partial', reason: 'partial_consolidation', consolidated: 1, consolidation_requested: 2, consolidation_failed: 1,
        consolidation_details: { 'billing-api': { 'orphan-agent': { status: 'partial', reason: 'incomplete_consolidation', notes_processed: 1, notes_requested: 2 } } } };
  await page.getByRole('button', { name: 'Review old notes', exact: true }).click();
  const dialog = page.getByRole('dialog');
  expect(calls(s, 'admin_gc_notes')).toHaveLength(0);
  await dialog.getByLabel('Age in days').fill('1.5');
  await dialog.getByRole('button', { name: 'Check old notes', exact: true }).click();
  await expect(dialog).toContainText('Enter a whole number of days');
  expect(calls(s, 'admin_gc_notes')).toHaveLength(0);
  await dialog.getByLabel('Age in days').fill('7');
  // The action is chosen before the check: the server binds its answer to it.
  await chooseAction(page, dialog, 'Delete without consolidation');
  await dialog.getByRole('button', { name: 'Check old notes', exact: true }).click();
  await expect(dialog).toContainText('Checked for deletion');
  await expect(dialog).toContainText('2 old notes');
  await expect(dialog).toContainText('Server message: scan <b>verbatim</b>');
  await expect(dialog).toContainText('orphan-agent: 2');
  expect(calls(s, 'admin_gc_notes')[0].arguments).toEqual({ space_id: 'billing-api', max_age_days: 7, confirm: false, delete_only: true });
  await expect(dialog).not.toContainText('opaque-proof-A');
  // A deletion check never offers a consolidation.
  await expect(dialog.getByRole('button', { name: 'Consolidate…', exact: true })).toHaveCount(0);
  // An age edit revokes the proof: deletion disappears until a new check.
  await dialog.getByLabel('Age in days').fill('8');
  await expect(dialog.getByRole('button', { name: 'Delete without consolidation…', exact: true })).toHaveCount(0);
  await dialog.getByLabel('Age in days').fill('7');
  await expect(dialog.getByRole('button', { name: 'Delete without consolidation…', exact: true })).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Check old notes', exact: true }).click();
  await dialog.getByRole('button', { name: 'Delete without consolidation…', exact: true }).click();
  const remove = dialog.getByRole('button', { name: 'Delete 2 notes', exact: true });
  await expect(remove).toBeDisabled();
  await dialog.getByLabel('Type delete 2 notes to confirm').fill('delete 1 notes');
  await expect(remove).toBeDisabled();
  await dialog.getByLabel('Type delete 2 notes to confirm').fill('delete 2 notes');
  await remove.evaluate(button => {
    const popup = button.closest('[role="dialog"]');
    button.addEventListener('focusout', event => {
      popup.dataset.cleanupFocusHandoff = String(event.relatedTarget === popup);
    }, { once: true });
  });
  await remove.click();
  await expect(dialog).toContainText('Deletion complete');
  await expect(dialog).toHaveAttribute('data-cleanup-focus-handoff', 'true');
  await expect(dialog).toContainText('supprimées <script>bad()</script>');
  await expect(page.locator('[data-gc-receipt="success"]')).toBeFocused();
  expect(calls(s, 'admin_gc_notes').at(-1).arguments).toEqual({ space_id: 'billing-api', max_age_days: 7, confirm: true, delete_only: true, expected_eligible_set_token: 'opaque-proof-A' });
  expect(calls(s, 'admin_gc_notes')).toHaveLength(3);
  await dialog.getByRole('button', { name: 'Check again', exact: true }).click();
  token = 'opaque-proof-B';
  await chooseAction(page, dialog, 'Consolidate into the Memory Bank');
  await dialog.getByRole('button', { name: 'Check old notes', exact: true }).click();
  await expect(dialog).toContainText('Checked for consolidation');
  await expect(dialog.getByRole('button', { name: 'Delete without consolidation…', exact: true })).toHaveCount(0);
  expect(calls(s, 'admin_gc_notes').at(-1).arguments).toEqual({ space_id: 'billing-api', max_age_days: 7, confirm: false, delete_only: false });
  await dialog.getByRole('button', { name: 'Consolidate…', exact: true }).click();
  await dialog.getByRole('button', { name: 'Consolidate 2 notes', exact: true }).click();
  await expect(dialog).toContainText('Consolidation partial');
  await expect(dialog).toContainText('1 of 2 old notes consolidated; 1 not consolidated');
  await expect(dialog.getByRole('table', { name: 'Consolidation by agent' })).toContainText('incomplete_consolidation');
  expect(calls(s, 'admin_gc_notes').at(-1).arguments).toEqual({ space_id: 'billing-api', max_age_days: 7, confirm: true, delete_only: false, expected_eligible_set_token: 'opaque-proof-B' });
  expect(calls(s, 'admin_gc_notes')).toHaveLength(5);
  await page.keyboard.press('Escape');
  await expect(page.locator('[data-gc-row]')).toContainText('Last cleanup: Consolidation partial. Check again before any other action.');
  await expect(page.getByRole('button', { name: 'Review old notes', exact: true })).toBeFocused();
  expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

test('a lost cleanup answer is unknown, kept, and never resent', async ({ page }) => {
  const s = await open(page, ['manage', 'read', 'write'], { session: ADMIN });
  s.handlers.admin_gc_notes = async a => a.confirm === false ? gcDry(a) : new Promise(() => {});
  await page.getByRole('button', { name: 'Review old notes', exact: true }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByRole('button', { name: 'Check old notes', exact: true }).click();
  await dialog.getByRole('button', { name: 'Consolidate…', exact: true }).click();
  await dialog.getByRole('button', { name: 'Consolidate 2 notes', exact: true }).click();
  await expect(dialog).toContainText('Consolidating old notes…');
  await expect(dialog.getByRole('button', { name: 'Close', exact: true }).last()).toBeDisabled();
  // The dialog stays modal; browser navigation to another tab aborts the transport
  // but not the mount, so the outcome is unknown, not failed.
  await page.evaluate(() => { location.hash = '#/spaces/billing-api/memory/short'; });
  await expect(page.getByRole('tab', { name: 'Short', exact: true })).toHaveAttribute('aria-selected', 'true');
  await page.getByRole('tab', { name: 'Settings', exact: true }).click();
  await expect(page.locator('[data-gc-row]')).toContainText('Last cleanup: Consolidation outcome unknown. Check again before any other action.');
  await page.getByRole('button', { name: 'Review old notes', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('may or may not have been applied');
  await expect(page.getByRole('dialog')).toContainText('not resent automatically');
  expect(calls(s, 'admin_gc_notes').filter(c => c.arguments.confirm === true)).toHaveLength(1);
});

test('cleanup is not offered without operator authority', async ({ page }) => {
  const s = await open(page);
  await expect(page.locator('[data-settings-section="maintenance"]')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Review old notes', exact: true })).toHaveCount(0);
  expect(calls(s, 'admin_gc_notes')).toHaveLength(0);
});

test('a signed-in operator is told the server refuses browser cleanup and gets no control', async ({ page }) => {
  const s = await open(page, ['manage', 'read', 'write'], { session: { ...OPERATOR, permissions: ['read', 'write', 'manage', 'admin'] } });
  const row = page.locator('[data-gc-row="unavailable"]');
  await expect(row).toContainText('Clean up old SHORT notes');
  await expect(row).toContainText('not for a signed-in browser session');
  await expect(row).toContainText('admin_gc_notes');
  await expect(page.getByRole('button', { name: 'Review old notes', exact: true })).toHaveCount(0);
  expect(calls(s, 'admin_gc_notes')).toHaveLength(0);
});

test('native store cleanup: proposal without age echo, sources listed, queued job never reported done', async ({ page }) => {
  const s = await open(page, ['manage', 'read', 'write'], { session: ADMIN });
  s.handlers.admin_gc_notes = async a => a.confirm === false ? gcNative(a.delete_only ? 3 : 2)
    : { job_id: 'job-42', kind: 'gc', status: 'queued', state: 'queued', error: null };
  await page.getByRole('button', { name: 'Review old notes', exact: true }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByRole('button', { name: 'Check old notes', exact: true }).click();
  await expect(dialog).toContainText('Checked for consolidation: 2 old notes (7 days or older) · 1 without an author');
  await expect(dialog).toContainText('billing-api/short/old-0.md');
  await expect(dialog).not.toContainText('native-proof-A');
  await dialog.getByRole('button', { name: 'Consolidate…', exact: true }).click();
  await dialog.getByRole('button', { name: 'Consolidate 2 notes', exact: true }).click();
  await expect(dialog).toContainText('Consolidation queued');
  await expect(dialog).toContainText('job-42');
  await expect(page.locator('[data-gc-receipt="queued"]')).toBeFocused();
  await expect(dialog).not.toContainText('Consolidation complete');
  expect(calls(s, 'admin_gc_notes').at(-1).arguments).toEqual({ space_id: 'billing-api', max_age_days: 7, confirm: true, delete_only: false, expected_eligible_set_token: 'native-proof-A' });
  expect(calls(s, 'admin_gc_notes')).toHaveLength(2);
  await page.keyboard.press('Escape');
  await expect(page.locator('[data-gc-row]')).toContainText('Last cleanup: Consolidation queued. Check again before any other action.');
  expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

test('a reader deep link explains maintenance and runs nothing', async ({ page }) => {
  const reader = await open(page, ['read'], { hash: '#/spaces/billing-api/maintenance' });
  await expect(page.getByRole('tab', { name: 'Settings', exact: true })).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('[data-settings-section="maintenance"]')).toHaveCount(0);
  await expect(page.locator('.hm-space-settings-notice')).toContainText('Maintenance needs manage rights on this space.');
  expect(calls(reader, 'bank_compact')).toHaveLength(0); expect(calls(reader, 'admin_gc_notes')).toHaveLength(0);
});

test('the space maintenance route focuses the one maintenance surface', async ({ page }) => {
  const s = await open(page, ['manage', 'read', 'write'], { session: ADMIN, hash: '#/spaces/billing-api/maintenance' });
  await expect(page.locator('[data-settings-section="maintenance"]')).toBeFocused();
  await expect(page.getByRole('button', { name: 'Review old notes', exact: true })).toBeVisible();
  for (const tool of ['bank_compact', 'bank_repair', 'short_trash_list', 'admin_gc_notes']) expect(calls(s, tool)).toHaveLength(0);
});

test('global Maintenance only chooses a space and mutates nothing before that choice', async ({ page }) => {
  // The global entry is a Platform Ops page of manage/admin token sessions (a signed-in
  // session is routed elsewhere, as before); each space's own rights still apply in Settings.
  const s = await open(page, ['manage', 'read', 'write'], { session: { status: 'ok', client_name: 'ops-lesur', auth_type: 'token', permissions: ['read', 'write', 'manage', 'admin'] } });
  await expect(page.locator('#sidebarOperatorGroup a[data-nav="maintenance"]')).toHaveAttribute('href', '#/operator/maintenance');
  const before = s.calls.length;
  await page.evaluate(() => { location.hash = '#/operator/maintenance'; });
  const entry = page.locator('[data-maintenance-entry]');
  await expect(entry.getByRole('heading', { name: 'Maintenance', exact: true })).toBeVisible();
  await expect(entry.getByText('Platform Ops', { exact: true })).toBeVisible();
  await expect(entry).toContainText('Choose a space to open it; nothing runs until you start an action there.');
  const choose = entry.getByRole('button', { name: 'Open maintenance', exact: true });
  await expect(choose).toBeDisabled();
  await expect(page.locator('#opMaintPicker, #opGcMaxAge, [data-action^="op-gc"], [data-action^="op-compact"]')).toHaveCount(0);
  await entry.getByRole('combobox', { name: 'Space', exact: true }).click();
  await page.getByRole('option', { name: 'billing-api', exact: true }).click();
  // The entry's one read is the visible space list; selecting sends nothing.
  expect(s.calls.slice(before).map(c => c.tool)).toEqual(['space_list']);
  await choose.click();
  await expect(page).toHaveURL(/#\/spaces\/billing-api\/maintenance$/);
  await expect(page.locator('[data-settings-section="maintenance"]')).toBeFocused();
  for (const tool of ['bank_compact', 'bank_repair', 'short_trash_list', 'admin_gc_notes', 'space_delete']) expect(calls(s, tool)).toHaveLength(0);
});

for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) for (const theme of ['light', 'dark']) {
  test(`maintenance Dashboard reference ${width} ${theme}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    await open(page);
    await page.getByRole('button', { name: 'Review trash', exact: true }).click();
    await page.getByRole('button', { name: 'Select note', exact: true }).click();
    await compareDashboardDesignSystem(page, `1615-maintenance-${width}-${theme}`, null, { selector: '[role="dialog"] .hm-coss', screen: 'space', minimumNodes: 5, ...(PROOF ? { outputDir: path.join(PROOF, 'catalogue') } : {}) });
    const targets = await smallTouchTargets(page, '[role="dialog"] button[data-slot=button]');
    expect(targets).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)).toBe(false);
    if (PROOF) { fs.mkdirSync(PROOF, { recursive: true }); await page.screenshot({ path: path.join(PROOF, `maintenance-${width}-${theme}.png`), fullPage: false }); }
    await page.keyboard.press('Escape');
    await page.goto(`${ORIGIN}/#/spaces/billing-api/memory/short`);
    // #1943 SH-1/SH-2: primary action naming the all-agent waiting total of this browser session.
    const consolidate = page.getByRole('button', { name: 'Consolidate 2 notes', exact: true });
    await expect(consolidate).toHaveAttribute('data-variant', 'primary');
    await consolidate.click();
    await expect(page.getByRole('radio', { name: 'All agents', exact: true })).toBeChecked();
    await expect(page.getByRole('radio', { name: 'My notes', exact: true })).toHaveCount(0);
    await compareDashboardDesignSystem(page, `1615-consolidation-${width}-${theme}`, null, { selector: '[role="dialog"] .hm-coss', screen: 'space', minimumNodes: 5, ...(PROOF ? { outputDir: path.join(PROOF, 'catalogue') } : {}) });
    if (PROOF) await page.screenshot({ path: path.join(PROOF, `consolidation-${width}-${theme}.png`), fullPage: false });
  });
}

// #2118: Platform Ops opens for an operator session only. A token session without manage rights is not
// an operator: the global Maintenance entry is never drawn for it and offers no choice; it lands on Home.
test('global Maintenance is not offered to a session without manage rights', async ({ page }) => {
  await open(page, ['read', 'write'], { session: { status: 'ok', client_name: 'writer', auth_type: 'token', permissions: ['read', 'write'] } });
  await page.evaluate(() => { location.hash = '#/operator/maintenance'; });
  await expect.poll(() => page.evaluate(() => location.hash)).toBe('#/dashboard');
  await expect(page.locator('h1')).toHaveText('Home');
  await expect(page.locator('[data-maintenance-entry]')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Open maintenance', exact: true })).toHaveCount(0);
});

// #1874 Dashboard reference gate for the two new surfaces: the cleanup dialog
// (typed deletion step) and the global choose-space entry.
for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) for (const theme of ['light', 'dark']) {
  test(`cleanup Dashboard reference ${width} ${theme}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    const s = await open(page, ['manage', 'read', 'write'], { session: ADMIN });
    s.handlers.admin_gc_notes = async a => gcDry(a);
    await page.getByRole('button', { name: 'Review old notes', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await chooseAction(page, dialog, 'Delete without consolidation');
    await dialog.getByRole('button', { name: 'Check old notes', exact: true }).click();
    await dialog.getByRole('button', { name: 'Delete without consolidation…', exact: true }).click();
    await compareDashboardDesignSystem(page, `1874-cleanup-${width}-${theme}`, null, { selector: '[role="dialog"] .hm-coss', screen: 'space', minimumNodes: 5, ...(PROOF ? { outputDir: path.join(PROOF, 'catalogue') } : {}) });
    expect(await smallTouchTargets(page, '[role="dialog"] button[data-slot=button]')).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)).toBe(false);
    if (PROOF) { fs.mkdirSync(PROOF, { recursive: true }); await page.screenshot({ path: path.join(PROOF, `cleanup-${width}-${theme}.png`), fullPage: false }); }
    await page.keyboard.press('Escape');
    await expect(page.getByRole('button', { name: 'Review old notes', exact: true })).toBeFocused();
    expect(s.errors).toEqual([]);
  });
  test(`maintenance entry Dashboard reference ${width} ${theme}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    const entry = await open(page, ['manage', 'read', 'write'], { session: { status: 'ok', client_name: 'ops-lesur', auth_type: 'token', permissions: ['read', 'write', 'manage', 'admin'] } });
    await page.evaluate(() => { location.hash = '#/operator/maintenance'; });
    await expect(page.locator('[data-maintenance-entry]')).toContainText('Choose a space');
    await compareDashboardDesignSystem(page, `1874-entry-${width}-${theme}`, null, { selector: '[data-maintenance-entry] .hm-coss', screen: 'backups', minimumNodes: 3, ...(PROOF ? { outputDir: path.join(PROOF, 'catalogue') } : {}) });
    expect(await smallTouchTargets(page, '[data-maintenance-entry] button')).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)).toBe(false);
    if (PROOF) await page.screenshot({ path: path.join(PROOF, `maintenance-entry-${width}-${theme}.png`), fullPage: true });
    expect(entry.errors).toEqual([]);
  });
}
