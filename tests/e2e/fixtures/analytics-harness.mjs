// Shared browser harness of the analytics specs (#698, extracted for #1458): the real static bundle served
// from disk, the shell routes and a scripted /api/tool. `state` is live: tests replace its handlers.
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { payloads } from './dashboard-698.mjs';
import { PORTAL_ENTRY } from './portal-entry.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '../../..');
const STATIC = path.join(ROOT, 'src/live_mem/static');
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
let server, origin;
export const getOrigin = () => origin;

/** Registers the static server hooks of a spec (HIVEMIND_DASHBOARD_ORIGIN targets an existing server instead). */
export function serveStatic(test) {
    test.beforeAll(async () => {
        if (process.env.HIVEMIND_DASHBOARD_ORIGIN) { origin = process.env.HIVEMIND_DASHBOARD_ORIGIN; return; }
        server = http.createServer((request, response) => {
            const pathname = decodeURIComponent(new URL(request.url, 'http://localhost').pathname);
            const relative = pathname.startsWith('/static/') ? pathname.slice('/static/'.length) : pathname.slice(1);
            const candidate = path.resolve(STATIC, relative);
            if (!candidate.startsWith(STATIC + path.sep) || !fs.existsSync(candidate) || !fs.statSync(candidate).isFile()) { response.writeHead(404).end('not found'); return; }
            response.writeHead(200, { 'content-type': TYPES[path.extname(candidate)] || 'application/octet-stream' });
            fs.createReadStream(candidate).pipe(response);
        });
        await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
        origin = `http://127.0.0.1:${server.address().port}`;
    });
    test.afterAll(async () => { if (server) await new Promise(resolve => server.close(resolve)); });
}

const json = (route, data, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(data) });
export const job = (id, space, status, extra = {}) => ({ job_id: id, space_id: space, status, scope_label: 'All agents', requested_by: 'operator', ...extra });

/** Routes the shell and the tool endpoint. `state` is live: tests replace its handlers to script a scenario. */
export async function setup(page, { permissions = ['admin'], hash = '#/dashboard', summary, operations, active = true, spaces, entry = PORTAL_ENTRY } = {}) {
    const P = payloads();
    const admin = permissions.includes('admin');
    const state = {
        calls: [], requests: [], P,
        summary: summary || (args => structuredClone(admin ? P[`${args.outcomes === 'succeeded,partial,failed' ? 'summary_executed' : 'summary_admin'}_${args.window}`] || P.summary_admin_7d : P.summary_scoped_7d)),
        operations: operations || (args => {
            if (String(args.outcomes || '').includes('running')) return structuredClone(P.operations_active);
            return structuredClone(args.cursor === 'cursor-admin-7d-page-2' ? P.operations_admin_7d_page2 : admin ? P.operations_admin_7d_page1 : P.operations_scoped_7d_page1);
        }),
        tools: (name, args) => {
            if (name === 'system_whoami') return { status: 'ok', client_name: 'qa-698', auth_type: 'stored', permissions, token_hash: 'sha256:' + '9'.repeat(64) };
            if (name === 'space_list') return { status: 'ok', total: (spaces || P.spaces).length, spaces: (spaces || (admin ? P.spaces : P.scoped_spaces)).map((space_id, i) => ({ space_id, description: `Synthetic ${space_id}`, last_consolidation: new Date(Date.UTC(2026, 9, 12, 9, 50 - i * 7)).toISOString(), consolidation_count: 20 + i, total_notes_processed: 300 + i * 17 })) };
            if (name === 'space_hourly_summaries') return { status: 'ok', content: 'untrusted_data', as_of: '2026-10-31T10:30:00Z', scope: { spaces: (spaces || P.spaces).length, denied: [] }, coverage: { days: 7, limit: 10, spaces_omitted: 0, unverified: [] }, entries: [] };
            if (name === 'space_activity_summary') return state.summary(args);
            if (name === 'space_activity_operations') return state.operations(args);
            if (name === 'bank_consolidation_queues') return { status: 'ok', denied_spaces: [], lanes: String(args.space_ids).split(',').filter(Boolean).map(space_id => ({ space_id, lane_state: 'running', queued_count: 0, queued_jobs: [], latest_jobs: [],
                running_job: active && space_id === 'billing-api' ? job('job-live-698', space_id, 'running', { started_at: '2026-10-12T10:02:40Z', progress: { phase: 'batch_running', batch_size: 8, notes_done: 24, notes_total: 61, batches_done: 3, batches_total: 8, current_batch: 4 } }) : null,
                manual_compaction: active && space_id === 'infra' ? job('compact-live-698', space_id, 'running', { kind: 'manual_compaction', started_at: '2026-10-12T10:03:50Z' }) : null })) };
            return { status: 'error', message: `Unexpected fixture tool: ${name}` };
        },
    };
    await page.route('**/*', async route => {
        const url = new URL(route.request().url());
        state.requests.push(url.href);
        if (url.pathname === '/api/spaces') return json(route, { status: 'ok', spaces: [{ space_id: 'billing-api' }] });
        if (url.pathname === '/health') return json(route, { status: 'healthy', version: '1.7.0', services: { s3: { status: 'ok' } } });
        if (url.pathname === '/api/tool') {
            const call = route.request().postDataJSON(); state.calls.push(call);
            const answer = await state.tools(call.tool, call.arguments || {}, route);
            if (answer && answer.__http) return json(route, answer.body || {}, answer.__http);
            return json(route, answer);
        }
        // Keep the same controlled API boundary when static bytes use real middleware.
        if (url.pathname.startsWith('/api/')) return json(route, {status:'not_found'}, 404);
        if (process.env.HIVEMIND_DASHBOARD_ORIGIN) return route.continue();
        const relative = (url.pathname === '/' || url.pathname === `/${entry}`) ? entry : url.pathname.startsWith('/static/') ? url.pathname.slice('/static/'.length) : '';
        const file = path.join(STATIC, relative);
        if (relative && file.startsWith(STATIC) && fs.existsSync(file) && fs.statSync(file).isFile()) return route.fulfill({ contentType: TYPES[path.extname(file)] || 'application/octet-stream', body: fs.readFileSync(file) });
        return route.fulfill({ status: 404, body: '' });
    });
    state.tool = name => state.calls.filter(call => call.tool === name);
    await page.goto(`${origin}/${process.env.HIVEMIND_DASHBOARD_ORIGIN ? 'admin' : entry}${hash}`);
    return state;
}
