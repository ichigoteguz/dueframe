// Run via python -m demo.clara. The only inputs are local assets and synthetic pages.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const pages = JSON.parse(fs.readFileSync(0, 'utf8'));
const assets = path.join(__dirname, '../ledger/static/ledger');
const output = path.join(__dirname, '../.local/clara-review');
const origin = 'https://dueframe.test';
const picker = '[data-theme-choice]';
const welcome = '.clara-welcome';
const investigation = '.clara-investigation';

async function checkSelection(login, transactions) {
  const select = login.locator(picker);
  assert.equal(await select.inputValue(), 'system');
  await login.emulateMedia({ colorScheme: 'dark' });
  await login.locator('html[data-theme="dark"]').waitFor();
  assert(!await login.locator(welcome).isVisible());
  for (const value of ['clara', 'dark', 'light', 'system', 'clara']) {
    await select.selectOption(value);
    for (const page of [login, transactions]) {
      const dark = value === 'system' ? page === login : value !== 'light';
      await page.waitForFunction(({ value, dark, picker }) => {
        const { theme, appearance } = document.documentElement.dataset;
        return theme === (dark ? 'dark' : 'light') && (appearance === 'clara') === (value === 'clara')
          && document.querySelector(picker).value === value;
      }, { value, dark, picker });
    }
    assert.equal(await login.locator(welcome).isVisible(), value === 'clara');
    assert.equal(await login.locator('.clara-greeting').isVisible(), value === 'clara');
    assert.equal(await transactions.locator(investigation).isVisible(), value === 'clara');
  }
  await login.emulateMedia({ colorScheme: 'light' });
  await login.locator('html[data-appearance="clara"][data-theme="dark"]').waitFor();
  await transactions.reload();
  assert.equal(await transactions.locator(picker).inputValue(), 'clara');
  // Blocking storage must not stop the selector from working within the current page.
  const restricted = await login.context().newPage();
  await restricted.addInitScript(() => Object.defineProperty(window, 'localStorage', {
    get() { throw new DOMException('Storage blocked', 'SecurityError'); },
  }));
  await restricted.goto(origin + '/login');
  assert.equal(await restricted.locator(picker).inputValue(), 'system');
  await restricted.locator(picker).selectOption('clara');
  await restricted.locator('html[data-appearance="clara"][data-theme="dark"]').waitFor();
  await restricted.close();
  console.log('Verified theme selection, System, cross-tab changes, restore and blocked storage.');
}

