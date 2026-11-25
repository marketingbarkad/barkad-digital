import 'dart:convert';

import 'package:barkad_digital/main.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, item, respond, retail;

void main() {
  testWidgets(
      'Kyrgyz login, purchase and order history keep the account language',
      (tester) async {
    final store = MemorySession();
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/auth/challenges':
          return respond({'id': 'challenge', 'demo_code': '042100'});
        case '/api/v1/auth/verify':
          expect(jsonDecode(request.body)['language'], 'ky');
          return respond(
              {...retail, 'language': 'ky', 'token': 'local-session'});
        case '/api/v1/me/contexts':
          return respond({...retail, 'language': 'ky'});
        case '/api/v1/content/home':
          expect(request.url.queryParameters['language'], 'ky');
          return respond({'blocks': [], 'categories': []});
        case '/api/v1/catalog/products':
          return respond({
            'items': [item]
          });
        case '/api/v1/cart/quote':
          return respond({'quote': 'signed', 'total_minor': 12990});
        case '/api/v1/orders':
          if (request.method == 'POST') return respond({'id': 'order-ky'}, 201);
          return respond({
            'items': [
              {
                'id': 'order-ky',
                'status': 'accepted',
                'total_minor': 12990,
                'created_at': '2026-11-21T08:00:00Z',
              }
            ]
          });
        case '/api/v1/me/word-campaign':
          return respond({'campaign': null});
        case '/api/v1/me/referrals':
          return respond({'balance_minor': 0, 'entries': []});
        case '/api/v1/orders/order-ky':
          return respond({
            'address': 'Бишкек, Чүй 10',
            'total_minor': 12990,
            'lines': [
              {'name': 'Манты', 'quantity': 1}
            ]
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(BarkadApp(api: api, store: store));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Кыргызча'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Кирүү же баштоо'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField).first, '+996555010105');
    await tester.tap(find.text('Код суроо'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField).last, '042100');
    await tester.tap(find.text('Кирүү'));
    await tester.pumpAndSettle();
    expect(find.text('Үйдөгү даам'), findsOneWidget);
    await tester.tap(find.text('Каталог'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Себетке кошуу'));
    await tester.tap(find.text('Себет'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Буйрутма берүү'));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.widgetWithText(TextField, 'Жеткирүү дареги'), 'Бишкек, Чүй 10');
    await tester.tap(find.text('Эсептөө'));
    await tester.pumpAndSettle();
    expect(find.text('Төлөнө турган сумма 129,90 сом'), findsOneWidget);
    expect(find.text('Буйрутмаңыз'), findsOneWidget);
    final confirm = find.text('Буйрутманы ырастоо');
    await tester.scrollUntilVisible(confirm.hitTestable(), 100,
        scrollable: find.byType(Scrollable).first);
    await tester.tap(confirm);
    await tester.pumpAndSettle();
    expect(find.text('Буйрутма кабыл алынды'), findsOneWidget);
    await tester.tap(find.text('Даяр'));
    await tester.pumpAndSettle();

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pumpWidget(BarkadApp(api: api, store: store));
    await tester.pumpAndSettle();
    expect(find.text('Үйдөгү даам'), findsOneWidget);
    await tester.tap(find.text('Профиль'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Буйрутмалар'));
    await tester.pumpAndSettle();
    expect(find.text('Кабыл алынды'), findsOneWidget);
    expect(find.text('21.11.2026 14:00'), findsOneWidget);
    await tester.tap(find.text('order-ky'));
    await tester.pumpAndSettle();
    expect(find.text('Буйрутманын чоо-жайы'), findsOneWidget);
    expect(find.text('Бишкек, Чүй 10'), findsOneWidget);
    await tester.tap(find.byType(BackButton));
    await tester.pumpAndSettle();
    await tester.tap(find.byType(BackButton));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Акциялар жана бонустар'));
    await tester.pumpAndSettle();
    expect(find.text('Раунд азырынча ачыла элек.'), findsOneWidget);
    await tester.tap(find.text('Чакыруу бонустары'));
    await tester.pumpAndSettle();
    expect(find.text('Баланс: 0,00 сом'), findsOneWidget);
    expect(find.text('Операциялардын тарыхы'), findsOneWidget);
  });
}
