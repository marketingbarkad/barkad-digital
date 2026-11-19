const prefix = 'barkad.cart.v1:';
export const guestCart = prefix + 'guest';
export const maxCartLines = 50;
export const maxCartQuantity = 10000;

export function accountCart(account, site) {
  return prefix + (site ? 'partner:' + account + ':' + site : 'buyer:' + account);
}

export function readCart(key) {
  const rows = new Map();
  try {
    const raw = localStorage.getItem(key);
    if (!raw || raw.length > 40000) return rows;
    const data = JSON.parse(raw);
    if (!Array.isArray(data)) return rows;
    for (const entry of data.slice(0, maxCartLines)) {
      if (!entry || typeof entry !== 'object') continue;
      const { sku, name, step, quantity } = entry;
      if (typeof sku !== 'string' || !sku.trim() || sku.length > 64 || rows.has(sku)
          || !Number.isInteger(quantity) || quantity < 1 || quantity > maxCartQuantity
          || !Number.isInteger(step) || step < 1 || step > maxCartQuantity) continue;
      rows.set(sku, { name: typeof name === 'string' && name.length <= 180 ? name : sku, quantity, step });
    }
  } catch {
    // Browsing with storage disabled still supports an in-memory basket.
  }
  return rows;
}

export function writeCart(key, rows) {
  try {
    if (rows.size) {
      localStorage.setItem(key, JSON.stringify(Array.from(rows, ([sku, row]) => ({ sku, ...row }))));
    } else {
      localStorage.removeItem(key);
    }
    return true;
  } catch {
    return false;
  }
}
