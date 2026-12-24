import { request as apiRequest, som } from './api.js';
import { accountCart, guestCart, maxCartLines, maxCartQuantity, readCart, writeCart } from './cart-storage.js';
import { clearFieldError, fieldError, trackOrderDraft } from './checkout-form.js';

const basket = document.querySelector('#basket');
const phoneForm = document.querySelector('#phone-form');
const phone = document.querySelector('#phone');
const codeForm = document.querySelector('#code-form');
const code = document.querySelector('#code');
const codePhone = document.querySelector('#sign-in-code-phone strong');
const changePhone = document.querySelector('#change-sign-in-phone');
const orderForm = document.querySelector('#order-form');
const status = document.querySelector('#status');
const orderSummary = document.querySelector('#order-summary');
const orderTotals = document.querySelector('#order-totals');
const totalAnnouncement = document.querySelector('#total-announcement');
const confirm = document.querySelector('#confirm');
const calculate = document.querySelector('#get-quote');
const address = document.querySelector('#address');
const storefront = document.querySelector('#storefront');
const language = storefront ? document.documentElement.lang : 'ru';
const localized = document.querySelector('#retail-messages');
const messages = localized ? JSON.parse(localized.textContent) : {};
const t = (message) => Object.hasOwn(messages, message) ? messages[message] : message;
const request = (path, options) => apiRequest(path, { ...options, language });
const partnerCart = document.querySelector('#partner-cart');
const site = partnerCart?.dataset.site;
const cartAccount = (partnerCart || storefront)?.dataset.cartAccount;
const partnerPhone = document.querySelector('#partner-phone');
const changesList = document.querySelector('#repeat-items');
const promoCode = document.querySelector('#promo-code');
const bonusField = document.querySelector('#bonus-field');
const bonusInput = document.querySelector('#bonus-amount');
const windowPicker = document.querySelector('#delivery-window');
const paymentMethod = document.querySelector('#payment-method');
const retryWindows = document.querySelector('#retry-windows');
const windowsStatus = document.querySelector('#windows-status');
const basketSummary = document.querySelector('#basket-summary');
const basketSubtotal = document.querySelector('#basket-subtotal');
const basketSubtotalValue = document.querySelector('#basket-subtotal-value');
const basketTitle = document.querySelector('#basket-title');
const shortcut = document.querySelector('#cart-shortcut');
const cartCount = document.querySelector('#cart-count');
const headerCartCount = document.querySelector('#header-cart-count');
let challenge;
const buyerPhone = storefront?.dataset.buyerPhone || '';
const cartKey = cartAccount ? accountCart(cartAccount, site) : guestCart;
const orderDraft = cartAccount ? trackOrderDraft(orderForm, address, cartKey, t) : null;
let items = readCart(cartKey);
let cartRevision = 0;
let quote;
let submission = orderDraft?.restoreSubmission();
let busy = false;
let loadingWindows = false;
let paymentRefresh = 0;
const sharedOwner = storefront ? cartAccount : null;
let sharedVersion = null;
let sharedReady = false;
let basketNearby = false;
let guestPrices = new Map();
let guestPriceRequest = 0;
const quantities = (rows) => Array.from(rows, ([sku, { quantity }]) => ({ sku, quantity }));
const validPhone = (value) => /^\+996[0-9]{9}$/.test(value.replace(/[ ()-]/g, ''));
const fields = {
  phone, code, contact: partnerPhone, address, promo_code: promoCode,
  bonus_minor: bonusInput, delivery_window_id: windowPicker, payment_method: paymentMethod,
};
const fieldForProblem = {
  invalid_code: code, code_expired: code, challenge_closed: code,
  promo_unavailable: promoCode, promo_products: promoCode, promo_limit: promoCode, promo_minimum: promoCode,
  bonus_unavailable: bonusInput, insufficient_bonus: bonusInput, payment_amount: paymentMethod,
  address_outside_zone: address, delivery_zone_required: windowPicker, delivery_unavailable: windowPicker,
  delivery_full: windowPicker, delivery_minimum: windowPicker,
};

