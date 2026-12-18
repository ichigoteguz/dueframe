// Invoked by python -m demo.guide. Never connect this capture to an installation.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const assets = path.join(__dirname, '../ledger/static/ledger');
const output = path.join(assets, 'guide');
const pages = JSON.parse(fs.readFileSync(0, 'utf8'));
const origin = 'https://dueframe.test';
const open = (page, name) => page.goto(origin + '/' + name);

async function capture(page) {
  fs.mkdirSync(output, { recursive: true });
  // Crop at element boundaries. The examples are the actual Django templates,
  // including the private review steps, rendered against a fresh sample ledger.
  async function shot(file, name, start, width = 740, end, prepare) {
    await page.setViewportSize({ width, height: 1400 });
    await open(page, name);
    if (prepare) await prepare();
    const first = await page.locator(start).first().boundingBox();
    const last = end ? await page.locator(end).first().boundingBox() : first;
    const clip = { ...first, height: last.y + last.height - first.y };
    console.log(file, Math.round(clip.width), Math.round(clip.height));
    await page.screenshot({ path: path.join(output, file + '.png'), clip });
  }
  await shot('account', 'account_edit', '.edit-form');
  await shot('schedule', 'definition_edit', '.form-grid', 980, '.recurrence-date-row');
  await shot('tracker', 'tracker', '.tracker-scroll', 1220, 'tr:has-text("Harbor Rewards")');
  await shot('payment', 'payment_new', '.form-grid', 980, '.field:has(#id_posted_on)', async () => {
    await page.locator('#id_amount').fill('65.00');
    await page.locator('#id_posted_on').fill('2026-06-15');
    await page.locator('#id_posted_on').blur();
  });
  await shot('history', 'payments', '.payment-item:has-text("Harbor Rewards")');
  await shot('overview', 'dashboard', '.metrics', 995);
  await shot('calendar', 'week', '.calendar-grid', 1300);
  await shot('reminders', 'reminders', 'form.panel', 650);
  await shot('income', 'income', '#paycheck-source', 745, '.income-schedules');
  await shot('savings', 'income', '#savings-transfers');
  await shot('forecast', 'forecast', 'section.panel .table-scroll', 1060, 'section.panel tbody tr:nth-child(5)');
  await shot('statement', 'statements', 'article');
  await shot('promotion', 'promotions', '.notice', 720, 'article');
  await shot('transaction', 'transaction_edit', '.edit-form');
  await shot('reconcile', 'reconciliation', '.payment-item:has(select[name=entry])', 745, null, async () => {
    await page.locator('select[name=entry]').first().selectOption({ index: 1 });
  });
  await shot('rules', 'classification', '.dashboard-grid .panel', 700);
  await shot('budget', 'budgets', '.table-scroll', 825);
  await shot('debt', 'debt_detail', 'section.panel', 745, '.data-card .notice');
  await shot('pdf', 'statement_imports', '.dashboard-grid .panel', 700, null, async () => {
    await page.locator('select[name=account]').selectOption({ label: 'Harbor Rewards' });
    await page.locator('input[type=file]').setInputFiles({
      name: 'Sample card statement.pdf', mimeType: 'application/pdf', buffer: Buffer.alloc(0),
    });
  });
  await shot('bank', 'bank_match', '.card-grid article', 690, '.card-grid .actions', async () => {
    await page.locator('#id_account').selectOption({ label: 'Everyday checking' });
  });
  await shot('review', 'statement_import_review', 'section.panel', 1260);
  await shot('agents', 'agent_edit', 'fieldset:has(#id_datasets)');
  await shot('export', 'data_tools', 'section:has(h2:text-is("Export records"))', 1240);
  for (const step of ['accounts', 'schedules', 'amounts', 'exceptions']) {
    await shot('workbook-' + step, step + '_step', '.setup-review-list', 1020);
  }
}

