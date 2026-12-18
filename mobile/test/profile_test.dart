import 'dart:convert';

// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:barkad_digital/main.dart';
import 'journeys_test.dart' show MemorySession, fakeApi, respond, retail, item;

void main() {
  testWidgets('customer edits profile and saves a delivery address',
      (tester) async {
    var updated = false;
    var savedAddress = false;
    var addressReads = 0;
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond(retail);
        case '/api/v1/content/home':
          return respond({'blocks': [], 'categories': []});
        case '/api/v1/catalog/products':
          return respond({
            'items': [item]
          });
        case '/api/v1/me/profile':
          if (request.method == 'POST') {
            final data = jsonDecode(request.body);
            expect(data['name'], 'Клиент');
            expect(data['marketing_opt_in'], isTrue);
            expect(data['version'], 1);
            updated = true;
          }
          return respond({
            'name': updated ? 'Клиент' : '',
            'phone': '+996555010105',
            'marketing_opt_in': updated,
            'language': 'ru',
            'version': updated ? 2 : 1
          });
        case '/api/v1/me/addresses':
          if (request.method == 'POST') {
            final data = jsonDecode(request.body);
            expect(data['address'], 'Учебная улица');
            savedAddress = true;
          } else if (++addressReads == 1) {
            return respond({'message': 'Address list unavailable'}, 503);
          }
          return request.method == 'POST'
              ? respond({'id': 'a'}, 201)
              : respond({
                  'items': savedAddress
                      ? [
                          {
                            'id': 'a',
                            'address': 'Учебная улица',
                            'label': 'Дом',
                            'is_default': true,
                            'version': 1
                          },
                        ]
                      : []
                });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester
        .pumpWidget(BarkadApp(api: api, store: MemorySession('session')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Профиль'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Настройки профиля'));
    await tester.pumpAndSettle();
    await tester.enterText(find.widgetWithText(TextField, 'Имя'), 'Клиент');
    await tester.tap(find.text('Рекламные уведомления'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Сохранить профиль'));
    await tester.pumpAndSettle();
    expect(updated, isTrue);
    await tester.tap(find.text('Мои адреса'));
    await tester.pumpAndSettle();
    expect(find.text('Address list unavailable'), findsOneWidget);
    await tester.tap(find.text('Address list unavailable'));
    expect(tester.takeException(), isNull);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Добавить адрес'));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.widgetWithText(TextField, 'Название адреса'), 'Дом');
    await tester.enterText(
        find.widgetWithText(TextField, 'Адрес доставки'), 'Учебная улица');
    await tester.pumpAndSettle();
    await tester.tap(find.text('Сохранить адрес'));
    await tester.pumpAndSettle();
    expect(savedAddress, isTrue);
    expect(addressReads, 3);
    expect(find.text('Проверьте подключение к сети.'), findsNothing);
    expect(find.text('Дом'), findsOneWidget);
  });

  testWidgets('mobile content respects the selected language', (tester) async {
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond(retail);
        case '/api/v1/content/home':
          return respond({'blocks': [], 'categories': []});
        case '/api/v1/catalog/products':
          return respond({
            'items': [item]
          });
        case '/api/v1/content/public':
          expect(request.url.queryParameters['channel'], 'mobile');
          final kyrgyz = request.url.queryParameters['language'] == 'ky';
          return respond({
            'items': kyrgyz
                ? []
                : [
                    {
                      'title': 'Новый рецепт',
                      'body': 'Текст рецепта.',
                      'kind': 'recipe'
                    },
                  ]
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester
        .pumpWidget(BarkadApp(api: api, store: MemorySession('session')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Профиль'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Новости и рецепты'));
    await tester.pumpAndSettle();
    expect(find.text('Новый рецепт'), findsOneWidget);
    await tester.tap(find.text('Русский'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Кыргызча').last);
    await tester.pumpAndSettle();
    expect(find.text('На этом языке пока нет публикаций.'), findsOneWidget);
  });
}