function showError(message, field) {
  status.textContent = fieldError(field, message) ? '' : message;
}

function applyShared(snapshot) {
  if (sharedVersion === snapshot.version) {
    updateSharedBasketDetails(snapshot.lines);
    return;
  }
  const needsQuote = Boolean(quote);
  const focusCalculate = needsQuote && document.activeElement === confirm;
  sharedVersion = snapshot.version;
  replaceBasket(new Map(snapshot.lines.map(({ sku, ...row }) => [sku, { ...row, step: 1 }])));
  if (needsQuote) status.textContent = t('Корзина обновилась. Рассчитайте заказ снова.');
  if (focusCalculate) calculate.focus();
}

function updateSharedBasketDetails(lines) {
  let changed = false;
  for (const { sku, name, unit_price_minor: price } of lines) {
    const item = items.get(sku);
    if (item && (item.name !== name || item.unit_price_minor !== price)) {
      item.name = name;
      item.unit_price_minor = price;
      changed = true;
    }
  }
  if (changed) renderBasket();
}

async function refreshGuestPrices() {
  if (!storefront || sharedOwner) return;
  const revision = ++guestPriceRequest;
  if (!items.size) {
    guestPrices.clear();
    return;
  }
  const params = new URLSearchParams({ limit: String(maxCartLines) });
  for (const sku of items.keys()) params.append('sku', sku);
  let catalog = [];
  try {
    ({ items: catalog } = await request('/catalog/products?' + params));
  } catch {
    // Keep saved names and quantities when current prices cannot be retrieved.
  }
  if (revision !== guestPriceRequest) return;
  guestPrices = new Map(catalog.map(({ sku, unit_price_minor }) => [sku, unit_price_minor]));
  let renamed = false;
  for (const { sku, name } of catalog) {
    const item = items.get(sku);
    if (item && item.name !== name) {
      item.name = name;
      renamed = true;
    }
  }
  if (renamed) renderBasket();
  else renderRetailPrices();
}

async function changeShared(change) {
  try {
    applyShared(await request('/cart', { cartAccount: sharedOwner, data: { ...change, version: sharedVersion } }));
  } catch (error) {
    if (error.code !== 'version_conflict') throw error;
    applyShared(await request('/cart', { cartAccount: sharedOwner }));
    if (change.action === 'import') return;
    if (!['adjust', 'add_product', 'merge'].includes(change.action)) throw error;
    applyShared(await request('/cart', { cartAccount: sharedOwner, data: { ...change, version: sharedVersion } }));
  }
}

async function refreshShared() {
  applyShared(await request('/cart', { cartAccount: sharedOwner }));
  if (sharedReady) return;
  const previous = accountCart(sharedOwner);
  const local = readCart(previous);
  if (sharedVersion === 0 && local.size) {
    await changeShared({ action: 'import', lines: quantities(local) });
  }
  if (local.size) writeCart(previous, new Map());
  const guest = readCart(guestCart);
  if (guest.size) {
    try {
      await changeShared({ action: 'merge', lines: quantities(guest) });
      writeCart(guestCart, new Map());
    } catch (error) {
      if (error.code === 'cart_limit') sharedReady = true;
      throw error;
    }
  }
  sharedReady = true;
}

async function ensureShared() {
  if (!sharedReady || sharedVersion === null) await refreshShared();
}

function pollShared() {
  if (sharedOwner && !document.hidden && !submission) act(refreshShared);
}

function replaceBasket(draft) {
  items = draft;
  cartRevision++;
  clearQuote();
  renderBasket();
  refreshGuestPrices();
}

function saveBasket() {
  writeCart(cartKey, items);
  replaceBasket(items);
}

