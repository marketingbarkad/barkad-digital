import { guestCart, maxCartLines, maxCartQuantity, readCart, writeCart } from './cart-storage.js';

const form = document.querySelector('#product-cart-form[data-guest]');
const status = document.querySelector('#product-cart-status');
const input = form.elements.quantity;
const button = form.querySelector('button');
const { sku, name, stock, inCart, stockError, limitError, storageError } = form.dataset;

function refresh() {
  const quantity = readCart(guestCart).get(sku)?.quantity ?? 0;
  const remaining = Math.max(0, Math.min(Number(stock), maxCartQuantity) - quantity);
  input.max = String(remaining);
  input.disabled = button.disabled = remaining === 0;
  if (remaining && Number(input.value) > remaining) input.value = String(remaining);
  status.textContent = inCart + ': ' + quantity;
}

form.addEventListener('submit', (event) => {
  event.preventDefault();
  const items = readCart(guestCart);
  const amount = input.valueAsNumber;
  const quantity = (items.get(sku)?.quantity ?? 0) + amount;
  if (!Number.isInteger(amount) || amount < 1 || quantity > Math.min(Number(stock), maxCartQuantity)) {
    refresh();
    status.textContent += ' · ' + stockError;
    return;
  }
  if (!items.has(sku) && items.size >= maxCartLines) {
    status.textContent = limitError;
    return;
  }
  items.set(sku, { name, quantity, step: 1 });
  if (!writeCart(guestCart, items)) {
    status.textContent = storageError;
    return;
  }
  refresh();
});

window.addEventListener('storage', (event) => {
  if (event.key === guestCart || event.key === null) refresh();
});
refresh();
form.hidden = false;
