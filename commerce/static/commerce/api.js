export async function request(path, { data, token, key, cartAccount, language } = {}) {
  const headers = { Accept: 'application/json' };
  if (language === 'ky') headers['Accept-Language'] = language;
  const csrf = document.cookie.split('; ').find((part) => part.startsWith('csrftoken='))?.slice(10);
  if (csrf) headers['X-CSRFToken'] = csrf;
  if (token) headers.Authorization = 'Bearer ' + token;
  if (key) headers['Idempotency-Key'] = key;
  if (cartAccount) headers['X-Cart-Account'] = String(cartAccount);
  if (data !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch('/api/v1' + path, {
    method: data === undefined ? 'GET' : 'POST',
    headers,
    body: data === undefined ? undefined : JSON.stringify(data),
  });
  const payload = await response.json();
  if (!response.ok) {
    const error = new Error(payload.message || 'Запрос завершился ошибкой');
    error.status = response.status;
    error.code = payload.code;
    error.fieldErrors = payload.field_errors;
    throw error;
  }
  return payload;
}

export function som(minor) {
  const amount = Math.abs(minor);
  const whole = Math.floor(amount / 100);
  const fraction = String(amount % 100).padStart(2, '0');
  return (minor < 0 ? '−' : '') + whole.toLocaleString('ru') + ',' + fraction + ' сом';
}
