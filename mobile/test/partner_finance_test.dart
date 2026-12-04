import 'package:barkad_digital/order_details.dart';
import 'package:barkad_digital/workspace.dart';
import 'package:barkad_digital/partner_finance.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;

import 'journeys_test.dart' show fakeApi, item, respond;

void main() {
  testWidgets('finance opens only the listed available PDF with the session',
      (tester) async {
    var reads = 0;
    final api = fakeApi((request) async {
      expect(request.headers['Authorization'], 'Bearer finance-session');
      if (request.url.path.endsWith('/documents/invoice-a/file')) {
        expect(
            request.url.queryParameters, {'version': reads == 0 ? '2' : '3'});
        expect(request.headers['Accept'], 'application/pdf');
        reads++;
        if (reads == 1)
          return respond({'message': 'Копия больше недоступна.'}, 404);
        return http.Response('%PDF-1.4', 200,
            headers: {'content-type': 'application/pdf'});
      }
      expect(request.url.path, '/api/v1/partner/sites/site-a/finance');
      return respond({
        'documents': [
          {
            'id': 'invoice-a',
            'version': reads == 0 ? 2 : 3,
            'kind_label': 'Счёт',
            'number': '01',
            'status': 'available',
            'status_label': 'Копия доступна',
            'download_path': '/web/a'
          },
          {
            'id': 'invoice-b',
            'version': 3,
            'kind_label': 'Счёт',
            'number': '02',
            'status': 'withdrawn',
            'status_label': 'Отозван'
          },
        ],
      });
    })
      ..token = 'finance-session';
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
        home: Scaffold(
            body: PartnerFinance(
      api: api,
      sites: const [
        {'id': 'site-a', 'name': 'Точка', 'company': 'Тест'}
      ],
    ))));
    await tester.pumpAndSettle();
    final open = find.byTooltip('Открыть PDF');
    expect(open, findsOneWidget);
    expect(find.text('Отозван'), findsOneWidget);
    await tester.tap(open);
    await tester.pumpAndSettle();
    expect(find.text('Копия больше недоступна.'), findsOneWidget);
    await tester.tap(find.text('Обновить список'));
    await tester.pumpAndSettle();
    expect(find.text('Версия 3'), findsNWidgets(2));
    await tester.tap(open);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
    expect(find.widgetWithText(AppBar, 'Счёт · 01'), findsOneWidget);
    expect(reads, 2);
    await tester.pageBack();
    await tester.pumpAndSettle();
  });

  testWidgets(
      'finance opens the permitted linked order and returns to the registry',
      (tester) async {
    final requests = <String>[];
    final api = fakeApi((request) async {
      requests.add(request.url.path);
      if (request.url.path == '/api/v1/orders/order-a') {
        return respond(
            {'address': 'Бишкек, склад 1', 'total_minor': 1000, 'lines': []});
      }
      expect(request.url.path, '/api/v1/partner/sites/site-a/finance');
      return respond({
        'documents': [
          {
            'kind_label': 'Счёт',
            'number': '01',
            'status_label': 'Копия доступна',
            'order_id': 'order-a',
            'order_path': '/business/account/orders/order-a/',
          },
          {
            'kind_label': 'Счёт',
            'number': '02',
            'status_label': 'Отозван',
            'order_id': 'order-unavailable',
          },
        ],
      });
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
        home: Scaffold(
      body: PartnerFinance(api: api, sites: const [
        {'id': 'site-a', 'name': 'Точка', 'company': 'Тест'},
      ]),
    )));
    await tester.pumpAndSettle();
    final orderLink = find.text('Открыть заказ');
    expect(orderLink, findsOneWidget);
    await tester.ensureVisible(orderLink);
    await tester.tap(orderLink);
    await tester.pumpAndSettle();
    expect(find.text('Бишкек, склад 1'), findsOneWidget);
    expect(find.text('Повторить заказ'), findsNothing);
    expect(requests,
        ['/api/v1/partner/sites/site-a/finance', '/api/v1/orders/order-a']);
    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(find.text('Документы'), findsOneWidget);
    expect(orderLink, findsOneWidget);
  });

  testWidgets('order opens only its own documents when finance is permitted',
      (tester) async {
    final queries = <Map<String, String>>[];
    final api = fakeApi((request) async {
      if (request.url.path.startsWith('/api/v1/orders/')) {
        return respond({
          'address': 'Бишкек',
          'total_minor': 1000,
          'lines': [],
          'site_id': 'site-a',
          if (request.url.path.endsWith('/order-a'))
            'documents_path':
                '/business/account/finance/?site=site-a&order_id=order-a',
        });
      }
      expect(request.url.path, '/api/v1/partner/sites/site-a/finance');
      queries.add(request.url.queryParameters);
      return respond({
        'documents': [
          {
            'kind_label': 'Счёт',
            'number': '01',
            'status_label': 'Копия доступна'
          },
        ]
      });
    });
    addTearDown(api.close);
    await tester.pumpWidget(
        MaterialApp(home: OrderDetailsScreen(api: api, id: 'no-finance')));
    await tester.pumpAndSettle();
    expect(find.text('Документы заказа'), findsNothing);
    await tester.pumpWidget(MaterialApp(
        home: OrderDetailsScreen(
      key: const ValueKey('order-a'),
      api: api,
      id: 'order-a',
    )));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Документы заказа'));
    await tester.pumpAndSettle();
    expect(queries.single, containsPair('order_id', 'order-a'));
    expect(find.text('Счёт · 01'), findsOneWidget);
    expect(find.text('Взаиморасчёты'), findsNothing);
    expect(find.text('Торговая точка'), findsNothing);
    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(find.text('Карточка заказа'), findsOneWidget);
  });

  testWidgets('finance changes context and pages without mixing balances',
      (tester) async {
    final paths = <String>[];
    final api = fakeApi((request) async {
      final site = request.url.pathSegments[4];
      final offset = request.url.queryParameters['offset'];
      paths.add('$site/$offset');
      final doc = {
        'kind_label': 'Счёт',
        'number': site == 'a'
            ? 'A'
            : offset == '0'
                ? 'B1'
                : 'B2',
        'status_label': 'Копия доступна',
        'download_path': '/private/file',
      };
      return respond({
        'balance': {
          'debt_minor': site == 'a' ? 100 : 200,
          'overdue_minor': 50,
          'credit_limit_minor': null,
          'as_of': '2026-11-19T04:00:00Z',
        },
        'documents': [doc],
        if (site == 'b' && offset == '0') 'next_offset': 30,
      });
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: PartnerFinance(api: api, sites: const [
          {'id': 'a', 'name': 'Утро', 'company': 'Тест'},
          {'id': 'b', 'name': 'Вечер', 'company': 'Тест'},
        ]),
      ),
    ));
    await tester.pumpAndSettle();
    expect(find.text('1,00 сом'), findsOneWidget);
    await tester.tap(find.text('Тест · Утро'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Тест · Вечер').last);
    await tester.pumpAndSettle();
    expect(find.text('1,00 сом'), findsNothing);
    expect(find.text('2,00 сом'), findsOneWidget);
    final next = find.text('Следующая страница');
    await tester.ensureVisible(next);
    await tester.tap(next);
    await tester.pumpAndSettle();
    expect(find.text('Счёт · B2'), findsOneWidget);
    expect(paths, ['a/0', 'b/0', 'b/30']);
  });

  testWidgets('finance formats dates and filters documents without stale pages',
      (tester) async {
    tester.view.physicalSize = const Size(390, 900);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final filters = <String>[];
    final api = fakeApi((request) async {
      final kind = request.url.queryParameters['kind'] ?? '';
      filters.add('$kind/${request.url.queryParameters['offset']}');
      return respond({
        'balance': {
          'debt_minor': 25000,
          'overdue_minor': 697,
          'credit_limit_minor': null,
          'available_credit_minor': 0,
          'as_of': '2026-11-19T04:00:00Z',
        },
        'document_kinds': [
          {'value': 'invoice', 'label': 'Счёт'},
          {'value': 'waybill', 'label': 'Накладная'},
        ],
        'documents': [
          if (kind != 'waybill')
            {
              'kind_label': 'Счёт',
              'number': 'СЧ-01',
              'status': 'available',
              'status_label': 'Копия доступна',
              'download_path': '/private/file',
              'issued_on': '2026-11-18',
              'version': 2,
            },
          if (kind != 'invoice')
            {
              'kind_label': 'Накладная',
              'number': 'НК-14',
              'status': 'failed',
              'status_label': 'Ошибка формирования',
              'version': 3,
            },
        ],
      });
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
        home: Scaffold(
      body: PartnerFinance(api: api, sites: const [
        {'id': 'a', 'name': 'Точка', 'company': 'Тест'},
      ]),
    )));
    await tester.pumpAndSettle();
    expect(find.text('19.11.2026 10:00'), findsOneWidget);
    expect(find.text('250,00 сом'), findsOneWidget);
    expect(find.text('0,00 сом'), findsOneWidget);
    expect(find.text('Кредитный лимит'), findsNothing);
    final filter = find.widgetWithText(ChoiceChip, 'Накладная');
    await tester.ensureVisible(filter);
    await tester.tap(filter);
    await tester.pumpAndSettle();
    expect(find.text('Счёт · СЧ-01'), findsNothing);
    expect(find.text('Накладная · НК-14'), findsOneWidget);
    expect(find.text('Версия 3'), findsOneWidget);
    expect(find.text('Скачать PDF в веб-кабинете'), findsNothing);
    final invoice = find.widgetWithText(ChoiceChip, 'Счёт');
    await tester.ensureVisible(invoice);
    await tester.tap(invoice);
    await tester.pumpAndSettle();
    expect(find.text('18.11.2026 · Версия 2'), findsOneWidget);
    expect(find.text('Скачать PDF в веб-кабинете'), findsOneWidget);
    expect(filters, ['/0', 'waybill/0', 'invoice/0']);
    expect(tester.takeException(), isNull);
  });

  testWidgets(
      'document search, status and issue period persist across pages and kinds',
      (tester) async {
    tester.view.physicalSize = const Size(390, 900);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final queries = <Map<String, String>>[];
    final api = fakeApi((request) async {
      final query = request.url.queryParameters;
      queries.add(query);
      return respond({
        'document_kinds': [
          {'value': 'invoice', 'label': 'Счёт'},
        ],
        'document_statuses': [
          {'value': 'available', 'label': 'Копия доступна'},
        ],
        'documents': [],
        if (query['offset'] == '0') 'next_offset': 30,
      });
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
          body: PartnerFinance(api: api, sites: const [
        {'id': 'a', 'name': 'Точка', 'company': 'Тест'},
      ])),
    ));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField), ' ORD- ');
    await tester.tap(find.byTooltip('Найти документ'));
    await tester.pumpAndSettle();
    expect(queries.last['q'], 'ORD-');
    await tester.tap(find.text('Все статусы'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Копия доступна').last);
    await tester.pumpAndSettle();
    final choosePeriod = find.text('Выбрать период документов');
    await tester.ensureVisible(choosePeriod);
    await tester.tap(choosePeriod);
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull, reason: 'при открытии календаря');
    final dialog = find.byType(DateRangePickerDialog);
    final localizations = MaterialLocalizations.of(tester.element(dialog));
    await tester.tap(find.byTooltip(localizations.inputDateModeButtonLabel));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull, reason: 'при переходе к вводу дат');
    final dates = find.descendant(of: dialog, matching: find.byType(TextField));
    await tester.enterText(dates.at(0), '11/18/2026');
    await tester.enterText(dates.at(1), '11/20/2026');
    await tester.tap(find.text('Применить'));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull, reason: 'после выбора периода');
    expect(queries.last, containsPair('offset', '0'));
    final nextPage = find.text('Следующая страница');
    await tester.ensureVisible(nextPage);
    await tester.tap(nextPage);
    await tester.pumpAndSettle();
    expect(queries.last, containsPair('offset', '30'));
    expect(queries.last, containsPair('issued_from', '2026-11-18'));
    expect(queries.last, containsPair('issued_to', '2026-11-20'));
    expect(queries.last, containsPair('status', 'available'));
    expect(queries.last, containsPair('q', 'ORD-'));
    await tester.tap(find.widgetWithText(ChoiceChip, 'Счёт'));
    await tester.pumpAndSettle();
    expect(queries.last, containsPair('offset', '0'));
    expect(queries.last, containsPair('kind', 'invoice'));
    expect(queries.last, containsPair('status', 'available'));
    expect(queries.last, containsPair('q', 'ORD-'));
    expect(queries.last, containsPair('issued_from', '2026-11-18'));
    expect(find.text('По заданным условиям документов нет.'), findsOneWidget);
    await tester.tap(find.text('Сбросить фильтры'));
    await tester.pumpAndSettle();
    expect(queries.last, containsPair('kind', 'invoice'));
    expect(queries.last, isNot(contains('q')));
    expect(queries.last, isNot(contains('status')));
    expect(queries.last, isNot(contains('issued_from')));
    expect(queries.last, isNot(contains('issued_to')));
  });

  testWidgets('partner finance uses only sites with a financial grant',
      (tester) async {
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/catalog/products':
          return respond({
            'items': [item]
          });
        case '/api/v1/partner/sites/finance-a/finance':
          expect(request.headers['authorization'], 'Bearer partner-session');
          return respond({
            'balance': null,
            'documents': [
              {
                'kind_label': 'Накладная',
                'number': 'ДЕМО-04',
                'status_label': 'Ошибка формирования',
              }
            ],
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    })
      ..token = 'partner-session';
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: Workspace(
        api: api,
        profile: const {
          'role': 'partner',
          'sites': [
            {'id': 'ordering', 'name': 'Закупки', 'company': 'Тест'}
          ],
          'finance_sites': [
            {'id': 'finance-a', 'name': 'Разрешённая точка', 'company': 'Тест'}
          ],
        },
        logout: () async {},
      ),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(NavigationDestination, 'Документы'));
    await tester.pumpAndSettle();
    expect(
        find.text('Выберите точку с доступом к документам.'), findsOneWidget);
    expect(find.text('Накладная · ДЕМО-04'), findsNothing);
    await tester.tap(find.byType(DropdownButtonFormField<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Тест · Разрешённая точка').last);
    await tester.pumpAndSettle();
    expect(
        find.text('Данные о задолженности ещё не получены.'), findsOneWidget);
    expect(find.text('Накладная · ДЕМО-04'), findsOneWidget);
    expect(find.text('Ошибка формирования'), findsOneWidget);
    expect(find.text('Закупки'), findsNothing);
  });

  testWidgets('partner tabs keep purchasing scope and open matching documents',
      (tester) async {
    tester.view.physicalSize = const Size(320, 790);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final reads = <String>[];
    final api = fakeApi((request) async {
      reads.add(request.url.path);
      if (request.url.path.endsWith('/overview')) {
        return respond({
          'since': '2026-11-05',
          'until': '2026-12-04',
          'metrics': {'orders': 0, 'ordered_total_minor': 0, 'in_progress': 0},
          'recent_orders': [],
        });
      }
      if (request.url.path == '/api/v1/orders') {
        expect(request.url.queryParameters['site_id'], 'south');
        return respond({'items': []});
      }
      expect(request.url.path, '/api/v1/partner/sites/south/finance');
      return respond({'documents': []});
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: Workspace(
        api: api,
        profile: const {
          'role': 'partner',
          'sites': [
            {'id': 'north', 'name': 'Север', 'company': 'Тест'},
            {'id': 'south', 'name': 'Юг', 'company': 'Тест'},
          ],
          'finance_sites': [
            {'id': 'north', 'name': 'Север', 'company': 'Тест'},
            {'id': 'south', 'name': 'Юг', 'company': 'Тест'},
          ],
        },
        logout: () async {},
      ),
    ));
    await tester.pumpAndSettle();
    expect(reads, ['/api/v1/partner/sites/north/overview']);
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Тест · Юг').last);
    await tester.pumpAndSettle();

    Future<void> openTab(String label, int index) async {
      await tester.tap(find.widgetWithText(NavigationDestination, label));
      await tester.pumpAndSettle();
      expect(
          tester
              .widget<NavigationBar>(find.byType(NavigationBar))
              .selectedIndex,
          index);
    }

    await openTab('Заказы', 3);
    expect(find.text('Заказов пока нет.'), findsOneWidget);
    await openTab('Документы', 4);
    expect(find.text('Тест · Юг'), findsOneWidget);
    expect(reads, [
      '/api/v1/partner/sites/north/overview',
      '/api/v1/partner/sites/south/overview',
      '/api/v1/orders',
      '/api/v1/partner/sites/south/finance',
    ]);
    await openTab('Главная', 0);
    expect(find.text('Тест · Юг'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
