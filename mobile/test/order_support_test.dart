import 'dart:convert';

// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:barkad_digital/main.dart';
import 'journeys_test.dart' show MemorySession, fakeApi, respond, retail, item;

void main() {
  testWidgets(
      'order detail submits a cancellation request with a stable operation key',
      (tester) async {
    var asked = false;
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond(retail);
        case '/api/v1/content/home':
          return respond({'blocks': [], 'categories': []});
        case '/api/v1/catalog/products':
          return respond({
            'items': [item]
          });
        case '/api/v1/orders':
          return respond({
            'items': [
              {'id': 'order', 'status': 'accepted', 'total_minor': 12990}
            ]
          });
        case '/api/v1/orders/order':
          return respond({
            'address': 'Бишкек',
            'total_minor': 12990,
            'version': 3,
            'status': 'accepted',
            'can_request_cancellation': true,
            'lines': []
          });
        case '/api/v1/orders/order/cancel':
          expect(request.headers['idempotency-key'], isNotEmpty);
          final fields = jsonDecode(request.body);
          expect(fields, {'version': 3, 'reason': 'Изменился адрес'});
          asked = true;
          return respond({'id': 'cancel-id', 'status': 'pending_review'}, 202);
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester
        .pumpWidget(BarkadApp(api: api, store: MemorySession('session')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Профиль'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Заказы'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('order'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Запросить отмену'));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.widgetWithText(TextField, 'Причина'), 'Изменился адрес');
    await tester.pumpAndSettle();
    await tester.tap(find.text('Отправить запрос'));
    await tester.pumpAndSettle();
    expect(asked, isTrue);
    expect(find.text('Запрос на отмену принят.'), findsOneWidget);
  });

  testWidgets('customer can save and remove a favorite', (tester) async {
    var favorite = false;
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond(retail);
        case '/api/v1/content/home':
          return respond({'blocks': [], 'categories': []});
        case '/api/v1/catalog/products':
          return respond({
            'items': [item]
          });
        case '/api/v1/me/profile':
          return respond({
            'name': '',
            'language': 'ru',
            'marketing_opt_in': false,
            'version': 1
          });
        case '/api/v1/me/favorites':
          if (request.method == 'POST') {
            final fields = jsonDecode(request.body);
            expect(fields['sku'], 'TEST');
            favorite = fields['selected'] as bool;
          }
          return respond({
            'items': favorite ? [item] : []
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester
        .pumpWidget(BarkadApp(api: api, store: MemorySession('session')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Каталог'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('В избранное'));
    await tester.pumpAndSettle();
    expect(favorite, isTrue);
    await tester.tap(find.text('Профиль'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Избранное'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Убрать из избранного'));
    await tester.pumpAndSettle();
    expect(favorite, isFalse);
  });
}
