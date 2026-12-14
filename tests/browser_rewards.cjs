const assert = require('node:assert/strict');
const { chromium } = require(process.env.BARKAD_PLAYWRIGHT || 'playwright');

async function run() {
  const phone = process.env.BARKAD_BONUS_PHONE;
  if (!phone) throw new Error('Set BARKAD_BONUS_PHONE to a synthetic customer with a bonus balance.');
  const browser = await chromium.launch({ executablePath: process.env.BARKAD_BROWSER_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 820 } });
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    const base = process.env.BARKAD_TEST_URL || 'http://127.0.0.1:8000';
    await page.goto(base);
    await page.getByRole('button', { name: 'В корзину' }).first().click();
    await page.getByLabel('Телефон', { exact: true }).fill(phone);
    await page.getByRole('button', { name: 'Запросить код' }).click();
    const status = page.locator('#status');
    await status.filter({ hasText: /Тестовый код:/ }).waitFor();
    await page.getByLabel('Код подтверждения').fill((await status.textContent()).match(/\d{6}/)[0]);
    await page.getByRole('button', { name: 'Войти', exact: true }).click();
    await page.getByLabel('Адрес доставки').fill('Бишкек, учебная проверка');
    const before = await page.request.get(base + '/api/v1/me/referrals');
    assert.equal(before.status(), 200);
    const balanceBefore = (await before.json()).balance_minor;
    const bonus = page.getByLabel('Списать бонусов, сом');
    await bonus.waitFor({ timeout: 3000 });
    await bonus.fill('1.00');
    const quoted = page.waitForResponse('**/api/v1/cart/quote');
    await page.getByRole('button', { name: 'Рассчитать' }).click();
    const response = await quoted;
    assert.equal(response.status(), 200);
    assert.equal((await response.json()).bonus_minor, 100);
    const summary = page.getByRole('region', { name: 'Ваш заказ' });
    await summary.getByText('Оплата бонусами', { exact: true }).waitFor();
    await summary.getByText('К оплате', { exact: true }).waitFor();
    await page.getByRole('button', { name: 'Подтвердить заказ' }).click();
    await status.filter({ hasText: 'Заказ принят' }).waitFor();
    await page.getByRole('link', { name: 'Кабинет покупателя' }).click();
    await page.getByRole('link', { name: 'Пригласить друга и мои бонусы' }).click();
    const latest = page.locator('li').filter({ hasText: 'Оплата заказа' }).first();
    await latest.locator('[data-minor="-100"]').waitFor();
    const after = await page.request.get(base + '/api/v1/me/referrals');
    assert.equal(after.status(), 200);
    assert.equal((await after.json()).balance_minor, balanceBefore - 100);
    assert.deepEqual(errors, []);
    console.log('PASS: browser submits a bonus-funded quote and displays the wallet entry');
  } finally {
    await browser.close();
  }
}

run().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
