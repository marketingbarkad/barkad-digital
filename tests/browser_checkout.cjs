const assert = require('node:assert/strict');
const { randomInt } = require('node:crypto');
const { chromium } = require(process.env.BARKAD_PLAYWRIGHT || 'playwright');

async function run() {
  const browser = await chromium.launch({
    executablePath: process.env.BARKAD_BROWSER_PATH,
    headless: true,
  });
  try {
    const page = await browser.newPage({ viewport: { width: 384, height: 770 } });
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    const base = process.env.BARKAD_TEST_URL || 'http://127.0.0.1:8000';
    const response = await page.goto(base);
    assert.equal(response.status(), 200);
    await page.getByRole('button', { name: 'В корзину' }).first().click();
    await page.getByLabel('Телефон').fill('+996555' + String(randomInt(0, 1_000_000)).padStart(6, '0'));
    await page.getByRole('button', { name: 'Запросить код' }).click();
    const status = page.getByRole('status');
    await status.filter({ hasText: /Тестовый код:/ }).waitFor();
    const code = (await status.textContent()).match(/\d{6}/)[0];
    await page.getByLabel('Код подтверждения').fill(code);
    await page.getByRole('button', { name: 'Войти', exact: true }).click();
    await page.getByLabel('Адрес доставки').fill('Бишкек, учебный адрес');
    await page.getByRole('button', { name: 'Рассчитать' }).click();
    await status.filter({ hasText: /К оплате/ }).waitFor();
    await page.getByRole('button', { name: 'Подтвердить заказ' }).click();
    await status.filter({ hasText: /Заказ принят/ }).waitFor();
    const id = (await status.textContent()).match(/([0-9a-f-]{36})/)[1];
    await page.getByRole('link', { name: 'Кабинет покупателя' }).click();
    await page.getByRole('link', { name: id, exact: true }).click();
    await page.getByText(/учебный адрес/).waitFor();
    await page.getByRole('link', { name: 'Вернуться в кабинет' }).click();
    await page.getByRole('link', { name: id, exact: true }).click();
    await page.getByRole('link', { name: 'Повторить заказ' }).click();
    await status.filter({ hasText: 'Корзина обновлена' }).waitFor();
    assert.equal(await page.locator('#basket li').count(), 1);
    await page.getByRole('link', { name: 'Кабинет покупателя' }).click();
    await page.getByRole('button', { name: 'Выйти' }).click();
    assert.deepEqual(errors, []);
    await page.goto(base + '/office/');
    assert.match(page.url(), /\/admin\/login\//);
    console.log('PASS: mobile-width storefront, OTP, quote, checkout and Back Office login guard');
  } finally {
    await browser.close();
  }
}

run().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
