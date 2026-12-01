// Opt-in author proof, invoked by the real B1/session Python journey. This
// forwards the browser's HTTP requests to that isolated ASGI app; no API/tool
// answer is fabricated and no token or extra login is used.
import { chromium } from '@playwright/test';
import { expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
const input = await new Promise(resolve => { let body=''; process.stdin.on('data', c=>body+=c); process.stdin.on('end',()=>resolve(JSON.parse(body))); });
const browser = await chromium.launch();
const context = await browser.newContext({viewport:{width:1440,height:900}, acceptDownloads:true});
const origin = 'https://memory.example';
let actionResult;
await context.addCookies([
  {name:'__Host-hivemind_session',value:input.cookie,url:origin,secure:true,httpOnly:true,sameSite:'Lax'},
  {name:'__Host-hivemind_csrf',value:input.csrf,url:origin,secure:true,sameSite:'Lax'},
]);
await context.addInitScript(stamp => { const RealDate=Date; const now=Date.parse(stamp); window.Date=class extends RealDate { constructor(...a){super(...(a.length?a:[now]));} static now(){return now;} }; }, input.now);
await context.route(origin+'/**', async route => {
  const request=route.request(), url=new URL(request.url());
  const headers=await request.allHeaders();
  // Forward the exact request bytes: a browser multipart upload is binary.
  const body=request.method()==='POST' ? request.postDataBuffer() : undefined;
  const response=await route.fetch({url:input.bridge+url.pathname+url.search,headers,...(body ? {postData:body} : {})});
  if (request.method()==='POST' && (url.pathname==='/api/backups/archive' ||
      (url.pathname==='/api/tool' && request.postDataJSON()?.tool==='backup_create'))) {
    // Keep the actual bridge response before successful restore reloads the
    // page and Chromium evicts its inspector response-body cache.
    actionResult=await response.json();
  }
  await route.fulfill({response});
});
const page=await context.newPage();
page.on('pageerror', error => {throw error;});
// #2118: the deployment-wide Backups page is retired. A space's backups live in its Settings › Backups
// (summary card, list in a drawer); a complete archive is imported from the Create space wizard.
const space=input.action==='import16' ? input.space : 'ordinary';
const card=page.locator('[data-settings-section="backups"]');
const openBackups=async()=>{
  await page.goto(origin+'/#/spaces/'+encodeURIComponent(space)+'/backups');
  await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap','react-shell');
  await expect(card.locator('[data-backup-summary]')).toBeVisible();
};
const backupList=async()=>{
  await card.getByRole('button',{name:'View backups',exact:true}).click();
  const drawer=page.getByRole('dialog',{name:'Backups of '+space});
  await expect(drawer.getByRole('table',{name:'Backups of '+space})).toBeVisible();
  return drawer;
};
// The wizard reports acceptance; the restore status is followed in the new space's Settings › Backups.
const followRestore=async label=>{
  await expect(async()=>{
    await openBackups();
    const drawer=await backupList();
    await expect(drawer.getByText(label,{exact:true})).toBeVisible();
  }).toPass({timeout:10000});
  return page.getByRole('dialog',{name:'Backups of '+space});
};
const wizard=async()=>{
  await page.goto(origin+'/#/spaces');
  await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap','react-shell');
  await page.locator('[data-action="spaces-open-create"]').first().click();
  const dialog=page.getByRole('dialog',{name:'Create space'});
  await dialog.getByRole('radio',{name:/A complete archive/}).click();
  return dialog;
};
let result;
if(input.action==='create'){
  await openBackups();
  await card.getByRole('button',{name:'Create backup',exact:true}).click();
  const reply=page.waitForResponse(r=>r.url().endsWith('/api/tool') && r.request().postDataJSON()?.tool==='backup_create');
  await page.getByRole('dialog').getByRole('button',{name:'Create backup',exact:true}).click();
  await reply;
  result=actionResult;
  expect(result.status).toBe('accepted');
  let download;
  await expect(async()=>{
    await openBackups();
    const drawer=await backupList();
    download=drawer.getByRole('button',{name:/^Download backup of /}).first();
    await expect(download).toBeEnabled();
  }).toPass({timeout:20000});
  const file=page.waitForEvent('download');
  await download.click();
  const saved=await file;
  expect(await saved.failure()).toBeNull();
  await saved.saveAs(path.join(input.evidence,'browser-download.tar.gz'));
}else if(input.action==='import16'){
  // #1532: supplied 1.6 space + LONG archives through the same import form, now in the wizard.
  const dialog=await wizard();
  await dialog.getByRole('combobox',{name:'Archive format',exact:true}).click();
  await page.getByRole('option',{name:'Hivemind 1.6 space archive',exact:true}).click();
  await dialog.getByLabel('Original space ID',{exact:true}).fill(input.space);
  // In-memory files: Chromium's interception omits disk-backed upload bytes.
  const supplied=file=>({name:path.basename(file),mimeType:'application/gzip',buffer:fs.readFileSync(file)});
  await dialog.getByLabel('1.6 space archive',{exact:true}).setInputFiles(supplied(input.archive));
  await dialog.getByLabel('LONG archive',{exact:true}).setInputFiles(supplied(input.long));
  await dialog.getByLabel('Type '+input.space+' to confirm').fill(input.space);
  const reply=page.waitForResponse(r=>r.url().includes('/api/backups/archive') && r.request().method()==='POST');
  await dialog.getByRole('button',{name:'Import archive',exact:true}).click();
  await reply;
  result=actionResult;
  expect(result.status,JSON.stringify(result)).toBe('accepted');
  expect(result.import_source.ontology.origin).toBe('target_library');
  await expect(dialog.getByText('Import accepted · '+input.space,{exact:true})).toBeVisible();
  await expect(dialog.getByRole('link',{name:'Open '+input.space,exact:true})).toHaveAttribute('href','#/spaces/'+input.space+'/backups');
  const drawer=await followRestore('Restored');
  await drawer.getByRole('button',{name:/^Details of backup of /}).first().click();
  await expect(page.getByRole('dialog',{name:'Backup details'})).toContainText(result.import_source.ontology.sha256);
}else{
  const dialog=await wizard();
  await dialog.getByLabel('Original space ID',{exact:true}).fill('ordinary');
  await dialog.getByLabel('Archive',{exact:true}).setInputFiles(input.archive);
  await dialog.getByLabel('Type ordinary to confirm').fill('ordinary');
  const reply=page.waitForResponse(r=>r.url().includes('/api/backups/archive') && r.request().method()==='POST');
  await dialog.getByRole('button',{name:'Import archive',exact:true}).click();
  await reply;
  result=actionResult;
  expect(result.status).toBe('accepted');
  await expect(dialog.getByText('Import accepted · ordinary',{exact:true})).toBeVisible();
  const drawer=await followRestore(input.action==='held' ? 'Operator recovery required' : 'Restored');
  if(input.action==='held'){
    await expect(drawer.getByRole('button',{name:/^Download backup of /}).first()).toBeDisabled();
    await expect(drawer.getByRole('button',{name:/^Delete backup of /}).first()).toBeDisabled();
    await drawer.getByRole('button',{name:/^Details of backup of /}).first().click();
    await expect(page.getByRole('dialog',{name:'Backup details'})).toContainText('Restore status only');
    await expect(page.getByRole('dialog',{name:'Backup details'})).toContainText(result.operation_id);
  }
}
await page.screenshot({path:path.join(input.evidence,`native-${input.action}.png`),fullPage:true,animations:'disabled'});
console.log(JSON.stringify({result,entry:'react-shell',action:input.action}));
await browser.close();
