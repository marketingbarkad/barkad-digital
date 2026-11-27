// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:barkad_digital/main.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, respond, retail, item;

void main() {
  testWidgets('inbox marks only the chosen event as read', (tester) async {
    var read = false;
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
        case '/api/v1/notifications':
          return respond({
            'items': [
              {
                'id': 7,
                'event': 'confirm',
                'label': 'Заказ подтверждён',
                'read': read
              },
            ]
          });
        case '/api/v1/notifications/7/read':
          expect(request.method, 'POST');
          read = true;
          return respond({'id': 7, 'read': true});
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester
        .pumpWidget(BarkadApp(api: api, store: MemorySession('session')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Профиль'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Уведомления'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Заказ подтверждён'));
    await tester.pumpAndSettle();
    expect(read, isTrue);
    expect(find.text('Прочитано'), findsOneWidget);
  });

  testWidgets('campaign notice opens without an order and can be marked read',
      (tester) async {
    const id = 'campaign-5072ab0a-1f6b-4a39-946a-4bc06e7562f7';
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond(retail);
        case '/api/v1/content/home':
          return respond({'blocks': [], 'categories': []});
        case '/api/v1/catalog/products':
          return respond({'items': []});
        case '/api/v1/notifications':
          return respond({
            'items': [
              {
                'id': id,
                'event': 'marketing',
                'label': 'Новинки',
                'message': 'Откройте новый каталог',
                'order_id': null,
                'read': false,
              },
            ],
          });
        case '/api/v1/notifications/$id/read':
          expect(request.method, 'POST');
          return respond({'id': id, 'read': true});
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(BarkadApp(api: api, store: MemorySession('session')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Профиль'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Уведомления'));
    await tester.pumpAndSettle();
    expect(find.text('Откройте новый каталог'), findsOneWidget);
    await tester.tap(find.text('Новинки'));
    await tester.pumpAndSettle();
    expect(find.text('Прочитано'), findsOneWidget);
  });

  testWidgets('reorder shows price and availability changes before checkout',
      (tester) async {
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
              {'id': 'order', 'status': 'fulfilled', 'total_minor': 12990}
            ]
          });
        case '/api/v1/orders/order':
          return respond({
            'address': 'Бишкек',
            'total_minor': 12990,
            'status': 'fulfilled',
            'lines': [
              {'name': 'Манты', 'quantity': 1}
            ]
          });
        case '/api/v1/orders/order/repeat':
          return respond({
            'site_id': null,
            'items': [
              {
                ...item,
                'quantity': 1,
                'changes': ['price_changed']
              },
              {
                'sku': 'old',
                'name': 'Пельмени',
                'quantity': 1,
                'multiple': 1,
                'available': 0,
                'unit_price_minor': null,
                'changes': ['product_unavailable']
              },
            ]
          });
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
    await tester.tap(find.text('Повторить заказ'));
    await tester.pumpAndSettle();
    expect(find.textContaining('изменилась цена'), findsOneWidget);
    expect(find.textContaining('товар снят с продажи'), findsOneWidget);
    await tester.tap(find.text('Заменить корзину'));
    await tester.pumpAndSettle();
    expect(find.text('Корзина (1)'), findsOneWidget);
    expect(find.byType(Scaffold), findsOneWidget);
  });
}
