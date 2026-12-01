// Author-only proof, invoked by test_native_mesh_1617.py with a real retained
// native session and two isolated signed peers. No Mesh response is scripted.
import { chromium, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
const staticRoot = path.join(root, 'src/live_mem/static');
const origin = 'https://memory.example';
let input = '';
for await (const chunk of process.stdin) input += chunk;
const { upstream, delivery, now, mode, invitation_code } = JSON.parse(input);
const evidence = path.join(root, '.artifacts/native-mesh-1617');
fs.mkdirSync(evidence, {recursive:true});
const browser = await chromium.launch({headless:true});
const context = await browser.newContext();
const requests = [];
try {
  await context.addCookies([
    {name:'__Host-hivemind_session', value:delivery.cookie, url:origin, secure:true, httpOnly:true, sameSite:'Strict'},
    {name:'__Host-hivemind_csrf', value:delivery.csrf, url:origin, secure:true, sameSite:'Strict'},
  ]);
  const page = await context.newPage();
  await page.clock.install({time:new Date(now)});
  await page.route(origin+'/**', async route => {
    const request = route.request(), url = new URL(request.url());
    if (url.pathname.startsWith('/api/')) {
      const response = await route.fetch({url:upstream+url.pathname+url.search,
        headers:{...await request.allHeaders(), host:'memory.example'}, maxRedirects:0});
      requests.push({method:request.method(), path:url.pathname, status:response.status()});
      return route.fulfill({response});
    }
    if (url.pathname === '/health') return route.fulfill({json:{status:'ok', version:'1.7.0'}});
    const relative = url.pathname === '/' ? 'admin-react.html' : url.pathname.replace(/^\/static\//,'');
    const file = path.resolve(staticRoot, relative);
    if (!file.startsWith(staticRoot+path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) return route.fulfill({status:404,body:''});
    const types = {'.html':'text/html','.js':'text/javascript','.css':'text/css','.svg':'image/svg+xml','.woff2':'font/woff2'};
    return route.fulfill({body:fs.readFileSync(file), contentType:types[path.extname(file)] || 'application/octet-stream'});
  });
  if (mode === 'join-create') {
    await page.goto(origin+'/#/mesh/join/invitation');
    await expect(page.locator('#loginOverlay')).toHaveClass(/hidden/);
    await expect(page.locator('#meshAccCode')).toBeVisible();
    // The initial status refresh changes the Join context generation. Paste
    // only after it settles, as a person waiting for the screen would do.
    await page.waitForLoadState('networkidle');
    await page.locator('#meshAccCode').fill(invitation_code);
    await expect(page.locator('#meshJoinSummary')).toContainText('will be created');
    await expect(page.locator('#meshAccSubmit')).toHaveText('Create space & accept');
    await page.locator('[data-mesh-control="meshAccQuiesced"]').getByRole('checkbox').check();
    await page.locator('#meshAccSubmit').click();
    await expect(page.locator('#meshJoinWait')).toBeVisible();
    expect(requests.filter(r=>r.method==='POST'&&r.path==='/api/tool'&&r.status===200)).toHaveLength(1);
    expect(requests.filter(r=>r.method==='POST'&&r.path==='/api/admin/mesh/accept'&&r.status===200)).toHaveLength(1);
    expect(requests.filter(r=>r.path==='/api/login'||r.path.endsWith('/operator-login'))).toHaveLength(0);
    await page.screenshot({path:path.join(evidence,'native-create-accept.png'),fullPage:true});
    fs.writeFileSync(path.join(evidence,'join-create-requests.json'),JSON.stringify(requests,null,2)+'\n');
    console.log('native Mesh Browser: real native creation and Mesh acceptance completed with one session');
  } else {
  await page.goto(origin+'/#/mesh');
  await expect(page.locator('#loginOverlay')).toHaveClass(/hidden/);
  await expect(page.getByRole('heading',{name:'Project Mesh',exact:true})).toBeVisible();
  await expect(page.getByRole('link',{name:'Mesh',exact:true})).toBeAttached();
  await page.screenshot({path:path.join(evidence,'empty.png'),fullPage:true});
  // Real mutation through the workspace's DS dialog (#1875) and REST client,
  // retaining its confirmation and session-CSRF header. Backend checks retained pair count.
  await page.getByRole('button',{name:'Create invitation',exact:true}).first().click();
  const create = page.getByRole('dialog',{name:'Create invitation',exact:true});
  await expect(create.getByRole('combobox',{name:'Ready source space'})).toHaveText(/meshspace/);
  await page.screenshot({path:path.join(evidence,'create-confirmation.png'),fullPage:true});
  await create.getByRole('button',{name:'Create invitation',exact:true}).click();
  await expect(page.locator('#meshInvCode')).toBeVisible();
  // R1-F1 (#1875): a real native session renews its identity object on
  // activity (session.js renewOnActivity). The navigation lock still holds and
  // the one-time code stays the single display.
  const code = await page.locator('#meshInvCode').textContent();
  expect(code.length).toBeGreaterThan(10);
  await page.evaluate(() => { const host = HivemindLegacyHost.session;
    host.setIdentity({...host.identity(), expires_at_utc:'2099-01-01T00:00:00Z', session_unconfirmed:false}); });
  await page.evaluate(() => { location.hash = '#/spaces'; });
  await expect.poll(() => page.evaluate(() => location.hash)).toBe('#/mesh');
  await expect(page.locator('#meshInvCode')).toHaveText(code);
  await page.getByRole('button',{name:'I have saved it',exact:true}).click();
  await expect(page.locator('#meshInvCode')).toHaveCount(0);
  expect(await page.content()).not.toContain(code);
  const sizes = [[1440,900],[768,1024],[390,844]];
  for (const theme of ['light','dark']) for (const [width,height] of sizes) {
    await page.setViewportSize({width,height});
    await page.evaluate(value => {localStorage.setItem('hivemind.portal.theme',value);},theme);
    await page.reload();
    await expect(page.getByRole('heading',{name:'Project Mesh',exact:true})).toBeVisible();
    await expect(page.locator('#loginOverlay')).toHaveClass(/hidden/);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth+1)).toBe(true);
    await page.screenshot({path:path.join(evidence,`${width}-${theme}.png`),fullPage:true});
    await page.goto(origin+'/#/mesh/join/invitation');
    await expect(page.getByRole('heading',{name:'Join a shared space',exact:true})).toBeVisible();
    await expect(page.locator('#meshAccCode')).toBeVisible();
    expect(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth+1)).toBe(true);
    await page.screenshot({path:path.join(evidence,`${width}-${theme}-join.png`),fullPage:true});
    await page.goto(origin+'/#/mesh');
  }
  expect(requests.filter(r=>r.method==='POST'&&r.path==='/api/admin/mesh/invitation'&&r.status===200)).toHaveLength(1);
  expect(requests.filter(r=>r.path==='/api/login'||r.path.endsWith('/operator-login'))).toHaveLength(0);
  fs.writeFileSync(path.join(evidence,'requests.json'),JSON.stringify(requests,null,2)+'\n');
  console.log('native Mesh browser: real invitation handler completed; overview/Join both themes at three sizes');
  }
} finally {
  fs.writeFileSync(path.join(evidence,'last-requests.json'),JSON.stringify(requests,null,2)+'\n');
  await context.close();await browser.close();
}
