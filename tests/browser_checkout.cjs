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
    const add = page.getByRole('button', { name: 'В корзину' }).first();
    const name = await add.getAttribute('data-name');
    await add.click();
    const increase = page.getByRole('button', { name: 'Увеличить количество: ' + name });
    await increase.waitFor({ timeout: 4000 });
    await increase.press('Enter');
    assert.equal(await increase.evaluate((button) => button === document.activeElement), true);
    const twoItems = page.locator('#basket li').filter({ hasText: name + ' × 2' });
    await twoItems.waitFor();
    await page.reload();
    await twoItems.waitFor({ timeout: 4000 });
    await page.getByRole('button', { name: 'Уменьшить количество: ' + name }).click();
    await page.reload();
    const savedItem = page.locator('#basket li').filter({ hasText: name + ' × 1' });
    await savedItem.waitFor({ timeout: 4000 });
    await page.getByRole('heading', { name: 'Оформление заказа', exact: true }).waitFor();
    await page.getByLabel('Телефон').fill('+996555' + String(randomInt(0, 1_000_000)).padStart(6, '0'));
    await page.getByRole('button', { name: 'Запросить код' }).click();
    const status = page.locator('#status');
    await status.filter({ hasText: /Тестовый код:/ }).waitFor();
    const code = (await status.textContent()).match(/\d{6}/)[0];
    await page.getByLabel('Код подтверждения').fill(code);
    await page.getByRole('button', { name: 'Войти', exact: true }).click();
    await status.filter({ hasText: 'Телефон подтверждён' }).waitFor();
    await page.reload();
    await savedItem.waitFor({ timeout: 4000 });
    const endpoint = base + '/api/v1/cart?language=ru';
    const saved = await (await page.request.get(endpoint)).json();
    assert.deepEqual(saved.lines, [{ sku: await add.getAttribute('data-sku'), name, quantity: 1 }]);
    const csrf = (await page.context().cookies()).find(cookie => cookie.name === 'csrftoken').value;
    const remote = await page.request.post(endpoint, {
      data: { version: saved.version, action: 'adjust', sku: saved.lines[0].sku, delta: 1 },
      headers: { 'X-CSRFToken': csrf },
    });
    assert.equal(remote.status(), 200);
    await page.evaluate(() => dispatchEvent(new Event('focus')));
    await twoItems.waitFor({ timeout: 4000 });
    await page.getByRole('button', { name: 'Уменьшить количество: ' + name }).click();
    await savedItem.waitFor({ timeout: 4000 });
    const updated = await (await page.request.get(endpoint)).json();
    assert.equal(updated.lines[0].quantity, 1);
    await page.getByLabel('Адрес доставки').fill('Бишкек, учебный адрес');
    await page.getByRole('button', { name: 'Рассчитать' }).click();
    const summary = page.getByRole('region', { name: 'Ваш заказ' });
    await summary.getByText('Товары', { exact: true }).waitFor();
    await summary.getByText('К оплате', { exact: true }).waitFor();
    await page.getByLabel('Промокод').fill('EDIT');
    await summary.waitFor({ state: 'hidden' });
    assert.equal(await page.getByRole('button', { name: 'Подтвердить заказ' }).isDisabled(), true);
    await page.getByLabel('Промокод').fill('');
    await page.getByRole('button', { name: 'Рассчитать' }).click();
    await summary.waitFor();
    await page.getByRole('button', { name: 'Подтвердить заказ' }).click();
    await status.filter({ hasText: /Заказ принят/ }).waitFor();
    const id = (await status.textContent()).match(/([0-9a-f-]{36})/)[1];
    await page.reload();
    await page.locator('#basket').getByText('Корзина пуста.').waitFor();
    await page.getByRole('link', { name: 'Кабинет покупателя' }).click();
    await page.getByRole('link', { name: id, exact: true }).click();
    await page.getByText(/учебный адрес/).waitFor();
    await page.getByRole('link', { name: 'Вернуться в кабинет' }).click();
    await page.getByRole('link', { name: id, exact: true }).click();
    await page.getByRole('link', { name: 'Повторить заказ' }).click();
    await status.filter({ hasText: 'Корзина обновлена' }).waitFor();
    assert.equal(await page.locator('#basket li').count(), 1);
    await page.goto(base);
    await savedItem.waitFor({ timeout: 4000 });
    await page.getByRole('link', { name: 'Кабинет покупателя' }).click();
    await page.getByRole('button', { name: 'Выйти' }).click();
    await page.locator('#basket').getByText('Корзина пуста.').waitFor();
    assert.deepEqual(errors, []);
    await page.goto(base + '/office/');
    const login = new URL(page.url());
    assert.equal(login.pathname, '/office/sign-in/');
    assert.equal(login.searchParams.get('next'), '/office/');
    console.log('PASS: mobile-width storefront, OTP, quote, checkout and Back Office login guard');
  } finally {
    await browser.close();
  }
}

run().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
