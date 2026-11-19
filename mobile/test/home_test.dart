// ignore_for_file: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:barkad_digital/main.dart';
import 'journeys_test.dart' show MemorySession, fakeApi, respond;

void main() {
  testWidgets('buyer home opens first and shares the cart across the four tabs',
      (tester) async {
    final product = {
      'sku': 'DINNER',
      'name': 'Манты для ужина',
      'description': '',
      'category': 'Заморозка',
      'unit_price_minor': 24900,
      'unit': 'уп.',
      'available': 8,
      'multiple': 1,
    };
    String? filteredCategory;
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond({'role': 'customer', 'sites': []});
        case '/api/v1/content/home':
          expect(request.url.queryParameters['channel'], 'mobile');
          return respond({
            'categories': ['Заморозка'],
            'blocks': [
              {
                'type': 'banner',
                'title': 'Домашний обед',
                'body': 'На каждый день',
                'target': 'catalog',
                'button_label': 'К покупкам'
              },
              {
                'type': 'collection',
                'title': 'Подборка к ужину',
                'body': '',
                'products': [product]
              },
            ],
          });
        case '/api/v1/catalog/products':
          filteredCategory = request.url.queryParameters['category'];
          return respond({
            'items': [product]
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(BarkadApp(api: api, store: MemorySession('buyer')));
    await tester.pumpAndSettle();
    final tabs = find.byType(NavigationBar);
    expect(tabs, findsOneWidget);
    expect(find.text('Домашний обед'), findsOneWidget);
    expect(find.text('Подборка к ужину'), findsOneWidget);
    await tester.ensureVisible(find.byTooltip('Добавить в корзину'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Добавить в корзину'));
    await tester.pumpAndSettle();
    await tester.tap(find.descendant(of: tabs, matching: find.text('Корзина')));
    await tester.pumpAndSettle();
    expect(find.text('Манты для ужина'), findsOneWidget);
    expect(find.text('Оформить заказ'), findsOneWidget);
    await tester.tap(find.descendant(of: tabs, matching: find.text('Каталог')));
    await tester.pumpAndSettle();
    expect(find.text('Манты для ужина'), findsOneWidget);
    await tester.tap(find.descendant(of: tabs, matching: find.text('Профиль')));
    await tester.pumpAndSettle();
    expect(find.text('Настройки профиля'), findsOneWidget);
    await tester.tap(find.descendant(of: tabs, matching: find.text('Главная')));
    await tester.pumpAndSettle();
    expect(find.text('Домашний обед'), findsOneWidget);
    final chip = find.widgetWithText(ActionChip, 'Заморозка');
    await tester.ensureVisible(chip);
    await tester.pumpAndSettle();
    await tester.tap(chip);
    await tester.pumpAndSettle();
    expect(filteredCategory, 'Заморозка');
  });
}