function clearQuote() {
  if (partnerCart && quote) {
    basket.querySelectorAll('.partner-basket-price').forEach((price) => price.remove());
  }
  quote = undefined;
  confirm.disabled = !submission;
  if (orderSummary) {
    orderSummary.hidden = true;
    totalAnnouncement.textContent = '';
  }
}

async function loadWindows() {
  if (loadingWindows) return;
  loadingWindows = true;
  retryWindows.setAttribute('aria-disabled', 'true');
  try {
    const query = site ? '?site_id=' + encodeURIComponent(site) : '';
    const { items: windows } = await request('/delivery/windows' + query);
    const selected = windowPicker.value;
    const format = new Intl.DateTimeFormat(language + '-KG', {
      timeZone: 'Asia/Bishkek', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
    });
    windowPicker.replaceChildren(new Option(t('Без выбора интервала'), ''));
    for (const row of windows) {
      const span = format.format(new Date(row.starts_at)) + ' – ' + format.format(new Date(row.ends_at));
      const entry = new Option(row.name + ' · ' + span + ' · ' + som(row.fee_minor), row.id);
      entry.disabled = row.remaining === 0;
      windowPicker.append(entry);
      if (!entry.disabled && row.id === selected) windowPicker.value = selected;
    }
    if (selected !== windowPicker.value) clearQuote();
    document.querySelector('#interval-field').hidden = windows.length === 0;
    windowsStatus.textContent = '';
    const restoreFocus = document.activeElement === retryWindows;
    retryWindows.hidden = true;
    if (restoreFocus) (windows.length ? windowPicker : address).focus();
  } catch {
    windowsStatus.textContent = t('Не удалось загрузить интервалы доставки. Адрес можно ввести вручную.');
    retryWindows.hidden = false;
  } finally {
    loadingWindows = false;
    retryWindows.removeAttribute('aria-disabled');
  }
}

async function loadPaymentMethods() {
  const requestVersion = ++paymentRefresh;
  const options = await request('/checkout/capabilities');
  if (requestVersion !== paymentRefresh) return;
  if (options.gopay_test_mode && options.payment_methods.includes('gopay')
      && !Array.from(paymentMethod.options).some(option => option.value === 'gopay')) {
    paymentMethod.add(new Option(t('GoPay · тестовая оплата'), 'gopay'));
  }
  if (bonusField) {
    const balance = options.bonus_balance_minor;
    bonusField.hidden = !options.bonus_spend_enabled || !(balance > 0);
    if (!bonusField.hidden) {
      document.querySelector('#bonus-balance').textContent = t('Доступно бонусов:') + ' ' + som(balance);
    } else if (bonusInput.value) {
      bonusInput.value = '';
      clearQuote();
    }
  }
}

function basketQuantityButton(sku, name, step, increase) {
  const button = document.createElement('button');
  button.type = 'button';
  button.dataset.quantitySku = sku;
  button.dataset.quantityAction = increase ? 'add' : 'remove';
  button.textContent = increase ? '+' : '−';
  const label = increase ? t('Увеличить количество:') : t('Уменьшить количество:');
  button.setAttribute('aria-label', label + ' ' + name);
  button.addEventListener('click', () => change(sku, name, increase ? step : -step, step));
  return button;
}

