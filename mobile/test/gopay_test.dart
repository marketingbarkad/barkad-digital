import 'dart:convert';

// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:barkad_digital/market.dart';

import 'journeys_test.dart' show fakeApi, respond, item;

void main() {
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
