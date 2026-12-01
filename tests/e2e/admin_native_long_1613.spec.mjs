// Source-bound presentation/action contract only. Synthetic API replies here do
// not establish backend ingestion; the real Core/Graph session proof is separate.
import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { serveSpace, ORIGIN, RENDERINGS } from './fixtures/space-frame-781.mjs';
import { installLong, mountSpaceLong } from './fixtures/space-long-1517.mjs';
import { REACT_ENTRY } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';

test.skip(!REACT_ENTRY, 'LONG actions use the production React Space module');
const proof = process.env.HIVEMIND_QA1613_DIR;

async function openLongControls(page, origin) {
  await page.goto(`${origin}/#/dashboard`);
  await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
  // The initial route dispatch would replace the fixture if identity is still loading.
  await expect(page.getByRole('heading', { name: 'Home', exact: true })).toBeVisible();
  expect(await mountSpaceLong(page, { modules: ['long', 'graph'] })).toBe(true);
}

for (const rendering of RENDERINGS.filter(value => [1440, 768, 390].includes(value.width))) for (const theme of ['light', 'dark']) {
  test(`1613 LONG controls ${rendering.name} ${theme}`, async ({ page }, info) => {
    await page.setViewportSize({ width: rendering.width, height: rendering.height });
    await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
    const origin = ORIGIN.replace('http:', 'https:');
    const state = installLong(await serveSpace(page, { origin }), { count: 4 });
    const graph = state.handlers.graph_status;
    state.handlers.graph_status = async args => ({ ...await graph(args), portal_actions: {
      long_ingest_async: true, long_ingest_cancel: true, long_push: true, long_reindex: true,
    } });
    state.handlers.long_ingest_async = async () => ({ status: 'ok', items: [{ status: 'queued', job_id: 'ing_visual' }] });
    state.handlers.long_ingest_status = async () => ({ status: 'succeeded', job_id: 'ing_visual' });
    state.handlers.long_reindex = async () => ({ status: 'ok', phase: 'verified', activated: true });
    await openLongControls(page, origin);
    const directIds = state.long.documents.filter(doc => doc.origin === 'document').map(doc => doc.document_id).sort();
    const rows = page.locator('.hm-ldocs [data-document-key]');
    await expect.poll(() => rows.evaluateAll(nodes => nodes.map(node => node.dataset.documentKey).sort())).toEqual(directIds);
    const uploadButton = page.getByRole('button', { name: 'Upload document…', exact: true });
    expect(await uploadButton.evaluate(el => getComputedStyle(el, '::after').minHeight)).toBe('44px');
    await page.getByRole('button', { name: 'Upload document…', exact: true }).click();
    await expect(page.getByRole('button', { name: 'Submit document', exact: true })).toBeDisabled();
    await page.locator('input[type=file]').setInputFiles({ name: 'facts.md', mimeType: 'text/markdown', buffer: Buffer.from('Canonical LONG document') });
    await page.getByRole('textbox', { name: 'Stable source path' }).fill('manual/facts.md');
    const capture = async suffix => {
      await page.evaluate(() => document.fonts.ready);
      if (suffix === 'upload' || suffix === 'reindex') {
        await expect(page.getByRole('dialog')).toHaveCSS('opacity', '1');
        await expect(page.locator('[data-slot="dialog-backdrop"]')).toHaveCSS('opacity', '1');
      }
      const file = info.outputPath(`${rendering.name}-${theme}-${suffix}.png`);
      await page.screenshot({ path: file, animations: 'disabled' });
      if (proof) { fs.mkdirSync(proof, { recursive: true }); fs.copyFileSync(file, path.join(proof, path.basename(file))); }
      await info.attach(suffix, { path: file, contentType: 'image/png' });
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    };
    await capture('upload');
    await compareDashboardDesignSystem(page, `1613-${rendering.name}-${theme}-upload`, null,
      { screen: 'native-long', scope: '.hm-ldocs *,[data-base-ui-portal] *', minimum: 20 });
    if (rendering.width === 1440) {
      for (const kind of ['hover', 'focus']) await compareDashboardDesignSystem(page,
        `1613-${theme}-${kind}`, { kind, target: '.hm-ldocs-job-footer button:last-child' },
        { screen: 'native-long', scope: '.hm-ldocs *,[data-base-ui-portal] *', minimum: 20 });
    }
    await page.getByRole('button', { name: 'Submit document', exact: true }).click();
    await expect(page.getByText('Document submitted', { exact: true })).toBeVisible();
    const sent = state.calls.filter(call => call.tool === 'long_ingest_async');
    expect(sent).toHaveLength(1);
    expect(sent[0].arguments.space_id).toBe('billing-api');
    expect(sent[0].arguments.documents[0].source_path).toBe('manual/facts.md');
    expect(state.calls.filter(call => call.tool === 'long_ingest')).toHaveLength(0);
    await page.getByRole('button', { name: 'Check job', exact: true }).click();
    await expect(page.getByText('LONG indexing complete', { exact: true })).toBeVisible();
    await capture('complete');
    await page.getByRole('button', { name: 'Reindex…', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Reindex LONG' })).toBeVisible();
    await capture('reindex');
    await page.getByRole('button', { name: 'Reindex', exact: true }).click();
    await expect(page.getByText('Reindex complete', { exact: true })).toBeVisible();
    expect(state.errors).toEqual([]);
    expect(state.unexpected).toEqual([]);
  });
}

test('1613 upload keyboard, pending/unknown response and stale authority presentation', async ({ page }, info) => {
  const origin = ORIGIN.replace('http:', 'https:');
  const state = installLong(await serveSpace(page, { origin }), { count: 0 });
  const graph = state.handlers.graph_status;
  state.handlers.graph_status = async args => ({ ...await graph(args), portal_actions: {
    long_ingest_async: true, long_reindex: false,
  } });
  state.handlers.long_ingest_async = async () => ({ status: 'error', transport_unconfirmed: true });
  await openLongControls(page, origin);
  await expect(page.getByText('No LONG documents yet', { exact: true })).toBeVisible();
  const upload = page.getByRole('button', { name: 'Upload document…', exact: true });
  await expect(upload).toBeVisible();
  await expect(page.getByRole('button', { name: 'Reindex…', exact: true })).toHaveCount(0);
  await upload.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('dialog')).toBeVisible();
  expect(await page.getByRole('dialog').evaluate(el => el.contains(document.activeElement))).toBe(true);
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(upload).toBeFocused();
  await upload.click();
  await page.locator('input[type=file]').setInputFiles({ name: 'unknown.md', mimeType: 'text/markdown', buffer: Buffer.from('Uncertain LONG upload') });
  await page.getByRole('textbox', { name: 'Stable source path' }).fill('manual/unknown.md');
  const release = state.hold('long_ingest_async');
  try {
    await page.getByRole('button', { name: 'Submit document', exact: true }).click();
    await expect(page.getByRole('button', { name: 'Submitting…', exact: true })).toBeDisabled();
    await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog')).toBeVisible();
    await expect.poll(() => state.calls.filter(call => call.tool === 'long_ingest_async').length).toBe(1);
  } finally { release(); }
  await expect(page.getByText('Outcome needs checking', { exact: true })).toBeVisible();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.getByText('LONG indexing complete', { exact: true })).toHaveCount(0);
  expect(state.calls.filter(call => call.tool === 'long_ingest_async')).toHaveLength(1);
  for (const [status, title, guidance] of [
    ['changed_skipped', 'Document was not changed', 'Select Replace an existing document'],
    ['held', 'Outcome needs checking', 'Core has not confirmed'],
    ['unqualified', 'Action unavailable', 'Ask an operator to review the space binding'],
  ]) {
    state.handlers.long_ingest_async = async () => status === 'unqualified'
      ? { status: 'error', code: 'auth17_remote_unqualified' }
      : { status: 'ok', items: [{ status, job_id: 'ing_' + status, error: 'auth17_ticket_unavailable' }] };
    await upload.click();
    await page.locator('input[type=file]').setInputFiles({ name: status + '.md', mimeType: 'text/markdown', buffer: Buffer.from('Action result ' + status) });
    await page.getByRole('textbox', { name: 'Stable source path' }).fill('manual/' + status + '.md');
    await page.getByRole('button', { name: 'Submit document', exact: true }).click();
    await expect(page.getByText(title, { exact: true })).toBeVisible();
    await expect(page.getByText(guidance, { exact: false })).toBeVisible();
    await expect(page.getByText('auth17_ticket_unavailable', { exact: false })).toHaveCount(0);
    const file = info.outputPath('1613-' + status + '.png');
    await page.screenshot({ path: file, animations: 'disabled' });
    if (proof) { fs.mkdirSync(proof, { recursive: true }); fs.copyFileSync(file, path.join(proof, path.basename(file))); }
  }
  state.long.graphError = { status: 'error', message: 'temporarily unavailable' };
  await page.evaluate(() => window.__spaceBaseController.refresh().catch(() => {}));
  expect(await page.evaluate(() => window.__spaceBaseController.snapshot().sections.graph.status)).toBe('stale');
  await expect(upload).toHaveCount(0);
  expect(state.errors).toEqual([]);
  expect(state.unexpected).toEqual([]);
});