function renderBasket() {
  const quantity = Array.from(items.values()).reduce((total, item) => total + item.quantity, 0);
  const announcement = quantity ? t('Товаров в корзине:') + ' ' + quantity : t('Корзина пуста.');
  if (basketSummary.textContent !== announcement) basketSummary.textContent = announcement;
  updateShortcut(quantity);
  const previousButtons = [...basket.querySelectorAll('button')];
  const focused = previousButtons.indexOf(document.activeElement);
  const previousControl = previousButtons[focused]?.dataset;
  basket.replaceChildren();
  const prices = new Map((partnerCart && quote ? quote.lines : []).map((line) => [line.sku, line]));
  for (const [sku, { name, quantity, step }] of items) {
    const row = document.createElement('li');
    const description = document.createElement('span');
    description.className = 'basket-line-name';
    description.textContent = name + ' × ' + quantity;
    const controls = document.createElement('div');
    controls.className = 'basket-line-controls';
    controls.append(basketQuantityButton(sku, name, step, false));
    if (storefront || partnerCart) controls.append(basketQuantityButton(sku, name, step, true));
    row.append(description, controls);
    const price = prices.get(sku);
    if (price) {
      const details = document.createElement('div');
      details.className = 'partner-basket-price';
      const total = document.createElement('strong');
      total.textContent = som(price.unit_price_minor * price.quantity);
      details.append(som(price.unit_price_minor) + ' / ' + price.unit, total);
      row.append(details);
    } else if (storefront) {
      const details = document.createElement('div');
      details.dataset.priceSku = sku;
      details.className = 'basket-line-prices';
      row.append(details);
    }
    basket.append(row);
  }
  if (!items.size) {
    const row = document.createElement('li');
    row.textContent = t('Корзина пуста.');
    basket.append(row);
  }
  renderRetailPrices();
  if (focused >= 0) {
    const buttons = [...basket.querySelectorAll('button')];
    const next = buttons.find((button) => button.dataset.quantitySku === previousControl.quantitySku &&
      button.dataset.quantityAction === previousControl.quantityAction) ||
      buttons[Math.min(focused, buttons.length - 1)] || basketTitle;
    next.focus({ preventScroll: true });
  }
}

function renderRetailPrices() {
  if (!basketSubtotal) return;
  let subtotal = 0;
  let completeSubtotal = true;
  for (const details of basket.querySelectorAll('[data-price-sku]')) {
    const sku = details.dataset.priceSku;
    const { quantity, unit_price_minor } = items.get(sku);
    const price = sharedOwner ? unit_price_minor : guestPrices.get(sku);
    if (!Number.isInteger(price)) {
      completeSubtotal = false;
      details.textContent = t('Цена уточнится при расчёте.');
      continue;
    }
    const unit = document.createElement('span');
    unit.className = 'basket-unit-price';
    const priceValue = document.createElement('span');
    priceValue.textContent = som(price);
    unit.append(t('Цена за единицу:'), ' ', priceValue);
    const total = document.createElement('span');
    total.className = 'basket-line-total';
    const totalValue = document.createElement('strong');
    totalValue.textContent = som(price * quantity);
    total.append(t('Сумма позиции:'), ' ', totalValue);
    details.replaceChildren(unit, total);
    subtotal += price * quantity;
  }
  basketSubtotal.hidden = !items.size;
  const value = !items.size ? '' : completeSubtotal
    ? som(subtotal) : t('Сумма уточнится при расчёте заказа.');
  if (basketSubtotalValue.textContent !== value) basketSubtotalValue.textContent = value;
}

function updateShortcut(quantity) {
  if (headerCartCount) {
    headerCartCount.textContent = quantity ? String(quantity) : '';
    headerCartCount.hidden = !quantity;
  }
  if (!shortcut) return;
  cartCount.textContent = quantity ? String(quantity) : '';
  shortcut.hidden = !quantity || basketNearby;
}

function change(sku, name, delta, step, expectedPrice, feedback) {
  if (busy || submission) return;
  if (sharedOwner) {
    const modification = expectedPrice !== undefined
      ? { action: 'add_product', sku, delta, expected_unit_price_minor: Number(expectedPrice) }
      : { action: 'adjust', sku, delta };
    act(async () => {
      if (feedback) feedback.textContent = '';
      await ensureShared();
      await changeShared(modification);
      if (feedback) feedback.textContent = t('Товар добавлен в корзину.');
    }, undefined, feedback);
    return;
  }
  const quantity = (items.get(sku)?.quantity || 0) + delta;
  if (quantity > maxCartQuantity || (!items.has(sku) && items.size >= maxCartLines)) {
    status.textContent = t('Достигнут лимит корзины.');
    return;
  }
  if (quantity > 0) items.set(sku, { quantity, name, step });
  else items.delete(sku);
  saveBasket();
}

