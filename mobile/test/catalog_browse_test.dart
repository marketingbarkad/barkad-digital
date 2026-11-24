import 'package:barkad_digital/main.dart';
import 'package:barkad_digital/product_details.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, item, respond, retail;

void main() {
  testWidgets(
      'catalog keeps search, collection, availability and sort after product routes',
      (tester) async {
    FlutterSecureStorage.setMockInitialValues({});
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(390, 844);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.view.resetPhysicalSize);
    const firstId = 'ed6f6c02-8f06-47c0-bd1d-ba9663fd97e4';
    const secondId = 'ed6f6c02-8f06-47c0-bd1d-ba9663fd97e5';
    final first = {...item, 'id': firstId, 'name': 'Тыквенные манты'};
    final second = {
      ...item,
      'id': secondId,
      'name': 'Манты с мясом',
      'sku': 'TEST-2'
    };
    final catalogQueries = <Map<String, String>>[];
    final api = fakeApi((request) async {
      final query = request.url.queryParameters;
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond(retail);
        case '/api/v1/content/home':
          return respond({'categories': [], 'blocks': []});
        case '/api/v1/catalog/products':
          catalogQueries.add(query);
          return respond({
            'items': [first]
          });
        case '/api/v1/catalog/products/$firstId':
          return respond({
            ...first,
            'related_products': [second]
          });
        case '/api/v1/catalog/products/$secondId':
          return respond(second);
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(BarkadApp(api: api, store: MemorySession('buyer')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Каталог'));
    await tester.pumpAndSettle();
    final newItems = find.widgetWithText(ChoiceChip, 'Новинки');
    await tester.tap(newItems);
    await tester.pumpAndSettle();
    expect(catalogQueries.last['section'], 'new');
    final offers = find.widgetWithText(ChoiceChip, 'Акции');
    await tester.tap(offers);
    await tester.pumpAndSettle();
    final inStock = find.widgetWithText(FilterChip, 'В наличии');
    await tester.tap(inStock);
    await tester.pumpAndSettle();
    await tester.tap(find.text('По умолчанию'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('По популярности').last);
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField), 'манты');
    await tester.tap(find.byTooltip('Найти'));
    await tester.pumpAndSettle();
    expect(catalogQueries.last, containsPair('section', 'offers'));
    expect(catalogQueries.last, containsPair('sort', 'popular'));
    expect(catalogQueries.last, containsPair('in_stock', '1'));
    expect(catalogQueries.last, containsPair('q', 'манты'));
    expect(catalogQueries.last, containsPair('channel', 'mobile'));

    await tester.tap(find.text('Тыквенные манты'));
    await tester.pumpAndSettle();
    final related = find.widgetWithText(TextButton, 'Манты с мясом');
    await tester.ensureVisible(related);
    await tester.tap(related);
    await tester.pumpAndSettle();
    expect(find.byType(ProductDetailsScreen), findsOneWidget);
    expect(find.text('Манты с мясом'), findsOneWidget);
    final routes =
        Navigator.of(tester.element(find.byType(ProductDetailsScreen)));
    routes.pop();
    await tester.pumpAndSettle();
    routes.pop();
    await tester.pumpAndSettle();
    expect(tester.widget<FilterChip>(inStock).selected, isTrue);
    expect(tester.widget<ChoiceChip>(offers).selected, isTrue);
    expect(find.text('По популярности'), findsOneWidget);
    expect(tester.widget<TextField>(find.byType(TextField)).controller!.text,
        'манты');
    expect(find.text('Тыквенные манты'), findsOneWidget);
  });
}
