const assert = require('node:assert/strict');
const { randomInt } = require('node:crypto');
const { launchBrowser, newPage } = require('./browser_options.cjs');

async function signIn(page, phone, labels) {
  await page.getByLabel(labels.phone, { exact: true }).fill(phone);
  await page.getByRole('button', { name: labels.request }).click();
  const status = page.locator('#status');
  await status.filter({ hasText: labels.demo }).waitFor();
  await page.getByLabel(labels.code).fill((await status.textContent()).match(/\d{6}/)[0]);
  await page.getByRole('button', { name: labels.login, exact: true }).click();
  await status.filter({ hasText: 'Телефон номери ырасталды.' }).waitFor();
}

async function run() {
  const browser = await launchBrowser();
  try {
    const base = process.env.BARKAD_TEST_URL || 'http://127.0.0.1:8000';
    const phone = '+996555' + String(randomInt(0, 1_000_000)).padStart(6, '0');
    const page = await newPage(browser, { viewport: { width: 320, height: 800 }, isMobile: true, hasTouch: true });
    page.setDefaultTimeout(4000);
    await page.goto(base);
    await page.getByRole('link', { name: 'Кыргызча' }).click();
    assert.equal(await page.locator('html').getAttribute('lang'), 'ky');
    await page.getByLabel('Товарды издөө').waitFor();
    assert.equal(await page.locator('.retail-account-compact').innerText(), 'Кабинети');
    const card = page.locator('.product').filter({ has: page.locator('.product-add:not(:disabled)') }).first();
    const productName = await card.locator('h3 a').innerText();
    const add = card.getByRole('button', { name: `Себетке кошуу: ${productName}`, exact: true });
    await add.waitFor();
    await card.locator('h3 a').click();
    await page.getByRole('link', { name: 'Каталогдон көрүү' }).click();
    await page.evaluate(() => localStorage.setItem('barkad.cart.v1:guest', JSON.stringify([
      { sku: 'qa-missing-price', name: 'QA missing price', quantity: 1, step: 1 },
    ])));
    await page.reload();
    await page.locator('#basket').getByText('Баа эсептөөдө такталат.').waitFor();
    const subtotal = page.locator('#basket-subtotal');
    await subtotal.getByText('Сумма буйрутманы эсептөөдө такталат.').waitFor();
    await page.getByRole('button', { name: /QA missing price/ }).first().click();
    await subtotal.waitFor({ state: 'hidden' });
    await add.click();
    await subtotal.getByText('Товарлардын болжолдуу суммасы', { exact: true }).waitFor();
    await page.locator('#basket .basket-unit-price').getByText('Бир даанасынын баасы').waitFor();
    await signIn(page, phone, {
      phone: 'Телефон', request: 'Код суроо', demo: 'Сыноо коду:',
      code: 'Ырастоо коду', login: 'Кирүү',
    });
    assert.equal(await page.locator('html').getAttribute('lang'), 'ky');
    const address = page.getByLabel('Жеткирүү дареги');
    const calculate = page.getByRole('button', { name: 'Эсептөө', exact: true });
    const confirm = page.getByRole('button', { name: 'Буйрутманы ырастоо' });
    await address.fill('Бишкек, Чүй 10');
    await calculate.click();
    const status = page.locator('#status');
    const summary = page.getByRole('region', { name: 'Буйрутмаңыз' });
    await summary.getByText('Төлөнө турган сумма', { exact: true }).waitFor();

    const cartUrl = base + '/api/v1/cart?language=ky';
    const orderUrl = '**/api/v1/orders';
    const csrf = (await page.context().cookies()).find(cookie => cookie.name === 'csrftoken').value;
    const changeCart = async () => {
      const cart = await (await page.request.get(cartUrl)).json();
      const changed = await page.request.post(cartUrl, {
        data: { action: 'adjust', sku: cart.lines[0].sku, version: cart.version, delta: 1 },
        headers: { 'X-CSRFToken': csrf },
      });
      assert.equal(changed.status(), 200);
    };

    await confirm.focus();
    await changeCart();
    await page.evaluate(() => dispatchEvent(new Event('focus')));
    await status.getByText('Себет жаңырды. Буйрутманы кайра эсептеңиз.', { exact: true }).waitFor();
    await page.locator('#basket li').filter({ hasText: '× 2' }).waitFor();
    await summary.waitFor({ state: 'hidden' });
    assert.equal(await calculate.evaluate((button) => button === document.activeElement), true);
    await page.keyboard.press('Enter');
    await summary.getByText('Төлөнө турган сумма', { exact: true }).waitFor();

    await page.route(orderUrl, async (route) => {
      await changeCart();
      await route.continue();
    }, { times: 1 });
    await confirm.press('Enter');
    await status.getByText('Себет өзгөрдү. Товарларды текшерип, буйрутманы кайра эсептеңиз.', { exact: true }).waitFor();
    await page.locator('#basket li').filter({ hasText: '× 3' }).waitFor();
    assert.equal(await address.inputValue(), 'Бишкек, Чүй 10');
    assert.equal(await calculate.evaluate((button) => button === document.activeElement), true);
    await page.keyboard.press('Enter');
    await summary.getByText('Төлөнө турган сумма', { exact: true }).waitFor();
    await confirm.press('Enter');
    await status.filter({ hasText: 'Буйрутма кабыл алынды' }).waitFor();
    const order = (await status.textContent()).match(/[0-9a-f-]{36}/)[0];
    await status.getByRole('link', { name: 'Буйрутманы көрүү', exact: true }).waitFor();

    await page.goto(base);
    assert.equal(await page.locator('html').getAttribute('lang'), 'ky');
    await page.locator('#basket').getByText('Себет бош.').waitFor();
    await page.getByRole('button', { name: 'Русский' }).click();
    await page.locator('html[lang=ru]').waitFor({ state: 'attached' });
    await page.getByRole('button', { name: 'Кыргызча' }).click();
    await page.locator('html[lang=ky]').waitFor({ state: 'attached' });
    await page.getByRole('link', { name: 'Сатып алуучунун кабинети' }).click();
    await page.getByRole('heading', { name: 'Буйрутмаларым' }).waitFor();
    const accountNav = page.getByRole('navigation', { name: 'Кабинеттин бөлүмдөрү' });
    await page.setViewportSize({ width: 320, height: 800 });
    await accountNav.getByRole('link', { name: 'Сакталган даректер' }).press('Enter');
    assert.equal(new URL(page.url()).hash, '#addresses');
    assert.equal(await page.locator('#addresses').evaluate(section => section === document.activeElement), true);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth === innerWidth), true);
    const notice = page.locator('#notifications li').filter({
      has: page.locator(`a[href="/account/orders/${order}/"]`),
    });
    await notice.getByRole('button', { name: 'Окулду деп белгилөө' }).press('Enter');
    await notice.getByText('Окулду', { exact: true }).waitFor();
    assert.equal(await notice.evaluate(row => row === document.activeElement), true);
    assert.equal(new URL(page.url()).hash, '#' + await notice.getAttribute('id'));
    await page.setViewportSize({ width: 1440, height: 900 });
    await accountNav.getByRole('link', { name: 'Буйрутмаларым' }).click();
    const navBox = await accountNav.boundingBox();
    const ordersBox = await page.locator('#orders').boundingBox();
    assert.ok(navBox.x + navBox.width < ordersBox.x);
    await page.getByRole('link', { name: order, exact: true }).press('Enter');
    await page.getByRole('heading', { name: 'Буйрутма', exact: true }).waitFor();
    await page.locator('#order-stage').getByText('Буйрутма кабыл алынды').waitFor();
    const tracking = page.locator('#order-stage').locator('..');
    const history = tracking.getByRole('list');
    await history.getByRole('listitem').filter({ hasText: 'Буйрутма кабыл алынды' })
      .and(history.locator('[aria-current="step"]')).waitFor();
    assert.equal(await history.locator('[aria-current]').count(), 1);
    console.log('PASS: Kyrgyz storefront, purchase, account language switching and order history');
  } finally {
    await browser.close();
  }
}

run().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