async function act(run, form, feedback) {
  if (busy) return;
  busy = true;
  try {
    await run();
  } catch (error) {
    if (error.code === 'cart_changed' && sharedOwner) await refreshShared().catch(() => {});
    if (error.code === 'cart_account_changed') {
      sharedVersion = null;
      replaceBasket(new Map());
    }
    const reportedFields = Object.keys(error.fieldErrors || {}).map((name) => fields[name]);
    const field = [fieldForProblem[error.code], ...reportedFields]
      .find((input) => input && input.form === form);
    const message = error instanceof TypeError ? t('Проверьте подключение к сети.') : t(error.message);
    if (feedback) feedback.textContent = message;
    else if (form === orderForm && submission) {
      status.textContent = message + ' ' + t('Повторите подтверждение, чтобы узнать результат предыдущего запроса.');
    } else showError(message, field);
  } finally {
    busy = false;
  }
}

for (const price of document.querySelectorAll('[data-minor]')) price.textContent = som(Number(price.dataset.minor));
for (const button of document.querySelectorAll('[data-sku]')) {
  const step = Number(button.dataset.step || 1);
  const expectedPrice = button.dataset.buyAgainPrice ?? button.dataset.recommendedPrice;
  const feedback = expectedPrice === undefined ? null : button.closest('.store-curation')?.querySelector('[role="status"]');
  button.addEventListener('click', () => change(button.dataset.sku, button.dataset.name, step, step, expectedPrice, feedback));
}
if (sharedOwner) items = new Map();
renderBasket();
refreshGuestPrices();
if (shortcut && 'IntersectionObserver' in window) {
  new IntersectionObserver(([entry]) => {
    basketNearby = entry.isIntersecting;
    updateShortcut(Number(cartCount.textContent));
  }).observe(basket.closest('aside'));
}
for (const form of [phoneForm, codeForm, orderForm].filter(Boolean)) {
  form.addEventListener('input', (event) => clearFieldError(event.target));
}
window.addEventListener('storage', (event) => {
  if (!sharedOwner && (event.key === cartKey || event.key === null) && !submission) {
    guestPrices.clear();
    replaceBasket(readCart(cartKey));
  }
});
if (storefront) {
  window.addEventListener('focus', pollShared);
  document.addEventListener('visibilitychange', pollShared);
  setInterval(pollShared, 15000);
}
loadPaymentMethods().catch(() => { /* Cash on delivery remains available. */ });
windowPicker?.addEventListener('change', clearQuote);
address.addEventListener('input', () => {
  if (windowPicker.value) clearQuote();
});
bonusInput?.addEventListener('input', clearQuote);
promoCode?.addEventListener('input', clearQuote);
if (site || buyerPhone) {
  loadWindows();
}
retryWindows.addEventListener('click', loadWindows);

const changeLabels = {
  price_changed: t('изменилась цена'),
  product_unavailable: t('товар снят с продажи'),
  price_unavailable: t('оптовой цены пока нет'),
  multiple_changed: t('проверьте кратность'),
  insufficient_stock: t('доступно меньше товара'),
};

function canRepeat(item) {
  return item.unit_price_minor !== null && item.quantity <= item.available && item.quantity % item.multiple === 0;
}

function repeatChange(item, code) {
  if (code === 'price_changed' && Number.isInteger(item.previous_unit_price_minor)) {
    return t('цена') + ' ' + som(item.previous_unit_price_minor) + ' → ' + som(item.unit_price_minor);
  }
  return changeLabels[code] || code;
}

