// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;

import 'package:barkad_digital/partner_offers.dart';
import 'package:barkad_digital/workspace.dart';

import 'journeys_test.dart' show fakeApi, respond;

void main() {
  testWidgets('partner opens offers, retries, and keeps the selected site',
      (tester) async {
    var attempts = 0;
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/partner/offers':
          expect(request.headers['authorization'], 'Bearer partner-test');
          attempts++;
          if (attempts == 1) return http.Response('{}', 503);
          return respond({
            'items': [
              {
                'title': 'Для магазинов',
                'body': 'Партия от 50 кг.',
                'ends_at': '2026-12-20T12:00:00+06:00',
              }
            ],
            'next_offset': null,
          });
        case '/api/v1/catalog/products':
          expect(request.url.queryParameters['site_id'], 'south');
          return respond({'items': []});
        default:
          fail('Unexpected request ${request.url}');
      }
    })
      ..token = 'partner-test';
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
      ),
    ));
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Оптовик · Юг').last);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Акции для партнёров'));
    await tester.pumpAndSettle();
    expect(find.text('Не удалось загрузить акции.'), findsOneWidget);
    await tester.tap(find.text('Повторить'));
    await tester.pumpAndSettle();
    expect(find.text('Для магазинов'), findsOneWidget);
    expect(find.text('Партия от 50 кг.'), findsOneWidget);
    expect(find.textContaining('20.12.2026'), findsOneWidget);
    await tester.tap(find.text('Открыть оптовый каталог'));
    await tester.pumpAndSettle();
    expect(find.text('Оптовик · Юг'), findsOneWidget);
    expect(attempts, 2);
    expect(tester.takeException(), isNull);
  });

  testWidgets('offers request protected artwork and navigate across pages',
      (tester) async {
    const imagePath = '/media/content/12345678-1234-1234-1234-123456789abc/';
    final offsets = <String?>[];
    var artworkRequests = 0;
    final api = fakeApi((request) async {
      expect(request.headers['authorization'], 'Bearer partner-test');
      if (request.url.path == imagePath) {
        expect(request.url.queryParameters['channel'], 'mobile');
        artworkRequests++;
        return http.Response('', 404);
      }
      expect(request.url.path, '/api/v1/partner/offers');
      final offset = request.url.queryParameters['offset'];
      offsets.add(offset);
      return respond(offset == '0'
          ? {
              'items': [
                {
                  'title': 'Акция',
                  'body': 'Условия акции',
                  'image_url': imagePath,
                  'image_alt': 'Обложка акции',
                },
              ],
              'next_offset': 20,
            }
          : {'items': [], 'next_offset': null});
    })
      ..token = 'partner-test';
    addTearDown(api.close);
    await tester.pumpWidget(
        MaterialApp(home: PartnerOffersScreen(api: api, openCatalog: () {})));
    await tester.pumpAndSettle();
    expect(find.text('Условия акции'), findsOneWidget);
    expect(artworkRequests, 1);
    await tester.tap(find.text('Следующая'));
    await tester.pumpAndSettle();
    expect(find.text('Активных акций пока нет.'), findsOneWidget);
    await tester.tap(find.text('Предыдущая'));
    await tester.pumpAndSettle();
    expect(find.text('Условия акции'), findsOneWidget);
    expect(offsets, ['0', '20', '0']);
  });
}
