import 'dart:convert';

import 'package:barkad_digital/api.dart';
import 'package:barkad_digital/main.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, respond;

void main() {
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
