import 'dart:convert';

// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:barkad_digital/main.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, respond;

void main() {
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
