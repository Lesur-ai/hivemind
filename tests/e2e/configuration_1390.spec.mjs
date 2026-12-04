// Existing equivalents: portal-634's real entry/assets/session/evidence harness,
// existing scope/session journeys. This adds only #1390's catalogue and drafts.
import fs from 'node:fs';
import { expect } from '@playwright/test';
import { test, routePortal, ORIGIN, configureViewport, evidence, VIEWPORTS } from './fixtures/portal-634.mjs';
import { REACT_ENTRY, PORTAL_BOOTSTRAP, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { tabTo } from './fixtures/portal-634.mjs';
const fixture = JSON.parse(fs.readFileSync(new URL('./fixtures/configuration-1390.json', import.meta.url)));

async function setup(page) {
    const state = await routePortal(page);
    Object.assign(state, {policy:{source:'instance', threshold:50, global_threshold:50, space_created_at:'2026-10-28T12:00:00Z', state:'waiting'}, configMode:'ok', conflict:false});
    await page.route('**/api/tool', async route => {
        const req = route.request().postDataJSON();
        if (!['admin_configuration','space_auto_consolidation','space_info'].includes(req.tool)) return route.fallback();
        state.calls.push(req);
        const reply = body => route.fulfill({contentType:'application/json',body:JSON.stringify(body)});
        if (req.tool === 'admin_configuration') {
            if (state.deferConfig) await state.deferConfig;
            if (state.configMode === 'denied') return reply({status:'error',reason:'admin_required',message:'Deployment operator authority required.'});
            const data = structuredClone(fixture);
            if (state.configMode === 'partial') { data.status='partial'; data.sections[1]={status:'unavailable',service:'long',entries:[]}; }
            if (state.missingSettings) data.missing_settings = state.missingSettings;
            if (req.arguments.changes) {
                const removal=req.arguments.changes.BANK_FILE_MAX_SIZE === null;
                data.draft={env:removal ? '' : "BANK_FILE_MAX_SIZE='42000'\n", assignments:removal ? {} : {BANK_FILE_MAX_SIZE:42000},removals:removal ? ['BANK_FILE_MAX_SIZE'] : [],services:['core'],message:'Preview only. Process environment takes precedence over .env; restart after deployment. Nothing was applied.'};
                if (req.arguments.changes.CONSOLIDATION_BATCH_SIZE === 4) Object.assign(data.draft,
                    {env:"CONSOLIDATION_BATCH_SIZE='4'\n",assignments:{CONSOLIDATION_BATCH_SIZE:4}});
            }
            return reply(data);
        }
        if (req.tool === 'space_info') return reply({status:'ok', automatic_consolidation:state.policy});
        if (state.conflict) return reply({status:'error',reason:'policy_conflict'});
        expect(req.arguments.expected).toEqual({source:state.policy.source,threshold:state.policy.threshold,space_created_at:state.policy.space_created_at});
        state.policy={...state.policy,source:req.arguments.threshold === 'default' ? 'instance' : 'space',
            threshold:req.arguments.threshold === 'default' ? state.policy.global_threshold : req.arguments.threshold};
        return reply({status:'ok',...state.policy});
    });
    return state;
}
async function ready(page) {
    await page.goto(`${ORIGIN}/#/operator/configuration`);
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', PORTAL_BOOTSTRAP);
    if (REACT_ENTRY) await page.getByRole('tab',{name:'Memory',exact:true}).click();
    await expect(page.locator('#configurationPage')).toContainText('MID file compaction threshold');
}
async function choose(page, label, value, name) {
    const control = REACT_ENTRY ? page.getByRole('combobox',{name:label,exact:true}) : page.getByLabel(label,{exact:true});
    if (!REACT_ENTRY) await control.selectOption(value);
    else { await control.click(); await page.getByRole('option',{name,exact:true}).click(); }
}
for (const viewport of VIEWPORTS.slice(0,3)) for (const theme of ['light','dark']) {
    test(`configuration ${viewport.name} ${theme}`, async ({page},info) => {
        await configureViewport(page,viewport); await page.addInitScript(theme=>localStorage.setItem('hivemind.portal.theme',theme),theme);
        const state=await setup(page); await ready(page);
        if (REACT_ENTRY) {
            await page.getByRole('tab',{name:'Overview',exact:true}).click();
            await expect(page.locator('#configurationPage')).toContainText('Hivemind WAF');
            await page.getByRole('tab',{name:'Advanced',exact:true}).click();
        } else await expect(page.locator('#configurationPage')).toContainText('WAF');
        const corePort=REACT_ENTRY ? page.locator('[data-config-key="MCP_SERVER_PORT"]').filter({has:page.getByText('core',{exact:true})}) : page.locator('[data-config-entry="core:MCP_SERVER_PORT"]');
        const longSetting=REACT_ENTRY ? page.locator('[data-config-key="MCP_SERVER_PORT"]').filter({has:page.getByText('long',{exact:true})}) : page.locator('[data-config-entry="long:MCP_SERVER_PORT"]');
        const longObserved=page.locator('[data-config-key="long.http.port"], [data-config-entry="long:long.http.port"]');
        await expect(corePort).toContainText('8000');
        await expect(longSetting).toContainText('Not observed');
        await expect(longSetting).not.toContainText('8000');
        await expect(longObserved).toContainText('8002');
        if (REACT_ENTRY) await page.getByRole('tab',{name:'Memory',exact:true}).click();
        expect(state.reads('inference_self_test')).toHaveLength(0);
        expect(state.reads('space_auto_consolidation')).toHaveLength(0);
        const initial=state.reads('admin_configuration').length;
        await page.waitForTimeout(150);
        expect(state.reads('admin_configuration')).toHaveLength(initial);
        await expect(page.locator('#configurationPage')).not.toContainText('synthetic');
        if (REACT_ENTRY) expect(await page.locator('.hm-configuration').evaluate(root => {
            const color=getComputedStyle(root).color;
            return [...root.querySelectorAll('h1,h2,h3')].every(heading=>getComputedStyle(heading).color===color);
        })).toBe(true);
        await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth)).toBe(true);
        await evidence(page,state,info,`configuration-${viewport.name}-${theme}`,viewport);
        expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
    });
}
test('global draft copy, invalidation and space zero/inherit/conflict', async ({page},info) => {
    const viewport=VIEWPORTS[0]; await configureViewport(page,viewport);
    const state=await setup(page); await page.addInitScript(()=>{window.copied=''; Object.defineProperty(navigator,'clipboard',{value:{writeText:async value=>{window.copied=value;}}});});
    await ready(page);
    const row=REACT_ENTRY ? page.locator('[data-config-key="BANK_FILE_MAX_SIZE"]') : page.locator('details').filter({has:page.locator('code',{hasText:'BANK_FILE_MAX_SIZE'})});
    if (REACT_ENTRY) await row.getByRole('button',{name:'Details · MID file compaction threshold',exact:true}).click();
    else await row.locator('summary').click();
    const input=REACT_ENTRY ? row.getByRole('textbox') : row.locator('input');
    await input.fill('42000'); if (!REACT_ENTRY) await input.dispatchEvent('change');
    if (REACT_ENTRY) {
        await page.getByRole('tab',{name:'Network',exact:true}).click();
        await expect(page.locator('#configurationPage')).toContainText('1 pending changes');
        await page.getByRole('tab',{name:'Memory',exact:true}).click();
    }
    await page.getByRole('button',{name:'Validate .env preview',exact:true}).click();
    await expect(page.locator('#configurationPage')).toContainText('Preview only');
    await page.getByRole('button',{name:'Copy .env changes',exact:true}).click();
    expect(await page.evaluate(()=>window.copied)).toBe("BANK_FILE_MAX_SIZE='42000'\n");
    expect(state.reads('admin_configuration').at(-1).arguments).toEqual({changes:{BANK_FILE_MAX_SIZE:42000}});
    expect(state.reads('space_auto_consolidation')).toHaveLength(0);
    await evidence(page,state,info,'configuration-draft',viewport);
    await input.fill('43000'); if (!REACT_ENTRY) await input.dispatchEvent('change');
    await expect(page.getByRole('button',{name:'Copy .env changes',exact:true})).toHaveCount(0);
    await choose(page,'Scope','space:demo','Space · demo');
    await expect(page.locator('#configurationPage')).toContainText('Global default');
    await choose(page,'Policy','override','Set override');
    const threshold=page.getByLabel('Eligible notes',{exact:true});
    await threshold.fill('0'); if (!REACT_ENTRY) await threshold.dispatchEvent('change');
    await page.getByRole('button',{name:'Save overrides',exact:true}).click();
    await expect(page.locator('#configurationPage')).toContainText('saved and verified');
    expect(state.reads('space_auto_consolidation').at(-1).arguments.threshold).toBe(0);
    await choose(page,'Policy','inherit','Inherit global');
    await page.getByRole('button',{name:'Save overrides',exact:true}).click();
    await expect.poll(()=>state.reads('space_auto_consolidation').length).toBe(2);
    await expect(page.locator('#configurationPage')).toContainText('saved and verified');
    expect(state.reads('space_auto_consolidation').at(-1).arguments.threshold).toBe('default');
    state.conflict=true;
    await page.getByRole('button',{name:'Save overrides',exact:true}).click();
    await expect(page.locator('#configurationPage')).toContainText('Conflict');
    await expect(page.getByRole('button',{name:'Save overrides',exact:true})).toBeDisabled();
    await evidence(page,state,info,'configuration-conflict',viewport);
    expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
});
test('search, keyboard edit, invalid input and explicit removal', async ({page},info) => {
    const viewport=VIEWPORTS[0]; await configureViewport(page,viewport);
    const state=await setup(page); await ready(page);
    if (REACT_ENTRY) {
        await page.getByRole('combobox',{name:'Family',exact:true}).click();
        await expect(page.getByRole('option',{name:'Memory',exact:true})).toBeVisible();
        await evidence(page,state,info,'configuration-family-open',viewport);
        await page.getByRole('option',{name:'Memory',exact:true}).click();
    }
    const search=REACT_ENTRY ? page.getByRole('textbox',{name:'Search settings'}) : page.locator('[data-config="search"]');
    await search.fill('BANK_FILE_MAX_SIZE'); if (!REACT_ENTRY) await search.dispatchEvent('change');
    const row=page.locator('[data-config-key="BANK_FILE_MAX_SIZE"], [data-config-entry="core:BANK_FILE_MAX_SIZE"]');
    await expect(row).toHaveCount(1);
    const disclosure=REACT_ENTRY ? row.getByRole('button',{name:'Details · MID file compaction threshold'}) : row.locator('summary');
    await tabTo(page,disclosure,30); await page.keyboard.press('Enter');
    const input=REACT_ENTRY ? row.getByRole('textbox') : row.locator('input');
    await tabTo(page,input,10); await page.keyboard.type('not-a-number');
    if (!REACT_ENTRY) await input.dispatchEvent('change');
    await page.getByRole('button',{name:'Validate .env preview',exact:true}).click();
    await expect(page.locator('#configurationPage')).toContainText('Invalid draft value');
    expect(state.reads('admin_configuration')).toHaveLength(1);
    await input.fill(''); if (!REACT_ENTRY) await input.dispatchEvent('change');
    await expect(page.getByRole('button',{name:'Validate .env preview',exact:true})).toBeDisabled();
    await expect(page.locator('#configurationPage')).toContainText('0 pending changes');
    await search.fill(''); if (!REACT_ENTRY) await search.dispatchEvent('change');
    const batch=page.locator('[data-config-key="CONSOLIDATION_BATCH_SIZE"], [data-config-entry="core:CONSOLIDATION_BATCH_SIZE"]');
    if (REACT_ENTRY) await batch.getByRole('button',{name:'Details · Consolidation model batch',exact:true}).click();
    else await batch.locator('summary').click();
    const batchInput=REACT_ENTRY ? batch.getByRole('textbox') : batch.locator('input');
    await batchInput.fill('4'); if (!REACT_ENTRY) await batchInput.dispatchEvent('change');
    await input.fill('42000'); if (!REACT_ENTRY) await input.dispatchEvent('change');
    await input.fill(''); if (!REACT_ENTRY) await input.dispatchEvent('change');
    await expect(page.locator('#configurationPage')).toContainText('1 pending changes');
    await page.getByRole('button',{name:'Validate .env preview',exact:true}).click();
    expect(state.reads('admin_configuration').at(-1).arguments).toEqual({changes:{CONSOLIDATION_BATCH_SIZE:4}});
    await batch.getByRole('button',{name:'Undo change',exact:true}).click();
    await row.getByRole('button',{name:REACT_ENTRY ? 'Prepare removal from .env' : 'Remove override from .env',exact:true}).click();
    await page.getByRole('button',{name:'Validate .env preview',exact:true}).click();
    expect(state.reads('admin_configuration').at(-1).arguments).toEqual({changes:{BANK_FILE_MAX_SIZE:null}});
    await expect(page.locator('#configurationPage')).toContainText('BANK_FILE_MAX_SIZE');
    await evidence(page,state,info,'configuration-removal-keyboard',viewport);
    await row.getByRole('button',{name:'Undo change',exact:true}).click();
    await expect(page.getByRole('button',{name:'Validate .env preview',exact:true})).toBeDisabled();
    expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
});
test('partial, unauthorized, loading and obsolete route response', async ({page},info) => {
    const viewport=VIEWPORTS[0]; await configureViewport(page,viewport);
    const state=await setup(page); state.configMode='partial'; await ready(page);
    await expect(page.locator('#configurationPage')).toContainText('long · unavailable').catch(async()=>await expect(page.locator('#configurationPage')).toContainText('long: unavailable'));
    await evidence(page,state,info,'configuration-partial',viewport);
    state.configMode='denied'; await page.locator('#configurationPage').getByRole('button',{name:'Refresh',exact:true}).click();
    await expect(page.locator('#configurationPage')).toContainText('Deployment operator authority required');
    await evidence(page,state,info,'configuration-denied',viewport);
    let release; state.deferConfig=new Promise(resolve=>{release=resolve;}); state.configMode='ok';
    await page.locator('#configurationPage').getByRole('button',{name:'Refresh',exact:true}).click();
    await expect(page.locator('#configurationPage')).toContainText('Loading configuration');
    await evidence(page,state,info,'configuration-loading',viewport);
    await page.evaluate(()=>{location.hash='#/spaces';});
    release(); await expect(page.locator('#configurationPage')).toHaveCount(0);
    expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
});

