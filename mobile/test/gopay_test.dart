import 'dart:convert';

// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:barkad_digital/market.dart';
import 'package:barkad_digital/order_details.dart';

import 'journeys_test.dart' show fakeApi, respond, item;

void main() {
  testWidgets('delivered GoPay order shows the verified payment and total',
      (tester) async {
    final api = fakeApi((request) async {
      expect(request.method, 'GET');
      switch (request.url.path) {
        case '/api/v1/orders/pilot-b2c':
          return respond({
            'address': 'Бишкек, учебный адрес',
            'total_minor': 25980,
            'payment_method': 'gopay',
            'payment_status': 'test_paid',
            'exchange_status': 'acknowledged',
            'lines': [
              {'name': 'Манты', 'quantity': 2}
            ],
            'tracking': {
              'stage': 'delivered',
              'label': 'Заказ доставлен',
              'payment_label': 'Онлайн-оплата GoPay',
              'events': []
            }
          });
        case '/api/v1/orders/pilot-b2c/payment':
          return respond({'status': 'committed', 'amount_minor': 25980});
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
        home: OrderDetailsScreen(api: api, id: 'pilot-b2c')));
    await tester.pumpAndSettle();
    expect(find.text('Заказ доставлен'), findsOneWidget);
    expect(find.textContaining('259,80'), findsOneWidget);
    expect(find.text('× 2'), findsOneWidget);
    final confirmation = find.text('Тестовая оплата подтверждена.');
    await tester.scrollUntilVisible(confirmation, 250,
        scrollable: find.byType(Scrollable).first);
    await tester.pumpAndSettle();
    expect(confirmation, findsOneWidget);
    expect(find.text('Перейти на GoPay'), findsNothing);
  });

  testWidgets(
      'checkout offers GoPay from server capabilities and sends the choice',
      (tester) async {
    var sent = false;
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/checkout/capabilities':
          return respond({
            'gopay_test_mode': true,
            'payment_methods': ['cash_on_delivery', 'gopay']
          });
        case '/api/v1/cart/quote':
          return respond({'quote': 'signed', 'total_minor': 12990});
        case '/api/v1/orders':
          expect(jsonDecode(request.body)['payment_method'], 'gopay');
          sent = true;
          return respond({'id': 'order-test'}, 201);
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
        home: CheckoutScreen(
      api: api,
      site: null,
      cart: {'TEST': 1},
      products: {'TEST': item},
      initialContact: '+996555010105',
    )));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.widgetWithText(TextField, 'Адрес доставки'), 'Учебный адрес');
    await tester.ensureVisible(find.text('Способ оплаты'));
    await tester.tap(find.text('Способ оплаты'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('GoPay · тестовая оплата'));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('Рассчитать'));
    await tester.tap(find.text('Рассчитать'));
    await tester.pumpAndSettle();
    final confirm = find.text('Подтвердить заказ');
    await tester.scrollUntilVisible(confirm.hitTestable(), 100,
        scrollable: find.byType(Scrollable).first);
    await tester.tap(confirm);
    await tester.pumpAndSettle();
    expect(sent, isTrue);
    expect(find.text('Заказ принят'), findsOneWidget);
  });
}
