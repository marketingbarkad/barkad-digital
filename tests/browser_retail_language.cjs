const assert = require('node:assert/strict');
const { randomInt } = require('node:crypto');
const { chromium } = require(process.env.BARKAD_PLAYWRIGHT || 'playwright');

async function signIn(page, phone, labels) {
  await page.getByLabel(labels.phone).fill(phone);
  await page.getByRole('button', { name: labels.request }).click();
  const status = page.locator('#status');
  await status.filter({ hasText: labels.demo }).waitFor();
  await page.getByLabel(labels.code).fill((await status.textContent()).match(/\d{6}/)[0]);
  await page.getByRole('button', { name: labels.login, exact: true }).click();
  await status.filter({ hasText: 'Телефон номери ырасталды.' }).waitFor();
}

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.BARKAD_BROWSER_PATH });
  try {
    const base = process.env.BARKAD_TEST_URL || 'http://127.0.0.1:8000';
    const phone = '+996555' + String(randomInt(0, 1_000_000)).padStart(6, '0');
    const page = await browser.newPage({ viewport: { width: 390, height: 800 } });
    page.setDefaultTimeout(4000);
    await page.goto(base);
    await page.getByRole('link', { name: 'Кыргызча' }).click();
    assert.equal(await page.locator('html').getAttribute('lang'), 'ky');
    await page.getByLabel('Товарды издөө').waitFor();
    const add = page.getByRole('button', { name: 'Себетке кошуу', exact: true }).first();
    const card = add.locator('..');
    await card.locator('h3 a').click();
    await page.getByRole('link', { name: 'Каталогдон көрүү' }).click();
    await add.click();
    await signIn(page, phone, {
      phone: 'Телефон', request: 'Код суроо', demo: 'Сыноо коду:',
      code: 'Ырастоо коду', login: 'Кирүү',
    });
    await page.getByLabel('Жеткирүү дареги').fill('Бишкек, Чүй 10');
    await page.getByRole('button', { name: 'Эсептөө', exact: true }).click();
    const status = page.locator('#status');
    await status.filter({ hasText: 'Төлөнө турган сумма' }).waitFor();
    await page.getByRole('button', { name: 'Буйрутманы ырастоо' }).click();
    await status.filter({ hasText: 'Буйрутма кабыл алынды' }).waitFor();
    const order = (await status.textContent()).match(/[0-9a-f-]{36}/)[0];

    await page.goto(base);
    assert.equal(await page.locator('html').getAttribute('lang'), 'ky');
    await page.getByRole('button', { name: 'Русский' }).click();
    await page.getByRole('button', { name: 'Кыргызча' }).click();
    assert.equal(await page.locator('html').getAttribute('lang'), 'ky');
    await page.getByRole('link', { name: 'Сатып алуучунун кабинети' }).click();
    await page.getByRole('heading', { name: 'Буйрутмаларым' }).waitFor();
    await page.getByRole('link', { name: order, exact: true }).click();
    await page.getByRole('heading', { name: 'Буйрутма', exact: true }).waitFor();
    await page.locator('#order-stage').getByText('Буйрутма кабыл алынды').waitFor();
    console.log('PASS: Kyrgyz storefront, purchase, account language switching and order history');
  } finally {
    await browser.close();
  }
}

run().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
