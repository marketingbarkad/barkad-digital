import 'dart:convert';

import 'package:barkad_digital/main.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, respond;

void main() {
  for (final role in ['courier', 'expediter']) {
    testWidgets('$role reads a route cancellation and returns to fresh stops',
        (tester) async {
      var cancelled = false;
      var read = false;
      final api = fakeApi((request) async {
        switch (request.url.path) {
          case '/api/v1/me/contexts':
            return respond({'role': role, 'sites': []});
          case '/api/v1/my/deliveries':
            return respond({
              'items': [
                if (!cancelled)
                  {
                    'id': 'stop-a',
                    'plan_id': 'route-a',
                    'plan_name': 'Утренняя смена',
                    'position': 1,
                    'status': 'assigned',
                    'version': 1,
                    'address': 'Отменённая точка',
                    'contact': '+996555010100',
                    'lines': [],
                    'actions': [],
                  },
              ],
            });
          case '/api/v1/notifications':
            return respond({
              'items': [
                {
                  'id': 7,
                  'order_id': 'order-a',
                  'event': 'delivery_plan_cancel',
                  'label': 'Заказ отменён и исключён из маршрута',
                  'read': read,
                },
              ],
            });
          case '/api/v1/notifications/7/read':
            expect(request.method, 'POST');
            read = true;
            return respond({'id': 7, 'read': true});
          default:
            fail('Unexpected request ${request.url}');
        }
      });
      await tester.pumpWidget(
          BarkadApp(api: api, store: MemorySession('staff-session')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Маршрут'));
      await tester.pumpAndSettle();
      expect(find.text('Отменённая точка'), findsOneWidget);
      cancelled = true;
      await tester.tap(find.byTooltip('Уведомления'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Заказ отменён и исключён из маршрута'));
      await tester.pumpAndSettle();
      expect(read, isTrue);
      expect(find.text('Прочитано'), findsOneWidget);
      await tester.tap(find.byType(BackButton));
      await tester.pumpAndSettle();
      expect(find.text('Маршрутные точки'), findsOneWidget);
      expect(find.text('Отменённая точка'), findsNothing);
    });
  }

  testWidgets('courier checks route order and confirms a failed stop',
      (tester) async {
    tester.view.physicalSize = const Size(390, 850);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    var failed = false;
    final plan = {
      'plan_id': 'route-a',
      'plan_name': 'Утренняя смена',
      'plan_day': '2026-11-25',
      'contact': '+996555010100',
      'version': 3,
      'lines': [],
    };
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond({'role': 'courier', 'sites': []});
        case '/api/v1/my/deliveries':
          expect(request.headers['authorization'], 'Bearer courier-session');
          return respond({
            'items': [
              {
                ...plan,
                'id': 'b',
                'position': 2,
                'status': 'delivered',
                'address': 'Вторая точка',
                'actions': []
              },
              {
                ...plan,
                'id': 'a',
                'position': 1,
                'status': failed ? 'failed' : 'in_transit',
                'address': 'Первая точка',
                'actions': failed ? [] : ['fail'],
                'delivery_window': {
                  'name': 'Утро',
                  'starts_at': '2026-11-25T04:00:00Z',
                  'ends_at': '2026-11-25T06:00:00Z',
                },
              },
              {
                ...plan,
                'id': 'unplanned',
                'plan_id': null,
                'plan_name': null,
                'position': null,
                'status': 'assigned',
                'address': 'Без маршрута, адрес',
                'actions': []
              },
            ]
          });
        case '/api/v1/deliveries/a/actions':
          expect(request.headers['idempotency-key'], isNotEmpty);
          expect(jsonDecode(request.body),
              {'version': 3, 'action': 'fail', 'reason': 'Клиент недоступен'});
          failed = true;
          return respond({'status': 'failed'});
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(
        BarkadApp(api: api, store: MemorySession('courier-session')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Маршрут'));
    await tester.pumpAndSettle();
    expect(find.text('Утренняя смена'), findsOneWidget);
    expect(find.text('25.11.2026'), findsOneWidget);
    expect(tester.getTopLeft(find.text('Первая точка')).dy,
        lessThan(tester.getTopLeft(find.text('Вторая точка')).dy));
    expect(find.text('25.11 10:00 – 12:00 (Бишкек)'), findsOneWidget);
    await tester.tap(find.text('Доставить не удалось'));
    await tester.pumpAndSettle();
    expect(
        find
            .widgetWithText(FilledButton, 'Подтвердить')
            .evaluate()
            .single
            .widget,
        isA<FilledButton>()
            .having((button) => button.onPressed, 'onPressed', isNull));
    await tester.enterText(find.byType(TextField), 'Клиент недоступен');
    await tester.pump();
    await tester.tap(find.text('Подтвердить'));
    await tester.pumpAndSettle();
    expect(failed, isTrue);
    expect(find.text('Неуспешная попытка'), findsOneWidget);
    expect(find.text('Утренняя смена'), findsOneWidget);
    await tester.tap(find.text('Задания'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('В работе'));
    await tester.pumpAndSettle();
    expect(find.text('Первая точка'), findsNothing);
    expect(find.text('Без маршрута, адрес'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
