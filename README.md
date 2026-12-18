# Barkad Digital

Единый сервер Django и Python обслуживает каталог, веб-витрину, Back Office и одно приложение Flutter. Приложение использует ролевые режимы покупателя, партнёра, курьера и экспедитора. В 1С остаётся учётный остаток. Сервер хранит его версионированную проекцию и временные блокировки цифрового заказа.

Текущая версия — локальный пилот коммерческого контура. [Матрица ТЗ](docs/scope.md) указывает, какие действия можно проверить сейчас и где требуются данные или решения BARKAD. [Контракт API](docs/openapi.json) описывает реализованные маршруты. [Проверки TDD](docs/tdd.md) связывают их с приёмкой.

## Рабочие места

| Раздел | Возможности |
| --- | --- |
| `/` и `/account/` | Главная с баннерами и подборками, каталог по категориям, общая корзина сайта и Flutter для покупателя, заказ и повтор, личная история и профиль |
| `/business/` и `/business/account/` | Заявка, вход B2B, закупка по разрешённой точке, повтор и поддержка |
| `/business/account/finance/` | Последний снимок взаиморасчётов и приватные PDF-копии по разрешённым точкам |
| `/office/` | Панель по роли, продажи, сборка, логистика и переходы в рабочие разделы |
| `/office/orders/{order_id}/` | Карточка менеджера, версия и история правок адреса, комментария и состава до первой выдачи в 1С |
| `/office/content/` | Черновики, медиа, публикации по каналам, версии, адреса и меню RU/KY |
| `/office/content/home/` | Баннеры и товарные подборки для сайта и Flutter по языку, каналу, порядку и расписанию |
| `/office/staff/` | Приглашения и отзыв доступа с аудитом |
| `/office/reports/assortment/` | Ассортимент по периоду, каналу, статусу и категории с рейтингом и CSV |
| `/office/clients/` и `/office/reports/` | CRM, внутренние заметки, передача компаний, сохранённые фильтры и CSV |
| `/office/integrations/` | Журнал версий и ошибок обмена, контролируемый повтор |
| `/office/delivery-plans/` и `/office/picking/` | Маршруты с несколькими доставками, назначение, подсчёт и решение качества |
| `/office/deliveries/` | Доставки по исполнителю и каналу, обещанный интервал и фактические времена по журналу |
| `/office/finance/refunds/` | Предложения и независимое согласование сумм по тестовым возвратам GoPay |
| `/office/stock/` и `/office/finance/verification/` | Давность остатков и локальные резервы, тестовые платежи GoPay и Freedom Pay, расхождения GoPay |
| `/office/settings/` | Публичные реквизиты, история и откат |
| `/office/settings/integrations/sms/nikita/` | Сохранение реквизитов SMSPRO, имя отправителя и управление отправкой кодов |
| `/office/settings/delivery-zones/` | Зоны доставки с адресами и историей изменений |
| `/office/marketing/` | Сегменты, черновики, расчёт аудитории с согласием и отчёт по акциям и бонусам |
| `/office/marketing/word/` и `/office/marketing/referrals/` | Правила розничных акций, победители, сумма реферального бонуса и разрешение оплаты бонусами |
| `/promotions/barkad/` и `/account/referrals/` | Условия акции и собранные буквы, приглашения, баланс и история бонусов |

## Локальный запуск в Windows

