import { request, som } from './api.js';

const role = document.querySelector('#office').dataset.role;
const output = document.querySelector('#office-status');
const items = document.querySelector('#work-items');
const next = document.querySelector('#next-page');
let nextOffset;
let busy = false;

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

async function refresh(offset = 0) {
  const path = role === 'manager' ? '/orders' : '/picking-tasks';
  const data = await request(path + '?offset=' + offset);
  if (offset === 0) items.replaceChildren();
  nextOffset = data.next_offset;
  next.hidden = nextOffset === null;
  for (const item of data.items) {
    if (role === 'manager') {
      const stage = managerLabels[item.status] || item.status;
      const exchange = item.exchange_status === 'acknowledged' ? 'в 1С' : 'ожидает 1С';
      const article = row(item.id, stage + ' · ' + exchange + ' · ' + som(item.total_minor));
      if (item.status === 'accepted' && item.exchange_status === 'acknowledged') {
        action(article, 'Подтвердить', '/orders/' + item.id + '/actions', { action: 'confirm', version: item.version });
      }
      items.append(article);
    } else {
      const article = row(item.order_id, item.status_label + ' · ' + item.lines.map(
        (line) => line.name + ' × ' + line.quantity + ' ' + line.unit).join(', '));
      if (item.status === 'pending' || item.status === 'working') {
        const start = item.status === 'pending';
        action(article, start ? 'Взять в сборку' : 'Отметить готовность',
          '/picking-tasks/' + item.order_id + '/actions',
          { action: start ? 'start' : 'ready', version: item.version });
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
} else {
  document.querySelector('#refresh').addEventListener('click', () => act(refresh));
  next.addEventListener('click', () => act(() => refresh(nextOffset)));
  act(refresh);
}
