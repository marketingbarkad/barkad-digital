import 'dart:convert';

// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:barkad_digital/main.dart';
import 'package:barkad_digital/workspace.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, respond;

void main() {
  testWidgets('partner home leads to scoped wholesale prices and the cart',
      (tester) async {
    tester.view.physicalSize = const Size(390, 820);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final sites = <String>[];
    final api = fakeApi((request) async {
      expect(request.url.path, '/api/v1/catalog/products');
      final site = request.url.queryParameters['site_id']!;
      sites.add(site);
      return respond({
        'items': [
          {
            'sku': 'B2B-01',
            'name': 'Манты',
            'category': 'Заморозка',
            'unit': 'уп.',
            'unit_price_minor': site == 'north' ? 18000 : 21000,
            'multiple': site == 'north' ? 2 : 3,
            'available': 12,
          }
        ]
      });
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
        home: Workspace(
      api: api,
      profile: const {
        'role': 'partner',
        'sites': [
          {'id': 'north', 'company': 'Оптовик', 'name': 'Север'},
          {'id': 'south', 'company': 'Оптовик', 'name': 'Юг'},
        ],
      },
      logout: () async {},
    )));
    await tester.pumpAndSettle();
    expect(find.text('Кабинет партнёра'), findsOneWidget);
    expect(find.text('Оптовик · Север'), findsOneWidget);
    expect(sites, isEmpty);
    await tester.tap(find.text('Открыть оптовый каталог'));
    await tester.pumpAndSettle();
    expect(find.text('Арт. B2B-01'), findsOneWidget);
    expect(find.text('180,00 сом / уп.'), findsOneWidget);
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Оптовик · Юг').last);
    await tester.pumpAndSettle();
    expect(sites, ['north', 'south']);
    expect(find.text('210,00 сом / уп.'), findsOneWidget);
    expect(find.text('180,00 сом / уп.'), findsNothing);
    await tester.tap(find.byTooltip('Добавить в корзину'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Корзина (1)'));
    await tester.pumpAndSettle();
    expect(find.text('Манты'), findsOneWidget);
    expect(find.text('3'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets(
      'business entry can send an application without registering an account',
      (tester) async {
    tester.view.physicalSize = const Size(800, 1300);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final api = fakeApi((request) async {
      expect(request.url.path, '/api/v1/partner-applications');
      expect(request.headers['authorization'], isNull);
      expect(request.headers['idempotency-key'], isNotEmpty);
      final body = jsonDecode(request.body);
      expect(body['tax_id'], '12345678901234');
      expect(body['kind'], 'store');
      return respond({'id': 'partner-request', 'status': 'new'}, 201);
    });
    addTearDown(api.close);
    final store = MemorySession();
    await tester.pumpWidget(BarkadApp(api: api, store: store));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Для бизнеса'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Стать партнёром'));
    await tester.pumpAndSettle();
    final fields = {
      'Название компании': 'Магазин',
      'ИНН': '12345678901234',
      'Контактное лицо': 'Тест',
      'Телефон': '+996555010100',
      'Торговая точка': 'Точка',
      'Адрес доставки': 'Учебный адрес',
    };
    for (final entry in fields.entries) {
      await tester.enterText(
          find.widgetWithText(TextField, entry.key), entry.value);
    }
    await tester.pumpAndSettle();
    await tester.tap(find.text('Отправить заявку'));
    await tester.pumpAndSettle();
    expect(find.textContaining('partner-request'), findsOneWidget);
    expect(store.token, isNull);
  });
}
