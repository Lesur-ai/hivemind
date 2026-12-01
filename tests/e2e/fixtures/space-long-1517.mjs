// #1517 LONG documents module: deterministic emulation of the real long_document_list /
// long_document_get / graph_status contracts, mounted through the production host port.
// Synthetic data only. The module under test is the compiled production code.
import { HOSTILE } from './space-frame-781.mjs';

export const HOSTILE_MARKDOWN = [
    '# Spec', '', 'Safe paragraph with **bold**.', '',
    `<img src=x onerror="window.__portal1517Xss=1"> ${HOSTILE}`, '',
    '<script>window.__portal1517Xss = 2</script>', '',
    '[click](javascript:window.__portal1517Xss=3) and [docs](https://example.com/docs)', '',
    '- item one', '- item two',
].join('\n');

const TYPES = [['md', 'text/markdown'], ['pdf', 'application/pdf'], ['csv', 'text/csv'], ['txt', 'text/plain']];
const STATUSES = ['succeeded', 'succeeded', 'succeeded', 'running', 'failed', 'deprecated', 'cleanup_pending'];

/** Rows newest first, like the server's ORDER BY ingested_at DESC. */
export function makeDocuments(count = 250) {
    return Array.from({ length: count }, (_, index) => {
        const [ext, contentType] = TYPES[index % TYPES.length];
        const archive = index % 5 === 0;
        const id = `doc-${String(index).padStart(4, '0')}`;
        const filename = archive ? `activeContext-${index}.md` : `report-${index}.${ext}`;
        return {
            document_id: id, filename,
            // Spoofed path: a direct document whose path looks like an archive path.
            source_path: archive ? `mid-archive/billing-api/2026-10-${String(1 + (index % 28)).padStart(2, '0')}/${filename}`
                : index === 1 ? `mid-archive/spoofed/${filename}` : `docs/${filename}`,
            repo_path: null, sha256: `${String(index).padStart(8, '0')}${'ab'.repeat(28)}`,
            ingestion_status: STATUSES[index % STATUSES.length], chunk_count: 1 + (index % 7), size_bytes: 1200 + index * 913,
            text_length: 900 + index, content_type: archive ? 'md' : ext, origin: archive ? 'mid_archive' : 'document',
            ...(archive ? { memory_id: 'billing-api-archive' } : {}),
            source_modified_at: '2026-10-01T08:00:00Z', ingested_at: new Date(Date.parse('2026-10-30T12:00:00Z') - index * 3600e3).toISOString(),
            last_ingest_job_id: `job-${index}`,
        };
    });
}

/**
 * Install the LONG tools on a serveSpace() state. `state.long` stays editable by tests
 * to inject failures, delays and graph shapes between interactions.
 */
