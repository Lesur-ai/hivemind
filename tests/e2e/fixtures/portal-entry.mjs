// One shell is supported in production. Keep the environment guard to catch
// stale CI jobs that still ask for the retired legacy entry.
const requestedEntry = process.env.HM_PORTAL_ENTRY;
if (requestedEntry !== undefined && !['', 'react'].includes(requestedEntry)) {
    throw new Error('HM_PORTAL_ENTRY must be react');
}
export const PORTAL_ENTRY = 'admin-react.html';
export const REACT_ENTRY = true;
// The bootstrap owner the served entry must select (data-hm-bootstrap), so a
// journey can prove it ran the requested entry rather than the default one.
export const PORTAL_BOOTSTRAP = REACT_ENTRY ? 'react-shell' : 'legacy-shell';

// #3123: the sign-in card has no token input. When it opens, focus lands on the
// card itself, the one element of it never re-rendered while its sign-in
// methods are read again; Tab then reaches the first method. Never on body, a
// replaced element or anything behind the card.
export const signInFocus = page => page.evaluate(() => {
    const panel = document.querySelector('#loginOverlay .hm-shell-login-panel');
    const active = document.activeElement;
    if (!panel || !active || !panel.contains(active)) return `outside:${active?.id || active?.className || active?.tagName}`;
    return active === panel ? 'deliberate' : `other:${active.id || active.getAttribute('name') || active.tagName}`;
});
export const TOKEN_SIGN_IN_TEXT = /access token|read-only token|write token|paste token|legacy token/i;

export const autoRefreshControl = page => page.locator('#portalAutoEnabled, #portalAutoControl [role="checkbox"]');
export const refreshIntervalControl = page => page.locator('#portalInterval, #portalIntervalControl [role="combobox"]');
export async function selectRefreshInterval(page, value) {
    const control = refreshIntervalControl(page);
    if (await control.evaluate(element => element.tagName === 'SELECT')) await control.selectOption(value);
    else {
        await control.click();
        await page.getByRole('listbox').getByRole('option', { name: `${value} s`, exact: true }).click();
    }
}

// Painted controls keep their catalogue geometry; transparent pseudo elements
// can provide the product's larger pointer region. Check computed hit geometry
// and real hit-testing when the whole target is in the viewport. `horizontal`
// also hit-tests 21px left and right of the centre, so a neighbour's region
// overlapping this control is reported (#1205). `chrome` ignores the sticky
// application header covering a scrolled-under control (#1203).
export async function smallTouchTargets(page, selector, { horizontal = false, chrome = false } = {}) {
    return page.locator(selector).evaluateAll((nodes, { horizontal, chrome }) => nodes.filter(el=>el.getClientRects().length&&!el.closest('[hidden]')).flatMap(el=>{
        if(el.matches('span.dash-bar-row'))el=el.closest('button');
        const r=el.getBoundingClientRect(),p=getComputedStyle(el,'::after');
        const expanded=p.content==='""'&&p.position==='absolute';
        const width=expanded?Math.max(r.width,parseFloat(p.width)||0,parseFloat(p.minWidth)||0):r.width;
        const height=expanded?Math.max(r.height,parseFloat(p.height)||0,parseFloat(p.minHeight)||0):r.height;
        const name=el.getAttribute('aria-label')||el.id||el.textContent.trim().slice(0,60);
        if(width<43.5||height<43.5)return [`${name}: ${Math.round(width)}x${Math.round(height)}`];
        if(expanded&&r.top>=24&&r.bottom<=innerHeight-24&&r.left>=24&&r.right<=innerWidth-24&&!el.closest('[inert],[aria-hidden="true"]')&&!el.disabled){
            const cx=r.x+r.width/2,cy=r.y+r.height/2;
            for(const [x,y] of [[cx,cy-21],[cx,cy+21],...(horizontal?[[cx-21,cy],[cx+21,cy]]:[])]){
                const hit=document.elementFromPoint(x,y);
                // `chrome`: the sticky application header may legitimately cover a scrolled-under control.
                // The React shell's topbar sits in the DS AppShell's sticky <header>.
                if(chrome&&hit?.closest('.hm-shell-topbar, header:has(.hm-shell-topbar)'))continue;
                if(!hit||!el.contains(hit))return [`${name}: 44px pointer region intercepted by ${hit?.tagName}.${hit?.className}`];
            }
        }
        return [];
    }), { horizontal, chrome });
}

