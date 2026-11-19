import { request, som } from './api.js';
import { accountCart, guestCart, maxCartLines, maxCartQuantity, readCart, writeCart } from './cart-storage.js';

const basket = document.querySelector('#basket');
const phoneForm = document.querySelector('#phone-form');
const codeForm = document.querySelector('#code-form');
const orderForm = document.querySelector('#order-form');
const status = document.querySelector('#status');
const confirm = document.querySelector('#confirm');
const address = document.querySelector('#address');
const storefront = document.querySelector('#storefront');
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
let challenge;
let buyerPhone = storefront?.dataset.buyerPhone || '';
let cartKey = cartAccount ? accountCart(cartAccount, site) : guestCart;
let items = readCart(cartKey);
let cartRevision = 0;
let quote;
let submission;
let busy = false;
let paymentRefresh = 0;

function attachGuestCart(account) {
  const signedInKey = accountCart(account);
  const guest = cartKey === guestCart ? items : readCart(guestCart);
  const draft = readCart(signedInKey);
  if (guest.size) {
    // Keep the quantity explicitly chosen in the guest basket for overlapping products.
    const merged = new Map(guest);
    for (const [sku, row] of draft) {
      if (!merged.has(sku) && merged.size < maxCartLines) merged.set(sku, row);
    }
    items = merged;
    if (writeCart(signedInKey, items)) writeCart(guestCart, new Map());
  } else {
    items = draft;
  }
  cartKey = signedInKey;
  cartRevision++;
}

function replaceBasket(draft) {
  items = draft;
  cartRevision++;
  clearQuote();
  renderBasket();
}

function saveBasket() {
  writeCart(cartKey, items);
  replaceBasket(items);
}

function clearQuote() {
  quote = undefined;
  confirm.disabled = true;
}

async function loadWindows() {
  const query = site ? '?site_id=' + encodeURIComponent(site) : '';
  const { items: windows } = await request('/delivery/windows' + query);
  const empty = new Option('Без выбора интервала', '');
  const format = new Intl.DateTimeFormat('ru-KG', {
    timeZone: 'Asia/Bishkek', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  });
  windowPicker.replaceChildren(empty);
  for (const row of windows) {
    const span = format.format(new Date(row.starts_at)) + ' – ' + format.format(new Date(row.ends_at));
    const entry = new Option(row.name + ' · ' + span + ' · ' + som(row.fee_minor), row.id);
    entry.disabled = row.remaining === 0;
    windowPicker.append(entry);
  }
  document.querySelector('#interval-field').hidden = windows.length === 0;
}

async function loadSavedAddresses() {
  const choices = document.querySelector('#saved-addresses');
  if (!choices) return;
  const { items: addresses } = await request('/me/addresses');
  choices.replaceChildren(...addresses.map((row) => new Option(row.label, row.address)));
}

async function loadPaymentMethods() {
  const requestVersion = ++paymentRefresh;
  const options = await request('/checkout/capabilities');
  if (requestVersion !== paymentRefresh) return;
  if (options.gopay_test_mode && options.payment_methods.includes('gopay')
      && !Array.from(paymentMethod.options).some(option => option.value === 'gopay')) {
    paymentMethod.add(new Option('GoPay · тестовая оплата', 'gopay'));
  }
  if (bonusField) {
    const balance = options.bonus_balance_minor;
    bonusField.hidden = !options.bonus_spend_enabled || !(balance > 0);
    if (!bonusField.hidden) {
      document.querySelector('#bonus-balance').textContent = 'Доступно бонусов: ' + som(balance);
    } else if (bonusInput.value) {
      bonusInput.value = '';
      clearQuote();
    }
  }
}

function renderBasket() {
  const count = document.querySelector('#cart-count');
  if (count) {
    const quantity = Array.from(items.values()).reduce((total, item) => total + item.quantity, 0);
    count.textContent = quantity ? String(quantity) : '';
    count.parentElement.hidden = !quantity;
  }
  basket.replaceChildren();
  for (const [sku, { name, quantity, step }] of items) {
    const row = document.createElement('li');
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.textContent = '−';
    remove.setAttribute('aria-label', 'Уменьшить количество: ' + name);
    remove.addEventListener('click', () => change(sku, name, -step, step));
    row.append(document.createTextNode(name + ' × ' + quantity), remove);
    basket.append(row);
  }
  if (!items.size) {
    const row = document.createElement('li');
    row.textContent = 'Корзина пуста.';
    basket.append(row);
  }
}

