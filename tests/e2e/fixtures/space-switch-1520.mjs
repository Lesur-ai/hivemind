// Non-public, authorized synthetic service contracts for the real compiled route.
import { expect } from '@playwright/test';
import { serveSpace, graphStatus, ORIGIN as HTTP_ORIGIN } from './space-frame-781.mjs';
import { installLong } from './space-long-1517.mjs';
import { PORTAL_ENTRY } from './portal-entry.mjs';
const ORIGIN = HTTP_ORIGIN.replace('http:', 'https:');
function analytics(documents) {
  const values = Array.from({ length: 30 }, (_, i) => i % 7 + 1);
  const buckets = values.map((_, i) => `2026-10-${String(i + 1).padStart(2, '0')}T00:00:00Z`);
  const indexed = buckets.map(day => documents.filter(doc => doc.ingested_at.slice(0, 10) === day.slice(0, 10)).length);
  return { status: 'ok', window: { name: '30d', timezone: 'UTC', buckets },
    scope: { spaces_count: 1, denied_spaces: [] }, filters: { space_ids: ['billing-api'] },
    coverage: { complete: true, pending_records: 0, dropped_records: 0, families: { short: { complete: true }, consolidation: { complete: true } } },
    series: { short: values, consolidation: values },
    document_indexing: { status: 'ok', metric: 'successful_document_indexing_events', unit: 'documents', values: indexed,
      coverage: { complete: true, buckets: values.map(() => ({ complete: true })) } } };
}

export async function openSpaceSwitch(page, suffix = '', options = {}) {
  const s = await serveSpace(page, { origin: ORIGIN, entry: PORTAL_ENTRY, realLimits: true, ...options });
  installLong(s, { count: options.documents ?? 12 });
  s.responses = { ...s.responses,
    graph_status: { ...graphStatus({ shape: 'mock' }), mid_automation: { archive_enabled: true } },
    space_summary: { status: 'ok', synthesis_only: true, space_id: s.spaceId, synthesis: '# Current focus\n\nBilling uses decimal amounts across every service.\n\n## Next steps\n- Backfill legacy currencies\n- Enable EUR and GBP\n- Close the retry review' },
    space_activity_summary: analytics(s.long.documents),
    long_pending_list: { status: 'ok', captures: [], count: 0, capture_count: 0, file_count: 0, limit: 25, offset: 0, read_at: '2026-11-05T12:00:00Z', partial: false, has_more: false, automation: { archive_enabled: true } },
    long_ingest_list: { status: 'ok', jobs: [], count: 0, total: 0, offset: 0 },
    admin_list_tokens: { status: 'ok', tokens: [{ name: 'Codex', permissions: ['read', 'write'], space_ids: [s.spaceId], expires_at: null }] },
    bank_compact: { status: 'ok', dry_run: true, files_total: 3, files_over_limit: 0, total_size_before: 9200 },
  };
  // Both real content contexts use the native, server-resolved scope contract.
  s.handlers.ontology_get = async args => ['document', 'mid_archive'].includes(args.scope) ? {
    status: 'ok', scope: args.scope, kind: args.scope === 'mid_archive' ? 'automatic' : 'named', state: 'ready',
    frozen: args.scope === 'mid_archive', name: args.scope === 'mid_archive' ? 'auto_vault_fixture' : 'software-development',
    content: `name: ${args.scope === 'mid_archive' ? 'auto_vault_fixture' : 'software-development'}\nentity_types:\n  - name: Project\nrelation_types:\n  - name: DEPENDS_ON\n`,
  } : { status: 'error', reason: 'invalid_scope' };
  // #1693: a matrix may replace the synthetic LONG answers (memory situations) before the first read.
  if (options.handlers) {
    s.handlers = { ...s.handlers, ...options.handlers };
    for (const tool of Object.keys(options.handlers)) delete s.responses[tool];
  }
  // Hold named tools from the first request; the matching releases are returned on the state.
  if (options.hold) s.releases = Object.fromEntries(options.hold.map(tool => [tool, s.hold(tool)]));
  await page.goto(`${ORIGIN}/#/spaces/billing-api${suffix}`);
  await expect(page.locator('[data-space-base="billing-api"]')).toBeVisible();
  // Existing graph/metadata journeys explicitly open their secondary home.
  if (options.expandDetails !== false && !suffix.endsWith('/graph') && await page.getByRole('button', { name: 'Space details', exact: true }).count())
      await page.getByRole('button', { name: 'Space details', exact: true }).click();
  return s;
}
