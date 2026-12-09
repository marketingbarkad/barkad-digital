const form = document.querySelector('[data-claim-form]');
const product = form.elements.namedItem('sku');
const quantity = form.elements.namedItem('quantity');

function updateQuantityLimit() {
  quantity.max = product.selectedOptions[0].dataset.claimLimit;
}

product.addEventListener('change', updateQuantityLimit);
updateQuantityLimit();