test('required setting is visible in an operator dialog on partial configuration', async ({page}, info) => {
    test.skip(!REACT_ENTRY, 'The React Portal presents the diagnostic dialog.');
    const viewport = VIEWPORTS[2];
    await configureViewport(page, viewport);
    const state = await setup(page);
    state.configMode = 'partial';
    state.missingSettings = [{
        key: 'AUTH_OIDC_CONNECTIONS_FILE',
        service: 'Core',
        impact: 'Active OIDC connections cannot be used to sign in.',
        action: 'Set the path to the private OIDC connections file and restart Core.',
    }];

    await page.goto(`${ORIGIN}/#/operator/configuration`);
    const dialog = page.getByRole('dialog', {name: 'Required configuration missing'});
    await expect(dialog).toContainText('AUTH_OIDC_CONNECTIONS_FILE');
    await expect(dialog).toContainText('Active OIDC connections cannot be used to sign in.');
    await expect(dialog).toContainText('restart Core');
    await evidence(page, state, info, 'configuration-required-settings', viewport);
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);

    const configuration = page.locator('#configurationPage');
    await configuration.getByRole('button', {name: 'Refresh', exact: true}).click();
    const review = configuration.getByRole('button', {name: 'Review required settings'});
    await expect(review).toBeVisible();
    await expect(dialog).toHaveCount(0);
    await review.click();
    await expect(dialog).toBeVisible();
    await dialog.getByRole('button', {name: 'Close', exact: true}).click();
    await expect(dialog).toHaveCount(0);

    state.configMode = 'denied';
    const refresh = configuration.getByRole('button', {name: 'Refresh', exact: true});
    await refresh.press('Enter');
    await expect(configuration).toContainText('Deployment operator authority required');
    await expect(refresh).toBeFocused();
    await expect(review).toHaveCount(0);
    await expect(dialog).toHaveCount(0);
    expect(state.errors).toEqual([]);
});

