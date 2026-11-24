import 'dart:convert';

import 'package:barkad_digital/main.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, item, respond, retail;

void main() {
  testWidgets('Kyrgyz category, search and server cart keep the original SKU',
      (tester) async {
    FlutterSecureStorage.setMockInitialValues({});
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(390, 844);
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    var quantity = 0;
    String? filter;
    String? search;
    final product = {
      ...item,
      'sku': 'MNT-007',
      'name': 'Ашкабак мантысы',
      'description': 'Бууга бышырыңыз.',
      'category': 'Полуфабрикаты',
      'category_label': 'Жарым фабрикаттар',
    };
    final api = fakeApi((request) async {
      final query = request.url.queryParameters;
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond({
            ...retail,
            'language': 'ky',
            'account_id': 42,
            'cart_sync': true
          });
        case '/api/v1/content/home':
          return respond({
            'categories': ['Полуфабрикаты'],
            'category_items': [
              {'key': 'Полуфабрикаты', 'label': 'Жарым фабрикаттар'},
            ],
            'blocks': [],
          });
        case '/api/v1/catalog/products':
          expect(query['language'], 'ky');
          filter = query['category'];
          search = query['q'];
          return respond({
            'items': [product]
          });
        case '/api/v1/cart':
          expect(request.headers['accept-language'], 'ky');
          if (request.method == 'POST') {
            final change = jsonDecode(request.body);
            expect(change['sku'], 'MNT-007');
            expect(change['delta'], 1);
            quantity++;
          }
          return respond({
            'version': quantity,
            'lines': [
              if (quantity > 0)
                {
                  'sku': 'MNT-007',
                  'name': 'Ашкабак мантысы',
                  'quantity': quantity
                },
            ],
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(BarkadApp(api: api, store: MemorySession('buyer')));
    await tester.pumpAndSettle();
    final category = find.widgetWithText(ActionChip, 'Жарым фабрикаттар');
    await tester.scrollUntilVisible(category, 200,
        scrollable: find.byType(Scrollable).first);
    await tester.tap(category);
    await tester.pumpAndSettle();
    expect(filter, 'Полуфабрикаты');
    expect(find.text('Бууга бышырыңыз.'), findsOneWidget);
    await tester.enterText(find.byType(TextField), 'АШКАБАК');
    await tester.tap(find.byTooltip('Издөө'));
    await tester.pumpAndSettle();
    expect(search, 'АШКАБАК');
    await tester.tap(find.byTooltip('Себетке кошуу'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Себет'));
    await tester.pumpAndSettle();
    expect(find.text('Ашкабак мантысы'), findsOneWidget);
    expect(quantity, 1);
    await tester.pumpWidget(const SizedBox.shrink());
  });
}
