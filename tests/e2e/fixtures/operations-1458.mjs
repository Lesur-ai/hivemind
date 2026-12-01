// Helpers of the Operations specs (#1458) that sit on top of the shared analytics harness without changing it.
// #2118 retired the Operations page: OPS remains the old bookmark that the redirect specs open.
import { PORTAL_ENTRY, REACT_ENTRY } from './portal-entry.mjs';
import { getOrigin, setup } from './analytics-harness.mjs';

export const OPS = '#/operator/operations';

export const noOverflow = page => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1
    && document.querySelector('.content').scrollWidth <= document.querySelector('.content').clientWidth + 1);

/**
 * Same as `setup`, but the identity answer is decided before the first request: `whoami(base)` returns the fields
 * to merge into (or a promise for) the stock `system_whoami` answer, so a spec can sign in as another kind of
 * caller or keep the identity unsettled. The harness navigates only after the override is installed.
 */
export async function open(page, { hash = OPS, whoami, local = false, ...options } = {}) {
    const deferred = new Proxy(page, { get: (target, key) => (key === 'goto' ? async () => null : typeof target[key] === 'function' ? target[key].bind(target) : target[key]) });
    const state = await setup(deferred, { ...options, ...(local ? { permissions: ['read'] } : {}), hash });
    if (local) {
        // A local deployment: the entry document names it (the legacy shell reads it there) and the caller is declared.
        await page.addInitScript(() => {
            const mark = () => { const html = document.documentElement; if (!html) return false; html.dataset.hivemindAuth = 'off'; html.dataset.hivemindEpoch = '1'; return true; };
            if (!mark()) new MutationObserver((_, observer) => { if (mark()) observer.disconnect(); }).observe(document, { childList: true });
        });
        const declared = whoami;
        whoami = async answer => ({ caller_kind: 'local_declared', declared_agent: 'local-agent', ...(declared ? await declared(answer) : {}) });
    }
    if (whoami) {
        const base = state.tools;
        state.tools = async (name, args, route) => {
            // Hourly feed tools remain unclassified in local mode (#1666).
            if (local && ['space_hourly_summaries', 'space_hourly_sources'].includes(name)) {
                return { status: 'error', code: 'local_mode_unclassified' };
            }
            const answer = await base(name, args, route);
            if (name !== 'system_whoami') return answer;
            const identity = local ? { status: 'ok', client_name: 'local-agent', authenticated: false,
                auth_mode: 'off', mode_epoch: 1, scope: 'local-common' } : answer;
            return { ...identity, ...(await whoami(answer)) };
        };
    }
    state.url = hashPart => `${getOrigin()}/${process.env.HIVEMIND_DASHBOARD_ORIGIN ? 'admin' : options.entry || PORTAL_ENTRY}${hashPart}`;
    await page.goto(state.url(hash));
    return state;
}

export const hashOf = page => page.evaluate(() => location.hash);
export const operatorLinks = page => page.locator('#sidebarNavOperator a').evaluateAll(links => links.map(link => link.dataset.nav));

// Same value oracle on the native legacy selects and on the design-system Select popups.
export async function selectFilter(page, name, value) {
    if (!REACT_ENTRY) { await page.locator(`select[data-filter="${name}"]`).selectOption(value); return; }
    const label = await page.evaluate(({ name, value }) => {
        const m = PortalDashboardModel;
        const dictionaries = { family: m.FAMILY_LABELS, outcome: { ...m.OUTCOME_LABELS, active: 'Active (queued, running, blocked)' }, origin: m.ORIGIN_LABELS };
        const defaults = { space: 'All spaces', family: 'All families', outcome: 'All results', origin: 'Any origin' };
        return !value ? defaults[name] : name === 'limit' ? `${value} rows` : dictionaries[name]?.[value] || value;
    }, { name, value });
    await page.locator(`[data-dashboard-filter="${name}"]`).getByRole('combobox').click();
    await page.getByRole('listbox').getByRole('option', { name: label, exact: true }).click();
}
export const period = (page, value) => page.getByRole('button', { name: value, exact: true });