// #1400 adds an observation condition absent from the existing catalogue tests.
// Reuse the same real entry, fixtures, themes and screenshot/evidence harness.
for (const viewport of VIEWPORTS.slice(0,3)) for (const theme of ['light','dark']) {
test(`upstream routes, provenance, stale and absent collection ${viewport.name} ${theme}`, async ({page},info) => {
    test.skip(!REACT_ENTRY, 'Network presentation belongs to the React Portal; legacy keeps the raw diagnostic.');
    await configureViewport(page,viewport);
    await page.addInitScript(theme=>localStorage.setItem('hivemind.portal.theme',theme),theme);
    const state=await setup(page);
    const metrics={body_bytes:78643200,read_seconds:1800,write_seconds:1800,headers_seconds:1800,
        rate_events:600,rate_window_seconds:60,rate_key:'remote_host',global_events:1500,global_window_seconds:60,global_key:'remote_host',body_inspection:false};
    const hops=['waf','proxy'].map(service=>({service,status:'ok',version:service==='waf'?'v2.11.7':'v2.11.4',
        config_sha256:'a'.repeat(64),started_at:'2026-10-28T16:00:00Z',proof:service==='waf'?'startup_match':'active_api',routes:{
            mcp:{enabled:true,metrics:service==='waf'?metrics:{body_inspection:false}},
            api:{enabled:true,metrics:service==='waf'?{...metrics,body_bytes:undefined,read_seconds:300,write_seconds:300,headers_seconds:300,rate_events:120,body_inspection:true,
                inspection_bytes:75000000,inspection_no_files_bytes:75000000,inspection_action:'ProcessPartial',tool_body_inspection:false}:{body_inspection:false}},
            mesh:{enabled:false,metrics:{}}
        }}));
    let status='ok', ttl=300;
    await page.route('**/api/tool',route=>{
        const req=route.request().postDataJSON();
        if(req.tool!=='admin_configuration')return route.fallback();
        state.calls.push(req);
        const data=structuredClone(fixture);
        data.sections[2]=status==='not_observed' ? {service:'upstream',status,entries:[],hops:[]}
            : {service:'upstream',status,entries:[],hops,observed_at:new Date().toISOString(),max_age_seconds:ttl};
        return route.fulfill({contentType:'application/json',body:JSON.stringify(data)});
    });
    await ready(page);
    await page.getByRole('textbox',{name:'Search settings',exact:true}).fill('body_bytes');
    await page.getByRole('button',{name:'Network · MCP',exact:true}).click();
    await expect(page.getByText('75 MiB',{exact:true})).toBeVisible();
    await expect(page.getByText('30 min',{exact:true})).toBeVisible();
    await page.getByRole('button',{name:'Sources and verification',exact:true}).click();
    await expect(page.getByRole('dialog')).toContainText('Verified startup configuration');
    await page.screenshot({path:info.outputPath('configuration-sources-drawer.png')});
    await page.getByRole('dialog').getByRole('button',{name:'Close',exact:true}).click();
    await expect(page.locator('[data-network-metric="body_bytes"]')).toContainText('Defaults not qualified');
    await page.getByRole('button',{name:'Details · Transport timeouts',exact:true}).click();
    await expect(page.getByRole('dialog')).toContainText('Transport read timeout');
    await page.getByRole('dialog').getByRole('button',{name:'Close',exact:true}).click();
    await page.getByRole('button',{name:'Interface / API',exact:true}).click();
    await expect(page.getByText('5 min',{exact:true})).toBeVisible();
    await expect(page.locator('[data-network-metric="body_bytes"]')).not.toContainText('75 MiB');
    await expect(page.locator('#configurationPage')).toContainText('/api/tool body bypassed');
    const routeTops=await page.getByRole('group',{name:'Network route',exact:true}).getByRole('button').evaluateAll(nodes=>nodes.map(node=>Math.round(node.getBoundingClientRect().top)));
    expect(new Set(routeTops).size).toBe(1);
    expect(await page.locator('.hm-configuration').evaluate(root => {
        const color=getComputedStyle(root).color;
        return [...root.querySelectorAll('h1,h2,h3')].every(heading=>getComputedStyle(heading).color===color);
    })).toBe(true);

    await page.evaluate(()=>scrollTo(0,0));
    await evidence(page,state,info,'configuration-network-api',viewport);
    await page.screenshot({path:info.outputPath('configuration-network-full.png'),fullPage:true});
    await page.getByRole('button',{name:'Mesh',exact:true}).click();
    await expect(page.locator('#configurationPage')).toContainText('Inactive route');
    status='stale';await page.locator('#configurationPage').getByRole('button',{name:'Refresh',exact:true}).click();
    await page.getByRole('tab',{name:'Network',exact:true}).click();
    await expect(page.locator('#configurationPage')).toContainText('Last observations are stale');
    await page.evaluate(()=>scrollTo(0,0));
    await evidence(page,state,info,'configuration-network-stale',viewport);
    status='ok';ttl=1;await page.locator('#configurationPage').getByRole('button',{name:'Refresh',exact:true}).click();
    await page.getByRole('tab',{name:'Overview',exact:true}).click();
    const beforeExpiry=state.reads('admin_configuration').length;
    await expect(page.getByRole('region',{name:'Instance services',exact:true})).toContainText('Stale');
    await page.evaluate(()=>scrollTo(0,0));
    await page.getByRole('region',{name:'Instance services',exact:true}).getByText('HTTPS proxy',{exact:true}).evaluate(element=>element.scrollIntoView({block:'center'}));
    await page.screenshot({path:info.outputPath('configuration-overview-stale.png'),fullPage:true});
    await page.getByRole('tab',{name:'Network',exact:true}).click();
    await expect(page.locator('#configurationPage')).toContainText('Last observations are stale');
    expect(state.reads('admin_configuration')).toHaveLength(beforeExpiry);
    status='not_observed';await page.locator('#configurationPage').getByRole('button',{name:'Refresh',exact:true}).click();
    await page.getByRole('tab',{name:'Network',exact:true}).click();
    await expect(page.locator('#configurationPage')).not.toContainText('75 MiB');
    await expect(page.locator('#configurationPage')).toContainText('No qualified deployment report');
    await page.evaluate(()=>scrollTo(0,0));
    await evidence(page,state,info,'configuration-network-absent',viewport);
    expect(state.errors).toEqual([]);expect(state.unexpected).toEqual([]);
});

}