async function useRepeat(draft) {
  if ((site || null) !== draft.site_id) throw new Error(t('Выберите торговую точку исходного заказа.'));
  const repeated = new Map();
  changesList.replaceChildren();
  for (const item of draft.items) {
    if (canRepeat(item)) {
      repeated.set(item.sku, { name: item.name, quantity: item.quantity, step: item.multiple });
    }
    if (item.changes.length) {
      const row = document.createElement('li');
      const labels = item.changes.map((code) => repeatChange(item, code));
      row.textContent = item.name + ' · ' + labels.join(', ');
      changesList.append(row);
    }
  }
  if (!repeated.size) {
    status.textContent = t('В исходном заказе нет доступных позиций.');
    return;
  }
  if (sharedOwner) {
    await ensureShared();
    await changeShared({ action: 'replace', lines: quantities(repeated) });
  } else {
    items = repeated;
    saveBasket();
  }
  status.textContent = t('Корзина обновлена. Рассчитайте заказ.');
}

const repeatDraft = document.querySelector('#repeat-draft');
if (repeatDraft) {
  act(async () => {
    await useRepeat(JSON.parse(repeatDraft.textContent));
    const current = new URL(location.href);
    current.searchParams.delete('repeat');
    history.replaceState(history.state, '', current);
  });
} else if (storefront?.hasAttribute('data-just-signed-in')) {
  act(async () => {
    await refreshShared();
    const fragmentTarget = document.getElementById(location.hash.slice(1));
    if (document.activeElement === document.body || document.activeElement === fragmentTarget) {
      address.focus();
    }
    status.textContent = t('Телефон подтверждён.');
  });
} else {
  pollShared();
}

const repeatPreview = document.querySelector('#repeat-preview');
if (repeatPreview) {
  const previewItems = repeatPreview.querySelector('ul');
  const noRepeatItems = repeatPreview.querySelector('[data-repeat-empty]');
  const replace = repeatPreview.querySelector('[value="replace"]');
  let draft;
  let opener;

  for (const button of document.querySelectorAll('[data-repeat]')) {
    button.addEventListener('click', () => act(async () => {
      if (submission) return;
      draft = await request('/orders/' + button.dataset.repeat + '/repeat');
      previewItems.replaceChildren();
      for (const item of draft.items) {
        const row = document.createElement('li');
        const priceChanged = item.changes.includes('price_changed');
        const details = [item.name + ' × ' + item.quantity];
        if (item.unit_price_minor !== null && !priceChanged) details.push(som(item.unit_price_minor));
        details.push(...item.changes.map((code) => repeatChange(item, code)));
        if (!canRepeat(item)) details.push('Не попадёт в корзину');
        row.textContent = details.join(' · ');
        previewItems.append(row);
      }
      replace.disabled = !draft.items.some(canRepeat);
      noRepeatItems.hidden = !replace.disabled;
      repeatPreview.returnValue = '';
      opener = button;
      repeatPreview.showModal();
    }));
  }

  repeatPreview.addEventListener('close', () => {
    const confirmed = repeatPreview.returnValue === 'replace';
    const selection = draft;
    draft = null;
    opener?.focus();
    opener = null;
    if (confirmed && selection) act(() => useRepeat(selection));
  });
}

phoneForm?.addEventListener('submit', (event) => {
  event.preventDefault();
  act(async () => {
    if (!validPhone(phone.value)) {
      showError(t('Проверьте номер телефона в формате +996XXXXXXXXX.'), phone);
      return;
    }
    const submittedPhone = phone.value.trim();
    const result = await request('/auth/challenges', { data: { phone: submittedPhone } });
    challenge = result.id;
    codePhone.textContent = submittedPhone;
    phoneForm.hidden = true;
    codeForm.hidden = false;
    status.textContent = result.demo_code ? t('Тестовый код:') + ' ' + result.demo_code : t('Код отправлен.');
    code.focus();
  }, phoneForm);
});
codeForm?.addEventListener('submit', (event) => {
  event.preventDefault();
  act(async () => {
    if (!/^[0-9]{6}$/.test(code.value)) {
      showError(t('Введите шестизначный код.'), code);
      return;
    }
    await request('/auth/web-verify', { data: { id: challenge, code: code.value } });
    if (['#buyer-sign-in', '#phone-form'].includes(location.hash)) {
      history.replaceState(history.state, '', '#basket-title');
    }
    location.reload();
  }, codeForm);
});

