import assert from 'node:assert/strict';
import { chromium } from 'playwright';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';

const direct = process.env.PORTAL_PROBE_DIRECT_URL || 'http://127.0.0.1:8765';
const waf = process.env.PORTAL_PROBE_WAF_URL;
if (!waf && !process.argv.includes('--direct-only')) throw new Error('Real WAF URL is required; use --direct-only only for partial local evidence');
const evidence = path.resolve(process.env.PORTAL_PROBE_EVIDENCE || '../../.artifacts/portal-browser');
await mkdir(evidence, { recursive: true });
const browser = await chromium.launch({ headless: true,
  ...(process.env.PW_NO_SANDBOX ? { args: ['--no-sandbox'] } : {}) });
const results = [];
let activeCase;
// #1196: with --shell, the same built server also runs the React shell entry
// (the default startup choice). Without storage this harness has no session,
// so it qualifies the unauthenticated login state of the production entry.
const shell = process.argv.includes('--shell');
const meshJoin = process.argv.includes('--mesh-only') || (shell && !process.argv.includes('--skip-join'));

// #1206: actual production assets/CSP and WAF, controlled API responses only.
// Protocol behavior is qualified separately by PLAN-604's existing oracles.
async function verifyJoin(origin, theme, width, height) {
  const context = await browser.newContext({ viewport: { width, height }, reducedMotion: 'reduce' });
  const page = await context.newPage();
  const calls = [], errors = [];
  const pair = 'pair_' + 'c'.repeat(32), space = 'mesh-proof';
  const hostile = '<img src=x onerror="window.compromised=true">' + 'long-source-'.repeat(18);
  let partial = false, previewMode = 'valid', approvalMode = 'approved';
  let permissions = ['read', 'write', 'manage', 'admin'];
  let releaseStatus, releasePreview;
  const statusGate = new Promise(resolve => { releaseStatus = resolve; });
  const previewGate = new Promise(resolve => { releasePreview = resolve; });
  const reply = (route, body) => route.fulfill({ contentType: 'application/json', body: JSON.stringify(body) });
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(theme => {
    localStorage.setItem('hivemind.portal.theme', theme);
    window.joinViolations = [];
    document.addEventListener('securitypolicyviolation', event => window.joinViolations.push(event.violatedDirective));
  }, theme);
  await page.route('**/api/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    const body = route.request().postDataJSON();
    calls.push({ pathname, body });
    if (pathname === '/api/auth17/browser/providers' || pathname === '/api/auth17/browser/session') {
      return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: 'auth_runtime_state' }) });
    }
    if (pathname === '/api/spaces') return reply(route, { status: 'ok', spaces: [] });
    if (pathname === '/api/tool') {
      if (body.tool === 'system_whoami') return reply(route, { status: 'ok', client_name: 'proof-admin', auth_type: 'stored', permissions });
      if (body.tool === 'space_create') return reply(route, { status: 'ok', space_id: space });
      return reply(route, { status: 'ok', spaces: [] });
    }
    if (pathname.endsWith('/availability')) return reply(route, { status: 'ok' });
    if (pathname.endsWith('/status')) return statusGate.then(() => reply(route, { status: 'ok', enabled: true, healthy: true, pairings: [], source_readiness: [], eligible_spaces: [] }));
    if (pathname.endsWith('/invitation-preview') && previewMode === 'expired') return reply(route, { status: 'error', code: 'expired', message: 'Synthetic invitation has expired. Ask the source administrator for a new invitation.' });
    if (pathname.endsWith('/invitation-preview')) return previewGate.then(() => reply(route, {
      status: 'ok', preview: { pair_id: pair, space_id: space, source_fingerprint: hostile,
        source_endpoint: 'https://source.invalid/' + 'long-'.repeat(30), expires_at_ms: 1800003600000 },
      target: { space_id: space, reason_code: 'create_blank_space', can_accept_existing: false, can_create_and_accept: true, can_retry_accept: false },
    }));
    if (pathname.endsWith('/accept')) return reply(route, partial ? { status: 'error', message: 'Synthetic lost acknowledgement' }
      : { status: 'ok', pair_id: pair, state: 'claimed' });
    if (pathname.includes('/approval/')) return reply(route, { status: 'ok', pair_id: pair, state: 'claimed', approval: approvalMode });
    if (pathname.endsWith('/enroll')) return reply(route, { status: 'ok', pair_id: pair, state: 'active', ack_status: 200 });
    return reply(route, { status: 'error', message: 'Unexpected proof API' });
  });
  const samples = [];
  const properties = ['fontFamily','fontSize','fontWeight','fontStyle','lineHeight','letterSpacing','color','backgroundColor','backgroundImage','borderTopWidth','borderRightWidth','borderBottomWidth','borderLeftWidth','borderTopStyle','borderTopColor','borderRightColor','borderBottomColor','borderLeftColor','borderTopLeftRadius','borderTopRightRadius','borderBottomLeftRadius','borderBottomRightRadius','paddingTop','paddingRight','paddingBottom','paddingLeft','boxShadow','minHeight','opacity','textDecorationLine','outlineWidth','outlineStyle','outlineColor','outlineOffset'];
  const capture = async state => {
    // Full-page captures retain a sticky header at its current scroll offset.
    // Reset the viewport so the evidence shows the actual top-of-page shell.
    await page.evaluate(() => { window.scrollTo(0, 0); const content = document.getElementById('content'); if (content) content.scrollTop = 0; });
    await page.evaluate(() => document.fonts.ready);
    samples.push({ state, theme, width, nodes: await page.locator('.hm-mesh-join .hm-coss, .hm-mesh-join [data-slot=spinner]').evaluateAll((nodes, properties) => nodes.filter(el => el.getBoundingClientRect().width && !el.closest('[hidden]')).map(el => ({
      slot: el.dataset.slot || el.tagName.toLowerCase(), tag: el.tagName,
      classes: [...el.classList].filter(c => c === 'hm-coss' || c.startsWith('hm:')).sort().join(' '),
      state: { disabled: el.matches(':disabled') || el.getAttribute('aria-disabled') === 'true', pressed: el.getAttribute('aria-pressed'), checked: el.hasAttribute('data-checked'), active: el.hasAttribute('data-active'), selected: el.hasAttribute('data-selected') },
      styles: Object.fromEntries(properties.map(p => [p, getComputedStyle(el)[p]])),
    })), properties) });
    await page.screenshot({ path: path.join(evidence, `join-${new URL(origin).hostname}-${new URL(origin).port}-${theme}-${width}-${state}.png`), fullPage: true });
  };
  const code = Buffer.from(JSON.stringify({ v: 1, secret: 'synthetic-proof-only', source_endpoint: 'https://source.invalid', invitation: 'SYNTHETIC_SIGNED_CODE' })).toString('base64url');
  try {
    const response = await page.goto(`${origin}/#/mesh/join/invitation`, { waitUntil: 'domcontentloaded' });
    assert.equal(response.status(), 200);
    const csp = response.headers()['content-security-policy'];
    assert.match(csp, /script-src 'self';/); assert.match(csp, /font-src 'self';/);
    await page.getByText('Loading Mesh status…', { exact: true }).waitFor();
    await capture('loading'); releaseStatus();
    await page.locator('[data-mesh-join="react"] #meshAccCode').waitFor();
    await page.evaluate(() => document.fonts.ready);
    assert.equal(await page.locator('html').getAttribute('data-hm-theme'), theme);
    assert.equal(await page.locator('.hm-mesh-join').getAttribute('data-hm-theme'), null);
    const skip = page.locator('a[data-slot="skip-link"]');
    await skip.focus(); await skip.press('Enter');
    assert.equal(await page.locator('#content').evaluate(node => node === document.activeElement), true);
    assert.equal(await page.locator('#content').evaluate(node => getComputedStyle(node).outlineStyle), 'solid');
    await page.locator('#meshJoinPageHeading').focus();
    assert.equal(await page.locator('#meshJoinPageHeading').evaluate(node => getComputedStyle(node).outlineWidth), '2px');
    await capture('empty');
    assert.equal(await page.locator('html').getAttribute('data-hm-bootstrap'), 'react-shell');
    assert.equal(await page.locator('#meshAccSubmit').isDisabled(), true);
    await page.locator('#meshAccCode').focus();
    await page.keyboard.type(code);
    await page.getByText('Checking the invitation with this server…', { exact: true }).waitFor();
    await capture('validation'); releasePreview();
    await page.waitForFunction(() => document.getElementById('meshJoinSummary')?.textContent.includes('will be created'));
    assert((await page.locator('#meshJoinSummary').innerText()).includes(hostile));
    assert((await page.locator('#meshJoinSummary').innerText()).includes('2027-01-15'));
    assert.equal(await page.locator('#meshJoinSummary img').count(), 0);
    assert.equal(await page.locator('#meshAccCode').inputValue(), code);
    assert.equal(await page.locator('#meshAccCode').evaluate(node => node === document.activeElement), true, 'preview retains input and focus');
    await page.keyboard.press('Tab');
    assert.equal(await page.locator('[data-mesh-control=meshAccCommit] [role=checkbox]').evaluate(node => node === document.activeElement), true);
    for (const checked of [true, false, true]) {
      await page.keyboard.press('Space');
      assert.equal(await page.locator('#meshAccCommit').isChecked(), checked);
      assert.equal(await page.locator('[data-mesh-control=meshAccCommit] [role=checkbox]').isChecked(), checked);
    }
    await page.keyboard.press('Tab'); await page.keyboard.press('Space');
    assert.equal(await page.locator('#meshAccQuiesced').isChecked(), true);
    const targets = await page.locator('.hm-mesh-join button, .hm-mesh-join [data-mesh-control] label, .hm-mesh-join a').evaluateAll(nodes => nodes.filter(node => node.getClientRects().length).flatMap(node => {
      const r = node.getBoundingClientRect(), p = getComputedStyle(node, '::after');
      const expanded = p.content === '""' && p.position === 'absolute';
      const width = expanded ? Math.max(r.width, parseFloat(p.minWidth) || 0) : r.width;
      const height = expanded ? Math.max(r.height, parseFloat(p.minHeight) || 0) : r.height;
      return width < 44 || height < 44 ? [{ width, height }] : [];
    }));
    assert.deepEqual(targets, []);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Join has no horizontal overflow');
    await capture('review');
    await page.keyboard.press('Tab'); await page.keyboard.press('Enter');
    await page.locator('#meshJoinWait').waitFor();
    assert.deepEqual(calls.find(c => c.pathname.endsWith('/accept')).body.scopes, ['read', 'commit']);
    assert.equal(await page.locator('#meshJoinStateHeading').evaluate(node => node === document.activeElement), true);
    assert.equal(await page.locator('#meshAccCode').count(), 0, 'secret input removed on accept');
    await capture('waiting');
    approvalMode = 'unreachable';
    await page.locator('#meshJoinCheckNow').click();
    await page.getByText(/could not be reached/).waitFor();
    await capture('unreachable');
    approvalMode = 'approved';
    await page.locator('#meshJoinCheckNow').click();
    await page.waitForFunction(() => document.getElementById('meshJoinStatus')?.textContent.includes('Enrollment complete'));
    assert.equal(calls.filter(c => c.pathname.endsWith('/enroll')).length, 1);
    await capture('complete');
    // Reuse this actual presentation for the kept-space/unknown-result state.
    partial = true;
    await page.reload({ waitUntil: 'networkidle' });
    await page.locator('#meshAccCode').fill(code);
    await page.waitForFunction(() => document.getElementById('meshJoinSummary')?.textContent.includes('will be created'));
    await page.locator('[data-mesh-control=meshAccQuiesced]').getByRole('checkbox').check(); await page.locator('#meshAccSubmit').click();
    await page.waitForFunction(() => !document.getElementById('meshAccErr')?.hidden);
    assert((await page.locator('#meshAccErr').innerText()).includes('was not deleted'));
    assert.equal(calls.filter(c => c.pathname.endsWith('/accept')).length, 2, 'no automatic mutation retry');
    await capture('partial');
    previewMode = 'expired';
    await page.locator('#meshAccCode').fill(code + ' ');
    await page.getByText('Synthetic invitation has expired. Ask the source administrator for a new invitation.').waitFor();
    assert.equal(await page.locator('#meshAccSubmit').isDisabled(), true);
    await capture('expired');
    await page.locator('#meshAccCode').fill('invalid-synthetic-code');
    await page.getByText('That does not look like a valid invitation code.').waitFor();
    await capture('invalid');
    permissions = ['read', 'write'];
    await page.reload({ waitUntil: 'networkidle' });
    await page.getByText('Requires deployment operator authority.', { exact: true }).waitFor();
    assert((await page.locator('.hm-mesh-join [role=alert]').innerText()).includes('Requires deployment operator authority.'));
    assert.equal(await page.locator('#meshAccSubmit').count(), 0);
    await capture('unauthorized');
    await page.getByRole('link', { name: 'Back to Project Mesh', exact: true }).click();
    await page.locator('[data-mesh-join="react"]').waitFor({ state: 'detached' });
    assert.deepEqual(await page.evaluate(() => window.joinViolations), []);
    assert.equal(await page.evaluate(() => window.compromised), undefined);
    assert.deepEqual(errors, []);
    return { csp, targets, enrollments: 1, partialCreationKept: true };
  } finally {
    await writeFile(path.join(evidence, `join-${new URL(origin).hostname}-${new URL(origin).port}-${theme}-${width}-components.json`), JSON.stringify({ properties, samples }, null, 2) + '\n');
    await context.close();
  }
}

