// Doubles of the two analytics reads for browser specs (#698). They answer with
// real payloads of the delivered read surface (tests/dashboard_698_payloads.py);
// nothing here is a production measure. Specs that exercise other Dashboard
// concerns derive the active-work part of the answers from their own queue lanes.
import fs from 'node:fs';

const RAW = fs.readFileSync(new URL('./dashboard-698-payloads.json', import.meta.url), 'utf8');
export const payloads = () => JSON.parse(RAW);

const ACTIVE = { blocked: 0, queued: 0, running: 0 };
const familyOf = job => (job.kind === 'manual_compaction' ? 'compaction' : 'consolidation');
const jobsOf = lanes => lanes.flatMap(lane => [lane.running_job, lane.manual_compaction, ...(lane.queued_jobs || [])]
    .filter(job => job && ['running', 'queued'].includes(job.status)).map(job => ({ ...job, space_id: lane.space_id })));

/** The answer to `space_activity_summary` / `space_activity_operations` for the given queue lanes, or null for other tools. */
export function analyticsFor(call, lanes = [], { admin = true } = {}) {
    const args = call.arguments || {};
    const jobs = jobsOf(lanes);
    if (call.tool === 'space_activity_summary') {
        const summary = payloads()[admin ? `summary_admin_${['24h', '30d'].includes(args.window) ? args.window : '7d'}` : 'summary_scoped_7d'];
        for (const family of ['consolidation', 'compaction']) {
            summary.families[family].active = { ...ACTIVE };
            for (const job of jobs.filter(item => familyOf(item) === family)) summary.families[family].active[job.status] += 1;
        }
        return summary;
    }
    if (call.tool === 'space_activity_operations') {
        const all = payloads();
        const page = admin ? all.operations_admin_7d_page1 : all.operations_scoped_7d_page1;
        if (String(args.outcomes || '').includes('running')) {
            const template = all.operations_active.rows[0];
            return { ...all.operations_active, rows: jobs.map(job => ({ ...template, space_id: job.space_id, op_id: job.job_id, family: familyOf(job), state: job.status })) };
        }
        return page;
    }
    return null;
}