Требуются Python 3.12+, Git и PowerShell. Команды выполняются в корне репозитория. Для локального запуска достаточно SQLite.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
$env:BARKAD_DEMO='1'
$env:DJANGO_DEBUG='1'
$env:DJANGO_ALLOWED_HOSTS='localhost,127.0.0.1,10.0.2.2'
$env:BARKAD_DEMO_PASSWORD='choose-a-local-password'
$env:BARKAD_1C_TOKEN='choose-a-separate-local-token'
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py seed_demo
.\.venv\Scripts\python.exe manage.py runserver 0.0.0.0:8000
```

Откройте [витрину](http://127.0.0.1:8000/) или [Back Office](http://127.0.0.1:8000/office/). Для проверки покупателя используйте тестовый номер формата `+996XXXXXXXXX`. В локальном режиме интерфейс показывает одноразовый код. Учётные записи `demo-manager`, `demo-warehouse`, `demo-logist`, `demo-partner`, `demo-courier` и `demo-expediter` созданы командой `seed_demo` и используют заданный локальный пароль. Повторный запуск команды сохраняет существующие пароли и остатки. Для администрирования справочников заведите отдельного суперпользователя через `manage.py createsuperuser`.

## Сквозная проверка заказа

1. Оформите заказ на витрине или в приложении и сохраните его ID.
2. Имитируйте регистрацию в 1С через API. Пример ниже использует только локальную учебную базу.
3. Подтвердите заказ под `demo-manager`. Под `demo-warehouse` возьмите задание в `/office/picking/`, начните сборку и введите собранное количество каждой позиции. Под `demo-logist` назначьте исполнителя или включите заказ в маршрут в `/office/delivery-plans/`.
4. Войдите в соответствующий режим Flutter. Получите заказ, выезжайте и зафиксируйте факт вручения. Заказ меняет состояние, а оплата остаётся отдельным фактом.
5. Для B2B войдите как `demo-partner`, выберите тестовую точку и добавляйте товар кратно указанной фасовке.

```powershell
$base = 'http://127.0.0.1:8000/api/v1/integration/1c'
$headers = @{ Authorization = "Bearer $env:BARKAD_1C_TOKEN" }
$event = (Invoke-RestMethod -Uri "$base/orders" -Headers $headers).items[0]
if ($null -ne $event) {
  $ack = @{ external_id = "demo-$($event.id)" } | ConvertTo-Json
  Invoke-RestMethod -Method Post -Uri "$base/orders/$($event.id)/ack" -Headers $headers -ContentType 'application/json' -Body $ack
}
```

## Проверка ролевых интерфейсов

Вход для сотрудников находится на `/office/sign-in/`. `seed_demo` в режиме `BARKAD_DEMO=1` добавляет отдельные учебные аккаунты `demo-admin`, `demo-director`, `demo-quality`, `demo-finance`, `demo-marketing` и `demo-editor`. Для новых аккаунтов используется заданный вами `BARKAD_DEMO_PASSWORD`. Для закупок используйте `/business/sign-in/` и `demo-partner`. Курьер и экспедитор входят через рабочий режим Flutter.

[Диагностика ролевых интерфейсов](docs/interface-audit.md) сопоставляет текущее поведение сайта и Flutter с мастер-планом, ТЗ и референсами.

## Flutter

Проверено с Flutter 3.50.0 и Dart 3.14. Android-эмулятор видит Windows-хост по адресу `10.0.2.2`. На реальном устройстве используйте доступный ему сервер с HTTPS. Сборкам release требуется HTTPS-адрес API. Для установки подписанной сборки нужны аккаунты и ключи BARKAD.

```powershell
cd mobile
flutter pub get
flutter analyze
flutter test
flutter run --dart-define=BARKAD_API=http://10.0.2.2:8000/api/v1
```

Если на Pixel 7 в Android-эмуляторе исчезают подписи полей входа или появляются графические артефакты, запустите отладочную сборку без Impeller. Эта команда предназначена для локальной проверки.

```powershell
flutter run --no-enable-impeller --dart-define=BARKAD_API=http://10.0.2.2:8000/api/v1
```

## Автоматические проверки

```powershell
python -m coverage run --source=commerce manage.py test --settings=barkad.test_settings
python -m coverage report --fail-under=80
cd mobile
flutter analyze
flutter test --coverage
```

Сквозные браузерные тесты запускаются на локальной демонстрационной базе. Установите `npm install --no-save playwright` и `npx playwright install chromium`. Запустите Django и выполните `node tests/browser_checkout.cjs` и `node tests/browser_partner.cjs` из корня. Сценарий партнёра использует `BARKAD_DEMO_PASSWORD`, заданный при наполнении базы. С тем же паролем запустите `node tests/browser_web003.cjs` для эмуляции телефона и настольного окна. Для другого адреса сервера задайте `BARKAD_TEST_URL`, а путь к установленному Chrome или Edge передайте в `BARKAD_BROWSER_PATH`. Для `node tests/browser_rewards.cjs` включите списание на демо-стенде и укажите в `BARKAD_BONUS_PHONE` номер учебного покупателя с положительным балансом. Шаблон GitHub Actions хранится в [docs/github-actions-ci.yml](docs/github-actions-ci.yml).

У машинных маршрутов общий префикс `/api/v1`. Для рабочих окружений потребуются PostgreSQL, TLS, управление секретами, ограничение запросов на прокси и согласованный договор обмена с тестовой 1С. SQLite и экран с тестовым OTP предназначены для локального сценария. Промышленный checkout по умолчанию выключен. [Настройка окружения и интеграции](docs/setup.md) и [условия запуска](docs/setup.md#что-нужно-для-запуска).

Для SMS используется адаптер Nikita SMSPRO. Оплату на сайте и во Flutter можно проверить через GoPay Test после установки Test-реквизитов. При локальных тестах ответы провайдеров имитируются. [Параметры подключения](docs/setup.md#nikita-smspro-и-gopay).