// #1739 searched for equivalents: this spec's catalogue, draft and network
// journeys, portal-entry's smallTouchTargets and portal-634's tabTo. None
// asserts the shared composition, keyboard order or draft placement; extend
// the same real entry and harness instead of adding a parallel suite.
for (const viewport of VIEWPORTS.slice(0,3)) for (const theme of ['light','dark']) {
test(`design-system composition, keyboard order and draft placement ${viewport.name} ${theme}`, async ({page},info) => {
    test.skip(!REACT_ENTRY, 'The design-system composition belongs to the React Portal.');
    await configureViewport(page,viewport); await page.addInitScript(theme=>localStorage.setItem('hivemind.portal.theme',theme),theme);
    const state=await setup(page); await ready(page);
    const root=page.locator('#configurationPage');
    await expect(root.locator('h1')).toHaveCount(1);
    await expect(root.getByRole('heading',{level:1})).toHaveText('Configuration');
    await expect(root.locator('.hm-config-eyebrow')).toHaveText('Platform Ops');
    const filters=root.getByRole('group',{name:'Configuration filters',exact:true});
    const scope=filters.getByRole('combobox',{name:'Scope',exact:true});
    const search=filters.getByRole('textbox',{name:'Search settings',exact:true});
    const family=filters.getByRole('combobox',{name:'Family',exact:true});
    await tabTo(page,scope,60);
    await page.keyboard.press('Tab'); await expect(search).toBeFocused();
    await page.keyboard.press('Tab'); await expect(family).toBeFocused();
    await page.keyboard.press('Tab'); await expect(root.getByRole('tab',{name:'Memory',exact:true})).toBeFocused();
    for (const name of ['Memory','LONG','Global draft']) await expect(root.getByRole('region',{name,exact:true})).toBeVisible();
    // The DS active-tab indicator sits under the selected tab only; that tab is already active.
    const targets='#configurationPage :is(button:not([role="tab"][aria-selected="true"]), [data-slot="input-control"])';
    const draft=root.locator('.hm-config-draft');
    const position=()=>draft.evaluate(el=>getComputedStyle(el).position);
    expect(await position()).toBe('static');
    const row=root.locator('[data-config-key="BANK_FILE_MAX_SIZE"]');
    await row.getByRole('button',{name:'Details · MID file compaction threshold',exact:true}).click();
    const input=row.getByRole('textbox'); await input.fill('42000');
    await expect(root.getByRole('region',{name:'Global draft',exact:true})).toContainText('1 pending changes');
    // The draft stays in flow: a docked region hid the field being edited.
    expect(await position()).toBe('static');
    expect(await input.evaluate(el=>{const r=el.getBoundingClientRect();return el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));})).toBe(true);
    expect(await smallTouchTargets(page,targets,{chrome:true})).toEqual([]);
    await page.getByRole('button',{name:'Validate .env preview',exact:true}).click();
    await expect(root).toContainText('Preview only');
    expect(await position()).toBe('static');
    await evidence(page,state,info,`configuration-composition-${viewport.name}-${theme}`,viewport);
    for (const name of ['AI','Security','Advanced']) {
        await root.getByRole('tab',{name,exact:true}).click();
        await page.screenshot({path:info.outputPath(`configuration-section-${name.toLowerCase()}.png`),fullPage:true});
    }
    await root.getByRole('tab',{name:'Overview',exact:true}).click();
    await page.screenshot({path:info.outputPath('configuration-section-overview.png'),fullPage:true});
    await expect(root.getByRole('region',{name:'Instance services',exact:true}).getByRole('table',{name:'Service status',exact:true})).toContainText('Long-term memory');
    await root.getByRole('tab',{name:'Network',exact:true}).click();
    await expect(root.getByRole('table',{name:'Limits · MCP',exact:true})).toBeVisible();
    expect(await smallTouchTargets(page,targets,{chrome:true})).toEqual([]);
    await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await choose(page,'Scope','space:demo','Space · demo');
    await expect(root.getByRole('region',{name:'Automatic consolidation',exact:true})).toContainText('Global default');
    expect(await smallTouchTargets(page,targets,{chrome:true})).toEqual([]);
    await evidence(page,state,info,`configuration-space-policy-${viewport.name}-${theme}`,viewport);
    expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
});
}
