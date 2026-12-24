const assert = require('node:assert/strict');
const { launchBrowser, newPage } = require('./browser_options.cjs');

async function run() {
  const password = process.env.BARKAD_DEMO_PASSWORD;
  if (!password) throw new Error('Set BARKAD_DEMO_PASSWORD to the seeded local demo password.');
  const browser = await launchBrowser();
  try {
    const base = process.env.BARKAD_TEST_URL || 'http://127.0.0.1:8000';
    const page = await newPage(browser, { viewport: { width: 412, height: 820 } });
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    await page.goto(base + '/business/sign-in/');
    await page.getByLabel('Логин').fill('demo-partner');
    await page.getByLabel('Пароль').fill(password);
    await page.getByRole('button', { name: 'Войти' }).click();
    await page.waitForURL('**/business/account/overview/');
    await page.getByRole('heading', { name: 'Обзор закупок' }).waitFor();
    await page.getByRole('navigation', { name: 'Разделы кабинета' }).getByRole('link', { name: 'Оптовый каталог' }).click();
    await page.getByText('Арт. TEST-MANTI', { exact: true }).waitFor();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.setViewportSize({ width: 1440, height: 900 });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    const add = page.getByRole('button', { name: 'В корзину' }).first();
    const name = await add.getAttribute('data-name');
    await page.getByRole('button', { name: `В корзину: ${name}`, exact: true }).waitFor();
    const step = await add.getAttribute('data-step');
    await add.click();
    const savedItem = page.locator('#basket li').filter({ hasText: name + ' × ' + step });
    await savedItem.waitFor();
    await page.reload();
    await savedItem.waitFor({ timeout: 4000 });
    await page.getByLabel('Телефон для доставки').fill('+996555010312');
    await page.getByLabel('Адрес доставки').fill('Бишкек, тестовая торговая точка');
    const calculate = page.getByRole('button', { name: 'Рассчитать' });
    const confirm = page.getByRole('button', { name: 'Подтвердить заказ' });
    const summary = page.getByRole('region', { name: 'Ваш заказ' });
    const plus = savedItem.getByRole('button', { name: 'Увеличить количество: ' + name });
    await plus.focus({ timeout: 3000 });
    await page.keyboard.press('Enter');
    const doubledItem = page.locator('#basket li').filter({ hasText: name + ' × ' + (2 * Number(step)) });
    await doubledItem.waitFor();
    assert.equal(await doubledItem.locator('button:focus').getAttribute('data-quantity-action'), 'add');
    await page.setViewportSize({ width: 320, height: 820 });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    const response = page.waitForResponse(r => r.url().endsWith('/cart/quote') && r.ok());
    await calculate.click();
    const quote = await (await response).json();
    const compareSom = (actual, minor) => assert.equal(actual.replace(/\s/g, ''), (minor / 100).toFixed(2).replace('.', ',') + 'сом');
    await summary.getByText('К оплате', { exact: true }).waitFor();
    compareSom(await summary.locator('dd').last().textContent(), quote.total_minor);
    const line = quote.lines[0];
    assert.equal(line.quantity, 2 * Number(step));
    compareSom(await doubledItem.locator('.partner-basket-price strong').textContent(), line.unit_price_minor * line.quantity);
    await doubledItem.getByRole('button', { name: 'Уменьшить количество: ' + name }).click();
    await summary.waitFor({ state: 'hidden' });
    await savedItem.waitFor();
    assert.equal(await savedItem.locator('.partner-basket-price').count(), 0);
    assert.equal(await confirm.isDisabled(), true);
    await calculate.click();
    await summary.getByText('К оплате', { exact: true }).waitFor();
    const status = page.locator('#status');
    const site = await page.locator('#partner-cart').getAttribute('data-site');
    const checkoutPage = page.url();
    const endpoint = '**/api/v1/orders';
    const requests = [];
    let committedOrder;
    const responseCodes = [];
    await page.route(endpoint, async (route) => {
      const request = route.request();
      if (request.method() !== 'POST') return route.continue();
      requests.push({ key: request.headers()['idempotency-key'], body: request.postDataJSON() });
      if (requests.length === 1) return route.abort('failed');
      const response = await route.fetch();
      responseCodes.push(response.status());
      if (requests.length === 2) {
        committedOrder = response.ok() ? await response.json() : null;
        return route.abort('failed');
      }
      return route.fulfill({ response });
    });
    await confirm.press('Enter');
    const retry = page.getByRole('button', { name: 'Повторить подтверждение заказа', exact: true });
    for (const attempt of [1, 2]) {
      await page.waitForFunction(() => document.getElementById('status').textContent.includes('Проверьте подключение к сети.'));
      assert.equal(requests.length, attempt);
      page.once('dialog', (dialog) => dialog.accept());
      await page.reload();
      await retry.waitFor({ timeout: 5000 });
      assert.equal(requests.length, attempt, 'Reload must wait for the buyer to confirm again');
      assert.equal(page.url(), checkoutPage);
      assert.equal(await page.locator('#partner-cart').getAttribute('data-site'), site);
      assert.equal(await page.getByLabel('Телефон для доставки').inputValue(), '+996555010312');
      assert.equal(await page.getByLabel('Адрес доставки').inputValue(), 'Бишкек, тестовая торговая точка');
      await savedItem.waitFor();
      await retry.press('Enter');
    }
    await status.filter({ hasText: /Заказ принят/ }).waitFor();
    const id = (await status.textContent()).match(/([0-9a-f-]{36})/)[1];
    assert.equal(committedOrder?.site_id, site);
    assert.equal(committedOrder?.id, id);
    assert.equal(requests.length, 3);
    assert.deepEqual(responseCodes, [201, 200], 'Create once and replay the accepted order');
    assert.ok(requests[0].key);
    assert.deepEqual(requests.slice(1), [requests[0], requests[0]]);
    await page.unroute(endpoint);
    await page.locator('#basket').getByText('Корзина пуста.', { exact: true }).waitFor();
    const orderLink = status.getByRole('link', { name: 'Открыть заказ', exact: true });
    await orderLink.waitFor({ timeout: 5000 });
    assert.equal(await orderLink.getAttribute('href'), `/business/account/orders/${id}/`);
    assert.equal(await orderLink.evaluate((link) => link === document.activeElement), true);
    await page.keyboard.press('Enter');
    await page.waitForURL(`**/business/account/orders/${id}/`);
    await page.getByLabel('Причина отмены').fill('Учебный запрос');
    await page.getByRole('button', { name: 'Запросить отмену' }).click();
    await page.getByText('Запрос на отмену · На рассмотрении').waitFor();
    const repeatPath = await page.getByRole('link', { name: 'Повторить заказ' }).getAttribute('href');
    await page.getByRole('link', { name: 'Вернуться в кабинет' }).click();
    await page.setViewportSize({ width: 320, height: 820 });
    const notices = page.locator('#partner-notifications');
    const forOrder = notices.getByRole('listitem').filter({
      has: page.locator(`a[href="/business/account/orders/${id}/"]`),
    });
    const acceptedNotice = forOrder.filter({ hasText: 'Заказ принят' });
    await acceptedNotice.getByRole('button', { name: 'Отметить прочитанным: Заказ принят' }).press('Enter');
    await acceptedNotice.getByText('Прочитано', { exact: true }).waitFor();
    assert.equal(await acceptedNotice.evaluate(row => row === document.activeElement), true);

    await page.setViewportSize({ width: 1440, height: 900 });
    await notices.getByRole('link', { name: 'Непрочитанные' }).press('Enter');
    const cancellationNotice = forOrder.filter({ hasText: 'Запрос на отмену зарегистрирован' });
    await cancellationNotice.getByRole('button', { name: /Отметить прочитанным/ }).press('Enter');
    await cancellationNotice.waitFor({ state: 'hidden' });
    assert.equal(new URL(page.url()).searchParams.get('notification_status'), 'unread');
    assert.equal(await notices.evaluate(section => section === document.activeElement), true);
    await page.getByRole('button', { name: 'В корзину' }).first().click();
    await savedItem.waitFor();
    await page.getByRole('button', { name: 'В корзину' }).first().click();
    const existingItem = page.locator('#basket li').filter({ hasText: name + ' × ' + (2 * Number(step)) });
    await existingItem.waitFor();
    await page.goto(new URL(repeatPath, base).href);
    await existingItem.waitFor();
    const repeatEndpoint = '**/api/v1/orders/' + id + '/repeat';
    const preview = page.getByRole('dialog', { name: 'Позиции повторного заказа' });
    const replace = preview.getByRole('button', { name: 'Заменить корзину этим заказом' });
    await page.route(repeatEndpoint, async (route) => {
      const response = await route.fetch();
      assert.ok(response.ok());
      const draft = await response.json();
      assert.ok(draft.items.length > 0);
      draft.items = draft.items.map((item) => ({
        ...item, available: 0, changes: ['insufficient_stock'],
      }));
      await route.fulfill({ response, json: draft });
    });
    const cartWrites = [];
    const trackCartWrite = (request) => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === '/api/v1/cart') {
        cartWrites.push(request);
      }
    };
    page.on('request', trackCartWrite);
    await page.locator('#confirm-order-repeat').click();
    await preview.waitFor({ timeout: 5000 });
    await preview.getByText('В исходном заказе нет доступных позиций.').waitFor();
    await preview.getByText(/доступно меньше товара/).waitFor();
    assert.equal(await replace.isDisabled(), true);
    await page.keyboard.press('Escape');
    await preview.waitFor({ state: 'hidden' });
    assert.equal(cartWrites.length, 0);
    await existingItem.waitFor();
    await page.waitForFunction(() => document.activeElement === document.getElementById('confirm-order-repeat'),
      undefined, { timeout: 3000 });

    await page.unroute(repeatEndpoint);
    await page.route(repeatEndpoint, async (route) => {
      const response = await route.fetch();
      assert.ok(response.ok());
      const draft = await response.json();
      const [item] = draft.items;
      draft.items = [
        { ...item, previous_unit_price_minor: 10000, unit_price_minor: 20000, changes: ['price_changed'] },
        { ...item, sku: 'TEST-UNAVAILABLE', name: 'Недоступная позиция', available: 0, changes: ['insufficient_stock'] },
      ];
      await route.fulfill({ response, json: draft });
    });
    await page.locator('#confirm-order-repeat').click();
    await preview.getByText(/100,00 сом → 200,00 сом/).waitFor();
    await preview.getByText(/Недоступная позиция/).waitFor();
    await preview.getByRole('button', { name: 'Отмена' }).click();
    await preview.waitFor({ state: 'hidden' });
    await page.reload();
    await existingItem.waitFor();
    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator(`#partner-orders [data-repeat="${id}"]`).click();
    await preview.waitFor();
    assert.ok(await preview.evaluate((dialog) => dialog.getBoundingClientRect().width < innerWidth));
    await replace.click();
    await preview.waitFor({ state: 'hidden' });
    assert.equal(cartWrites.length, 0);
    page.off('request', trackCartWrite);
    await status.filter({ hasText: /Корзина обновлена/ }).waitFor();
    await savedItem.waitFor();
    assert.equal(await existingItem.count(), 0);
    assert.equal(await page.locator('#basket li').count(), 1);
    await page.reload();
    await savedItem.waitFor();
    assert.deepEqual(errors, []);
    console.log('PASS: B2B session, wholesale quote, checkout recovery after reload and cancellation request');
  } finally {
    await browser.close();
  }
}

run().catch((error) => { console.error(error); process.exitCode = 1; });
