import 'dart:convert';

import 'package:barkad_digital/main.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, item, respond, retail;

void main() {
  testWidgets(
      'buyer home shows live and withdrawn purchases and preserves the shared basket',
      (tester) async {
    FlutterSecureStorage.setMockInitialValues({});
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(390, 900);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.view.resetPhysicalSize);
    var bought = false;
    final product = {
      ...item,
      'id': 'ed6f6c02-8f06-47c0-bd1d-ba9663fd97e4',
      'sku': 'BUY-A',
      'name': 'Буудагы манты',
      'unit_price_minor': 32900,
      'previous_unit_price_minor': 24900,
      'withdrawn': false
    };
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond({
            ...retail,
            'language': 'ky',
            'account_id': 42,
            'cart_sync': true
          });
        case '/api/v1/content/home':
          expect(request.url.queryParameters['language'], 'ky');
          return respond({
            'categories': [],
            'blocks': [],
            'buy_again': [
              product,
              {
                'sku': 'BUY-B',
                'name': 'Снятый товар',
                'available': 0,
                'withdrawn': true,
                'unit_price_minor': null,
                'previous_unit_price_minor': 15000
              }
            ]
          });
        case '/api/v1/catalog/products':
          return respond({'items': []});
        case '/api/v1/cart':
          if (request.method == 'POST') {
            expect(jsonDecode(request.body), {
              'version': 1,
              'sku': 'BUY-A',
              'action': 'add_product',
              'delta': 1,
              'expected_unit_price_minor': 32900
            });
            bought = true;
          }
          return respond({
            'version': bought ? 2 : 1,
            'lines': [
              {'sku': 'BUY-X', 'name': 'В корзине ранее', 'quantity': 2},
              if (bought)
                {'sku': 'BUY-A', 'name': 'Буудагы манты', 'quantity': 1}
            ]
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(BarkadApp(api: api, store: MemorySession('buyer')));
    await tester.pumpAndSettle();
    final block = find.byKey(const Key('buy-again'));
    await tester.scrollUntilVisible(block, 200,
        scrollable: find.byType(Scrollable).first);
    expect(find.descendant(of: block, matching: find.text('Кайра сатып алуу')),
        findsOneWidget);
    expect(find.descendant(of: block, matching: find.text('329,00 сом / уп.')),
        findsOneWidget);
    expect(
        find.descendant(of: block, matching: find.textContaining('249,00 сом')),
        findsOneWidget);
    expect(find.descendant(of: block, matching: find.text('Снятый товар')),
        findsOneWidget);
    expect(
        find.descendant(
            of: block, matching: find.text('Товар сатуудан алынды')),
        findsOneWidget);
    final add =
        find.descendant(of: block, matching: find.byTooltip('Себетке кошуу'));
    expect(add, findsOneWidget);
    await tester.ensureVisible(add);
    await tester.tap(add);
    await tester.pumpAndSettle();
    expect(bought, isTrue);
    await tester.tap(find.text('Себет'));
    await tester.pumpAndSettle();
    expect(find.text('В корзине ранее'), findsOneWidget);
    expect(find.text('Буудагы манты'), findsOneWidget);
    expect(find.textContaining('Саны: 2'), findsOneWidget);
    expect(find.textContaining('Саны: 1'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });
}