async function checkLayout(page, name, width, height, file) {
  await page.setViewportSize({ width, height });
  await page.goto(origin + '/' + name);
  const isLogin = name === 'login';
  const art = page.locator(isLogin ? welcome : investigation);
  const visible = await art.isVisible();
  const label = name + ' at ' + width;
  if (visible) {
    await art.locator('img').evaluate(image => image.decode());
  }
  if (file && process.argv[2] === 'capture') {
    await page.screenshot({ path: path.join(output, file + '.png'), animations: 'disabled' });
  }
  const overflow = await page.evaluate(() => {
    const selectors = 'html, .page-head, .panel, .form-stack, .actions, .filters, .table-scroll';
    return [...document.querySelectorAll(selectors)].filter(node => node.scrollWidth > node.clientWidth + 1)
      .map(node => node.className || node.tagName);
  });
  assert.deepEqual(overflow, [], label + ' has horizontal overflow: ' + overflow.join(', '));
  if (isLogin) {
    assert(visible, 'Missing portrait on ' + label);
    const portrait = await art.boundingBox();
    const brand = await page.locator('.brand').boundingBox();
    assert(portrait.x >= brand.x + brand.width || portrait.x + portrait.width <= brand.x,
      'Portrait overlaps wordmark on ' + label);
    const greeting = await page.locator('.clara-greeting').boundingBox();
    const form = await page.locator('.form-stack').boundingBox();
    assert(greeting && (greeting.x + greeting.width <= form.x || greeting.y + greeting.height <= form.y),
      'Clara’s greeting crowds the form on ' + label);
    if (width <= 390) {
      const submit = await page.locator('.login [type=submit]').boundingBox();
      assert(submit && submit.y + submit.height <= height, 'Phone sign-in button is below the fold');
    }
    for (const selector of ['#id_username', '#id_password', '.login [type=submit]', picker]) {
      await page.locator(selector).click({ trial: true });
    }
  } else {
    if (width <= 1280 || width === 1920) assert.equal(visible, width === 1920, label + ' artwork');
    assert.equal(await page.locator('.tracker thead th').count(), 6);
    assert(await page.locator('.tracker td[data-label="Amount"]').first().isVisible());
    if (width > 790) {
      const split = await page.locator('.tracker thead th, .tracker td[data-label="Amount"]').evaluateAll(cells =>
        cells.filter(cell => {
          const range = document.createRange();
          range.selectNodeContents(cell);
          return range.getClientRects().length > 1;
        }).map(cell => cell.textContent));
      assert.deepEqual(split, [], label + ' split headers or amounts: ' + split.join(', '));
    }
    const trigger = page.locator('.type-filter summary');
    await trigger.press('Enter');
    const menu = page.locator('.type-filter-menu');
    await menu.waitFor();
    const rect = await menu.boundingBox();
    assert(rect.x >= 0 && rect.x + rect.width <= width + 1, label + ' filter leaves viewport');
    const checkbox = menu.getByRole('checkbox').first();
    await checkbox.check();
    await menu.getByRole('button', { name: 'Apply' }).click({ trial: true });
    await trigger.press('Enter');
    assert(!await menu.isVisible());
  }
  console.log(label + (visible ? ' with Clara' : ' without Clara'));
}

async function checkReflow(page) {
  await page.setViewportSize({ width: 1920, height: 900 });
  await page.goto(origin + '/transactions');
  const figure = page.locator(investigation);
  await figure.locator('img').evaluate(image => image.decode());
  await page.locator('tbody th a').first().evaluate(link => {
    link.textContent = 'North Station — payment reference ' + '1234567890'.repeat(7);
  });
  const table = page.locator('.table-scroll');
  const filter = page.locator('.type-filter summary');
  await filter.press('Enter');
  for (const width of [1920, 1680, 1536, 1440, 1366, 1280, 1061, 961, 960, 791, 790, 390, 320]) {
    await page.setViewportSize({ width, height: 800 });
    const menu = await page.locator('.type-filter-menu').boundingBox();
    const bounds = await table.boundingBox();
    assert(menu.x >= 0 && menu.x + menu.width <= width, 'Filter clipped at ' + width);
    if (await figure.isVisible()) {
      const art = await figure.boundingBox();
      assert(art.x > bounds.x + bounds.width && art.x > menu.x + menu.width);
    }
    assert(await table.evaluate(el => el.scrollWidth <= el.clientWidth + 1), 'Long entry overflows at ' + width);
  }
  assert(!await figure.isVisible());
  await filter.press('Enter');
  const help = page.locator('h1 .help-trigger');
  await help.press('Enter');
  await page.locator('h1 .help-popover').waitFor();
  await page.keyboard.press('Escape');
  assert(await help.evaluate(el => document.activeElement === el));
  console.log('Verified reflow with long entries, an open filter and keyboard help.');
}

async function checkMissingArt(page) {
  await page.setViewportSize({ width: 1920, height: 900 });
  await page.route('**/clara/*.webp', route => route.abort());
  await page.goto(origin + '/login');
  await page.locator(welcome + '[hidden]').waitFor({ state: 'attached' });
  assert(await page.locator('.clara-greeting').isVisible());
  await page.locator('#id_username').fill('review');
  await page.locator('.login [type=submit]').click({ trial: true });
  await page.goto(origin + '/transactions');
  await page.locator(investigation + '[hidden]').waitFor({ state: 'attached' });
  const panel = await page.locator('.transactions-panel').boundingBox();
  const workspace = await page.locator('.transaction-workspace').boundingBox();
  assert.equal(panel.width, workspace.width);
  console.log('Verified usable sign-in and full table width when illustrations fail.');
}

