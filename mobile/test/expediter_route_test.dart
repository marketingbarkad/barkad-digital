import 'dart:async';
import 'dart:convert';

import 'package:barkad_digital/api.dart';
import 'package:barkad_digital/main.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, respond;

void main() {
  for (final label in ['Подтвердить передачу', 'Частичная приёмка']) {
    testWidgets('expediter reviews the assigned order before opening $label',
        (tester) async {
      tester.view.physicalSize = const Size(400, 900);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      var reviewed = false;
      final stop = <String, dynamic>{
        'id': 'stop-a',
        'order_id': 'order-a',
        'site_id': 'south',
        'site_name': 'Южная точка',
        'plan_id': 'route-a',
        'address': 'Бишкек, учебная улица',
        'contact': '+996555010101',
        'status': 'in_transit',
        'version': 2,
        'actions': ['deliver', 'partial'],
        'lines': [
          {'sku': 'M', 'name': 'Манты', 'quantity': 2, 'unit': 'уп'},
        ],
      };
      final api = fakeApi((request) async {
        switch (request.url.path) {
          case '/api/v1/me/contexts':
            return respond({'role': 'expediter', 'sites': []});
          case '/api/v1/my/deliveries':
            return respond({
              'items': [stop]
            });
          case '/api/v1/delivery-plans/route-a/sites/south':
            return respond({
              'stops': [
                {
                  ...stop,
                  'id': 'other-stop',
                  'documents': [],
                  'review': {'required': false, 'fingerprint': 'other'},
                },
                {
                  ...stop,
                  'documents': [],
                  'review': {'required': !reviewed, 'fingerprint': 'current'},
                },
              ],
            });
          case '/api/v1/deliveries/stop-a/review':
            expect(jsonDecode(request.body), {'fingerprint': 'current'});
            reviewed = true;
            return respond({'required': false, 'fingerprint': 'current'});
          default:
            fail('Unexpected request ${request.url}');
        }
      });
      addTearDown(api.close);
      await tester.pumpWidget(
          BarkadApp(api: api, store: MemorySession('staff-session')));
      await tester.pumpAndSettle();
      await tester.tap(find.text(label));
      await tester.pumpAndSettle();
      expect(find.byType(AlertDialog), findsNothing);
      expect(find.text('Южная точка'), findsOneWidget);
      final review = find.text('Подтвердить проверку');
      await tester.ensureVisible(review);
      await tester.tap(review);
      await tester.pumpAndSettle();
      expect(reviewed, isTrue);
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      await tester.tap(find.text(label));
      await tester.pumpAndSettle();
      expect(find.byType(AlertDialog), findsOneWidget);
    });
  }

  testWidgets('expediter retries a failed reports page at the same offset',
      (tester) async {
    final offsets = <String?>[];
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond({'role': 'expediter', 'sites': []});
        case '/api/v1/my/deliveries':
          return respond({'items': []});
        case '/api/v1/delivery-plans':
          final offset = request.url.queryParameters['offset'];
          offsets.add(offset);
          if (offset == '25' && offsets.length == 2) {
            return respond({'message': 'Реестр временно недоступен'}, 503);
          }
          return respond({
            'items': [
              {'name': 'Рейс $offset', 'day': '2026-12-22'},
            ],
            'next_offset': offset == '0' ? 25 : null,
          });
        default:
          fail('Unexpected request ${request.url}');
      }
    });
    addTearDown(api.close);
    await tester
        .pumpWidget(BarkadApp(api: api, store: MemorySession('staff-session')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Маршрут'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Отчёты по рейсам'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Дальше'));
    await tester.pumpAndSettle();
    expect(find.text('Реестр временно недоступен'), findsOneWidget);
    await tester.tap(find.text('Повторить'));
    await tester.pumpAndSettle();
    expect(find.text('Рейс 25'), findsOneWidget);
    expect(offsets, ['0', '25', '25']);
  });

  testWidgets('closed expediter report retries and shows warehouse receipt',
      (tester) async {
    var reads = 0;
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond({'role': 'expediter', 'sites': []});
        case '/api/v1/my/deliveries':
          return respond({'items': []});
        case '/api/v1/delivery-plans':
          return respond({
            'items': [
              {'id': 'route-a', 'name': 'Учебный рейс', 'day': '2026-12-22'},
            ],
          });
        case '/api/v1/delivery-plans/route-a/expediter-report':
          reads++;
          if (reads == 2) {
            return respond({'message': 'Отчёт временно недоступен'}, 503);
          }
          return respond({
            'closed_at': '2026-12-22T10:00:00+06:00',
            'can_close': false,
            'counts': {'active': 0, 'delivered': 0, 'partial': 1, 'failed': 0},
            'stops': [
              {
                'position': 1,
                'site_name': 'Южная точка',
                'status': 'partial',
                'order_id': 'order-a',
                'outstanding_return': {'M': reads == 1 ? 2 : 1},
                'payment_unconfirmed': true,
              },
            ],
          });
        default:
          fail('Unexpected request ${request.url}');
      }
    });
    addTearDown(api.close);
    await tester
        .pumpWidget(BarkadApp(api: api, store: MemorySession('staff-session')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Маршрут'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Отчёты по рейсам'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Учебный рейс'));
    await tester.pumpAndSettle();
    expect(find.text('M × 2'), findsOneWidget);
    await tester.tap(find.byTooltip('Обновить'));
    await tester.pumpAndSettle();
    expect(find.text('Отчёт временно недоступен'), findsOneWidget);
    await tester.tap(find.text('Повторить'));
    await tester.pumpAndSettle();
    expect(find.text('Рейс закрыт'), findsOneWidget);
    expect(find.text('M × 1'), findsOneWidget);
    expect(find.text('M × 2'), findsNothing);
    expect(find.text('Оплата заказа не подтверждена'), findsOneWidget);
    expect(reads, 3);
  });

  for (final scenario in [
    'success',
    'lost after commit',
    'lost before commit'
  ]) {
    testWidgets(
        'route closure displays the server state with response scenario $scenario',
        (tester) async {
      var closed = false;
      final route = {
        'id': 'route-a',
        'name': 'Утренняя смена',
        'day': '2026-11-26',
        'version': 1
      };
      Json report() => {
            ...route,
            'can_close': !closed,
            'closed_at': closed ? '2026-11-26T10:00:00+06:00' : null,
            'counts': {'active': 0, 'delivered': 0, 'partial': 1, 'failed': 0},
            'stops': [
              {
                'position': 1,
                'site_name': 'Южная точка',
                'status': 'partial',
                'order_id': 'order-a',
                'outstanding_return': {'M': 1},
                'payment_unconfirmed': true,
              }
            ],
          };
      final api = fakeApi((request) async {
        switch (request.url.path) {
          case '/api/v1/me/contexts':
            return respond({'role': 'expediter', 'sites': []});
          case '/api/v1/my/deliveries':
            return respond({'items': []});
          case '/api/v1/delivery-plans':
            return respond({
              'items': [route]
            });
          case '/api/v1/delivery-plans/route-a/expediter-report':
            return respond(report());
          case '/api/v1/delivery-plans/route-a/close':
            expect(request.method, 'POST');
            expect(jsonDecode(request.body), {'version': 1});
            closed = scenario != 'lost before commit';
            if (scenario != 'success') throw TimeoutException('POST timed out');
            return respond(report());
          default:
            fail('Unexpected request ${request.url}');
        }
      });
      addTearDown(api.close);
      await tester.pumpWidget(
          BarkadApp(api: api, store: MemorySession('staff-session')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Маршрут'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Отчёты по рейсам'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Утренняя смена'));
      await tester.pumpAndSettle();
      expect(find.text('Остаток к сдаче'), findsOneWidget);
      await tester.tap(find.text('Закрыть рейс'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Подтвердить закрытие'));
      await tester.pumpAndSettle();
      final committed = scenario != 'lost before commit';
      expect(closed, committed);
      expect(
          find.text(committed ? 'Рейс закрыт' : 'Рейс открыт'), findsOneWidget);
      expect(find.text('Проверьте подключение к сети.'),
          committed ? findsNothing : findsOneWidget);
      expect(find.text('M × 1'), findsOneWidget);
      expect(find.text('Оплата заказа не подтверждена'), findsOneWidget);
    });
  }

  testWidgets(
      'expediter opens one site with multiple orders and refreshes a changed PDF',
      (tester) async {
    tester.view.physicalSize = const Size(400, 900);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    var revised = false;
    var pointReads = 0;
    var verified = false;
    final south = <String, dynamic>{
      'site_id': 'south',
      'site_name': 'Южная точка',
      'plan_id': 'route-a',
      'plan_name': 'Утренняя смена',
      'contact': '+996555010101',
      'address': 'Бишкек, учебная улица',
      'status': 'assigned',
      'version': 1,
      'actions': [],
    };
    final first = <String, dynamic>{
      ...south,
      'id': 'stop-a',
      'order_id': 'order-a',
      'position': 1,
      'lines': [
        {'sku': 'M', 'name': 'Манты', 'quantity': 2, 'unit': 'уп'},
      ],
    };
    final second = <String, dynamic>{
      ...south,
      'id': 'stop-b',
      'order_id': 'order-b',
      'position': 3,
      'lines': [
        {'sku': 'P', 'name': 'Пельмени', 'quantity': 3, 'unit': 'уп'},
      ],
    };
    final api = fakeApi((request) async {
      expect(request.headers['authorization'], 'Bearer staff-session');
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond({'role': 'expediter', 'sites': []});
        case '/api/v1/my/deliveries':
          return respond({
            'items': [
              first,
              {
                ...second,
                'id': 'stop-c',
                'site_id': 'north',
                'site_name': 'Северная точка',
                'position': 2,
              },
              second,
            ],
          });
        case '/api/v1/delivery-plans/route-a/sites/south':
          pointReads++;
          return respond({
            'site_name': 'Южная точка',
            'stops': [
              {
                ...first,
                'review': {
                  'required': !verified,
                  'fingerprint': revised ? 'new-snapshot' : 'old-snapshot',
                },
                'documents': <Json>[
                  {
                    'id': 'bill-a',
                    'kind_label': 'Накладная',
                    'number': revised ? 'НК-102' : 'НК-101',
                    'version': revised ? 2 : 1,
                    'status': 'available',
                    'status_label': 'Копия доступна',
                  },
                ],
              },
              {...second, 'documents': []},
            ],
          });
        case '/api/v1/deliveries/stop-a/documents/bill-a/versions/1/file':
          expect(request.headers['accept'], 'application/pdf');
          revised = true;
          return respond(
              {'code': 'document_changed', 'message': 'Документ обновился.'},
              409);
        case '/api/v1/deliveries/stop-a/review':
          expect(request.method, 'POST');
          expect(jsonDecode(request.body), {'fingerprint': 'new-snapshot'});
          verified = true;
          return respond({'required': false, 'fingerprint': 'new-snapshot'});
        default:
          fail('Unexpected request ${request.url}');
      }
    });
    await tester
        .pumpWidget(BarkadApp(api: api, store: MemorySession('staff-session')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Маршрут'));
    await tester.pumpAndSettle();
    expect(find.text('Южная точка'), findsOneWidget);
    expect(find.text('Северная точка'), findsOneWidget);
    await tester.tap(find.text('Южная точка'));
    await tester.pumpAndSettle();
    expect(find.textContaining('order-a'), findsOneWidget);
    expect(find.textContaining('order-b'), findsOneWidget);
    expect(find.textContaining('Манты'), findsOneWidget);
    expect(find.textContaining('Пельмени'), findsOneWidget);
    expect(find.text('Документы ещё не поступили.'), findsOneWidget);
    await tester.tap(find.text('Накладная № НК-101'));
    await tester.pumpAndSettle();
    expect(pointReads, 2);
    expect(find.text('Документ обновился.'), findsOneWidget);
    expect(find.text('Накладная № НК-101'), findsNothing);
    expect(find.text('Накладная № НК-102'), findsOneWidget);
    expect(find.textContaining('Версия 2'), findsOneWidget);
    final confirm = find.text('Подтвердить проверку');
    await tester.ensureVisible(confirm);
    await tester.tap(confirm);
    await tester.pumpAndSettle();
    expect(verified, isTrue);
    expect(find.text('Состав и документы проверены'), findsOneWidget);
  });
}
