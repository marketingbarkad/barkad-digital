import 'dart:convert';

// ignore_for_file: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:barkad_digital/main.dart';
import 'journeys_test.dart' show fakeApi, item, MemorySession, respond, retail;

void main() {
  testWidgets(
      'retail cart survives restart per account and clears on acceptance',
      (tester) async {
    FlutterSecureStorage.setMockInitialValues({});
    var account = 101;
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond({...retail, 'account_id': account});
        case '/api/v1/content/home':
          return respond({'blocks': [], 'categories': []});
        case '/api/v1/catalog/products':
          return respond({
            'items': [item]
          });
        case '/api/v1/cart/quote':
          expect(jsonDecode(request.body)['lines'], [
            {'sku': 'TEST', 'quantity': 2}
          ]);
          return respond({'quote': 'live-quote', 'total_minor': 26000});
        case '/api/v1/orders':
          expect(request.headers['idempotency-key'], isNotEmpty);
          return respond({'id': 'accepted-cart'}, 201);
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    final session = MemorySession('session');

    Future<void> restart() async {
      await tester.pumpWidget(const SizedBox.shrink());
      await tester.pumpAndSettle();
      await tester.pumpWidget(BarkadApp(api: api, store: session));
      await tester.pumpAndSettle();
    }

    Future<void> openCart() async {
      await tester.tap(find.text('Корзина'));
      await tester.pumpAndSettle();
    }

    await restart();
    await tester.tap(find.text('Каталог'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Добавить в корзину'));
    await tester.tap(find.byTooltip('Добавить в корзину'));
    await tester.pumpAndSettle();

    await restart();
    await openCart();
    expect(find.text('Манты'), findsOneWidget);
    expect(find.text('Оформить заказ'), findsOneWidget);

    account = 202;
    await restart();
    await openCart();
    expect(find.text('Корзина пуста.'), findsOneWidget);

    account = 101;
    await restart();
    await openCart();
    await tester.tap(find.text('Оформить заказ'));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.widgetWithText(TextField, 'Адрес доставки'), 'Бишкек');
    await tester.tap(find.text('Рассчитать'));
    await tester.pumpAndSettle();
    expect(find.text('К оплате 260,00 сом'), findsOneWidget);
    final confirm = find.text('Подтвердить заказ');
    await tester.scrollUntilVisible(confirm.hitTestable(), 100,
        scrollable: find.byType(Scrollable).first);
    await tester.tap(confirm);
    await tester.pumpAndSettle();
    expect(find.text('Заказ принят'), findsOneWidget);

    await restart();
    await openCart();
    expect(find.text('Корзина пуста.'), findsOneWidget);
  });

  testWidgets('wholesale carts restore independently for each ordering site',
      (tester) async {
    FlutterSecureStorage.setMockInitialValues({});
    var catalogAvailable = true;
    var pricesReachable = true;
    var price = 13000;
    var multiple = 2;
    final refreshedSites = <String>[];
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond({
            'account_id': 301,
            'role': 'partner',
            'sites': [
              {'id': 'site-a', 'company': 'Тест', 'name': 'Первый магазин'},
              {'id': 'site-b', 'company': 'Тест', 'name': 'Второй магазин'},
            ],
          });
        case '/api/v1/catalog/products':
          final filters = request.url.queryParametersAll;
          if (filters['sku'] case final skus?) {
            expect(skus, ['TEST']);
            refreshedSites.add(filters['site_id']!.single);
            if (!pricesReachable) return respond({}, 503);
          }
          return respond({
            'items': [
              if (catalogAvailable)
                {...item, 'multiple': multiple, 'unit_price_minor': price}
            ]
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    final session = MemorySession('partner');

    Future<void> restart() async {
      await tester.pumpWidget(const SizedBox.shrink());
      await tester.pumpAndSettle();
      await tester.pumpWidget(BarkadApp(api: api, store: session));
      await tester.pumpAndSettle();
    }

    await restart();
    await tester.tap(find.text('Каталог'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Добавить в корзину'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Добавить в корзину'));
    await tester.pumpAndSettle();
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Тест · Второй магазин').last);
    await tester.pumpAndSettle();
    expect(find.text('Корзина (0)'), findsOneWidget);
    await tester.tap(find.byTooltip('Добавить в корзину'));
    await tester.pumpAndSettle();

    await restart();
    await tester.tap(find.text('Каталог'));
    await tester.pumpAndSettle();
    expect(find.text('Корзина (1)'), findsOneWidget);
    expect(find.text('4'), findsOneWidget);
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Тест · Второй магазин').last);
    await tester.pumpAndSettle();
    expect(find.text('Корзина (1)'), findsOneWidget);
    expect(find.text('2'), findsOneWidget);

    price = 17500;
    multiple = 3;
    await restart();
    await tester.tap(find.text('Корзина (1)'));
    await tester.pumpAndSettle();
    expect(refreshedSites, isNotEmpty);
    expect(refreshedSites.last, 'site-a');
    expect(find.text('175,00 сом / уп.'), findsOneWidget);
    expect(find.text('Количество: 4 · кратность заказа: 3'), findsOneWidget);
    expect(find.text('Исправьте количество или уберите недоступные товары.'),
        findsOneWidget);
    final checkout = find.widgetWithText(FilledButton, 'Оформить заказ');
    expect(tester.widget<FilledButton>(checkout).onPressed, isNull);

    await tester.tap(find.text('Изменить количество на 3'));
    await tester.pumpAndSettle();
    expect(find.text('3'), findsOneWidget);
    expect(tester.widget<FilledButton>(checkout).onPressed, isNotNull);

    expect(find.text('Сумма товаров'), findsOneWidget);
    expect(find.text('525,00 сом'), findsOneWidget);

    multiple = 4;
    await restart();
    await tester.tap(find.text('Корзина (1)'));
    await tester.pumpAndSettle();
    expect(tester.widget<FilledButton>(checkout).onPressed, isNull);
    await tester.tap(find.text('Изменить количество на 4'));
    await tester.pumpAndSettle();
    expect(find.text('700,00 сом'), findsOneWidget);
    expect(tester.widget<FilledButton>(checkout).onPressed, isNotNull);

    pricesReachable = false;
    await restart();
    await tester.tap(find.text('Корзина (1)'));
    await tester.pumpAndSettle();
    expect(find.text('Количество: 4 · цена при расчёте'), findsOneWidget);
    expect(find.text('Сумма уточнится при расчёте заказа.'), findsOneWidget);
    expect(find.text('700,00 сом'), findsNothing);
    expect(tester.widget<FilledButton>(checkout).onPressed, isNotNull);

    pricesReachable = true;
    catalogAvailable = false;
    await restart();
    await tester.tap(find.text('Корзина (1)'));
    await tester.pumpAndSettle();
    expect(find.text('Манты'), findsOneWidget);
    expect(find.text('Товар недоступен для этой точки.'), findsOneWidget);
    expect(find.text('700,00 сом'), findsNothing);
    expect(tester.widget<FilledButton>(checkout).onPressed, isNull);
    await tester.tap(find.byTooltip('Убрать товар'));
    await tester.pumpAndSettle();
    expect(find.text('Корзина пуста.'), findsOneWidget);
    await restart();
    expect(find.text('Корзина (0)'), findsOneWidget);
  });
}