changePhone?.addEventListener('click', () => {
  if (busy) return;
  challenge = undefined;
  phone.value = codePhone.textContent;
  codePhone.textContent = '';
  code.value = '';
  clearFieldError(code);
  status.textContent = '';
  codeForm.hidden = true;
  phoneForm.hidden = false;
  phone.focus();
});

async function calculateQuote() {
  if (submission) {
    status.textContent = t('Повторите подтверждение, чтобы узнать результат предыдущего запроса.');
    return;
  }
  clearQuote();
  if (sharedOwner) await ensureShared();
  const lines = quantities(items);
  if (!lines.length) {
    status.textContent = t('Добавьте товар в корзину.');
    return;
  }
  const data = { lines };
  if (sharedOwner) data.cart_version = sharedVersion;
  if (site) data.site_id = site;
  if (promoCode?.value.trim()) data.promo_code = promoCode.value.trim();
  const bonusValue = bonusField && !bonusField.hidden ? bonusInput.value.trim() : '';
  if (bonusValue) {
    const match = bonusValue.match(/^([0-9]{1,9})(?:[.,]([0-9]{1,2}))?$/);
    if (!match) {
      showError(t('Проверьте сумму списания бонусов.'), bonusInput);
      return;
    }
    data.bonus_minor = Number(match[1]) * 100 + Number((match[2] || '').padEnd(2, '0'));
  }
  if (windowPicker?.value) {
    data.delivery_window_id = windowPicker.value;
    if (address?.value.trim()) data.address = address.value.trim();
  }
  const calculatingRevision = cartRevision;
  const checked = await request('/cart/quote', { data, cartAccount: sharedOwner });
  if (calculatingRevision !== cartRevision ||
      (promoCode?.value.trim() || '') !== (data.promo_code || '') ||
      (bonusInput?.value.trim() || '') !== bonusValue ||
      (windowPicker?.value || '') !== (data.delivery_window_id || '') ||
      (data.delivery_window_id && address.value.trim() !== (data.address || ''))) {
    status.textContent = t('Условия изменились. Рассчитайте корзину снова.');
    return;
  }
  quote = checked;
  if (partnerCart) renderBasket();
  confirm.disabled = false;
  const amounts = [];
  if (quote.discount_minor) amounts.push(['Скидка', quote.discount_minor]);
  if (quote.bonus_minor) amounts.push(['Оплата бонусами', quote.bonus_minor]);
  if (quote.delivery_window || quote.delivery_fee_minor > 0) amounts.push(['Доставка', quote.delivery_fee_minor]);
  amounts.push(['К оплате', quote.total_minor]);
  if (orderSummary) {
    amounts.unshift(['Товары', quote.subtotal_minor]);
    orderTotals.replaceChildren(...amounts.map(([label, amount]) => {
      const row = document.createElement('div');
      const name = document.createElement('dt');
      const value = document.createElement('dd');
      name.textContent = t(label);
      value.textContent = som(amount);
      row.append(name, value);
      return row;
    }));
    orderSummary.hidden = false;
    totalAnnouncement.textContent = t('К оплате') + ' ' + som(quote.total_minor);
  } else {
    status.textContent = amounts.map(([label, amount]) => t(label) + ' ' + som(amount)).join(' · ');
  }
}

function lockOrderFields(locked) {
  for (const field of [address, partnerPhone, promoCode, bonusInput].filter(Boolean)) {
    field.readOnly = locked;
  }
  windowPicker.disabled = locked;
  paymentMethod.disabled = locked;
}

