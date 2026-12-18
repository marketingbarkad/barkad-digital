import 'dart:convert';

import 'package:barkad_digital/main.dart';
import 'package:barkad_digital/market.dart';
import 'package:barkad_digital/order_details.dart';
import 'package:barkad_digital/workspace.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show fakeApi, item, respond, retail;

const code = '2af18b8794f042c3870e131f29afba12';

void main() {
  testWidgets('customer opens word progress and referral balance',
      (tester) async {
    final rounds = <String?>[];
    var referralReads = 0;
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/content/home':
          return respond({'blocks': [], 'categories': []});
        case '/api/v1/catalog/products':
          return respond({
            'items': [item]
          });
        case '/api/v1/me/word-campaign':
          final round = request.url.queryParameters['campaign'];
          rounds.add(round);
          if (rounds.length == 2) {
            return respond({'message': 'Round unavailable'}, 503);
          }
          return respond({
            'campaign': {
              'title': round == null ? 'Собери БАРКАД' : 'Раунд за ноябрь',
              'minimum_minor': 150000,
              'accepting_orders': true,
              'rare_letter': 'К',
              'rare_every': 100,
              'rarest_letter': 'Д',
              'rarest_every': 150,
              'prize': {'name': 'Корзина БАРКАД'}
            },
            'slots': [
              {'letter': 'А', 'collected': true},
              {'letter': 'А', 'collected': false}
            ],
            'past_rounds': [
              if (round == null) {'id': 'november', 'title': 'Ноябрь'}
            ],
            'awards': [],
            'prize': null
          });
        case '/api/v1/me/referrals':
          referralReads++;
          return respond({
            'enabled': true,
            'balance_minor': referralReads == 1 ? 5000 : 6000,
            'reward_minor': 5000,
            'minimum_minor': 0,
            'invite_url': 'https://test.example/invite/$code/',
            'rewarded_count': 1,
            'entries': []
          });
      }
      throw StateError('Unexpected request ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: Workspace(api: api, profile: retail, logout: () async {}),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Акции и бонусы'));
    await tester.pumpAndSettle();
    expect(find.text('Собери БАРКАД'), findsOneWidget);
    expect(find.text('Корзина БАРКАД'), findsOneWidget);
    expect(find.text('А'), findsNWidgets(2));
    expect(find.text('Собрано букв: 1 / 2'), findsOneWidget);
    final november = find.text('Ноябрь');
    await tester.ensureVisible(november);
    await tester.tap(november);
    expect(tester.takeException(), isNull);
    await tester.pumpAndSettle();
    expect(find.text('Round unavailable'), findsOneWidget);
    await tester.tap(find.text('Обновить'));
    expect(tester.takeException(), isNull);
    await tester.pumpAndSettle();
    expect(rounds, [null, 'november', 'november']);
    expect(find.text('Раунд за ноябрь'), findsOneWidget);
    await tester.tap(find.text('Реферальные бонусы'));
    await tester.pumpAndSettle();
    expect(find.text('Баланс: 50,00 сом'), findsOneWidget);
    expect(find.text('https://test.example/invite/$code/'), findsOneWidget);
    final refresh = find.text('Обновить');
    await tester.ensureVisible(refresh);
    await tester.tap(refresh);
    expect(tester.takeException(), isNull);
    await tester.pumpAndSettle();
    expect(find.text('Баланс: 60,00 сом'), findsOneWidget);
  });

  testWidgets('buyer can paste a referral link before phone registration',
      (tester) async {
    final verification = <String, dynamic>{};
    final api = fakeApi((request) async {
      if (request.url.path.endsWith('/challenges')) {
        return respond({'id': 'otp-1', 'demo_code': '500111'});
      }
      verification.addAll(jsonDecode(request.body) as Map<String, dynamic>);
      return respond(retail);
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: LoginScreen(api: api, title: 'Вход покупателя', byPhone: true),
    ));
    await tester.enterText(
        find.widgetWithText(TextField, 'Телефон +996…'), '+996555011760');
    await tester.enterText(
        find.widgetWithText(TextField, 'Пригласительный код или ссылка'),
        'https://test.example/invite/$code/');
    await tester.tap(find.text('Запросить код'));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.widgetWithText(TextField, 'Код подтверждения'), '500111');
    await tester.tap(find.text('Войти'));
    await tester.pumpAndSettle();
    expect(verification['referral_code'], code);
  });

  testWidgets('order shows restored bonuses only after cancellation',
      (tester) async {
    var cancelled = false;
    final api = fakeApi((request) async {
      expect(request.url.path, '/api/v1/orders/bonus-order');
      return respond({
        'address': 'Учебный адрес',
        'total_minor': 1200,
        'payment_method': 'cash_on_delivery',
        'lines': [],
        'bonus_payment': {
          'spent_minor': 700,
          'restored_minor': cancelled ? 700 : 0
        },
      });
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: OrderDetailsScreen(api: api, id: 'bonus-order'),
    ));
    await tester.pumpAndSettle();
    expect(find.text('Списано бонусов: 7,00 сом'), findsOneWidget);
    expect(find.text('Возвращено бонусов: 7,00 сом'), findsNothing);
    cancelled = true;
    await tester.tap(find.byTooltip('Обновить'));
    await tester.pumpAndSettle();
    expect(find.text('Списано бонусов: 7,00 сом'), findsOneWidget);
    expect(find.text('Возвращено бонусов: 7,00 сом'), findsOneWidget);
  });

  testWidgets('bonus amount is included in the checkout quote', (tester) async {
    final quote = <String, dynamic>{};
    final api = fakeApi((request) async {
      if (request.url.path.endsWith('/capabilities')) {
        return respond(
            {'bonus_balance_minor': 1000, 'bonus_spend_enabled': true});
      }
      quote.addAll(jsonDecode(request.body) as Map<String, dynamic>);
      return respond(
          {'quote': 'signed', 'total_minor': 12290, 'bonus_minor': 700});
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: CheckoutScreen(
          api: api,
          site: null,
          cart: const {'TEST': 1},
          products: const {'TEST': item},
          initialContact: '+996555011760'),
    ));
    final choose = find.text('Использовать бонусы');
    await tester.ensureVisible(choose);
    await tester.tap(choose);
    await tester.pumpAndSettle();
    final amountField = find.widgetWithText(TextField, 'Списать бонусов, сом');
    await tester.ensureVisible(amountField);
    await tester.enterText(amountField, '7,00');
    final calculate = find.text('Рассчитать');
    await tester.ensureVisible(calculate);
    await tester.tap(calculate);
    await tester.pumpAndSettle();
    expect(quote['bonus_minor'], 700);
    expect(find.text('Оплата бонусами 7,00 сом'), findsOneWidget);
  });
}
