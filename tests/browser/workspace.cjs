// Start the isolated synthetic fixture first:
// PYTHONPATH=. python tests/browser/workspace_fixture.py
// Then: CHROMIUM_PATH=/usr/bin/chromium node tests/browser/workspace.cjs
// Requires Playwright (npm install --no-save playwright) and Chromium.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const root = 'http://127.0.0.1:8176';
const offset = locator => locator.evaluate(s => s.getBoundingClientRect().top);
const scrollY = page => page.evaluate(() => window.scrollY);
const near = (actual, expected, message) => assert.ok(Math.abs(actual-expected)<24, message + ': ' + actual + ' vs ' + expected);
(async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.CHROMIUM_PATH || undefined, args:['--no-sandbox']});
  try {
    for (const viewport of [{width:1280,height:720},{width:390,height:844}]) {
      const page = await browser.newPage({viewport});
      await page.goto(root+'/login/');
      await page.locator('[name="username"]').fill('browser-test');
      await page.locator('[name="password"]').fill('synthetic-browser-password');
      await page.locator('button[type="submit"]').click();
      await page.waitForURL(root+'/');
      await page.goto(root+'/data/bank/');
      const key = viewport.width > 400 ? 'bank6' : 'bank7';
      const card = page.locator('[data-workspace-anchor="bank-'+key+'"]');
      const panel = card.locator('[data-workspace-anchor="bank-'+key+'-statements"]');
      await panel.locator('summary').click();
      await panel.locator('[name="confirm_trial"]').check();
      const button = panel.locator('button[value="start_statement_access"]');
      await button.scrollIntoViewIfNeeded();
      const before = await offset(panel);
      assert.ok(await scrollY(page)>200,'bank page is scrolled');
      await Promise.all([page.waitForNavigation(),button.click()]);
      await panel.getByRole('link',{name:'Open Plaid sign-in'}).waitFor();
      assert.ok(await scrollY(page)>200,'bank authorization should not jump to top');
      near(await offset(panel),before,'bank panel remains in place');
      await Promise.all([page.waitForNavigation(),panel.getByRole('button',{name:'Check connection'}).click()]);
      assert.ok(await scrollY(page)>200,'verification should retain working position');
      assert.ok(await panel.getByText(/Authorized. Refresh all connections once/).isVisible());
      // Bank rename details remain open after same-page save.
      const rename = card.locator('details[data-workspace-details$="-rename"]');
      await rename.locator('summary').click();
      await page.reload();
      assert.ok(await rename.evaluate(el=>el.open),'expanded details survive reload');
      assert.ok(await scrollY(page)>200);
      await page.goto(root+'/transactions/?kind=expense&page=1');
      const target = page.locator('tr[data-workspace-anchor]').nth(12);
      await target.scrollIntoViewIfNeeded();
      const link = target.locator('a[href*="/transactions/"]').first();
      const position = await offset(target);
      const listUrl = page.url();
      await link.click();
      await page.locator('form button[type=submit]').filter({hasText:'Save'}).first().click();
      await page.waitForURL(listUrl);
      assert.equal(page.url(),listUrl);
      near(await offset(target),position,'save preserves transaction row');
      await link.click();
      await page.locator('a.back').click();
      near(await offset(target),position,'back preserves transaction row');
      await page.reload();
      near(await offset(target),position,'reload preserves transaction row');
      // Explicit main-menu selection restarts instead of restoring stale scroll.
      if (viewport.width<600) await page.locator('.menu-toggle').click();
      await page.locator('#navigation a').filter({hasText:'Transactions'}).click();
      assert.ok(await scrollY(page)<50,'main navigation starts near top');
      console.log('PASS',viewport, 'bank consent, reload, expanded controls, filtered detail return, main navigation');
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});
