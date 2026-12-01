import 'dart:convert';

import 'package:barkad_digital/main.dart';
import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, respond;

void main() {
  testWidgets('lost delivery reply survives restart for the same courier',
      (tester) async {
    FlutterSecureStorage.setMockInitialValues({});
    final sent = <({String? key, String body})>[];
    var offlineList = false;
    final api = fakeApi((request) async {
      final session = request.headers['authorization'];
      final other = session == 'Bearer other';
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond({'role': 'courier', 'account_id': other ? 42 : 41});
        case '/api/v1/my/deliveries':
          if (offlineList) throw Exception('Сеть недоступна');
          return respond({
            'items': other
                ? []
                : [
                    {
                      'id': 'stop',
                      'version': sent.isEmpty ? 4 : 5,
                      'status': sent.isEmpty ? 'collected' : 'in_transit',
                      'address': 'Учебный адрес',
                      'actions': sent.isEmpty ? ['depart'] : []
                    }
                  ]
          });
        case '/api/v1/deliveries/stop/actions':
          sent.add(
              (key: request.headers['idempotency-key'], body: request.body));
          if (sent.length == 1) throw Exception('Ответ потерян');
          expect(session, 'Bearer renewed');
          offlineList = false;
          return respond({'status': 'in_transit'});
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);

    Future<void> open(String token) async {
      await tester.pumpWidget(const SizedBox.shrink());
      await tester.pumpAndSettle();
      await tester.pumpWidget(BarkadApp(api: api, store: MemorySession(token)));
      await tester.pumpAndSettle();
    }

    final retry = find.text('Проверить результат отправки');
    await open('original');
    await tester.tap(find.text('Выехать'));
    await tester.pumpAndSettle();
    expect(retry, findsOneWidget);
    expect(sent.single.key, isNotEmpty);
    expect(jsonDecode(sent.single.body), {'version': 4, 'action': 'depart'});

    await open('other');
    expect(retry, findsNothing);
    expect(sent, hasLength(1));
    offlineList = true;
    await open('renewed');
    expect(retry, findsOneWidget);
    expect(sent, hasLength(1));
    await tester.tap(retry);
    await tester.pumpAndSettle();
    expect(sent, [sent.first, sent.first]);
    expect(retry, findsNothing);
    expect(find.text('Учебный адрес'), findsOneWidget);
    await open('renewed');
    expect(retry, findsNothing);
    expect(sent, hasLength(2));
  });
}
