import 'dart:convert';

// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:barkad_digital/main.dart';
import 'package:barkad_digital/workspace.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, respond;

void main() {
  testWidgets('partner home leads to scoped wholesale prices and the cart',
      (tester) async {
    tester.view.physicalSize = const Size(390, 820);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final sites = <String>[];
    final api = fakeApi((request) async {
      expect(request.url.path, '/api/v1/catalog/products');
      final site = request.url.queryParameters['site_id']!;
      sites.add(site);
      return respond({
        'items': [
          {
            'sku': 'B2B-01',
            'name': 'Манты',
            'category': 'Заморозка',
            'unit': 'уп.',
            'unit_price_minor': site == 'north' ? 18000 : 21000,
            'multiple': site == 'north' ? 2 : 3,
            'available': 12,
          }
        ]
      });
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
        home: Workspace(
      api: api,
      profile: const {
        'role': 'partner',
        'sites': [
          {'id': 'north', 'company': 'Оптовик', 'name': 'Север'},
          {'id': 'south', 'company': 'Оптовик', 'name': 'Юг'},
        ],
      },
      logout: () async {},
    )));
    await tester.pumpAndSettle();
    expect(find.text('Кабинет партнёра'), findsOneWidget);
    expect(find.text('Оптовик · Север'), findsOneWidget);
    expect(sites, isEmpty);
    await tester.tap(find.text('Открыть оптовый каталог'));
    await tester.pumpAndSettle();
    expect(find.text('Арт. B2B-01'), findsOneWidget);
    expect(find.text('180,00 сом / уп.'), findsOneWidget);
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Оптовик · Юг').last);
    await tester.pumpAndSettle();
    expect(sites, ['north', 'south']);
    expect(find.text('210,00 сом / уп.'), findsOneWidget);
    expect(find.text('180,00 сом / уп.'), findsNothing);
    await tester.tap(find.byTooltip('Добавить в корзину'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Корзина (1)'));
    await tester.pumpAndSettle();
    expect(find.text('Манты'), findsOneWidget);
    expect(find.text('3'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets(
      'partner sees delivery and payment separately after refreshing an order',
      (tester) async {
    tester.view.physicalSize = const Size(390, 1000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    var delivered = false;
    var paid = false;
    final order = {
      'id': 'pilot-b2b',
      'site_id': 'north',
      'status': 'exception',
      'payment_status': 'unpaid',
      'total_minor': 21000,
      'address': 'Бишкек, учебная точка',
      'lines': [
        {'name': 'Манты', 'quantity': 2},
      ],
      'tracking': {
        'stage': 'partial',
        'label': 'Заказ принят частично',
        'payment_label': 'Оплата при получении',
        'events': [
          {
            'event': 'delivery_collect',
            'label': 'Заказ передан экспедитору',
            'created_at': '2026-11-27T08:00:00Z',
          },
        ],
      },
    };
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/orders':
          return respond({
            'items': [order]
          });
        case '/api/v1/orders/pilot-b2b':
          final tracking = order['tracking'] as Map<String, dynamic>;
          return respond({
            ...order,
            if (!delivered)
              'partial_delivery_lines': [
                {'sku': 'MANTI', 'shipped': 2, 'accepted': 1, 'return_due': 1},
                {'sku': 'TESTO', 'shipped': 3, 'accepted': 3, 'return_due': 0},
              ],
            'tracking': {
              ...tracking,
              if (delivered) 'stage': 'delivered',
              if (delivered) 'label': 'Заказ доставлен',
              if (delivered)
                'payment_status_label': paid ? 'Оплачен' : 'Ожидает оплаты',
            }
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: Workspace(
        api: api,
        profile: const {
          'role': 'partner',
          'sites': [
            {'id': 'north', 'company': 'Оптовик', 'name': 'Север'},
          ],
        },
        logout: () async {},
      ),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Заказы'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('pilot-b2b'));
    await tester.pumpAndSettle();
    expect(find.text('Заказ принят частично'), findsOneWidget);
    expect(find.text('Заказ передан экспедитору'), findsOneWidget);
    expect(find.text('Оплата при получении'), findsOneWidget);
    final outcome = find.text('Итоги частичной приёмки');
    expect(outcome, findsOneWidget);
    expect(find.text('Артикул: MANTI'), findsOneWidget);
    expect(find.text('Отгружено: 2'), findsOneWidget);
    expect(find.text('Принято: 1'), findsOneWidget);
    expect(find.text('К возврату: 1'), findsOneWidget);
    expect(find.text('Артикул: TESTO'), findsOneWidget);
    expect(find.text('К возврату: 0'), findsOneWidget);
    delivered = true;
    await tester.tap(find.byTooltip('Обновить'));
    await tester.pumpAndSettle();
    expect(find.text('Заказ доставлен'), findsOneWidget);
    expect(find.text('Статус оплаты'), findsOneWidget);
    expect(outcome, findsNothing);
    expect(find.text('Ожидает оплаты'), findsOneWidget);
    paid = true;
    await tester.tap(find.byTooltip('Обновить'));
    await tester.pumpAndSettle();
    expect(find.text('Заказ доставлен'), findsOneWidget);
    expect(find.text('Оплачен'), findsOneWidget);
    expect(find.text('Ожидает оплаты'), findsNothing);
  });

  testWidgets(
      'business entry can send an application without registering an account',
      (tester) async {
    tester.view.physicalSize = const Size(800, 1300);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final api = fakeApi((request) async {
      expect(request.url.path, '/api/v1/partner-applications');
      expect(request.headers['authorization'], isNull);
      expect(request.headers['idempotency-key'], isNotEmpty);
      final body = jsonDecode(request.body);
      expect(body['tax_id'], '12345678901234');
      expect(body['kind'], 'store');
      return respond({'id': 'partner-request', 'status': 'new'}, 201);
    });
    addTearDown(api.close);
    final store = MemorySession();
    await tester.pumpWidget(BarkadApp(api: api, store: store));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Для бизнеса'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Стать партнёром'));
    await tester.pumpAndSettle();
    final fields = {
      'Название компании': 'Магазин',
      'ИНН': '12345678901234',
      'Контактное лицо': 'Тест',
      'Телефон': '+996555010100',
      'Торговая точка': 'Точка',
      'Адрес доставки': 'Учебный адрес',
    };
    for (final entry in fields.entries) {
      await tester.enterText(
          find.widgetWithText(TextField, entry.key), entry.value);
    }
    await tester.pumpAndSettle();
    await tester.tap(find.text('Отправить заявку'));
    await tester.pumpAndSettle();
    expect(find.textContaining('partner-request'), findsOneWidget);
    expect(store.token, isNull);
  });
}
