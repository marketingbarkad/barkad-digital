import 'dart:convert';

import 'package:barkad_digital/courier_report.dart';
import 'package:barkad_digital/delivery_workspace.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show fakeApi, respond;

void main() {
  testWidgets('courier report retries a failed request for the chosen day',
      (tester) async {
    final requestedDays = <String?>[];
    final api = fakeApi((request) async {
      expect(request.url.path, '/api/v1/my/courier-report');
      final day = request.url.queryParameters['day'];
      requestedDays.add(day);
      if (requestedDays.length == 2) {
        return respond({'message': 'Temporary error'}, 503);
      }
      return respond({
        'day': day ?? '2026-12-18',
        'totals': {
          'deliveries': 2,
          'online_deliveries': 1,
          'expected_cash_minor': 10000,
          'documented_cash_minor': 8000,
          'cash_needs_confirmation_minor': 2000,
        },
        'routes': [],
      });
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(home: CourierReport(api: api)));
    await tester.pumpAndSettle();
    await tester.tap(find.text('2026-12-18 · Бишкек'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('19'));
    await tester.tap(find.text('OK'));
    await tester.pumpAndSettle();
    expect(find.text('Temporary error'), findsOneWidget);
    await tester.tap(find.text('Повторить'));
    expect(tester.takeException(), isNull);
    await tester.pumpAndSettle();
    expect(requestedDays, [null, '2026-12-19', '2026-12-19']);
    expect(find.text('2026-12-19 · Бишкек'), findsOneWidget);
    expect(find.text('Доставлено 2'), findsOneWidget);
  });

  for (final courier in [true, false]) {
    testWidgets('warehouse retry status refreshes for courier=$courier',
        (tester) async {
      var approved = false;
      final api = fakeApi((request) async {
        expect(request.url.path, '/api/v1/my/deliveries');
        return respond({
          'items': [
            {
              'id': 'stop',
              'version': 3,
              'status': 'assigned',
              'address': 'Учебный заказ',
              'ready_for_handoff': true,
              'handoff_retry_status': approved ? 'approved' : 'pending',
              'handoff': {
                'status': 'discrepancy',
                'places': 1,
                'reason': 'Разрыв упаковки',
              },
              'actions': approved ? ['collect'] : [],
            }
          ],
        });
      });
      await tester.pumpWidget(MaterialApp(
        home: DeliveryList(
            api: api, logout: () async {}, showCourierReport: courier),
      ));
      await tester.pumpAndSettle();
      expect(
          find.text('Ожидает согласования повторной передачи'), findsOneWidget);
      expect(find.text('Разрыв упаковки'), findsOneWidget);
      expect(find.text('Получить со склада'), findsNothing);

      approved = true;
      await tester.tap(find.text('Обновить'));
      await tester.pumpAndSettle();
      expect(
          find.text('Ожидает согласования повторной передачи'), findsNothing);
      expect(find.text('Повторное получение согласовано'), findsOneWidget);
      expect(find.text('Получить со склада'), findsOneWidget);
    });
  }

  testWidgets('courier records quantities and waits for warehouse confirmation',
      (tester) async {
    var phase = 0;
    final api = fakeApi((request) async {
      if (request.method == 'POST') {
        expect(request.url.path, '/api/v1/deliveries/stop/actions');
        expect(jsonDecode(request.body), {
          'action': 'collect',
          'version': phase + 1,
          'places': 1,
          if (phase == 0) 'temperature_c': '-13,50',
          'reason': phase == 0 ? 'Недостача' : '',
          'actual_lines': [
            {'sku': 'M', 'quantity': phase == 0 ? 1 : 2}
          ],
        });
        phase++;
        return respond({'status': 'assigned'});
      }
      expect(request.url.path, '/api/v1/my/deliveries');
      return respond({
        'items': [
          {
            'id': 'stop',
            'version': phase + 1,
            'status': 'assigned',
            'address': 'Учебный заказ',
            'lines': [
              {'sku': 'M', 'name': 'Манты', 'quantity': 2, 'unit': 'шт'}
            ],
            'actions': phase == 2 ? [] : ['collect'],
            if (phase > 0)
              'handoff': {
                'status': phase == 1 ? 'discrepancy' : 'waiting',
                'places': 1,
                if (phase == 1) 'collector_temperature_c': '-13.50',
              },
          }
        ],
      });
    });
    await tester.pumpWidget(MaterialApp(
        home: DeliveryList(
      api: api,
      logout: () async {},
      showCourierReport: true,
    )));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Получить со склада'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const ValueKey('handoff-places')), '1');
    await tester.enterText(
        find.byKey(const ValueKey('handoff-quantity-M')), '1');
    await tester.pumpAndSettle();
    final confirm = find.text('Подтвердить получение');
    expect(
        tester
            .widget<FilledButton>(
                find.ancestor(of: confirm, matching: find.byType(FilledButton)))
            .onPressed,
        isNull);
    await tester.enterText(
        find.byKey(const ValueKey('handoff-reason')), 'Недостача');
    await tester.pumpAndSettle();
    final temperature = find.byKey(const ValueKey('handoff-temperature'));
    await tester.ensureVisible(temperature);
    await tester.enterText(temperature, '-13,501');
    await tester.pumpAndSettle();
    expect(find.text('Укажите температуру с точностью до двух знаков'),
        findsOneWidget);
    expect(
        tester
            .widget<FilledButton>(
                find.ancestor(of: confirm, matching: find.byType(FilledButton)))
            .onPressed,
        isNull);
    await tester.enterText(temperature, '-13,50');
    await tester.pumpAndSettle();
    await tester.tap(confirm);
    await tester.pumpAndSettle();
    expect(find.text('Расхождение при получении'), findsOneWidget);
    expect(find.text('Температура при получении -13,50 °C'), findsOneWidget);
    await tester.tap(find.text('Получить со склада'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const ValueKey('handoff-places')), '1');
    await tester.pumpAndSettle();
    await tester.tap(confirm);
    await tester.pumpAndSettle();
    expect(find.text('Ожидает подтверждения склада'), findsOneWidget);
    expect(find.text('Выехать'), findsNothing);
  });
}