function showOrderRetry() {
  confirm.textContent = t('Повторить подтверждение заказа');
  confirm.setAttribute('aria-describedby', status.id);
  confirm.disabled = false;
}

let restoredPaymentOption;
if (submission) {
  address.value = submission.data.address;
  if (partnerPhone) partnerPhone.value = submission.data.contact;
  if (submission.data.payment_method === 'gopay' && ![...paymentMethod.options].some(option => option.value === 'gopay')) {
    restoredPaymentOption = new Option(t('GoPay · тестовая оплата'), 'gopay');
    paymentMethod.add(restoredPaymentOption);
  }
  paymentMethod.value = submission.data.payment_method;
  lockOrderFields(true);
  orderDraft.setPending(submission);
  status.textContent = t('Повторите подтверждение, чтобы узнать результат предыдущего запроса.');
  showOrderRetry();
}

orderForm.addEventListener('submit', (event) => {
  event.preventDefault();
  if (event.submitter !== confirm) {
    act(calculateQuote, orderForm);
    return;
  }
  act(async () => {
    if (!quote && !submission) return;
    if (!submission) {
      if (!address.value.trim()) {
        showError(t('Введите адрес доставки.'), address);
        return;
      }
      if (partnerPhone && !validPhone(partnerPhone.value)) {
        showError(t('Проверьте номер телефона в формате +996XXXXXXXXX.'), partnerPhone);
        return;
      }
      const savedCart = sharedOwner ? null : JSON.stringify([...readCart(cartKey)]);
      submission = { key: crypto.randomUUID(), savedCart, data: {
        quote: quote.quote, contact: partnerPhone ? partnerPhone.value : buyerPhone,
        address: address.value, payment_method: paymentMethod.value,
      }};
    }
    orderDraft?.setPending(submission);
    lockOrderFields(true);
    try {
      const order = await request('/orders', submission);
      const { savedCart, data } = submission;
      submission = undefined;
      lockOrderFields(false);
      if (bonusInput) {
        bonusInput.value = '';
        loadPaymentMethods().catch(() => {});
      }
      orderDraft?.complete();
      if (sharedOwner) {
        sharedVersion = null;
        replaceBasket(new Map());
        await refreshShared().catch(() => {});
      } else {
        const latestCart = readCart(cartKey);
        // Keep any cart edited in a different tab while this order was being confirmed.
        if (JSON.stringify([...latestCart]) === savedCart) {
          latestCart.clear();
          writeCart(cartKey, latestCart);
        }
        replaceBasket(latestCart);
      }
      status.textContent = t('Заказ принят. Номер') + ' ' + order.id;
      const details = document.createElement('a');
      details.className = 'button';
      const prefix = site ? '/business/account/orders/' : '/account/orders/';
      details.href = prefix + encodeURIComponent(order.id) + '/';
      const awaitingPayment = data.payment_method === 'gopay' && order.payment_status !== 'paid';
      details.textContent = t(awaitingPayment ? 'Открыть заказ и статус оплаты' : 'Открыть заказ');
      status.append(document.createElement('br'), details);
      if (document.activeElement === confirm || document.activeElement === document.body) {
        details.focus();
      }
    } catch (error) {
      if (error.status && error.status < 500) {
        const needsNewQuote = ['quote_expired', 'quote_changed', 'cart_changed'].includes(error.code);
        const focusCalculate = needsNewQuote && document.activeElement === confirm;
        submission = undefined;
        orderDraft?.setPending(null);
        lockOrderFields(false);
        clearQuote();
        if (focusCalculate) calculate.focus();
      } else if (submission) {
        showOrderRetry();
      }
      throw error;
    } finally {
      if (!submission) {
        confirm.textContent = t('Подтвердить заказ');
        confirm.removeAttribute('aria-describedby');
        if (restoredPaymentOption) {
          restoredPaymentOption.remove();
          restoredPaymentOption = undefined;
          loadPaymentMethods().catch(() => {});
        }
      }
    }
  }, orderForm);
});
