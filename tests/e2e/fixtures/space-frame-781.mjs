// #781 Space frame and joint SHORT/MID reading: real admin bundle, controlled API.
// Synthetic contract data only; every /api/tool request is recorded.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { PORTAL_ENTRY } from './portal-entry.mjs';

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
const STATIC = path.join(ROOT, 'src/live_mem/static');
export const ORIGIN = 'http://portal-781.e2e';
export const HOSTILE = '<img src=x onerror="window.__portal781Xss=1">';
// #2031: computed type of a heading on the compiled build, beside its parent's type, so a heading
// whose DS token is undefined, and silently falls back to the inherited body text, cannot pass.
// HEADING_MEDIUM is the DS heading-medium role (DS Card titles, Dashboard). A sub-heading (Banner
// title pattern) keeps the heading-medium family and weight at the size of its parent context.
export const HEADING_MEDIUM = { family: 'Instrument Sans', weight: '600', size: '20px', lineHeight: '26px', letterSpacing: '-0.1px' };
export function headingType(locator) {
    return locator.evaluate(node => {
        const own = getComputedStyle(node), context = getComputedStyle(node.parentElement);
        return { family: own.fontFamily.split(',')[0].replace(/["']/g, '').trim(), weight: own.fontWeight, size: own.fontSize,
            lineHeight: own.lineHeight, letterSpacing: own.letterSpacing, context: { size: context.fontSize, lineHeight: context.lineHeight } };
    });
}
export const subHeading = type => ({ family: 'Instrument Sans', weight: '600', size: type.context.size, lineHeight: type.context.lineHeight });
// 200 % zoom of a 1440×900 window lays out as a 720×450 CSS-pixel viewport.
export const RENDERINGS = [
    { name: 'desktop-1440', width: 1440, height: 900 },
    { name: 'tablet-768', width: 768, height: 1024 },
    { name: 'mobile-390', width: 390, height: 844 },
    { name: 'zoom-200', width: 720, height: 450, deviceScaleFactor: 2 },
];
const CAPABILITIES = JSON.parse(fs.readFileSync(path.join(STATIC, 'js/admin-tool-capabilities.generated.js'), 'utf8')
    .split('Object.freeze(')[1].split(');\n')[0]);
export const READ_ONLY_ALLOWLIST = new Set(Object.entries(CAPABILITIES)
    .filter(([, meta]) => meta.portal_read_only === true).map(([name]) => name));

const STAMP = '2026-10-11T09:00:00Z';
const LONG_NAME = 'billing-api-multi-currency-invoicing-and-tax-migration-space';

export function notes(count = 12) {
    const agents = ['codex-billing', 'claude-review', 'cursor-ui', 'ops-lesur'];
    const categories = ['decision', 'issue', 'progress', 'todo', 'observation', 'insight'];
    return Array.from({ length: count }, (_, index) => ({
        filename: `note-${String(index).padStart(3, '0')}.md`,
        timestamp: new Date(Date.parse('2026-10-11T12:07:00Z') - index * 23 * 60000).toISOString(),
        agent: agents[index % agents.length],
        category: categories[index % categories.length],
        tags: index % 3 === 0 ? ['billing', 'tax'] : [],
        content: index === 1
            ? `Review of #318: retry loop swallows 409s. ${'A-very-long-unbroken-token-'.repeat(8)}`
            : `Invoices use \`Decimal\` end to end; note ${index}.`,
    }));
}

export const BANK = {
    'activeContext.md': '# Active context\n\nMulti-currency invoicing is the current milestone.\n\n## Next\n\n- Backfill legacy currencies\n- Enable EUR/GBP for pilot accounts\n- Close #318\n',
    'progress.md': '# Progress\n\n- Decimal migration done\n',
    'decisions.md': '# Decisions\n\n- Use PdfKit for invoices\n',
};

function lane(spaceId) {
    return {
        space_id: spaceId, lane_state: 'idle', queued_count: 0, queued_jobs: [], running_job: null,
        latest_jobs: [{ job_id: `${spaceId}-done`, space_id: spaceId, status: 'succeeded', scope_label: 'All agents', requested_at: STAMP, started_at: STAMP, finished_at: '2026-10-11T08:14:00Z', progress: { phase: 'done', notes_total: 64, notes_done: 64 } }],
        guarantee: 'in_memory_best_effort',
    };
}

export async function serveSpace(page, options = {}) {
    const origin = options.origin || ORIGIN;
    const state = {
        permissions: ['read', 'write', 'manage', 'admin'], spaceId: 'billing-api', notes: notes(), bank: { ...BANK },
        unknownModified: [], responses: {},
        hive: 'local_only', hasMore: true, calls: [], refusals: [], unexpected: [], errors: [], defer: new Map(),
        description: 'Billing service shared memory',
        created_by: { source: 'recorded', kind: 'user', id: 'u-julien', name: 'julien' }, ...options,
    };
    const writeTier = () => state.permissions.some(p => ['write', 'manage', 'admin'].includes(p));
    page.on('pageerror', error => state.errors.push(error.message));
    const json = (route, body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    const archive=async route=>{
        const request=route.request(),url=new URL(request.url());
    const checking = request.headers()['x-hivemind-archive'] === 'check';
    if (checking) state.archives = [...(state.archives || []), url.searchParams.get('backup_id')];
    if (state.archive) return json(route, state.archive.body, state.archive.status);
    if (checking) return json(route, { status:'ok', download_url:url.pathname+url.search });
    return route.fulfill({ status:200, contentType:'application/gzip',
        headers:{'Content-Disposition':'attachment; filename="billing-api-backup.tar.gz"'}, body:Buffer.from('synthetic archive') });
    };
    // Native attachment navigation opens a new target: page.route does not
    // intercept a popup's first request, so cover it at context level too.
    await page.context().route(origin+'/api/backups/archive?*',archive);
    await page.route('**/*', async route => {
        const request = route.request();
        const url = new URL(request.url()), p = url.pathname;
        if (url.origin !== origin) { state.unexpected.push(url.href); return route.abort(); }
        if (p === '/health') return json(route, { status: 'healthy', service: 'hivemind', version: '1.7.0-e2e', services: { s3: { status: 'ok' } } });
        // #3123: no /api/login route: the Portal never posts a token, and a request would be unexpected.
        if (p === '/api/logout') return json(route, { status: 'ok' });
        // Match portal-634's agent-only fixture: native identity is unavailable.
        // All other unknown endpoints remain failures in state.unexpected.
        if (request.method() === 'GET' && ['/api/auth17/browser/providers', '/api/auth17/browser/session'].includes(p)) {
            return json(route, { error: 'auth_runtime_state' }, 503);
        }
        if (p === '/api/spaces') return json(route, { status: 'ok', spaces: [{ space_id: state.spaceId }] });
        if (p.startsWith('/api/admin/mesh/')) return route.fulfill({ status: 404, body: '' });
        if (p === '/api/backups/archive' && request.method() === 'GET') return archive(route);
        if (p === '/api/tool') {
            const req = request.postDataJSON(), a = req.arguments || {};
            state.calls.push(req);
            // Native owner backup reads reach the real server's resource guard.
            const ownerBackupRead = state.browserOwnerBackups === true && req.tool === 'backup_list';
            if (!writeTier() && !ownerBackupRead && (!READ_ONLY_ALLOWLIST.has(req.tool) || req.tool === 'space_summary' && a.synthesis_only !== true)) {
                state.refusals.push(req);
                return json(route, { status: 'error', message: "The 'write' permission is required for this operation" }, 403);
            }
            const gate = state.defer.get(req.tool);
            if (gate) { state.defer.delete(req.tool); await gate.promise; }
            if (state.responses && Object.hasOwn(state.responses, req.tool)) return json(route, state.responses[req.tool]);
            // Dynamic emulations (#1517): a handler may return a body or a promise of one.
            if (state.handlers && Object.hasOwn(state.handlers, req.tool)) return json(route, await state.handlers[req.tool](a, req));
            const files = Object.keys(state.bank);
            switch (req.tool) {
            case 'system_whoami': return json(route, { status: 'ok', client_name: 'ops-lesur', auth_type: 'token', permissions: state.permissions, allowed_spaces: [state.spaceId] });
            case 'space_list': return json(route, { status: 'ok', total: 1, spaces: [{ space_id: state.spaceId, last_consolidation: '2026-10-11T08:14:00Z', consolidation_count: 7 }] });
            case 'bank_consolidation_queues': return json(route, { status: 'ok', lanes: [state.lane || lane(state.spaceId)], denied_spaces: [] });
            case 'space_info': return json(route, {
                status: 'ok', space_id: a.space_id, description: state.description, created_by: state.created_by, created_at: '2026-09-01T10:00:00Z',
                live: { notes_count: state.notesCount ?? 412, total_size: 182000 }, bank: { files_count: files.length, total_size: 9200 },
                last_consolidation: state.lastConsolidation === undefined ? '2026-10-11T08:14:00Z' : state.lastConsolidation,
                consolidation_count: state.consolidationCount ?? 7, synthesis_exists: true,
                hive_status_label: state.hive, consolidation_queue: state.lane || lane(a.space_id),
                automatic_consolidation: state.automaticConsolidation,
                ...(state.agents ? { agents: typeof state.agents === 'function' ? state.agents() : state.agents } : {}), // #2159
            });
            case 'live_read': {
                const filtered = state.notes.filter(note => (!a.agent || note.agent === a.agent) && (!a.category || note.category === a.category));
                // realLimits (#1515) follows the server: limit bounded at 500, has_more only when notes were cut.
                const limit = state.realLimits ? Math.min(a.limit || 50, 500) : a.limit || 50;
                const limited = filtered.slice(0, limit);
                return json(route, { status: 'ok', notes: limited, total: limited.length, has_more: state.realLimits ? filtered.length > limit : state.hasMore });
            }
            case 'bank_list': return json(route, state.responses.bank_list || { status: 'ok', file_count: files.length, files: files.map(filename => ({ filename, size: state.bank[filename].length, ...(state.unknownModified.includes(filename) ? {} : { last_modified: '2026-10-11 08:14:00+00:00' }) })) });
            case 'bank_read': return state.responses.bank_read ? json(route, state.responses.bank_read)
                : state.bank[a.filename] === undefined
                ? json(route, { status: 'not_found', message: 'File not found' })
                : json(route, { status: 'ok', filename: a.filename, content: state.bank[a.filename], size: state.bank[a.filename].length,
                    ...(state.unknownModified.includes(a.filename) ? {} : { last_modified: '2026-10-11 08:14:00+00:00' }) });
            case 'space_rules': return json(route, { status: 'ok', rules: '# Rules\n' });
            case 'graph_status': return json(route, { status: 'ok', connected: false, embedded: true, bound: false, message: 'Auto-binds at first push.' });
            case 'backup_list': return json(route, { status: 'ok', backups: state.backups || [] });
            default: return json(route, { status: 'ok' });
            }
        }
        const rel = p === '/' || p === '/' ? (options.entry || PORTAL_ENTRY) : p.startsWith('/static/') ? p.slice(8) : null;
        const file = rel && path.resolve(STATIC, rel);
        if (!file || !file.startsWith(STATIC + path.sep) || !fs.existsSync(file)) { state.unexpected.push(p); return route.fulfill({ status: 404, body: '' }); }
        const mime = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
        return route.fulfill({ status: 200, contentType: mime[path.extname(file)] || 'application/octet-stream',
            headers: path.extname(file) === '.html' ? options.htmlHeaders : undefined, body: fs.readFileSync(file) });
    });
    state.tools = () => state.calls.map(call => call.tool);
    state.hold = tool => {
        let release;
        const promise = new Promise(resolve => { release = resolve; });
        state.defer.set(tool, { promise });
        return release;
    };
    return state;
}

export { LONG_NAME };

// Non-public composition fixture (#1510). Reuses the selected real shell,
// transport and host mounts. This view exists only in the intercepted test
// document, never in shipped routing; there is no extra bootstrap or HTML.
export async function mountSpaceBase(page, { spaceId = 'billing-api', tab = 'overview', tier = 'short', longCounts = false, emptySlots = false, activity = false, overview = false, memoryComposition = false, memory = false, modules } = {}) {
    const mounted = await page.evaluate(({ spaceId, tab, tier, longCounts, emptySlots, activity, overview, memoryComposition, memory, modules }) => {
        AdminViews.register('__space_base_fixture', (container, params, ctx) => {
            window.__spaceBaseController = HivemindLegacyHost.spaceBase.render(container, params, ctx, {
                route: { tab: params.tab, tier: params.tab === 'memory' ? params.tier : undefined },
                midBank: true,
                activity: params.activity ? typeof params.activity === 'object' ? params.activity : { limit: 50 } : null,
                overview: params.overview ? {} : null,
                memory: params.memoryComposition || params.memory ? {} : null,
                ...(params.modules ? { modules: params.modules } : {}),
                readers: { secret: { tab: 'settings', read: context => context.call('space_rules') },
                    ...(params.longCounts ? { graphCount: { tab: 'overview', read: context => context.call('graph_status') } } : {}) },
                ...(params.longCounts ? { headerCounts: snapshot => ({ vault: null, documents: ['ready', 'partial'].includes(snapshot.sections.graphCount?.status)
                    ? snapshot.sections.graphCount.data?.graph_stats?.document_count : null }) } : {}),
                slots: params.emptySlots ? {} : { ...(params.activity || params.overview ? {} : { overview: 'Overview module slot', activity: 'Activity module slot' }),
                    ...(params.memoryComposition || params.memory ? {} : { memory: 'Memory module slot' }),
                    // #1512: only Recovery owns Settings; the graph module keeps this witness.
                    ...(params.modules?.some(name => ['recovery', 'settings'].includes(name)) ? {} : { settings: snapshot => snapshot.sections.secret.status === 'ready' ? 'Settings module loaded' : 'Settings module pending' }) },
            });
        });
        const owner = HivemindLegacyHost.mountRoute(document.getElementById('content'), {
            view: '__space_base_fixture', params: { spaceId, tab, tier, longCounts, emptySlots, activity, overview, memoryComposition, memory, modules },
            sessionGeneration: HivemindLegacyHost.session.current(),
        });
        return !!owner && !!window.__spaceBaseController;
    }, { spaceId, tab, tier, longCounts, emptySlots, activity, overview, memoryComposition, memory, modules: modules || null });
    if (mounted && await page.getByRole('button', { name: 'Space details', exact: true }).count())
      await page.getByRole('button', { name: 'Space details', exact: true }).click();
    return mounted;
}
// #1512: a graph_status answer shaped like the server's bounded, sanitised
// projection (synthetic IDs, allowlisted fields, at most 160 nodes/320 edges).
export function graphStatus({ nodes = 160, truncated = true, label = index => null, shape = 'bounds' } = {}) {
    if (shape === 'mock') return mockGraphStatus({ label });
    const types = ['Project', 'Concept', 'Technology', 'Person', 'Organization', 'Decision'];
    const documents = Math.min(24, Math.floor(nodes / 6));
    const list = Array.from({ length: nodes }, (_, i) => {
        const document = i >= nodes - documents;
        return { id: `n${i + 1}`, node_type: document ? 'document' : 'entity',
            label: label(i) ?? (i === 0 ? 'Hivemind' : i === 1 ? 'Project Mesh' : document ? `design-note-${i}.md` : `${types[i % types.length]} ${i + 1}`),
            type: document ? 'Document' : types[i % types.length], description: document ? '' : i === 0 ? 'Open memory layer for agents.' : '',
            mentions: document ? 0 : nodes - i, ...(document ? { filename: `design-note-${i}.md` } : {}) };
    });
    const edges = [];
    const add = (from, to, type) => { if (from !== to && edges.length < 320) edges.push({ id: `e${edges.length + 1}`, from: `n${from}`, to: `n${to}`, type, weight: 1 }); };
    const entities = nodes - documents;
    for (let i = 2; i <= entities; i++) add(i, 1 + ((i * 7) % Math.max(1, Math.min(i - 1, 12))), i % 4 ? 'RELATED_TO' : 'USES');
    for (let d = entities + 1; d <= nodes; d++) for (const target of [1, 2 + (d % 9)]) add(d, target, 'MENTIONS');
    for (let i = 3; i <= entities && edges.length < 320; i += 3) add(i, 1 + ((i * 13) % entities), 'SUPPORTS');
    return { status: 'ok', space_id: 'billing-api', connected: true, reachable: true,
        graph_stats: { document_count: documents, entity_count: entities + 63, relation_count: edges.length + 100, entity_types: {} },
        graph_view: { status: 'ok', nodes: list, edges, node_count: list.length, edge_count: edges.length,
            total_node_count: truncated ? nodes + 63 : nodes, total_edge_count: truncated ? edges.length + 100 : edges.length, truncated } };
}

// Non-public Memory fixture (#1515): the production Memory composition,
// requested through the render port's `memory` option and mounted through the
// same host route.
export async function mountSpaceMemory(page, { spaceId = 'billing-api', tier = 'short' } = {}) {
    return page.evaluate(({ spaceId, tier }) => {
        AdminViews.register('__space_memory_fixture', (container, params, ctx) => {
            window.__spaceBaseController = HivemindLegacyHost.spaceBase.render(container, params, ctx, { route: { tab: 'memory', tier: params.tier }, memory: {} });
        });
        const owner = HivemindLegacyHost.mountRoute(document.getElementById('content'), {
            view: '__space_memory_fixture', params: { spaceId, tier },
            sessionGeneration: HivemindLegacyHost.session.current(),
        });
        return !!owner && !!window.__spaceBaseController;
    }, { spaceId, tier });
}

// #1352: audit real visible text/control paint, compositing translucent fills
// through its ancestors. Disabled controls are exempt from WCAG text contrast;
// they remain in screenshots and the explicit state matrix.
export async function spaceContrast(page, selector = '#content') {
    return page.locator(selector).evaluateAll(roots => {
        const rgba = value => {
            const n = (value.match(/[\d.]+/g) || []).map(Number);
            // color-mix() computes to color(srgb r g b / a), with channels from 0 to 1.
            return value.startsWith('color(srgb') ? [n[0] * 255, n[1] * 255, n[2] * 255, n[3] ?? 1] : n;
        };
        const over = (fg, bg) => {
            const a = (fg[3] ?? 1) + (bg[3] ?? 1) * (1 - (fg[3] ?? 1));
            return [0, 1, 2].map(i => a ? (fg[i] * (fg[3] ?? 1) + bg[i] * (bg[3] ?? 1) * (1 - (fg[3] ?? 1))) / a : 0).concat(a);
        };
        const paint = (el, ink = [0, 0, 0, 0]) => {
            for (let p = el; p; p = p.parentElement) {
                const c = getComputedStyle(p);
                ink = over(ink, rgba(c.backgroundColor));
                ink[3] *= Number(c.opacity);
            }
            return over(ink, [255, 255, 255, 1]);
        };
        const luminance = rgb => rgb.slice(0, 3).map(v => v / 255).map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4).reduce((v, c, i) => v + c * [.2126, .7152, .0722][i], 0);
        const samples = roots.flatMap(root => [root, ...root.querySelectorAll('*')]).filter(el => {
            if (!el.getClientRects().length || el.closest('[hidden],[inert],[aria-hidden="true"],:disabled,[aria-disabled="true"]')) return false;
            const c = getComputedStyle(el);
            if (c.visibility !== 'visible' || c.display === 'none') return false;
            const r = el.getBoundingClientRect();
            if (r.width < 2 || r.height < 2 || c.clip !== 'auto' || el.classList.contains('sr-only') || el.classList.contains('hm-shell-sr')) return false;
            return [...el.childNodes].some(n => n.nodeType === Node.TEXT_NODE && n.textContent.trim()) || el.matches('input:not([type="checkbox"]):not([type="radio"]),textarea,select');
        }).map(el => {
            const bg = paint(el), fg = paint(el, rgba(getComputedStyle(el).color));
            const a = luminance(fg), b = luminance(bg);
            return { element: el.id || el.className || el.tagName, text: (el.value || el.textContent).trim().slice(0, 90), foreground: fg, background: bg, ratio: (Math.max(a, b) + .05) / (Math.min(a, b) + .05) };
        });
        return { samples: samples.length, failures: samples.filter(x => x.ratio < 4.5) };
    });
}

// #1512 comparable content for mock/build comparison: the shape of the
// reference demo harness (935a33f0 demo/long_mock.py, about 18 documents and
// 40 entities, 2-5 MENTIONS per document, 1.4 relations per entity) in the
// server's sanitised projection (entities by mentions, then documents).
function mockGraphStatus({ label = () => null } = {}) {
    let seed = 1512;
    const random = () => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 2147483648; };
    const pick = list => list[Math.floor(random() * list.length)];
    const sample = (list, k) => [...list].sort(() => random() - 0.5).slice(0, k);
    const names = ['Onboarding', 'Push', 'Offline', 'Release', 'Ombé', 'Alex', 'Sam', 'Équipe Paiements', 'Équipe Data', 'SRE',
        'Stripe', 'ClickHouse', 'Kubernetes', 'RGPD', 'Onboarding v3', 'Feature flags', 'Design tokens', 'SLA 99,9 %',
        'Roadmap T1 2027', 'Dashboard analytics', 'Revue adversariale', 'Sauvegardes', 'Hivemind UI', 'Mesh Sync'];
    const types = ['MCPTool', 'Enum', 'SecurityBoundary', 'ExternalService', 'Protocol', 'Layer', 'Algorithm', 'DataModel'];
    const entities = Array.from({ length: 40 }, (_, k) => ({ label: label(k) ?? (names[k % names.length] + (k < names.length ? '' : ` (${Math.floor(k / names.length) + 1})`)),
        type: k < 8 ? types[k] : pick(types), node_type: 'entity', mentions: 1 + Math.floor(random() * 24),
        description: `${names[k % names.length]} is recorded in the space's LONG memory.` }))
        .sort((a, b) => b.mentions - a.mentions);
    const documents = Array.from({ length: 18 }, (_, k) => ({ label: `note-${String(k + 1).padStart(2, '0')}.md`, type: 'Document', node_type: 'document',
        description: '', mentions: 0, filename: `note-${String(k + 1).padStart(2, '0')}.md` }));
    const nodes = [...entities, ...documents].map((node, index) => ({ id: `n${index + 1}`, ...node }));
    const entityIds = nodes.filter(node => node.node_type === 'entity').map(node => node.id);
    const edges = [];
    for (const document of nodes.filter(node => node.node_type === 'document')) {
        for (const target of sample(entityIds, 2 + Math.floor(random() * 4))) edges.push({ from: document.id, to: target, type: 'MENTIONS' });
    }
    for (let i = 0; i < 56; i++) {
        const [a, b] = sample(entityIds, 2);
        edges.push({ from: a, to: b, type: pick(['USES', 'DEPENDS_ON', 'RELATED_TO', 'OWNS', 'PART_OF']) });
    }
    edges.forEach((edge, index) => Object.assign(edge, { id: `e${index + 1}`, weight: 1 }));
    return { status: 'ok', space_id: 'billing-api', connected: true, reachable: true,
        graph_stats: { document_count: 24, entity_count: 174, relation_count: 741, entity_types: {} },
        graph_view: { status: 'ok', nodes, edges, node_count: nodes.length, edge_count: edges.length,
            total_node_count: 198, total_edge_count: 741, truncated: true } };
}
