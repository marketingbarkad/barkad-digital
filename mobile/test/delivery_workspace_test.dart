import 'dart:convert';

import 'package:barkad_digital/delivery_workspace.dart';
import 'package:barkad_digital/main.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, respond;

void main() {
  testWidgets(
      'planned partial handover records recipient and a reason per returned line',
      (tester) async {
    tester.view.physicalSize = const Size(400, 900);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    Object? result;
    await tester.pumpWidget(MaterialApp(home: Builder(builder: (context) {
      return TextButton(
        onPressed: () async {
          result = await showDialog<Object>(
              context: context,
              builder: (_) => const DeliveryConfirmation(
                      action: 'partial',
                      address: 'Бишкек',
                      plannedAcceptance: true,
                      lines: [
                        {
                          'sku': 'M',
                          'name': 'Манты',
                          'quantity': 2,
                          'unit': 'уп'
                        },
                        {
                          'sku': 'P',
                          'name': 'Пельмени',
                          'quantity': 2,
                          'unit': 'уп'
                        },
                      ]));
        },
        child: const Text('Открыть'),
      );
    })));
    await tester.tap(find.text('Открыть'));
    await tester.pumpAndSettle();
    final submit = find.widgetWithText(FilledButton, 'Подтвердить');
    await tester.enterText(
        find.widgetWithText(TextFormField, 'Манты (до 2 уп)'), '1');
    await tester.enterText(
        find.widgetWithText(TextField, 'Получатель'), 'Айгуль Т.');
    expect(tester.widget<FilledButton>(submit).onPressed, isNull);
    expect(find.text('Причина возврата · Пельмени'), findsNothing);
    await tester.enterText(
        find.widgetWithText(TextField, 'Причина возврата · Манты'),
        'Повреждена упаковка');
    await tester.pumpAndSettle();
    expect(tester.widget<FilledButton>(submit).onPressed, isNotNull);
    final temperature = find.byKey(const ValueKey('completion-temperature'));
    await tester.ensureVisible(temperature);
    await tester.enterText(temperature, '-18,75');
    await tester.pumpAndSettle();
    await tester.tap(submit);
    await tester.pumpAndSettle();
    expect(result, {
      'reason': 'Частичная приёмка',
      'temperature_c': '-18,75',
      'actual_lines': [
        {'sku': 'M', 'quantity': 1},
        {'sku': 'P', 'quantity': 2}
      ],
      'acceptance': {
        'recipient': 'Айгуль Т.',
        'line_reasons': {'M': 'Повреждена упаковка'}
      },
    });
  });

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
                if (failed) 'completion_temperature_c': '-9.50',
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
          expect(jsonDecode(request.body), {
            'version': 3,
            'action': 'fail',
            'reason': 'Клиент недоступен',
            'temperature_c': '-9,50',
          });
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
    await tester.enterText(
        find.widgetWithText(TextField, 'Причина'), 'Клиент недоступен');
    final temperature = find.byKey(const ValueKey('completion-temperature'));
    expect(temperature, findsOneWidget);
    await tester.enterText(temperature, '-9,500');
    await tester.pump();
    expect(
        tester
            .widget<FilledButton>(
                find.widgetWithText(FilledButton, 'Подтвердить'))
            .onPressed,
        isNull);
    await tester.enterText(temperature, '-9,50');
    await tester.pump();
    await tester.tap(find.text('Подтвердить'));
    await tester.pumpAndSettle();
    expect(failed, isTrue);
    expect(find.text('Неуспешная попытка'), findsOneWidget);
    expect(find.text('Температура при завершении доставки -9,50 °C'),
        findsOneWidget);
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
