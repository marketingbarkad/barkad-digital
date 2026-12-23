const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { chromium } = require(process.env.BARKAD_PLAYWRIGHT);

const base = process.argv[2];
const { password, sites } = JSON.parse(readFileSync(0, 'utf8'));

async function signIn(page, username, landing) {
  await page.goto(base + '/business/sign-in/');
  await page.getByLabel('Логин').fill(username);
  await page.getByLabel('Пароль').fill(password);
  await page.getByRole('button', { name: 'Войти', exact: true }).click();
  await page.waitForURL(`**/business/account/${landing}/`);
}

async function switchSite(page, available, target) {
  const selector = page.getByRole('combobox', { name: /Торговая точка/ });
  await selector.waitFor();
  const values = await selector.locator('option').evaluateAll(options => options.map(option => option.value));
  assert.deepEqual(values, available.map(site => site.site));
  await selector.selectOption(target.site);
  await page.getByRole('button', { name: 'Показать', exact: true }).click();
  await page.waitForURL(url => url.searchParams.get('site') === target.site);
}

async function fits(page) {
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
}

async function purchaser(page) {
  const { first, second, outsider } = sites;
  await signIn(page, 'qa-purchaser', 'overview');
  const nav = page.getByRole('navigation', { name: 'Разделы кабинета' });
  await nav.getByRole('link', { name: 'Оптовый каталог' }).waitFor();
  await nav.getByRole('link', { name: 'Заказы', exact: true }).waitFor();
  assert.equal(await nav.getByRole('link', { name: 'Финансы и документы' }).count(), 0);
  await switchSite(page, [first, second], second);
  await fits(page);
  await page.getByRole('link', { name: `№ ${second.order}`, exact: true }).waitFor();
  assert.equal(await page.getByRole('link', { name: `№ ${first.order}`, exact: true }).count(), 0);
  await page.getByRole('link', { name: `№ ${second.order}`, exact: true }).click();
  await page.getByText('Учебный адрес second').waitFor();
  assert.equal(await page.getByRole('link', { name: 'Документы заказа' }).count(), 0);
  assert.equal((await page.request.get(base + second.financePath)).status(), 403);
  assert.equal((await page.request.get(base + second.pdfPath)).status(), 404);
  assert.equal((await page.request.get(base + outsider.orderPath)).status(), 404);
}

async function financialEmployee(page) {
  const { first, second, archive, outsider } = sites;
  await signIn(page, 'qa-finance', 'overview');
  const nav = page.getByRole('navigation', { name: 'Разделы кабинета' });
  await nav.getByRole('link', { name: 'Финансы и документы' }).click();
  await page.getByRole('heading', { name: `Счёт · ${second.number}` }).waitFor();
  await page.getByRole('link', { name: `Открыть заказ по документу ${second.number}` }).waitFor();
  await switchSite(page, [second, archive], archive);
  await fits(page);
  await page.getByRole('heading', { name: `Счёт · ${archive.number}` }).waitFor();
  assert.equal(await page.getByRole('heading', { name: `Счёт · ${second.number}` }).count(), 0);
  assert.equal(await page.getByRole('link', { name: `Открыть заказ по документу ${archive.number}` }).count(), 0);
  assert.equal(new URL(await nav.getByRole('link', { name: 'Заказы', exact: true }).getAttribute('href'), base).searchParams.get('site'), second.site);
  const pdfLink = page.getByRole('link', { name: `Скачать PDF: Счёт ${archive.number}` });
  const download = page.waitForEvent('download');
  await pdfLink.click();
  assert.match((await download).suggestedFilename(), /^barkad-.*\.pdf$/);
  assert.equal((await page.request.get(base + archive.orderPath)).status(), 404);
  assert.equal((await page.request.get(base + first.financePath)).status(), 404);
  assert.equal((await page.request.get(base + outsider.pdfPath)).status(), 404);
}

async function archiveFinance(page) {
  const { archive, second } = sites;
  await signIn(page, 'qa-archive-finance', 'finance');
  const nav = page.getByRole('navigation', { name: 'Разделы кабинета' });
  assert.deepEqual(await nav.getByRole('link').allTextContents(), ['Финансы и документы']);
  await page.getByRole('heading', { name: `Счёт · ${archive.number}` }).waitFor();
  await fits(page);
  assert.equal((await page.request.get(base + '/business/account/overview/')).status(), 403);
  assert.equal((await page.request.get(base + archive.orderPath)).status(), 403);
  assert.equal((await page.request.get(base + second.pdfPath)).status(), 404);
}

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.BARKAD_BROWSER_PATH });
  try {
    for (const width of [320, 1440]) {
      for (const check of [purchaser, financialEmployee, archiveFinance]) {
        const page = await browser.newPage({ viewport: { width, height: 900 }, isMobile: width === 320 });
        page.setDefaultTimeout(5000);
        const errors = [];
        page.on('pageerror', error => errors.push(error.message));
        try {
          await check(page);
          assert.deepEqual(errors, []);
          console.log(`PASS: ${check.name}, ${width}px`);
        } finally {
          await page.close();
        }
      }
    }
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