function change(sku, name, delta, step) {
  if (busy || submission) return;
  const quantity = (items.get(sku)?.quantity || 0) + delta;
  if (quantity > maxCartQuantity || (!items.has(sku) && items.size >= maxCartLines)) {
    status.textContent = 'Достигнут лимит корзины.';
    return;
  }
  if (quantity > 0) items.set(sku, { quantity, name, step });
  else items.delete(sku);
  saveBasket();
}

async function act(run) {
  if (busy) return;
  busy = true;
  try {
    await run();
  } catch (error) {
    status.textContent = error instanceof TypeError ? 'Проверьте подключение к сети.' : error.message;
  } finally {
    busy = false;
  }
}

for (const price of document.querySelectorAll('[data-minor]')) price.textContent = som(Number(price.dataset.minor));
for (const button of document.querySelectorAll('[data-sku]')) {
  const step = Number(button.dataset.step || 1);
  button.addEventListener('click', () => change(button.dataset.sku, button.dataset.name, step, step));
}
if (cartAccount && storefront) attachGuestCart(cartAccount);
renderBasket();
window.addEventListener('storage', (event) => {
  if ((event.key === cartKey || event.key === null) && !submission) replaceBasket(readCart(cartKey));
});
loadPaymentMethods().catch(() => { /* Cash on delivery remains available. */ });
windowPicker?.addEventListener('change', clearQuote);
bonusInput?.addEventListener('input', clearQuote);
promoCode?.addEventListener('input', clearQuote);
if (site || buyerPhone) {
  loadWindows().catch((error) => { status.textContent = error.message; });
}

const changeLabels = {
  price_changed: 'изменилась цена',
  product_unavailable: 'товар снят с продажи',
  price_unavailable: 'оптовой цены пока нет',
  multiple_changed: 'проверьте кратность',
  insufficient_stock: 'доступно меньше товара',
};

function useRepeat(draft) {
  if ((site || null) !== draft.site_id) throw new Error('Выберите торговую точку исходного заказа.');
  items.clear();
  changesList.replaceChildren();
  for (const item of draft.items) {
    if (item.unit_price_minor !== null && item.quantity <= item.available && item.quantity % item.multiple === 0) {
      items.set(item.sku, { name: item.name, quantity: item.quantity, step: item.multiple });
    }
    if (item.changes.length) {
      const row = document.createElement('li');
      const labels = item.changes.map((code) => {
        if (code === 'price_changed' && Number.isInteger(item.previous_unit_price_minor)) {
          return 'цена ' + som(item.previous_unit_price_minor) + ' → ' + som(item.unit_price_minor);
        }
        return changeLabels[code] || code;
      });
      row.textContent = item.name + ' · ' + labels.join(', ');
      changesList.append(row);
    }
  }
  saveBasket();
  status.textContent = items.size ? 'Корзина обновлена. Рассчитайте заказ.' : 'В исходном заказе нет доступных позиций.';
}

const repeatDraft = document.querySelector('#repeat-draft');
if (repeatDraft) {
  useRepeat(JSON.parse(repeatDraft.textContent));
  const current = new URL(location.href);
  current.searchParams.delete('repeat');
  history.replaceState(history.state, '', current);
}

for (const button of document.querySelectorAll('[data-repeat]')) {
  button.addEventListener('click', () => act(async () => {
    if (!submission) useRepeat(await request('/orders/' + button.dataset.repeat + '/repeat'));
  }));
}

phoneForm?.addEventListener('submit', (event) => {
  event.preventDefault();
  act(async () => {
    const phone = document.querySelector('#phone').value;
    const result = await request('/auth/challenges', { data: { phone } });
    challenge = { id: result.id, phone };
    codeForm.hidden = false;
    status.textContent = result.demo_code ? 'Тестовый код: ' + result.demo_code : 'Код отправлен.';
    document.querySelector('#code').focus();
  });
});
codeForm?.addEventListener('submit', (event) => {
  event.preventDefault();
  act(async () => {
    const code = document.querySelector('#code').value;
    const session = await request('/auth/web-verify', { data: { id: challenge.id, code } });
    attachGuestCart(session.account_id);
    clearQuote();
    renderBasket();
    buyerPhone = challenge.phone;
    phoneForm.hidden = true;
    codeForm.hidden = true;
    orderForm.hidden = false;
    document.querySelector('#buyer-account').hidden = false;
    status.textContent = 'Телефон подтверждён.';
    address.focus();
    await Promise.all([loadWindows(), loadPaymentMethods(), loadSavedAddresses()]);
  });
});

