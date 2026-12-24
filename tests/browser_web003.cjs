const assert = require('node:assert/strict');
const { randomInt } = require('node:crypto');
const { launchBrowser, newPage } = require('./browser_options.cjs');

const base = process.env.BARKAD_TEST_URL || 'http://127.0.0.1:8000';
const password = process.env.BARKAD_DEMO_PASSWORD;
const profiles = [
  ['phone 320 × 720', { viewport: { width: 320, height: 720 }, isMobile: true, hasTouch: true }],
  ['desktop 1440 × 900', { viewport: { width: 1440, height: 900 } }],
];

if (process.env.BARKAD_BROWSER_GOPAY === '1') {
  profiles.push(['phone 320 × 720, GoPay', profiles[0][1], true]);
}

async function fits(page) {
  const [pageWidth, viewportWidth] = await page.evaluate(() => [
    document.documentElement.scrollWidth, document.documentElement.clientWidth,
  ]);
  assert.ok(pageWidth <= viewportWidth, `Page is ${pageWidth}px wide inside ${viewportWidth}px`);
}

async function fieldError(field, message, { focused = true } = {}) {
  await field.page().waitForFunction(({ id, message, focused }) => {
    const input = document.getElementById(id);
    return input?.getAttribute('aria-invalid') === 'true'
      && (!focused || document.activeElement === input)
      && input.getAttribute('aria-describedby')?.split(/\s+/).some((ref) => {
        const explanation = document.getElementById(ref);
        return explanation && !explanation.hidden && explanation.textContent.includes(message);
      });
  }, { id: await field.getAttribute('id'), message, focused });
}

async function warnsBeforeLeaving(page) {
  return page.evaluate(() => !dispatchEvent(new Event('beforeunload', { cancelable: true })));
}