export function installLong(state, options = {}) {
    state.long = {
        documents: makeDocuments(options.count ?? 250), partial: false, listError: null, getError: null,
        contents: {}, graph: 'unlinked', graphError: null, listLog: [], getLog: [], ...options.long,
    };
    const long = state.long;
    state.handlers = {
        ...state.handlers,
        ontology_get: state.handlers?.ontology_get || (async ({ scope }) => ({
            status: 'ok', scope, kind: 'named', state: 'ready', name: 'document-fixture', frozen: true,
            content: 'name: document-fixture\nentity_types: []\nrelation_types: []\n',
        })),
        long_document_list: async a => {
            long.listLog.push({ ...a });
            if (long.listError) return long.listError;
            if (a.limit < 1 || a.limit > 100) return { status: 'error', message: 'limit must be an integer between 1 and 100' };
            const needle = typeof a.query === 'string' ? a.query.toLowerCase() : '';
            const rows = long.documents.filter(d => (!a.status || d.ingestion_status === a.status) && (!a.origin || d.origin === a.origin)
                && (!needle || d.filename.toLowerCase().includes(needle) || (d.source_path || '').toLowerCase().includes(needle)));
            const page = rows.slice(a.offset, a.offset + a.limit);
            return { status: 'ok', space_id: a.space_id, count: page.length, total_count: rows.length, limit: a.limit, offset: a.offset,
                documents: page, ...(long.partial ? { partial: true, warnings: [{ scope: 'mid_archive', reason: 'archive_unavailable', message: 'The MID archive namespace did not answer.' }] } : {}) };
        },
        long_document_get: async a => {
            long.getLog.push({ ...a });
            if (long.getError) return typeof long.getError === 'function' ? long.getError(a) : long.getError;
            const doc = long.documents.find(d => d.document_id === a.document_id && (!a.origin || d.origin === a.origin));
            if (!doc) return { status: 'error', message: `Document '${a.document_id}' not found` };
            const custom = long.contents[doc.document_id];
            if (custom?.document) return { status: 'ok', space_id: a.space_id, ...custom };
            if (doc.content_type === 'pdf') {
                return { status: 'ok', space_id: a.space_id, document: { ...doc, content_format: 'raw' }, content_base64: 'JVBERi0xLjQ=', content_format: 'raw',
                    content_note: `Text extraction is unsupported for ${doc.content_type}; using automatic base64 fallback.` };
            }
            const content = custom?.content ?? (doc.content_type === 'md' ? HOSTILE_MARKDOWN : `plain text of ${doc.filename}\nsecond line`);
            return { status: 'ok', space_id: a.space_id, document: { ...doc, content }, content };
        },
        graph_status: async a => {
            if (long.graphError) return long.graphError;
            const base = { status: 'ok', connected: true, bound: true, embedded: false, graph_stats: { document_count: long.documents.length } };
            if (!a.include_graph) return base;
            const link = long.graph === 'linked' || long.graph === 'many';
            // 'many': 18 more linked entities than the three below (21 in all), in a complete view.
            const extra = long.graph === 'many' ? Array.from({ length: 18 }, (_, i) => ({ id: `m${i}`, label: `Entity ${i}`, node_type: 'entity', type: 'Concept', mentions: 1, description: '' })) : [];
            return { ...base, graph_view: { status: 'ok', node_count: 4 + extra.length, edge_count: 3 + extra.length,
                total_node_count: link ? 4 + extra.length : 60, total_edge_count: link ? 3 + extra.length : 90,
                truncated: !link,
                nodes: [...extra,
                    { id: 'n1', label: 'report-0.md', node_type: 'document', type: 'Document', filename: 'report-0.md', mentions: 0, description: '',
                        ...(link ? { document_id: 'doc-0000' } : {}) },
                    { id: 'n2', label: 'Invoice engine', node_type: 'entity', type: 'System', mentions: 12, description: '' },
                    { id: 'n3', label: 'Decimal', node_type: 'entity', type: 'Concept', mentions: 7, description: '' },
                    { id: 'n4', label: HOSTILE, node_type: 'entity', type: 'Person', mentions: 2, description: '' },
                ],
                edges: [{ id: 'e1', from: 'n1', to: 'n2', type: 'MENTIONS', weight: 1 }, { id: 'e2', from: 'n1', to: 'n3', type: 'MENTIONS', weight: 1 },
                    { id: 'e3', from: 'n1', to: 'n4', type: 'MENTIONS', weight: 1 },
                    ...extra.map(node => ({ id: `e-${node.id}`, from: 'n1', to: node.id, type: 'MENTIONS', weight: 1 }))] } };
        },
    };
    return state;
}

/**
 * Non-public composition fixture. It registers a view only in the intercepted test
 * document and asks the production render port for the closed-registry module `long`
 * (`composition.modules: ['long']`): the LONG panel becomes the `long` tier of the
 * production Memory composition and frame, through the same mount, transport and
 * refresh owner. There is no extra bootstrap, route or host API.
 */
// #1693: the catalogue is the Documents tab; a Memory tier is only mounted when a test asks for it.
export async function mountSpaceLong(page, { spaceId = 'billing-api', tier = 'short', tab = 'documents', modules = ['long'] } = {}) {
    const mounted = await page.evaluate(({ spaceId, tier, tab, modules }) => {
        AdminViews.register('__space_long_fixture', (container, params, ctx) => {
            window.__spaceBaseController = HivemindLegacyHost.spaceBase.render(container, params, ctx, {
                route: params.tab === 'memory' ? { tab: 'memory', tier: params.tier } : { tab: params.tab }, memory: {}, modules,
            });
        });
        const owner = HivemindLegacyHost.mountRoute(document.getElementById('content'), {
            view: '__space_long_fixture', params: { spaceId, tier, tab },
            sessionGeneration: HivemindLegacyHost.session.current(),
        });
        return !!owner && !!window.__spaceBaseController;
    }, { spaceId, tier, tab, modules });
    if (mounted && await page.getByRole('button', { name: 'Space details', exact: true }).count())
      await page.getByRole('button', { name: 'Space details', exact: true }).click();
    return mounted;
}
