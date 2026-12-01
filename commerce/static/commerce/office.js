import { request, som } from './api.js';

const role = document.querySelector('#office').dataset.role;
const output = document.querySelector('#office-status');
const items = document.querySelector('#work-items');
const next = document.querySelector('#next-page');
const filters = new URLSearchParams(document.querySelector('#office-filter')?.dataset.query || '');
let nextOffset;
let busy = false;
let stateFilter = '';

async function act(run) {
  if (busy) return;
  busy = true;
  output.textContent = '';
  try {
    await run();
  } catch (error) {
    output.textContent = error.message;
  } finally {
    busy = false;
  }
}

function row(label, details) {
  const article = document.createElement('article');
  article.className = 'work-item';
  const heading = document.createElement('h3');
  heading.textContent = label;
  const description = document.createElement('p');
  description.textContent = details;
  article.append(heading, description);
  return article;
}

function action(article, label, path, data) {
  const button = document.createElement('button');
  button.textContent = label;
  button.addEventListener('click', () => act(async () => {
    await request(path, { data });
    await refresh();
  }));
  article.append(button);
}

const managerLabels = { accepted: 'Принят', confirmed: 'Подтверждён', in_progress: 'В работе',
  fulfilled: 'Выполнен', exception: 'Исключение' };
const sourceLabels = { web: 'Сайт', mobile: 'Приложение', unknown: 'Канал не указан' };
const operationLabels = { pending: 'Ожидает сборки', working: 'В работе', ready: 'Готово',
  handed_off: 'Передано', discrepancy: 'Расхождение', assigned: 'Назначено', collected: 'Получено',
  quality_pending: 'На проверке качества',
  in_transit: 'В пути', delivered: 'Доставлено', failed: 'Неудачная доставка', partial: 'Частично принято' };
for (const amount of document.querySelectorAll('[data-minor]')) amount.textContent = som(Number(amount.dataset.minor));
for (const label of document.querySelectorAll('[data-state]')) {
  label.textContent = managerLabels[label.dataset.state] || operationLabels[label.dataset.state] || label.dataset.state;
}
for (const link of document.querySelectorAll('[data-filter]')) {
  link.addEventListener('click', () => {
    stateFilter = link.dataset.filter;
    act(refresh);
  });
}

async function refresh(offset = 0) {
  const path = role === 'manager' ? '/orders' : '/picking-tasks';
  const params = role === 'manager' ? new URLSearchParams(filters) : new URLSearchParams();
  params.set('offset', offset);
  if (stateFilter) params.set('status', stateFilter);
  const data = await request(path + '?' + params);
  if (offset === 0) items.replaceChildren();
  nextOffset = data.next_offset;
  next.hidden = nextOffset === null;
  for (const item of data.items) {
    if (role === 'manager') {
      const stage = managerLabels[item.status] || item.status;
      const exchange = item.exchange_status === 'acknowledged' ? 'в 1С' : 'ожидает 1С';
      const source = sourceLabels[item.source_channel] || sourceLabels.unknown;
      const article = row(item.id, [stage, exchange, source, som(item.total_minor)].join(' · '));
      const detail = document.createElement('a');
      detail.href = '/office/orders/' + item.id + '/';
      detail.textContent = 'Карточка заказа';
      article.append(detail);
      if (item.status === 'accepted' && item.exchange_status === 'acknowledged') {
        action(article, 'Подтвердить', '/orders/' + item.id + '/actions', { action: 'confirm', version: item.version });
      }
      items.append(article);
    } else {
      const article = row(item.order_id, item.status_label + ' · ' + item.lines.map(
        (line) => line.name + ' × ' + line.quantity + ' ' + line.unit).join(', '));
      if (item.status !== 'handed_off') {
        const work = document.createElement('a');
        work.href = '/office/picking/';
        work.textContent = 'Перейти к комплектации';
        article.append(work);
      }
      items.append(article);
    }
  }
  if (!data.items.length && offset === 0) output.textContent = 'Записей пока нет.';
}

if (role === 'logist') {
  const form = document.querySelector('#assignment');
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    act(async () => {
      const values = new FormData(form);
      const delivery = await request('/routes', { data: {
        order_id: values.get('order_id').trim(), assignee_id: Number(values.get('assignee_id')),
      }});
      form.reset();
      output.textContent = 'Доставка назначена. Номер ' + delivery.id;
    });
  });
} else if (items) {
  document.querySelector('#refresh').addEventListener('click', () => {
    stateFilter = '';
    act(refresh);
  });
  next.addEventListener('click', () => act(() => refresh(nextOffset)));
  act(refresh);
}
