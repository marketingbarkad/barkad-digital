import { request, som } from './api.js';

const items = new Map();
const basket = document.querySelector('#basket');
const phoneForm = document.querySelector('#phone-form');
const codeForm = document.querySelector('#code-form');
const orderForm = document.querySelector('#order-form');
const status = document.querySelector('#status');
const confirm = document.querySelector('#confirm');
const address = document.querySelector('#address');
let challenge;
let token;
let quote;
let submission;
let busy = false;

function clearQuote() {
  quote = undefined;
  confirm.disabled = true;
}

function renderBasket() {
  basket.replaceChildren();
  for (const [sku, { name, quantity }] of items) {
    const row = document.createElement('li');
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.textContent = '−';
    remove.setAttribute('aria-label', 'Уменьшить количество: ' + name);
    remove.addEventListener('click', () => change(sku, name, -1));
    row.append(document.createTextNode(name + ' × ' + quantity), remove);
    basket.append(row);
  }
  if (!items.size) {
    const row = document.createElement('li');
    row.textContent = 'Корзина пуста.';
    basket.append(row);
  }
}

function change(sku, name, delta) {
  if (busy || submission) return;
  const quantity = (items.get(sku)?.quantity || 0) + delta;
  if (quantity > 0) items.set(sku, { quantity, name });
  else items.delete(sku);
  clearQuote();
  renderBasket();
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
  button.addEventListener('click', () => change(button.dataset.sku, button.dataset.name, 1));
}
renderBasket();

phoneForm.addEventListener('submit', (event) => {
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
codeForm.addEventListener('submit', (event) => {
  event.preventDefault();
  act(async () => {
    const code = document.querySelector('#code').value;
    const result = await request('/auth/verify', { data: { id: challenge.id, code } });
    token = result.token;
    phoneForm.hidden = true;
    codeForm.hidden = true;
    orderForm.hidden = false;
    status.textContent = 'Телефон подтверждён.';
    address.focus();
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
  quote = await request('/cart/quote', { token, data: { lines } });
  confirm.disabled = false;
  status.textContent = 'К оплате ' + som(quote.total_minor);
}));

orderForm.addEventListener('submit', (event) => {
  event.preventDefault();
  act(async () => {
    if (!quote && !submission) return;
    if (!submission) {
      submission = { key: crypto.randomUUID(), data: {
        quote: quote.quote, contact: challenge.phone, address: address.value, payment_method: 'cash_on_delivery',
      }};
    }
    address.readOnly = true;
    try {
      const order = await request('/orders', { token, ...submission });
      submission = undefined;
      address.readOnly = false;
      items.clear();
      clearQuote();
      renderBasket();
      status.textContent = 'Заказ принят. Номер ' + order.id;
    } catch (error) {
      if (error.status && error.status < 500) {
        submission = undefined;
        address.readOnly = false;
        clearQuote();
      }
      throw error;
    }
  });
});
