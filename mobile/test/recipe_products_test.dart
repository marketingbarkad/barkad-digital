import 'dart:convert';

import 'package:barkad_digital/main.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, item, respond, retail;

void main() {
  testWidgets(
      'buyer opens a Kyrgyz recipe and adds its linked product to the shared cart',
      (tester) async {
    FlutterSecureStorage.setMockInitialValues({});
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(390, 920);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.view.resetPhysicalSize);
    const id = 'ed6f6c02-8f06-47c0-bd1d-ba9663fd97e4';
    final product = {
      ...item,
      'id': id,
      'sku': 'RCP-MANTI',
      'name': 'Буу мантысы',
      'unit_price_minor': 35900
    };
    final queries = <Map<String, String>>[];
    var quantity = 0;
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
          return respond({'items': []});
        case '/api/v1/content/public':
          queries.add(request.url.queryParameters);
          return respond({
            'items': [
              {
                'kind': 'recipe',
                'title': 'Мантыны даярдоо',
                'body': 'Бууга бышырыңыз.',
                'products': [product]
              }
            ]
          });
        case '/api/v1/catalog/products/$id':
          expect(request.url.queryParameters['language'], 'ky');
          return respond(product);
        case '/api/v1/cart':
          if (request.method == 'POST') {
            expect(jsonDecode(request.body), {
              'action': 'add_product',
              'sku': 'RCP-MANTI',
              'delta': 1,
              'version': quantity
            });
            quantity++;
          }
          return respond({
            'version': quantity,
            'lines': [
              if (quantity > 0)
                {
                  'sku': 'RCP-MANTI',
                  'name': 'Буу мантысы',
                  'quantity': quantity
                }
            ]
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(BarkadApp(api: api, store: MemorySession('buyer')));
    await tester.pumpAndSettle();
    final publications =
        find.widgetWithText(OutlinedButton, 'Жаңылыктар жана рецепттер');
    await tester.ensureVisible(publications);
    await tester.tap(publications);
    await tester.pumpAndSettle();
    expect(queries.last['language'], 'ky');
    final recipes = find.widgetWithText(FilterChip, 'Рецепттер');
    await tester.tap(recipes);
    await tester.pumpAndSettle();
    expect(queries.last['kind'], 'recipe');
    await tester.tap(find.text('Мантыны даярдоо'));
    await tester.pumpAndSettle();
    expect(find.text('Бууга бышырыңыз.'), findsOneWidget);
    await tester.tap(find.text('Буу мантысы'));
    await tester.pumpAndSettle();
    expect(find.text('359,00 сом / уп.'), findsOneWidget);
    final add = find.widgetWithText(FilledButton, 'Себетке кошуу');
    await tester.ensureVisible(add);
    await tester.tap(add);
    await tester.pumpAndSettle();
    expect(quantity, 1);
    await tester.tap(find.widgetWithText(TextButton, 'Себетке өтүү'));
    await tester.pumpAndSettle();
    expect(find.text('Буу мантысы'), findsOneWidget);
    expect(find.textContaining('Саны: 1'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });
}
