const assert = require('node:assert/strict');
const { randomInt } = require('node:crypto');
const { launchBrowser, newPage } = require('./browser_options.cjs');

async function run() {
  const browser = await launchBrowser();
  try {
    const page = await newPage(browser, { viewport: { width: 320, height: 770 }, isMobile: true, hasTouch: true });
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    const base = process.env.BARKAD_TEST_URL || 'http://127.0.0.1:8000';
    const response = await page.goto(base);
    assert.equal(response.status(), 200);
    const add = page.getByRole('button', { name: 'В корзину' }).first();
    const name = await add.getAttribute('data-name');
    const sku = await add.getAttribute('data-sku');
    const catalog = await (await page.request.get(base + '/api/v1/catalog/products', { params: { sku } })).json();
    const price = catalog.items.find(item => item.sku === sku).unit_price_minor;
    const money = minor => (minor / 100).toLocaleString('ru', {
      minimumFractionDigits: 2, maximumFractionDigits: 2,
    }) + ' сом';
    const subtotal = page.locator('#basket-subtotal');
    await add.click();
    await page.locator('#basket .basket-unit-price').getByText(money(price), { exact: true }).waitFor();
    const increase = page.getByRole('button', { name: 'Увеличить количество: ' + name });
    await increase.waitFor({ timeout: 4000 });
    await increase.press('Enter');
    assert.equal(await increase.evaluate((button) => button === document.activeElement), true);
    const twoItems = page.locator('#basket li').filter({ hasText: name + ' × 2' });
    await twoItems.waitFor();
    await twoItems.locator('.basket-line-total').getByText(money(price * 2), { exact: true }).waitFor();
    await subtotal.getByText(money(price * 2), { exact: true }).waitFor();
    await page.reload();
    await twoItems.waitFor({ timeout: 4000 });
    await subtotal.getByText(money(price * 2), { exact: true }).waitFor();
    await page.getByRole('button', { name: 'Уменьшить количество: ' + name }).click();
    await page.reload();
    const savedItem = page.locator('#basket li').filter({ hasText: name + ' × 1' });
    await savedItem.waitFor({ timeout: 4000 });
    await page.getByRole('heading', { name: 'Оформление заказа', exact: true }).waitFor();
    const status = page.locator('#status');
    const phone = page.getByLabel('Телефон', { exact: true });
    const codeInput = page.getByLabel('Код подтверждения');
    const initialNumber = '+996555' + String(randomInt(0, 500_000)).padStart(6, '0');
    const correctedNumber = '+996555' + String(randomInt(500_000, 1_000_000)).padStart(6, '0');
    await page.getByRole('link', { name: 'Кабинет покупателя' }).click();
    assert.equal(new URL(page.url()).hash, '#buyer-sign-in');
    await phone.fill(initialNumber);
    await page.getByRole('button', { name: 'Запросить код' }).click();
    await status.filter({ hasText: /Тестовый код:/ }).waitFor();
    assert.equal(await phone.isVisible(), false);
    assert.equal(await codeInput.evaluate(input => input === document.activeElement), true);
    await page.locator('#sign-in-code-phone').getByText(initialNumber, { exact: true }).waitFor();
    await codeInput.fill('123456');
    await page.getByRole('button', { name: 'Изменить номер' }).press('Enter');
    assert.equal(await phone.evaluate(input => input === document.activeElement), true);
    assert.equal(await phone.inputValue(), initialNumber);
    assert.equal(await codeInput.isVisible(), false);
    assert.equal(await status.textContent(), '');
    await phone.fill(correctedNumber);
    await page.getByRole('button', { name: 'Запросить код' }).click();
    await status.filter({ hasText: /Тестовый код:/ }).waitFor();
    assert.equal(await codeInput.inputValue(), '');
    const code = (await status.textContent()).match(/\d{6}/)[0];
    await page.getByLabel('Код подтверждения').fill(code);
    await page.getByRole('button', { name: 'Войти', exact: true }).click();
    await status.filter({ hasText: 'Телефон подтверждён' }).waitFor();
    assert.equal(await page.locator('#storefront').getAttribute('data-buyer-phone'), correctedNumber);
    assert.equal(await page.locator('#buyer-sign-in').isVisible(), false);
    assert.equal(new URL(page.url()).hash, '#basket-title');
    await page.reload();
    await savedItem.waitFor({ timeout: 4000 });
    const endpoint = base + '/api/v1/cart?language=ru';
    const saved = await (await page.request.get(endpoint)).json();
    assert.deepEqual(saved.lines, [{ sku, name, quantity: 1, unit_price_minor: price }]);
    await subtotal.getByText(money(price), { exact: true }).waitFor();
    const csrf = (await page.context().cookies()).find(cookie => cookie.name === 'csrftoken').value;
    const remote = await page.request.post(endpoint, {
      data: { version: saved.version, action: 'adjust', sku: saved.lines[0].sku, delta: 1 },
      headers: { 'X-CSRFToken': csrf },
    });
    assert.equal(remote.status(), 200);
    await page.evaluate(() => dispatchEvent(new Event('focus')));
    await twoItems.waitFor({ timeout: 4000 });
    await subtotal.getByText(money(price * 2), { exact: true }).waitFor();
    await page.getByRole('button', { name: 'Уменьшить количество: ' + name }).click();
    await savedItem.waitFor({ timeout: 4000 });
    await subtotal.getByText(money(price), { exact: true }).waitFor();
    const updated = await (await page.request.get(endpoint)).json();
    assert.equal(updated.lines[0].quantity, 1);
    await page.getByLabel('Адрес доставки').fill('Бишкек, учебный адрес');
    await page.getByRole('button', { name: 'Рассчитать' }).click();
    const summary = page.getByRole('region', { name: 'Ваш заказ' });
    await summary.getByText('Товары', { exact: true }).locator('xpath=following-sibling::dd[1]').filter({ hasText: money(price) }).waitFor();
    await summary.getByText('К оплате', { exact: true }).waitFor();
    await page.getByLabel('Промокод').fill('EDIT');
    await summary.waitFor({ state: 'hidden' });
    assert.equal(await page.getByRole('button', { name: 'Подтвердить заказ' }).isDisabled(), true);
    await page.getByLabel('Промокод').fill('');
    await page.getByRole('button', { name: 'Рассчитать' }).click();
    await summary.waitFor();
    const ordersEndpoint = '**/api/v1/orders';
    const checkout = page.getByRole('button', { name: 'Подтвердить заказ' });
    const recalculate = page.getByRole('button', { name: 'Рассчитать', exact: true });
    await page.route(ordersEndpoint, async (route) => {
      if (route.request().method() !== 'POST') return route.continue();
      const changed = await page.request.post(endpoint, {
        data: { version: updated.version, action: 'adjust', sku, delta: 1 },
        headers: { 'X-CSRFToken': csrf },
      });
      assert.equal(changed.status(), 200);
      await route.continue();
    }, { times: 1 });
    const rejection = page.waitForResponse((response) => response.url().endsWith('/api/v1/orders')
      && response.request().method() === 'POST');
    await checkout.press('Enter');
    const rejected = await rejection;
    assert.equal(rejected.status(), 409);
    assert.equal((await rejected.json()).code, 'cart_changed');
    await status.getByText('Корзина изменилась. Проверьте товары и пересчитайте заказ.', { exact: true }).waitFor();
    await twoItems.waitFor();
    assert.equal(await page.getByLabel('Адрес доставки').inputValue(), 'Бишкек, учебный адрес');
    assert.equal(await checkout.isDisabled(), true);
    assert.equal(await recalculate.evaluate((button) => button === document.activeElement), true);
    await page.keyboard.press('Enter');
    await summary.getByText('Товары', { exact: true }).locator('xpath=following-sibling::dd[1]')
      .filter({ hasText: money(price * 2) }).waitFor();
    const acceptance = page.waitForResponse((response) => response.url().endsWith('/api/v1/orders')
      && response.request().method() === 'POST' && response.status() === 201);
    await checkout.press('Enter');
    const order = await (await acceptance).json();
    assert.equal(order.lines.find((line) => line.sku === sku).quantity, 2);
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
    await twoItems.waitFor({ timeout: 4000 });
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
