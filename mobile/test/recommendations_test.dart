import 'dart:convert';

import 'package:barkad_digital/main.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, item, respond, retail;

void main() {
  testWidgets('home recommendation adds through the shared cart',
      (tester) async {
    FlutterSecureStorage.setMockInitialValues({});
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(390, 1000);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.view.resetPhysicalSize);
    var quantity = 1;
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond({...retail, 'account_id': 42, 'cart_sync': true});
        case '/api/v1/content/home':
          return respond({
            'categories': [],
            'blocks': [],
            'recommendations': [
              {
                ...item,
                'name': 'Тыквенные манты',
                'sku': 'REC-M',
                'unit_price_minor': 32900
              }
            ]
          });
        case '/api/v1/catalog/products':
          return respond({'items': []});
        case '/api/v1/cart':
          if (request.method == 'POST') {
            expect(jsonDecode(request.body), {
              'action': 'add_product',
              'sku': 'REC-M',
              'version': quantity,
              'delta': 1,
              'expected_unit_price_minor': 32900
            });
            quantity++;
          }
          return respond({
            'version': quantity,
            'lines': [
              {'sku': 'REC-M', 'name': 'Тыквенные манты', 'quantity': quantity}
            ]
          });
        default:
          throw StateError('Unexpected: ${request.url}');
      }
    });
    addTearDown(api.close);
    await tester.pumpWidget(BarkadApp(api: api, store: MemorySession('buyer')));
    await tester.pumpAndSettle();
    final block = find.byKey(const Key('recommendations'));
    expect(block, findsOneWidget);
    final plus = find.descendant(
        of: block, matching: find.byTooltip('Добавить в корзину'));
    await tester.ensureVisible(plus);
    await tester.tap(plus);
    await tester.pumpAndSettle();
    expect(quantity, 2);
    await tester.tap(find.text('Корзина').last);
    await tester.pumpAndSettle();
    expect(find.text('Тыквенные манты'), findsOneWidget);
    expect(find.textContaining('Количество: 2'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });
}
