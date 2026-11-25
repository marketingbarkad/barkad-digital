import 'dart:convert';

// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:barkad_digital/market.dart';

import 'journeys_test.dart' show fakeApi, respond, item;

void main() {
  testWidgets('address, selected delivery interval and promo go into the quote',
      (tester) async {
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/delivery/windows':
          return respond({
            'items': [
              {
                'id': 'slot',
                'name': 'Бишкек',
                'starts_at': '2026-11-19T15:00:00+06:00',
                'ends_at': '2026-11-19T17:00:00+06:00',
                'remaining': 1,
                'fee_minor': 1000,
              }
            ]
          });
        case '/api/v1/cart/quote':
          final data = jsonDecode(request.body);
          expect(data['promo_code'], 'DEMO');
          expect(data['delivery_window_id'], 'slot');
          expect(data['address'], 'Бишкек, Чуй 10');
          return respond({
            'quote': 'signed',
            'subtotal_minor': 12990,
            'discount_minor': 500,
            'delivery_fee_minor': 1000,
            'total_minor': 13490
          });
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
    await tester.enterText(find.widgetWithText(TextField, 'Промокод'), 'DEMO');
    await tester.enterText(
        find.widgetWithText(TextField, 'Адрес доставки'), 'Бишкек, Чуй 10');
    await tester.tap(find.text('Выбрать интервал'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Бишкек'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Рассчитать'));
    await tester.pumpAndSettle();
    expect(find.text('Скидка 5,00 сом'), findsOneWidget);
    expect(find.text('Доставка 10,00 сом'), findsOneWidget);
    expect(find.text('К оплате 134,90 сом'), findsOneWidget);
    expect(find.text('Ваш заказ'), findsOneWidget);
    expect(find.text('Товары 129,90 сом'), findsOneWidget);
    final address = find.widgetWithText(TextField, 'Адрес доставки');
    await tester.ensureVisible(address);
    await tester.enterText(address, 'Бишкек, Чуй 12');
    await tester.pumpAndSettle();
    expect(find.text('К оплате 134,90 сом'), findsNothing);
    final confirm = find.widgetWithText(FilledButton, 'Подтвердить заказ');
    await tester.ensureVisible(confirm);
    expect(tester.widget<FilledButton>(confirm).onPressed, isNull);
  });
}
