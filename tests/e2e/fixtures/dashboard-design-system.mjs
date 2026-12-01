// #1199 (and the #1198 Consolidation screen, whose page and Drawer are
// sampled too): compare every rendered DS node with the pinned catalogue styles in
// isolation. Application composition is retained; consumer classes are removed
// from catalogue nodes so they cannot conceal a visual override. admin.css is
// absent. The optional real Storybook canvas is used for local qualification;
// nightly uses the identical installed public stylesheet without private sources.
import fs from 'node:fs';
import path from 'node:path';
import {gunzipSync} from 'node:zlib';
import {createHash} from 'node:crypto';
import {fileURLToPath} from 'node:url';
import {expect} from '@playwright/test';
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
// Read the reviewed archive directly: ordinary browser CI does not install
// frontend dependencies, and this guard must not create that requirement.
const vendor=path.join(root,'third_party/hivemind-ui');
const archives=fs.readdirSync(vendor).filter(file=>file.endsWith('.tgz'));
if(archives.length!==1)throw new Error('Expected exactly one pinned DS archive');
const archive=fs.readFileSync(path.join(vendor,archives[0]));
const provenance=JSON.parse(fs.readFileSync(path.join(vendor,'provenance.json')));
if(createHash('sha256').update(archive).digest('hex')!==provenance.sha256)throw new Error('Unverified DS archive');
const tar=gunzipSync(archive);
let css;
for(let offset=0;offset+512<=tar.length;){
    const name=tar.subarray(offset,offset+100).toString().replace(/\0.*$/s,'');
    const size=parseInt(tar.subarray(offset+124,offset+136).toString().replace(/\0.*$/s,'').trim(),8)||0;
    if(name==='package/dist/styles-external.css'){css=tar.subarray(offset+512,offset+512+size).toString();break;}
    offset+=512+Math.ceil(size/512)*512;
}
if(!css)throw new Error('Missing public catalogue stylesheet');
// Avatar's public mesh CSS uses hm-avatar-mesh rather than utility classes.
// Preserve only names proven to belong to the verified catalogue, while still
// stripping application classes. Otherwise the reference loses its DS paint.
const catalogueClasses=[...new Set([...css.matchAll(/\.(hm-[A-Za-z0-9_-]+)/g)].map(match=>match[1]))];
const consumer=['shell.css','dashboard.css','home.css','space.css','space-base/space-frame.css','space-base/activity.css','space-base/memory.css','space-base/long/long-documents.css','space-base/access.css','identity.css'].map(file=>fs.readFileSync(path.join(root,'frontend/portal/src/shell',file),'utf8')).join('\n');
const properties=['fontFamily','fontSize','fontWeight','fontStyle','lineHeight','letterSpacing','color','backgroundColor','backgroundImage','borderTopWidth','borderRightWidth','borderBottomWidth','borderLeftWidth','borderTopStyle','borderTopColor','borderRightColor','borderBottomColor','borderLeftColor','borderTopLeftRadius','borderTopRightRadius','borderBottomLeftRadius','borderBottomRightRadius','paddingTop','paddingRight','paddingBottom','paddingLeft','boxShadow','minHeight','opacity','textDecorationLine','fill','stroke','strokeWidth','outlineWidth','outlineStyle','outlineColor','outlineOffset','whiteSpace'];
const canvases=new WeakMap();
const DASHBOARD_SCOPE='.hm-coss,[data-slot="spinner"],.hm-shell-chrome *,#dashPage *,.hm-dashboard-detail *,#consolPage *,.hm-consolidation-detail *,[data-base-ui-portal] *';
// `scope` narrows the audited nodes for another migrated screen (#1205); the
// reference keeps the same catalogue + consumer stylesheets, without admin.css.
// `exclude` leaves a subtree out and `login` audits the login surface when it is
// shown (#1196 recovery: SHELL_AUDIT covers the chrome, login and body portals
// on any route; legacy islands keep admin.css and belong to their screens).
export const SHELL_AUDIT={scope:'.hm-shell-chrome *,#loginOverlay *,[data-base-ui-portal] *',exclude:'.hm-legacy-island',login:true,minimum:40};
export async function compareDashboardDesignSystem(page, label, interaction, options = {}) {
    const {scope=options.selector || DASHBOARD_SCOPE,minimum=options.minimumNodes ?? 100,screen='dashboard',exclude=null,login=false,extraStyles=[]}=options;
    const stable=await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    if(interaction?.kind!=='hover')await page.mouse.move(0,0);
    await page.evaluate(async()=>{document.activeElement?.blur();await document.fonts.ready;});
    if(interaction){
        if(interaction.kind==='focus'){await page.keyboard.press('Tab');await page.locator(interaction.target).first().focus();}
        else await page.locator(interaction.target).first().hover();
    }
    const sample=await page.evaluate(({properties,target,scope,exclude,login,catalogueClasses})=>{
        const canonicalClass=name=>name==='hm-coss'||name.startsWith('hm:')||catalogueClasses.includes(name);
        const body=document.body.cloneNode(true);
        body.querySelectorAll('script,link,style').forEach(el=>el.remove());
        const audited=el=>!exclude||!el.closest(exclude);
        const loginShown=login&&!document.getElementById('loginOverlay')?.classList.contains('hidden');
        const originals=[...document.querySelectorAll(scope)].filter(audited);
        const clones=[...body.querySelectorAll(scope)].filter(audited);
        const nodes=originals.map((el,i)=>{
            clones[i].dataset.dsAudit=String(i);
            if(el.classList.contains('hm-coss'))clones[i].className=[...el.classList].filter(canonicalClass).join(' ');
            const c=getComputedStyle(el),r=el.getBoundingClientRect();
            return {id:i,focused:el===document.activeElement,focusVisible:el.matches(':focus-visible'),target:!!target&&el===document.querySelector(target),applicationClasses:el.getAttribute('class'),catalogue:el.classList.contains('hm-coss')||el.dataset.slot==='spinner',slot:el.dataset.slot||el.tagName.toLowerCase(),classes:[...el.classList].filter(x=>x==='hm-coss'||x.startsWith('hm:')).sort().join(' '),text:el.textContent?.trim().slice(0,80),visible:!!(r.width&&r.height)&&(loginShown||!el.closest('#loginOverlay')),styles:Object.fromEntries(properties.map(p=>[p,c[p]]))};
        });
        return {html:body.innerHTML,nodes,theme:document.documentElement.dataset.hmTheme,loginShown};
    },{properties,target:interaction?.target,scope,exclude,login,catalogueClasses});
    const origin=new URL(page.url()).origin;
    let canvas=canvases.get(page);
    if(!canvas){
        const context=await page.context().browser().newContext({viewport:page.viewportSize(),reducedMotion:'reduce'});
        const reference=await context.newPage();
        await reference.route('**/static/**',route=>{
            const file=path.resolve(root,'src/live_mem/static',new URL(route.request().url()).pathname.slice(8));
            if(!file.startsWith(path.join(root,'src/live_mem/static')+path.sep)||!fs.existsSync(file))return route.abort();
            return route.fulfill({body:fs.readFileSync(file),contentType:file.endsWith('.woff2')?'font/woff2':file.endsWith('.svg')?'image/svg+xml':'text/css'});
        });
        let kind='pinned-public-stylesheet';
        if(process.env.HIVEMIND_STORYBOOK_ORIGIN){
            await reference.goto(`${process.env.HIVEMIND_STORYBOOK_ORIGIN}/iframe.html?id=components-button--secondary&viewMode=story&globals=theme:${sample.theme}`);
            await reference.locator('[data-slot="button"]').waitFor();
            await reference.waitForFunction(theme=>document.documentElement.dataset.hmTheme===theme,sample.theme);
            kind='pinned-actual-storybook-canvas';
        } else {
            await reference.setContent('<!doctype html><html><head></head><body></body></html>');
            await reference.addStyleTag({content:css.replaceAll('./fonts/InstrumentSans',`${origin}/static/portal/InstrumentSans`)});
        }
        const geometry=await reference.evaluate(()=>Object.fromEntries(['sm','md'].map(size=>{const el=document.createElement('div');el.style.minHeight=`var(--hm-size-control-${size})`;document.body.append(el);const value=getComputedStyle(el).minHeight;el.remove();return [size,value];})));
        const extra = extraStyles.map(file=>fs.readFileSync(path.join(root,'frontend/portal/src/shell',file),'utf8')).join('\n');
        await reference.addStyleTag({content:consumer+'\n'+extra+'\nbody{margin:0}*,*::before,*::after{animation:none!important;transition:none!important}'});
        canvas={context,reference,kind,geometry};canvases.set(page,canvas);
        page.on('close',()=>{void context.close().catch(()=>{});});
    }
    const {reference,kind,geometry}=canvas;
    await reference.setViewportSize(page.viewportSize());
    await reference.evaluate(({html,theme,origin,screen})=>{
        document.documentElement.dataset.hmTheme=theme;
        document.documentElement.dataset.hmScreen=screen;
        document.documentElement.dataset.hmBootstrap='react-shell';
        document.body.innerHTML=html;
        const base=document.createElement('base');base.href=origin;document.head.prepend(base);
    },{html:sample.html,theme:sample.theme,origin,screen});
    await reference.evaluate(()=>document.fonts.ready);
    expect(await reference.evaluate(()=>document.fonts.check('400 16px "Instrument Sans"')),'The catalogue reference must load the real font').toBe(true);
    const actualGeometry=await page.locator(scope===DASHBOARD_SCOPE?'.hm-coss':scope).evaluateAll((els,{geometry,exclude,loginShown})=>els
        .filter(el=>el.getBoundingClientRect().width&&(loginShown||!el.closest('#loginOverlay'))&&(!exclude||!el.closest(exclude)))
        .flatMap(el=>{
            // #1942: the approved Space V2 main tab strip uses a 48px band.
            // Only its generic min-height expectation differs; paint is still compared below.
            const expectedHeights=el.matches('[data-space-base] .hm-space-base-tabs [data-slot="tabs-tab"]')
                ? ['48px']
                : ['sm','md'].filter(size=>el.classList.contains(`hm:min-h-control-${size}`)).map(size=>geometry[size]);
            const actual=getComputedStyle(el).minHeight;
            return expectedHeights.filter(expected=>actual!==expected)
                .map(expected=>({slot:el.dataset.slot,text:el.textContent?.slice(0,40),actual,expected}));
        }),{geometry,exclude,loginShown:sample.loginShown});
    expect(actualGeometry,'Public control dimensions must match the catalogue tokens').toEqual([]);
    await reference.mouse.move(0,0);
    const focused=sample.nodes.find(node=>node.focused&&node.visible);
    if(focused){
        if(focused.focusVisible)await reference.keyboard.press('Tab');
        await reference.locator(`[data-ds-audit="${focused.id}"]`).focus();
    }
    if(interaction?.kind==='hover')await reference.locator(`[data-ds-audit="${sample.nodes.find(node=>node.target).id}"]`).hover();
    const expected=await reference.locator('[data-ds-audit]').evaluateAll((els,properties)=>els.map(el=>({id:Number(el.dataset.dsAudit),styles:(()=>{const c=getComputedStyle(el);return Object.fromEntries(properties.map(p=>[p,c[p]]));})()})),properties);
    const results=sample.nodes.filter(node=>node.visible).map(node=>{
        const canonical=expected.find(x=>x.id===node.id);
        return {...node,differences:properties.filter(p=>node.styles[p]!==canonical.styles[p] && !(p==='minHeight'&&!node.classes.includes('hm:min-h-')&&[node.styles[p],canonical.styles[p]].every(value=>['auto','0px'].includes(value)))).map(property=>({property,actual:node.styles[property],reference:canonical.styles[property]}))};
    });
    await stable.evaluate(el=>el.remove());
    const failures=results.filter(node=>node.differences.length);
    const outputDir=options.outputDir || process.env.HIVEMIND_QA1199_DS_DIR;
    if(outputDir){
        fs.mkdirSync(outputDir,{recursive:true});
        fs.writeFileSync(path.join(outputDir,`${label}-${sample.theme}.json`),JSON.stringify({kind,version:provenance.version,properties,results},null,2));
    }
    expect(results.length,'The conformance audit must inspect real components').toBeGreaterThan(minimum);
    expect(failures.map(({slot,text,differences})=>({slot,text,differences})),`${label}: catalogue paint, without legacy CSS`).toEqual([]);
    return results;
}