document.querySelector('#get-quote').addEventListener('click', () => act(async () => {
  if (submission) {
    status.textContent = 'Повторите подтверждение, чтобы узнать результат предыдущего запроса.';
    return;
  }
  clearQuote();
  const lines = Array.from(items, ([sku, { quantity }]) => ({ sku, quantity }));
  if (!lines.length) {
    status.textContent = 'Добавьте товар в корзину.';
    return;
  }
  const data = { lines };
  if (site) data.site_id = site;
  if (promoCode?.value.trim()) data.promo_code = promoCode.value.trim();
  const bonusValue = bonusField && !bonusField.hidden ? bonusInput.value.trim() : '';
  if (bonusValue) {
    const match = bonusValue.match(/^([0-9]{1,9})(?:[.,]([0-9]{1,2}))?$/);
    if (!match) {
      status.textContent = 'Проверьте сумму списания бонусов.';
      return;
    }
    data.bonus_minor = Number(match[1]) * 100 + Number((match[2] || '').padEnd(2, '0'));
  }
  if (windowPicker?.value) {
    data.delivery_window_id = windowPicker.value;
    if (address?.value.trim()) data.address = address.value.trim();
  }
  const calculatingRevision = cartRevision;
  const checked = await request('/cart/quote', { data });
  if (calculatingRevision !== cartRevision ||
      (promoCode?.value.trim() || '') !== (data.promo_code || '') ||
      (bonusInput?.value.trim() || '') !== bonusValue ||
      (windowPicker?.value || '') !== (data.delivery_window_id || '')) {
    status.textContent = 'Условия изменились. Рассчитайте корзину снова.';
    return;
  }
  quote = checked;
  confirm.disabled = false;
  const summary = [];
  if (quote.discount_minor) summary.push('Скидка ' + som(quote.discount_minor));
  if (quote.bonus_minor) summary.push('Оплата бонусами ' + som(quote.bonus_minor));
  if (quote.delivery_window) summary.push('Доставка ' + som(quote.delivery_fee_minor));
  summary.push('К оплате ' + som(quote.total_minor));
  status.textContent = summary.join(' · ');
}));

orderForm.addEventListener('submit', (event) => {
  event.preventDefault();
  act(async () => {
    if (!quote && !submission) return;
    if (!submission) {
      const savedCart = JSON.stringify([...readCart(cartKey)]);
      submission = { key: crypto.randomUUID(), savedCart, data: {
        quote: quote.quote, contact: partnerPhone ? partnerPhone.value : buyerPhone,
        address: address.value, payment_method: paymentMethod.value,
      }};
    }
    address.readOnly = true;
    if (partnerPhone) partnerPhone.readOnly = true;
    if (promoCode) promoCode.readOnly = true;
    if (bonusInput) bonusInput.readOnly = true;
    windowPicker.disabled = true;
    paymentMethod.disabled = true;
    try {
      const order = await request('/orders', submission);
      const latestCart = readCart(cartKey);
      // Keep any cart edited in a different tab while this order was being confirmed.
      if (JSON.stringify([...latestCart]) === submission.savedCart) {
        latestCart.clear();
        writeCart(cartKey, latestCart);
      }
      submission = undefined;
      address.readOnly = false;
      if (partnerPhone) partnerPhone.readOnly = false;
      if (promoCode) promoCode.readOnly = false;
      if (bonusInput) {
        bonusInput.readOnly = false;
        bonusInput.value = '';
        loadPaymentMethods().catch(() => {});
      }
      windowPicker.disabled = false;
      paymentMethod.disabled = false;
      replaceBasket(latestCart);
      status.textContent = 'Заказ принят. Номер ' + order.id;
      if (paymentMethod.value === 'gopay' && order.payment_status !== 'paid') {
        const details = document.createElement('a');
        details.className = 'button';
        const prefix = site ? '/business/account/orders/' : '/account/orders/';
        details.href = prefix + encodeURIComponent(order.id) + '/';
        details.textContent = 'Открыть заказ и статус оплаты';
        status.append(document.createElement('br'), details);
      }
    } catch (error) {
      if (error.status && error.status < 500) {
        submission = undefined;
        address.readOnly = false;
        if (partnerPhone) partnerPhone.readOnly = false;
        if (promoCode) promoCode.readOnly = false;
        if (bonusInput) bonusInput.readOnly = false;
        windowPicker.disabled = false;
        paymentMethod.disabled = false;
        clearQuote();
      }
      throw error;
    }
  });
});