// #2134: layout defects of the visible DS cards inside `selector`. `brokenWords` lists title words split
// across two lines (identifiers in `allowBroken` may break at their own hyphens), `misalignedRows` the card
// rows whose footer dividers sit at different heights, and `wrappedActions` footer buttons whose label wraps.
export async function cardLayoutDefects(page, selector, { allowBroken = [] } = {}) {
    return page.locator(selector).first().evaluate((root, allowBroken) => {
        const lines = range => new Set([...range.getClientRects()].filter(rect => rect.width > 0).map(rect => Math.round(rect.top))).size;
        const cards = [...root.querySelectorAll('[data-slot="card"]')].filter(card => card.getClientRects().length);
        const brokenWords = [], rows = new Map(), wrappedActions = [];
        for (const card of cards) {
            const title = card.querySelector('[data-slot="card-title"]');
            const walker = title && document.createTreeWalker(title, NodeFilter.SHOW_TEXT);
            for (let node = walker?.nextNode(); node; node = walker.nextNode()) {
                for (const match of node.data.matchAll(/\S+/g)) {
                    const range = document.createRange();
                    range.setStart(node, match.index); range.setEnd(node, match.index + match[0].length);
                    if (lines(range) > 1 && !allowBroken.includes(match[0])) brokenWords.push(match[0]);
                }
            }
            const top = Math.round(card.getBoundingClientRect().top);
            const footer = card.querySelector('[data-slot="card-footer"]');
            rows.set(top, [...rows.get(top) || [], footer ? Math.round(footer.getBoundingClientRect().top) : null]);
            for (const button of card.querySelectorAll('[data-slot="card-footer"] button')) {
                const range = document.createRange(); range.selectNodeContents(button);
                if (lines(range) > 1) wrappedActions.push(button.textContent.trim());
            }
        }
        return { cards: cards.length, brokenWords, wrappedActions,
            misalignedRows: [...rows.values()].filter(row => row.length > 1 && new Set(row).size > 1) };
    }, allowBroken);
}

// #1203: the Documents filters are native controls in the legacy entry and design
// system controls in the React entry. The selectors, choices and labels are the
// panel's own; the request each choice produces is asserted by the journeys.
const DOCUMENT_FILTER_ID = { query: '#sdDocumentQuery', status: '#sdDocumentStatus', origin: '#sdDocumentOrigin' };
const DOCUMENT_FILTER_LABEL = {
    status: { '': 'Any status', running: 'Running', succeeded: 'Succeeded', deprecated: 'Deprecated', cleanup_pending: 'Cleanup pending' },
    origin: { '': 'All origins', document: 'Documents', mid_archive: 'MID archives' },
};
export const documentFilter = (page, name) => (REACT_ENTRY && name !== 'query'
    ? page.locator(`[data-documents-filter="${name}"] [role="combobox"]`) : page.locator(DOCUMENT_FILTER_ID[name]));
export async function chooseDocumentFilter(page, name, value) {
    if (!REACT_ENTRY) return documentFilter(page, name).selectOption(value);
    await documentFilter(page, name).click();
    await page.getByRole('listbox').getByRole('option', { name: DOCUMENT_FILTER_LABEL[name][value], exact: true }).click();
}
export async function expectDocumentFilter(page, name, value, expect) {
    if (!REACT_ENTRY || name === 'query') return expect(documentFilter(page, name)).toHaveValue(value);
    return expect(documentFilter(page, name)).toHaveText(DOCUMENT_FILTER_LABEL[name][value]);
}
// A refresh the page itself performs (auto-refresh, Space refresh) while a modal Drawer is
// open; a pointer cannot reach the control behind the Drawer, a refresh still can.
export const refreshLongPanel = page => page.locator('[data-action="sd-long-refresh"]').evaluate(button => button.click());