async function verifyShell(origin, theme, width, height) {
  const context = await browser.newContext({ viewport: { width, height }, reducedMotion: 'reduce', colorScheme: theme });
  const page = await context.newPage();
  const failures = [], responses = [];
  page.on('pageerror', error => failures.push(error.message));
  page.on('console', message => {
    // Without storage the legacy session probe answers 401, while the native
    // identity runtime and /health answer 503 by design,
    // and the WAF rejects the hostile sign-in body with 403. Every failed
    // response is still checked by path below.
    if (message.type() === 'error' && !/^Failed to load resource: the server responded with a status of (401|403|503)/.test(message.text())) failures.push(message.text());
  });
  page.on('request', request => {
    if (new URL(request.url()).origin !== new URL(origin).origin) failures.push(`external request: ${request.url()}`);
  });
  page.on('response', response => responses.push(response));
  await page.addInitScript(() => {
    window.probeViolations = [];
    document.addEventListener('securitypolicyviolation', event => window.probeViolations.push(event.violatedDirective));
  });
  try {
    // HumanLogin intentionally leaves refusal bodies unread. Chromium may keep
    // those fetches open, so wait for the actual bootstrap responses instead of
    // network-idle; static assets still have to finish loading.
    const bootstrap = Promise.all(['/api/auth17/browser/providers', '/api/auth17/browser/session',
      '/api/spaces', '/health'].map(pathname => page.waitForResponse(
      response => new URL(response.url()).pathname === pathname)));
    // Own both rejections even when navigation fails and closing the page
    // cancels the pending response waits; the outer handler must write evidence.
    const [response] = await Promise.all([
      page.goto(`${origin}/`, { waitUntil: 'load' }), bootstrap]);
    assert.equal(response.status(), 200);
    const csp = response.headers()['content-security-policy'];
    assert.match(csp, /script-src 'self';/); assert.match(csp, /font-src 'self';/);
    assert.doesNotMatch(csp, /unsafe-eval|script-src[^;]*unsafe-inline/);
    // #3123: the card has no token form. With the identity runtime unavailable it
    // says the sign-in options could not load, and offers no token instead.
    await page.getByText('Hivemind could not load the sign-in options. Retry in a moment.').waitFor();
    assert.equal(await page.locator('#loginToken, #loginBtn').count(), 0, 'no token form');
    assert.doesNotMatch(await page.locator('#loginOverlay').innerText(), /access token|read-only token|write token|paste token|legacy token/i);
    assert.equal(await page.evaluate(() => document.documentElement.dataset.hmBootstrap), 'react-shell');
    assert.equal(await page.evaluate(() => document.documentElement.dataset.hmTheme), theme);
    assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme), theme);
    assert(!responses.some(item => /admin-app\.js/.test(item.url())), 'the old shell never loads');
    for (const name of ['shell.js', 'shell.css']) {
      const item = responses.find(entry => entry.url().endsWith(`/static/portal/${name}`));
      assert(item && item.status() === 200 && item.headers()['cache-control'] === 'no-cache', name);
    }
    const font = await page.evaluate(async () => (await document.fonts.load('400 16px "Instrument Sans"')).map(face => face.status));
    assert.deepEqual(font, ['loaded']);
    assert.match(await page.locator('#loginTitle').evaluate(node => getComputedStyle(node).fontFamily), /Instrument Sans/);
    // Focus lands on the card itself; Tab then reaches its first control.
    assert(await page.locator('#loginOverlay .hm-shell-login-panel').evaluate(node => node === document.activeElement), 'card focus');
    await page.keyboard.press('Tab');
    assert(await page.evaluate(() => !!document.activeElement?.closest('#loginOverlay button')), 'Tab reaches a control of the card');
    const targets = await page.locator('#loginOverlay :is(button, input, a)').evaluateAll(nodes => nodes
      .filter(node => node.getClientRects().length).map(node => {
        // #1196 keeps 32/40px painted controls and extends the pointer region
        // to 44px with a transparent absolute `::after` (the input's lives on
        // its input-control wrapper). Measure that effective region, as the
        // shared smallTouchTargets e2e helper does.
        const target = node.matches('input') && node.closest('[data-slot="input-control"]') || node;
        const box = target.getBoundingClientRect(), after = getComputedStyle(target, '::after');
        const expanded = after.content === '""' && after.position === 'absolute';
        const width = expanded ? Math.max(box.width, parseFloat(after.width) || 0, parseFloat(after.minWidth) || 0) : box.width;
        const height = expanded ? Math.max(box.height, parseFloat(after.height) || 0, parseFloat(after.minHeight) || 0) : box.height;
        return { label: node.id || node.textContent, width, height };
      }));
    assert.deepEqual(targets.filter(target => target.height < 44 || target.width < 44), []);
    assert.equal(await page.locator('#loginOverlay img:not(.hm-shell-login-brand img)').count(), 0);
    assert.equal(await page.evaluate(() => window.compromised), undefined);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), 'no horizontal overflow');
    assert.deepEqual(await page.evaluate(() => window.probeViolations), []);
    for (const suffix of ['providers', 'session']) {
      const pathname = `/api/auth17/browser/${suffix}`;
      const probes = responses.filter(item => new URL(item.url()).pathname === pathname);
      // The `/admin` base and `/` entry both read session twice at startup (the
      // shell and the sign-in card each read it). Providers is startup-only.
      // Keep both path runs on this same request-count contract.
      const expected = suffix === 'session' ? 2 : 1;
      assert.equal(probes.length, expected, `${pathname}: expected native bootstrap/login probes`);
      assert.equal(probes[0].status(), 503, `${pathname}: native runtime unavailable`);
      assert.equal(probes[0].headers()['cache-control'], 'no-store');
      assert.match(probes[0].headers()['content-type'], /^application\/json/);
    }
    const failed = responses.filter(item => item.status() >= 400).map(item => `${new URL(item.url()).pathname} ${item.status()}`);
    assert.deepEqual(failed.filter(entry => !/^\/api\/spaces 401$|^\/health 503$|^\/api\/auth17\/browser\/(providers|session) 503$/.test(entry)), [], 'unexpected failed response');
    assert.deepEqual(failures, []);
    await page.screenshot({ path: path.join(evidence, `shell-${new URL(origin).hostname}-${theme}-${width}.png`), fullPage: true });
    return { csp, targets };
  } finally {
    await context.close();
  }
}
try {
  for (const [mode, origin] of [['direct', direct], ...(waf ? [['waf', waf]] : [])]) {
    for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
      for (const theme of ['light', 'dark']) {
        if (process.argv.includes('--mesh-only')) {
          activeCase = { entry: 'mesh-join', mode, theme, width, height };
          results.push({ ...activeCase, status: 'passed', ...await verifyJoin(origin, theme, width, height) });
          activeCase = undefined;
          continue;
        }
        activeCase = { mode, theme, width, height };
        const context = await browser.newContext({ viewport: { width, height }, reducedMotion: 'reduce' });
        const page = await context.newPage();
        const failures = [], responses = [];
        page.on('pageerror', error => failures.push(error.message));
        page.on('console', message => { if (message.type() === 'error') failures.push(message.text()); });
        page.on('request', request => {
          if (new URL(request.url()).origin !== new URL(origin).origin) failures.push(`external request: ${request.url()}`);
        });
        page.on('response', response => responses.push(response));
        await page.addInitScript(() => {
          window.probeViolations = [];
          document.addEventListener('securitypolicyviolation', event => window.probeViolations.push(event.violatedDirective));
        });
        const response = await page.goto(`${origin}/admin/portal-probe`, { waitUntil: 'networkidle' });
        assert.equal(response.status(), 200);
        const headers = response.headers();
        assert.match(headers['content-security-policy'], /script-src 'self';/);
        assert.match(headers['content-security-policy'], /font-src 'self';/);
        assert.doesNotMatch(headers['content-security-policy'], /unsafe-eval|script-src[^;]*unsafe-inline/);
        assert.equal(headers['cache-control'], 'no-cache');
        await page.getByRole('heading', { name: 'Compiled design-system probe' }).waitFor();
        const surfaceStyles = () => page.evaluate(() => ({
          scheme: getComputedStyle(document.documentElement).colorScheme,
          background: getComputedStyle(document.body).backgroundColor,
          text: getComputedStyle(document.body).color,
        }));
        const lightStyles = await surfaceStyles();
        if (theme === 'dark') await page.getByRole('button', { name: 'Dark theme', exact: true }).click();
        const styles = await surfaceStyles();
        assert.equal(styles.scheme, theme, 'Pinned DS theme CSS must actually apply');
        assert.notEqual(styles.background, 'rgba(0, 0, 0, 0)', 'DS surface is painted');
        if (theme === 'dark') {
          assert.notEqual(styles.background, lightStyles.background, 'Dark surface changes actual paint');
          assert.notEqual(styles.text, lightStyles.text, 'Dark text changes actual paint');
        }
        const fonts = await page.evaluate(async () => {
          const normal = await document.fonts.load('400 16px "Instrument Sans"');
          const italic = await document.fonts.load('italic 400 16px "Instrument Sans"');
          return { normal: normal.map(face => face.status), italic: italic.map(face => face.status),
            family: getComputedStyle(document.querySelector('h1')).fontFamily,
            code: getComputedStyle(document.querySelector('code')).fontFamily,
            numerals: getComputedStyle(document.querySelector('time')).fontVariantNumeric };
        });
        assert.deepEqual(fonts.normal, ['loaded']); assert.deepEqual(fonts.italic, ['loaded']);
        assert.match(fonts.family, /Instrument Sans/); assert.doesNotMatch(fonts.code, /Instrument Sans/);
        assert.equal(fonts.numerals, 'tabular-nums');
        const fontResponses = responses.filter(item => item.url().endsWith('.woff2'));
        assert.equal(fontResponses.length, 2);
        for (const item of fontResponses) {
          assert.equal(item.status(), 200); assert.equal(item.headers()['content-type'], 'font/woff2');
          assert.equal(item.headers()['cache-control'], 'no-cache');
        }
        assert(!responses.some(item => /admin\.css|live\.css|hanken|jetbrains|space-grotesk/i.test(item.url())));
        const cdp = await context.newCDPSession(page);
        await cdp.send('DOM.enable'); await cdp.send('CSS.enable');
        const { root } = await cdp.send('DOM.getDocument');
        const { nodeId } = await cdp.send('DOM.querySelector', { nodeId: root.nodeId, selector: 'h1' });
        const platform = await cdp.send('CSS.getPlatformFontsForNode', { nodeId });
        assert(platform.fonts.some(font => /InstrumentSans/.test(font.postScriptName) && font.glyphCount > 0), 'Actual rendered heading font');
        const hostile = '<img src=x onerror="window.compromised=true">' + ' very-long-identifier'.repeat(20);
        await page.getByLabel('Untrusted display name').fill(hostile);
        assert.equal(await page.locator('[data-probe=text]').textContent(), hostile);
        assert.equal(await page.locator('[data-probe=text] img').count(), 0);
        assert.equal(await page.evaluate(() => window.compromised), undefined);
        for (const state of ['loading', 'empty', 'error', 'stale', 'partial', 'unauthorized']) {
          await page.getByLabel('Illustrated state (no live data)').selectOption(state);
          assert.match(await page.locator('[data-probe=state]').textContent(), new RegExp(`^${state}:`));
        }
        const measureTargets = () => page.locator('button, input, select').evaluateAll(nodes =>
          nodes.filter(node => node.getClientRects().length).map(node => {
            const box = node.getBoundingClientRect();
            return { label: node.getAttribute('aria-label') || node.id || node.textContent,
              width: box.width, height: box.height };
          }));
        const targets = await measureTargets();
        const trigger = page.getByRole('button', { name: 'Open dialog', exact: true });
        const box = await trigger.boundingBox(); assert(box.width >= 44 && box.height >= 44);
        await trigger.focus(); await page.keyboard.press('Enter');
        const dialog = page.getByRole('dialog', { name: 'Same-origin component' });
        await dialog.waitFor();
        targets.push(...await measureTargets());
        assert.deepEqual(targets.filter(target => target.width < 44 || target.height < 44), [],
          'Every visible probe and body-portal control must have a 44px hit area');
        assert(await dialog.evaluate(node => !document.querySelector('#portal-probe').contains(node)), 'body portal');
        await page.keyboard.press('Tab');
        assert(await dialog.evaluate(node => node.contains(document.activeElement)), 'focus remains in dialog');
        await page.keyboard.press('Escape'); await dialog.waitFor({ state: 'hidden' });
        await page.waitForFunction(() => document.activeElement?.textContent === 'Open dialog');
        assert(await trigger.evaluate(node => getComputedStyle(node).outlineStyle !== 'none' || getComputedStyle(node).boxShadow !== 'none'), 'visible keyboard focus');
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), 'no horizontal overflow');
        assert.deepEqual(await page.evaluate(() => window.probeViolations), []);
        assert.deepEqual(failures, []);
        await page.screenshot({ path: path.join(evidence, `${mode}-${theme}-${width}.png`), fullPage: true });
        results.push({ mode, theme, width, height, status: 'passed', styles, targets, fonts, csp: headers['content-security-policy'], fontResponses: 2 });
        activeCase = undefined;
        await context.close();
        if (shell) {
          activeCase = { entry: 'react-shell', mode, theme, width, height };
          results.push({ ...activeCase, status: 'passed', ...await verifyShell(origin, theme, width, height) });
          if (meshJoin) {
            activeCase = { entry: 'mesh-join', mode, theme, width, height };
            results.push({ ...activeCase, status: 'passed', ...await verifyJoin(origin, theme, width, height) });
          }
          activeCase = undefined;
        }
      }
    }
  }
  console.log(`Portal browser proof: ${results.length} built-server/theme/viewport cases passed; WAF: ${Boolean(waf)}; shell: ${shell}`);
} catch (error) {
  if (activeCase) results.push({ ...activeCase, status: 'failed' });
  throw error;
} finally {
  await writeFile(path.join(evidence, 'portal-report.json'), JSON.stringify({ browser: browser.version(), direct, waf, results }, null, 2) + '\n');
  await browser.close();
}