async function check(page, appearance) {
  const problems = [];
  for (const width of [320, 390, 768, 800, 1024, 1440, 1920]) {
    await page.setViewportSize({ width, height: 800 });
    const colorScheme = [390, 1024, 1920].includes(width) ? 'dark' : 'light';
    await page.emulateMedia({ colorScheme });
    for (const name of Object.keys(pages)) {
      await open(page, name);
      await page.locator('.guide-entry').evaluateAll(entries => entries.forEach(entry => { entry.open = true; }));
      const errors = await page.evaluate(({ appearance, colorScheme }) => {
        const issues = [];
        const { theme, appearance: applied } = document.documentElement.dataset;
        const clara = appearance === 'clara';
        if (document.querySelector('[data-theme-choice]')?.value !== appearance ||
            theme !== (clara ? 'dark' : colorScheme) || (applied === 'clara') !== clara) issues.push('wrong theme');
        if (document.documentElement.scrollWidth > innerWidth + 1) issues.push('page overflow');
        if ([...document.querySelectorAll('.period-nav .square')].some(button => button.offsetWidth < 36)) issues.push('month controls too narrow');
        for (const item of document.querySelectorAll('.panel, .metric, .field, .event-list, .page-head, .actions, .filters, .form-grid, .card-grid, .setup-steps, .guide-topic')) {
          if (item.offsetWidth && item.scrollWidth > item.clientWidth + 2) issues.push(item.className);
        }
        return issues;
      }, { appearance, colorScheme });
      if (errors.length) problems.push([appearance, name, width, ...new Set(errors)]);
    }
  }
  assert.deepEqual(problems, []);
  for (const width of [320, 1440]) {
    await page.setViewportSize({ width, height: 650 });
    await open(page, 'definition_edit');
    const trigger = page.locator('.field .help-trigger').first();
    await trigger.press('Enter');
    const tip = page.locator('.help-popover:popover-open');
    await tip.waitFor();
    await page.locator('.help-trigger[aria-expanded=true]').waitFor();
    const rect = await tip.boundingBox();
    assert(rect.x >= 0 && rect.y >= 0 && rect.x + rect.width <= width && rect.y + rect.height <= 650);
    await page.keyboard.press('Tab');
    assert(await tip.locator('.help-close').evaluate(node => node === document.activeElement));
    await page.keyboard.press('Escape');
    await tip.waitFor({ state: 'hidden' });
    assert(await trigger.evaluate(node => node === document.activeElement));
    await trigger.click();
    await page.mouse.click(3, 500);
    assert(!await tip.count());
    await page.locator('[data-recurrence-frequency]').selectOption('weekly');
    assert(!await page.locator('.schedule-dates').isVisible());
    await page.locator('[data-recurrence-frequency]').selectOption('monthly');
    assert(await page.locator('.schedule-dates').isVisible());
    await open(page, 'account_new');
    await page.locator('[data-account-kind]').selectOption('credit');
    assert(await page.locator('#id_credit_limit').isVisible());
    await page.locator('[data-account-kind]').selectOption('checking');
    assert(!await page.locator('#id_credit_limit').isVisible());
    await open(page, 'promotion_edit');
    await page.locator('[data-promotion-kind]').selectOption('equal_pay');
    assert(await page.locator('#id_installment').isVisible());
    assert(!await page.locator('#id_use_account_balance').isVisible());
    await open(page, 'guide_step');
    const sample = page.locator('#bank .guide-image');
    await page.locator('#bank summary').click();
    await sample.press('Enter');
    await page.locator('dialog[open] img').evaluate(node => node.decode());
    assert.equal(await page.locator('dialog img').getAttribute('alt'), await sample.locator('img').getAttribute('alt'));
    await page.locator('[data-zoom]').click();
    assert(await page.locator('.preview-canvas').evaluate(el => el.scrollWidth > el.clientWidth));
    await page.keyboard.press('Escape');
    assert(await sample.evaluate(node => node === document.activeElement));
    await open(page, 'guide_step#calendar');
    assert(await page.locator('#calendar').evaluate(node => node.open));
  }
  console.log('Checked ' + Object.keys(pages).length + ' pages across seven widths with ' + appearance + '.');
}

async function main() {
  const browser = await chromium.launch({ channel: process.argv[3] || undefined });
  try {
    const context = await browser.newContext({ serviceWorkers: 'block', deviceScaleFactor: 1.5, colorScheme: 'light' });
    const errors = [];
    const page = await context.newPage();
    page.setDefaultTimeout(4000);
    page.on('pageerror', error => errors.push(error.message));
    // No outbound requests or URL option. Only serve the test pages and static assets.
    await context.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin === origin) {
        const key = url.pathname.slice(1);
        if (Object.hasOwn(pages, key)) {
          return route.fulfill({ contentType: 'text/html; charset=utf-8', body: pages[key],
            headers: { 'Content-Security-Policy': "default-src 'self'; style-src 'self'; script-src 'self'" } });
        }
        const asset = key.match(/^static\/ledger\/((?:(?:guide|clara)\/)?[\w.-]+\.(?:js|css|png|svg|webp))$/);
        if (asset && fs.existsSync(path.join(assets, asset[1]))) return route.fulfill({ path: path.join(assets, asset[1]) });
      }
      errors.push(url.pathname);
      await route.abort();
    });
    if (process.argv[2] === 'check') {
      await check(page, 'system');
      // Choose Clara through the real control. Every subsequent navigation must retain it.
      await open(page, 'login');
      await page.locator('[data-theme-choice]').selectOption('clara');
      await check(page, 'clara');
    } else {
      await capture(page);
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