async function storefront(page, options, gopay) {
  const mobile = options.isMobile;
  await page.goto(base);
  await fits(page);
  await page.keyboard.press('Tab');
  const skipLink = page.getByRole('link', { name: 'Перейти к содержанию' });
  assert.equal(await skipLink.evaluate((link) => link === document.activeElement), true,
    'The first Tab must focus the skip link');
  assert.equal(await skipLink.evaluate((link) => {
    const bounds = link.getBoundingClientRect();
    return bounds.top >= 0 && bounds.bottom <= innerHeight;
  }), true, 'The focused skip link must be visible in the viewport');
  await page.keyboard.press('Enter');
  assert.equal(await page.locator(':focus').getAttribute('id'), 'storefront');

  const menu = page.getByRole('button', { name: 'Меню', exact: true });
  const business = page.locator('#site-menu').getByRole('link', {
    name: 'Для бизнеса', exact: true, includeHidden: true,
  });
  if (mobile) {
    assert.equal(await menu.getAttribute('aria-expanded'), 'false');
    assert.equal(await business.isVisible(), false);
    await menu.focus();
    await page.keyboard.press('Enter');
    await business.waitFor();
    await business.focus();
    await page.keyboard.press('Escape');
    assert.equal(await menu.getAttribute('aria-expanded'), 'false');
    assert.equal(await page.locator(':focus').getAttribute('id'), await menu.getAttribute('id'));
  } else {
    assert.equal(await menu.isVisible(), false);
    await business.waitFor();
  }

  const add = page.locator('.product-add:not(:disabled)').first();
  const productName = await add.getAttribute('data-name');
  await page.getByRole('button', { name: `В корзину: ${productName}`, exact: true }).first().waitFor();
  await add.click();
  await add.click();
  if (mobile) {
    await page.locator('#cart-shortcut').click();
    assert.equal(await page.locator(':focus').getAttribute('id'), 'basket-title');
  }
  const decrease = page.getByRole('button', { name: /^Уменьшить количество/ }).first();
  await decrease.focus();
  await page.keyboard.press('Enter');
  assert.equal(await decrease.evaluate((button) => button === document.activeElement), true);

  const phone = page.getByLabel('Телефон', { exact: true });
  await phone.fill('123');
  await phone.press('Enter');
  await fieldError(phone, 'Проверьте номер телефона');
  await phone.fill('+996555' + String(randomInt(0, 1_000_000)).padStart(6, '0'));
  await phone.press('Enter');
  const status = page.locator('#status');
  await status.filter({ hasText: /Тестовый код:/ }).waitFor();
  const actualCode = (await status.textContent()).match(/\d{6}/)[0];
  const code = page.getByLabel('Код подтверждения');
  await code.fill(actualCode === '000000' ? '000001' : '000000');
  await code.press('Enter');
  await fieldError(code, 'Неверный код.');
  await code.fill(actualCode);
  await code.press('Enter');
  await status.filter({ hasText: 'Телефон подтверждён.' }).waitFor();

  const address = page.getByLabel('Адрес доставки');
  const typedAddress = 'Бишкек, Чүй 10, учебное оформление';
  await page.waitForFunction(() => document.activeElement === document.getElementById('address'),
    undefined, { timeout: 3000 });
  await address.fill(typedAddress);
  await page.getByText('Черновик адреса сохранён в этой вкладке.').waitFor();
  assert.equal(await warnsBeforeLeaving(page), false);
  const deliveryStatus = page.locator('#windows-status');
  assert.equal(await deliveryStatus.getAttribute('role'), 'status');
  assert.equal(await deliveryStatus.getAttribute('hidden'), null);
  assert.match(await address.getAttribute('aria-describedby'), /\bwindows-status\b/);
  const windowsRoute = '**/api/v1/delivery/windows*';
  await page.route(windowsRoute, (route) => route.abort());
  await page.reload();
  assert.equal(await address.inputValue(), typedAddress);
  assert.equal(await address.isEditable(), true);
  await fits(page);

  const retry = page.getByRole('button', { name: 'Повторить загрузку интервалов' });
  await retry.waitFor();
  assert.match(await deliveryStatus.textContent(), /Не удалось загрузить интервалы доставки/);
  assert.equal(await retry.getAttribute('aria-describedby'), 'windows-status');
  const failedRetry = page.waitForEvent('requestfailed',
    { predicate: (request) => request.url().includes('/delivery/windows') });
  await retry.press('Enter');
  await failedRetry;
  await page.waitForFunction(() => !document.getElementById('retry-windows').hasAttribute('aria-disabled'));
  assert.equal(await retry.evaluate((button) => button === document.activeElement), true);
  assert.equal(await address.inputValue(), typedAddress);

  await page.unroute(windowsRoute);
  await retry.press('Enter');
  await retry.waitFor({ state: 'hidden' });
  assert.equal(await deliveryStatus.getAttribute('hidden'), null);
  assert.equal(await deliveryStatus.textContent(), '');
  assert.equal(await address.evaluate((input) => input === document.activeElement), true);
  assert.equal(await address.inputValue(), typedAddress);

  const promo = page.getByLabel('Промокод');
  await promo.fill('WEB003_INVALID');
  assert.equal(await warnsBeforeLeaving(page), true);
  await page.getByRole('button', { name: 'Рассчитать' }).click();
  await fieldError(promo, 'Промокод недоступен для этого заказа.');
  assert.equal(await address.inputValue(), typedAddress);
  await promo.fill('');
  assert.notEqual(await promo.getAttribute('aria-invalid'), 'true');
  assert.equal(await warnsBeforeLeaving(page), false);
  await page.getByRole('button', { name: 'Рассчитать' }).click();
  const summary = page.getByRole('region', { name: 'Ваш заказ' });
  await summary.getByText('К оплате', { exact: true }).waitFor();
  await address.fill('   ');
  await page.getByRole('button', { name: 'Подтвердить заказ' }).click();
  await fieldError(address, 'Введите адрес доставки.');
  await address.fill(typedAddress);
  await page.getByRole('button', { name: 'Рассчитать' }).click();
  await summary.getByText('К оплате', { exact: true }).waitFor();
  const paymentMethod = page.getByLabel('Способ оплаты');
  const gopayLabel = 'GoPay · тестовая оплата';
  if (gopay) await paymentMethod.selectOption({ label: gopayLabel });
  const ordersEndpoint = '**/api/v1/orders';
  const confirm = page.getByRole('button', { name: 'Подтвердить заказ' });
  const retryOrder = page.getByRole('button', { name: 'Повторить подтверждение заказа', exact: true });
  const expiredAttempts = [];
  if (!mobile) {
    await page.route(ordersEndpoint, async (route) => {
      const request = route.request();
      if (request.method() !== 'POST') return route.continue();
      expiredAttempts.push(request.headers()['idempotency-key']);
      if (expiredAttempts.length === 1) return route.abort('failed');
      return route.fulfill({ status: 409, json: { code: 'quote_expired', message: 'Пересчитайте корзину.' } });
    });
    await confirm.press('Enter');
    await retryOrder.waitFor();
    await retryOrder.press('Enter');
    await status.getByText('Пересчитайте корзину.', { exact: true }).waitFor();
    assert.ok(expiredAttempts[0]);
    assert.deepEqual(expiredAttempts, [expiredAttempts[0], expiredAttempts[0]]);
    assert.equal(await address.inputValue(), typedAddress);
    assert.equal(await address.getAttribute('readonly'), null);
    assert.equal(await confirm.isDisabled(), true);
    await page.unroute(ordersEndpoint);
    const calculate = page.getByRole('button', { name: 'Рассчитать', exact: true });
    assert.equal(await calculate.evaluate((button) => button === document.activeElement), true);
    await page.keyboard.press('Enter');
    await summary.getByText('К оплате', { exact: true }).waitFor();
  }
  const submissions = [];
  let committedOrder;
  await page.route(ordersEndpoint, async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    submissions.push({
      key: route.request().headers()['idempotency-key'],
      body: route.request().postDataJSON(),
    });
    if (submissions.length > 1) return route.continue();
    const response = await route.fetch();
    committedOrder = response.ok() ? await response.json() : null;
    await route.abort('failed');
  });
  await confirm.press('Enter');
  await status.filter({ hasText: 'Проверьте подключение к сети.' }).waitFor();
  assert.ok(committedOrder?.id, 'The server must have created the order before the response was lost');
  assert.equal(await address.inputValue(), typedAddress);
  assert.equal(await address.getAttribute('readonly'), '');
  await retryOrder.waitFor();
  assert.equal(await retryOrder.evaluate((button) => button === document.activeElement), true);
  assert.match(await retryOrder.getAttribute('aria-describedby'), /\bstatus\b/);
  assert.match(await status.textContent(), /Повторите подтверждение/);
  if (mobile) {
    page.once('dialog', (dialog) => dialog.accept());
    await page.reload();
    await retryOrder.waitFor();
    assert.equal(submissions.length, 1, 'Reload must not submit without confirmation');
    assert.equal(await address.inputValue(), typedAddress);
    assert.equal(await address.getAttribute('readonly'), '');
    assert.match(await status.textContent(), /Повторите подтверждение/);
    if (gopay) {
      assert.equal(await paymentMethod.inputValue(), 'gopay');
      assert.equal(await paymentMethod.isDisabled(), true);
      assert.equal(await paymentMethod.locator('option:checked').textContent(), gopayLabel);
    }
  }
  await retryOrder.press('Enter');
  const accepted = status.filter({ hasText: 'Заказ принят' });
  await accepted.waitFor();
  const [orderId] = (await accepted.textContent()).match(/[0-9a-f-]{36}/);
  assert.equal(orderId, committedOrder.id);
  assert.equal(submissions.length, 2);
  assert.ok(submissions[0].key);
  if (!mobile) assert.notEqual(submissions[0].key, expiredAttempts[0]);
  assert.deepEqual(submissions[1], submissions[0]);
  await confirm.waitFor();
  assert.equal(await confirm.getAttribute('aria-describedby'), null);
  await page.unroute(ordersEndpoint);
  const linkName = gopay ? 'Открыть заказ и статус оплаты' : 'Открыть заказ';
  const orderLink = accepted.getByRole('link', { name: linkName, exact: true });
  await orderLink.waitFor();
  assert.equal(await orderLink.getAttribute('href'), `/account/orders/${orderId}/`);
  assert.equal(await orderLink.evaluate((link) => link === document.activeElement), true);
  if (gopay) {
    assert.equal(submissions[0].body.payment_method, 'gopay');
    assert.equal(committedOrder.payment_status, 'unpaid');
    await page.keyboard.press('Enter');
    await page.waitForURL(`**/account/orders/${orderId}/`);
    await page.getByRole('heading', { name: gopayLabel, exact: true }).waitFor();
    await page.getByText('Оплата станет доступна после подтверждения обмена по заказу.', { exact: true }).waitFor();
    await page.goto(base);
  } else {
    await page.reload();
  }
  assert.equal(await address.inputValue(), '');
  await fits(page);
}

