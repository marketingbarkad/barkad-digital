import 'dart:convert';

import 'package:barkad_digital/main.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, item, respond, retail;

void main() {
  testWidgets('buyer opens localized product details and adds to shared cart',
      (tester) async {
    FlutterSecureStorage.setMockInitialValues({});
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(390, 844);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.view.resetPhysicalSize);
    const id = 'ed6f6c02-8f06-47c0-bd1d-ba9663fd97e4';
    final product = {...item, 'id': id, 'name': 'Ашкабак мантысы'};
    var quantity = 1;
    var version = 2;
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
          return respond({'categories': [], 'blocks': []});
        case '/api/v1/catalog/products':
          return respond({
            'items': [product]
          });
        case '/api/v1/catalog/products/$id':
          expect(request.url.queryParameters['language'], 'ky');
          return respond({
            ...product,
            'characteristics': {
              'ingredients': 'Ашкабак жана камыр',
              'storage': 'При −18 °C'
            }
          });
        case '/api/v1/cart':
          if (request.method == 'POST') {
            expect(jsonDecode(request.body), {
              'version': version,
              'sku': 'TEST',
              'action': 'add_product',
              'delta': 1
            });
            quantity++;
            version++;
          }
          return respond({
            'version': version,
            'lines': [
              {'sku': 'TEST', 'name': 'Ашкабак мантысы', 'quantity': quantity}
            ]
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(BarkadApp(api: api, store: MemorySession('buyer')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Каталог'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Ашкабак мантысы'));
    await tester.pumpAndSettle();
    expect(find.text('Курамы'), findsOneWidget);
    expect(find.text('Ашкабак жана камыр'), findsOneWidget);
    expect(find.text('При −18 °C'), findsOneWidget);
    expect(find.text('Азыктык баалуулугу'), findsNothing);
    final add = find.widgetWithText(FilledButton, 'Себетке кошуу');
    await tester.ensureVisible(add);
    await tester.tap(add);
    await tester.pumpAndSettle();
    expect(find.text('Себетте: 2'), findsOneWidget);
    final openCart = find.widgetWithText(TextButton, 'Себетке өтүү');
    await tester.ensureVisible(openCart);
    await tester.tap(openCart);
    await tester.pumpAndSettle();
    expect(find.textContaining('Саны: 2'), findsOneWidget);
    expect(quantity, 2);
    await tester.pumpWidget(const SizedBox.shrink());
  });
}
