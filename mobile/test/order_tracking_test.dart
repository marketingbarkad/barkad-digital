// ignore_for_file: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:barkad_digital/order_details.dart';
import 'package:barkad_digital/main.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, respond, retail;

void main() {
  for (final (nameKy, expected) in const [
    ('Кайра жеткирүү', 'Кайра жеткирүү'),
    (null, 'Повторная доставка'),
  ]) {
    testWidgets('Kyrgyz tracking displays the delivery window as $expected',
        (tester) async {
      final api = fakeApi((request) async {
        expect(request.url.path, '/api/v1/orders/tracked-order');
        return respond({
          'address': 'Бишкек, Чүй 10',
          'total_minor': 58400,
          'lines': [],
          'tracking': {
            'stage': 'retry',
            'label': 'Назначена повторная доставка',
            'delivery_window': {
              'name': 'Повторная доставка',
              if (nameKy != null) 'name_ky': nameKy,
              'starts_at': '2026-11-21T08:00:00Z',
              'ends_at': '2026-11-21T10:00:00Z',
            },
            'events': [],
          },
        });
      });
      addTearDown(api.close);
      await tester.pumpWidget(MaterialApp(
        locale: const Locale('ky'),
        supportedLocales: const [Locale('ky')],
        localizationsDelegates: GlobalMaterialLocalizations.delegates,
        home: OrderDetailsScreen(id: 'tracked-order', api: api),
      ));
      await tester.pumpAndSettle();
      expect(find.text('Кайра жеткирүү дайындалды'), findsOneWidget);
      expect(find.textContaining('$expected · 21.11 14:00'), findsOneWidget);
    });
  }

  for (final (outcome, label) in const [
    ('delivered', 'Заказ доставлен'),
    ('failed', 'Не удалось доставить заказ'),
  ]) {
    testWidgets('notification opens a refreshable order with outcome $outcome',
        (tester) async {
      var readMarks = 0;
      var inboxRequests = 0;
      var completed = false;
      final api = fakeApi((request) async {
        switch (request.url.path) {
          case '/api/v1/me/contexts':
            return respond(retail);
          case '/api/v1/content/home':
            return respond({'blocks': [], 'categories': []});
          case '/api/v1/catalog/products':
            return respond({'items': []});
          case '/api/v1/notifications':
            inboxRequests++;
            return respond({
              'items': [
                {
                  'id': 9,
                  'order_id': 'tracked-order',
                  'label': 'Заказ в пути',
                  'read': readMarks > 0,
                },
              ],
            });
          case '/api/v1/notifications/9/read':
            expect(request.method, 'POST');
            readMarks++;
            return respond({'id': 9, 'read': true});
          case '/api/v1/orders/tracked-order':
            return respond({
              'address': 'Бишкек, Чүй 10',
              'total_minor': 58400,
              'payment_method': 'cash_on_delivery',
              'lines': [
                {'name': 'Манты', 'quantity': 2},
              ],
              'tracking': {
                'stage': completed ? outcome : 'in_transit',
                'label': completed ? label : 'Заказ в пути',
                'payment_label': 'Оплата при получении',
                'delivery_window': {
                  'name': 'После обеда',
                  'starts_at': '2026-11-21T08:00:00Z',
                  'ends_at': '2026-11-21T10:00:00Z',
                },
                'events': [
                  {
                    'event': 'accept',
                    'label': 'Заказ принят',
                    'created_at': '2026-11-20T08:00:00Z',
                  },
                ],
              },
            });
        }
        throw StateError('Unexpected request: ${request.url}');
      });
      addTearDown(api.close);
      await tester
          .pumpWidget(BarkadApp(api: api, store: MemorySession('buyer')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Профиль'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Уведомления'));
      await tester.pumpAndSettle();
      expect(find.text('Новое'), findsOneWidget);
      expect(find.text('tracked-order'), findsOneWidget);
      await tester.tap(find.text('Заказ в пути'));
      await tester.pumpAndSettle();
      expect(find.text('Карточка заказа'), findsOneWidget);
      expect(find.text('Оплата при получении'), findsOneWidget);
      expect(find.textContaining('21.11 14:00'), findsOneWidget);
      expect(find.text('Отслеживание заказа'), findsOneWidget);
      expect(find.text('История заказа'), findsOneWidget);
      expect(find.text('20.11.2026 14:00'), findsOneWidget);
      completed = true;
      await tester.tap(find.byTooltip('Обновить'));
      await tester.pumpAndSettle();
      expect(find.text(label), findsOneWidget);
      await tester.tap(find.byTooltip('Назад'));
      await tester.pumpAndSettle();
      expect(find.text('Прочитано'), findsOneWidget);
      await tester.tap(find.byTooltip('Обновить'));
      await tester.pumpAndSettle();
      expect(inboxRequests, 2);
      await tester.tap(find.text('Заказ в пути'));
      await tester.pumpAndSettle();
      expect(find.text(label), findsOneWidget);
      expect(readMarks, 1);
    });
  }
}