async function businessEntry(page, options) {
  await page.goto(base);
  if (options.isMobile) await page.getByRole('button', { name: 'Меню', exact: true }).click();
  await page.locator('#site-menu').getByRole('link', { name: 'Для бизнеса', exact: true }).click();
  await page.getByRole('link', { name: 'Войти в кабинет партнёра' }).click();
  await fits(page);
  const username = page.getByLabel('Логин');
  const secret = page.getByLabel('Пароль');
  const enlargedText = await page.addStyleTag({ content: 'html { font-size: 200% !important; }' });
  for (const width of [320, 800]) {
    await page.setViewportSize({ width, height: options.viewport.height });
    await fits(page);
    await secret.press('Tab');
    const toggle = page.getByRole('button', { name: 'Показать пароль', exact: true });
    assert.equal(await toggle.evaluate((button) => button === document.activeElement), true);
    assert.ok((await toggle.boundingBox()).width >= 24);
  }
  await enlargedText.evaluate((style) => style.remove());
  await page.setViewportSize(options.viewport);
  await username.fill('demo-partner');
  await secret.fill('invalid demo password');
  const show = page.getByRole('button', { name: 'Показать пароль', exact: true });
  await show.press('Enter');
  assert.equal(await secret.getAttribute('type'), 'text');
  assert.equal(await secret.inputValue(), 'invalid demo password');
  await page.getByRole('button', { name: 'Скрыть пароль', exact: true }).press('Space');
  assert.equal(await secret.getAttribute('type'), 'password');
  assert.equal(await secret.inputValue(), 'invalid demo password');
  await secret.press('Enter');
  await fieldError(username, 'Проверьте логин и пароль.');
  await fieldError(secret, 'Проверьте логин и пароль.', { focused: false });
  assert.equal(await username.inputValue(), 'demo-partner');
  assert.equal(await secret.inputValue(), '');
  await fits(page);
  await secret.fill(password);
  await secret.press('Enter');
  await page.waitForURL('**/business/account/overview/');
  await page.getByRole('heading', { name: 'Обзор закупок' }).waitFor();
  await fits(page);
  const windowsRoute = '**/api/v1/delivery/windows*';
  await page.route(windowsRoute, (route) => route.abort());
  await page.getByRole('navigation', { name: 'Разделы кабинета' }).getByRole('link', { name: 'Оптовый каталог' }).click();
  await page.getByRole('heading', { name: 'Оптовый каталог' }).waitFor();
  const status = page.getByRole('status').filter({ hasText: 'Не удалось загрузить интервалы доставки' });
  await status.waitFor();
  const address = page.getByLabel('Адрес доставки');
  assert.match(await address.getAttribute('aria-describedby'), /\bwindows-status\b/);
  const retry = page.getByRole('button', { name: 'Повторить загрузку интервалов' });
  assert.equal(await retry.getAttribute('aria-describedby'), 'windows-status');
  await fits(page);
  await page.unroute(windowsRoute);
  await retry.press('Enter');
  await retry.waitFor({ state: 'hidden' });
  assert.equal(await page.locator('#windows-status').textContent(), '');
  assert.equal(await address.evaluate((input) => input === document.activeElement), true);
}

async function run() {
  if (!password) throw new Error('Set BARKAD_DEMO_PASSWORD to the seeded local demo password.');
  const browser = await launchBrowser();
  const failures = [];
  try {
    for (const [name, options, gopay] of profiles) {
      const journeys = [['checkout', storefront]];
      if (!gopay) journeys.push(['B2B sign-in', businessEntry]);
      for (const [journey, test] of journeys) {
        const page = await newPage(browser, options);
        page.setDefaultTimeout(5000);
        const errors = [];
        page.on('pageerror', (error) => errors.push(error.message));
        try {
          await test(page, options, gopay);
          assert.deepEqual(errors, []);
          console.log(`PASS: ${name}, ${journey}`);
        } catch (error) {
          failures.push(`${name}, ${journey}: ${error.stack || error}`);
        } finally {
          await page.close();
        }
      }
    }
  } finally {
    await browser.close();
  }
  assert.equal(failures.length, 0, failures.join('\n'));
}

run().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
