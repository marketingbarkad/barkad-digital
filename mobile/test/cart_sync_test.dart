import 'dart:convert';

import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import 'package:barkad_digital/main.dart';
import 'journeys_test.dart' show MemorySession, fakeApi, item, respond, retail;

void main() {
  testWidgets('retail cart shows current line prices and a complete subtotal',
      (tester) async {
    FlutterSecureStorage.setMockInitialValues({});
    var quantity = 2;
    var price = 14550;
    var version = 1;
    var unknownLine = true;
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond({...retail, 'account_id': 1, 'cart_sync': true});
        case '/api/v1/content/home':
          return respond({'blocks': [], 'categories': []});
        case '/api/v1/catalog/products':
          return respond({
            'items': [item]
          });
        case '/api/v1/cart':
          if (request.method == 'POST') {
            final change = jsonDecode(request.body) as Map<String, dynamic>;
            expect(change['version'], version);
            if (change['sku'] == 'MISSING') {
              unknownLine = false;
            } else {
              quantity += change['delta'] as int;
              price = 15000;
            }
            version++;
          }
          return respond({
            'version': version,
            'lines': [
              {
                'sku': 'TEST',
                'name': 'Манты',
                'quantity': quantity,
                'unit_price_minor': price,
              },
              if (unknownLine)
                {'sku': 'MISSING', 'name': 'Недоступный товар', 'quantity': 1},
            ],
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(BarkadApp(api: api, store: MemorySession('local')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Корзина'));
    await tester.pumpAndSettle();
    expect(find.text('Цена за единицу: 145,50 сом'), findsOneWidget);
    expect(find.text('Сумма позиции: 291,00 сом'), findsOneWidget);
    expect(find.text('Сумма уточнится при расчёте заказа.'), findsOneWidget);
    expect(find.text('291,00 сом'), findsNothing);

    await tester.tap(find.byTooltip('Убрать товар').last);
    await tester.pumpAndSettle();
    expect(find.text('Предварительная сумма товаров'), findsOneWidget);
    expect(find.text('291,00 сом'), findsOneWidget);

    await tester.tap(find.byTooltip('Увеличить количество'));
    await tester.pumpAndSettle();
    expect(find.text('Цена за единицу: 150,00 сом'), findsOneWidget);
    expect(find.text('Сумма позиции: 450,00 сом'), findsOneWidget);
    expect(find.text('450,00 сом'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  for (final (tooltip, delta) in const [
    ('Уменьшить количество', -1),
    ('Увеличить количество', 1),
  ]) {
    testWidgets('synced cart line adjusts by $delta after a version conflict',
        (tester) async {
      FlutterSecureStorage.setMockInitialValues({});
      var version = 0;
      var quantity = 0;
      var writes = 0;
      var conflict = true;

      final api = fakeApi((request) async {
        switch (request.url.path) {
          case '/api/v1/me/contexts':
            return respond({...retail, 'account_id': 1, 'cart_sync': true});
          case '/api/v1/catalog/products':
            return respond({
              'items': [item]
            });
          case '/api/v1/content/home':
            return respond({'blocks': [], 'categories': []});
          case '/api/v1/cart':
            if (request.method == 'POST') {
              final change = jsonDecode(request.body) as Map<String, dynamic>;
              expect(change['action'], 'adjust');
              expect(change['sku'], 'TEST');
              expect(change['delta'], delta);
              writes++;
              if (conflict) {
                conflict = false;
                quantity++;
                return respond(
                    {'code': 'version_conflict', 'current_version': ++version},
                    409);
              }
              expect(change['version'], version);
              quantity += delta;
              version++;
            }
            return respond({
              'version': version,
              'lines': [
                if (quantity > 0)
                  {'sku': 'TEST', 'name': 'Манты', 'quantity': quantity}
              ]
            });
        }
        throw StateError('Unexpected request: ${request.url}');
      });
      addTearDown(api.close);
      await tester
          .pumpWidget(BarkadApp(api: api, store: MemorySession('local')));
      await tester.pumpAndSettle();
      version = 1;
      quantity = 2;
      await tester.tap(find.text('Корзина'));
      await tester.pumpAndSettle();
      expect(find.text('Манты'), findsOneWidget);
      expect(find.textContaining('Количество: 2'), findsOneWidget);
      final quantityControl = find.byTooltip(tooltip);
      expect(quantityControl, findsOneWidget);
      await tester.tap(quantityControl);
      await tester.pumpAndSettle();
      expect(find.textContaining('Количество: ${3 + delta}'), findsOneWidget);
      expect(writes, 2);
      expect(version, 3);
      await tester.pumpWidget(const SizedBox.shrink());
    });
  }
}