async function checkSignInStates(page) {
  await page.setViewportSize({ width: 320, height: 640 });
  await page.goto(origin + '/invalid');
  await page.locator('.errorlist').first().waitFor();
  await page.locator('#id_password').click({ trial: true });
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.goto(origin + '/offline');
  assert.equal(await page.locator('html').getAttribute('data-appearance'), 'clara');
  assert.equal(await page.locator(welcome).count(), 0);
  await page.getByRole('link', { name: 'Try again' }).click({ trial: true });
  console.log('Verified validation errors and offline fallback.');
}

async function checkScenes(page) {
  for (const [name, scene] of Object.entries({ dashboard: 'overview', tracker: 'tracker', budgets: 'budgets' })) {
    await page.setViewportSize({ width: 1560, height: 960 });
    await page.goto(origin + '/' + name);
    const art = page.locator('.clara-scene img');
    assert.equal(await art.getAttribute('src'), '/static/ledger/clara/' + scene + '.webp');
    await art.evaluate(image => image.decode());
    const records = await page.locator('.clara-records').boundingBox();
    assert((await art.boundingBox()).x > records.x + records.width);
    if (process.argv[2] === 'capture') {
      await page.screenshot({ path: path.join(output, scene + '.png'), animations: 'disabled' });
    }
    await page.setViewportSize({ width: 390, height: 844 });
    assert(!await art.isVisible());
  }
  console.log('Verified Overview, Monthly tracker and Budgets & reports artwork.');
}

async function main() {
  const browser = await chromium.launch({ channel: process.argv[3] || undefined });
  try {
    const context = await browser.newContext({
      serviceWorkers: 'block', colorScheme: 'light', viewport: { width: 1920, height: 1080 },
    });
    context.setDefaultTimeout(5000);
    const errors = [];
    context.on('page', page => page.on('pageerror', error => errors.push(error.message)));
    await context.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin === origin) {
        const key = url.pathname.slice(1);
        if (Object.hasOwn(pages, key)) {
          return route.fulfill({ contentType: 'text/html; charset=utf-8', body: pages[key],
            headers: { 'Content-Security-Policy': "default-src 'self'; style-src 'self'; script-src 'self'" } });
        }
        const asset = key.match(/^static\/ledger\/((?:[\w-]+\/)*[\w.-]+\.(?:js|css|png|webp|avif|jpg|svg|woff2))$/);
        if (asset && fs.existsSync(path.join(assets, asset[1]))) return route.fulfill({ path: path.join(assets, asset[1]) });
      }
      errors.push(url.pathname);
      await route.abort();
    });
    const login = await context.newPage();
    const transactions = await context.newPage();
    await login.goto(origin + '/login');
    await transactions.goto(origin + '/transactions');
    await checkSelection(login, transactions);
    await checkLayout(login, 'login', 1440, 900, 'login-desktop');
    await checkLayout(login, 'login', 390, 844, 'login-phone');
    await checkLayout(transactions, 'transactions', 1920, 1080, 'transactions-wide');
    await checkLayout(transactions, 'transactions', 1280, 800, 'transactions-laptop');
    await checkLayout(transactions, 'transactions', 390, 844, 'transactions-phone');
    await checkLayout(login, 'login', 320, 640);
    await checkLayout(transactions, 'transactions', 1440, 900, 'transactions-desktop');
    for (const width of [320, 768, 791, 961, 1024, 1536]) {
      await checkLayout(transactions, 'transactions', width, 800);
    }
    await checkReflow(transactions);
    await checkScenes(transactions);
    await checkSignInStates(login);
    await checkMissingArt(login);
    assert.deepEqual(errors, []);
    if (process.argv[2] === 'capture') console.log('Saved review screenshots to ' + output);
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
