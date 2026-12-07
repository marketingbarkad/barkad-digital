// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;

import 'package:barkad_digital/document_pdf_screen.dart';
import 'package:barkad_digital/workspace.dart';

import 'journeys_test.dart' show fakeApi, respond;

void main() {
  testWidgets(
      'wholesale catalog pages scoped results and keeps controls on return',
      (tester) async {
    tester.view.physicalSize = const Size(360, 720);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    var priceListAttempts = 0;
    final requests = <Map<String, String>>[];
    final api = fakeApi((request) async {
      final params = request.url.queryParameters;
      final secondPage = params['offset'] != null;
      const item = {
        'id': 'manty',
        'sku': 'B2B-101',
        'name': 'Манты',
        'category': 'Заморозка',
        'unit': 'уп.',
        'unit_price_minor': 21000,
        'multiple': 3,
        'available': 9,
      };
      switch (request.url.path) {
        case '/api/v1/partner/sites/north/overview':
          return respond({
            'since': '2026-11-05',
            'until': '2026-12-04',
            'metrics': {
              'orders': 0,
              'ordered_total_minor': 0,
              'in_progress': 0
            },
            'recent_orders': [],
          });
        case '/api/v1/partner/sites/south/price-list/pdf':
          expect(params, isEmpty);
          expect(request.headers['authorization'], 'Bearer partner-session');
          expect(request.headers['accept'], 'application/pdf');
          if (++priceListAttempts == 1) return respond({}, 403);
          return http.Response('%PDF-1.4', 200,
              headers: {'content-type': 'application/pdf'});
        case '/api/v1/catalog/products/manty':
          expect(params['site_id'], 'north');
          return respond(item);
        case '/api/v1/catalog/products':
          requests.add(params);
          final north = params['site_id'] == 'north';
          return respond({
            'categories': north ? ['Заморозка', 'Деликатесы'] : ['Тесто'],
            'items': [
              if (params['category'] != 'Деликатесы')
                if (secondPage) item else {...item, 'name': 'Пельмени'},
            ],
            'next_offset': secondPage || params['category'] != null
                ? null
                : int.parse(params['limit']!),
          });
        default:
          throw StateError('Unexpected request: ${request.url}');
      }
    });
    api.token = 'partner-session';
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
    await tester.pumpAndSettle();
    await tester.tap(find.text('Каталог'));
    await tester.pumpAndSettle();
    final pageSize = requests.single['limit'];
    expect(requests.single['site_id'], 'north');
    expect(find.text('Пельмени'), findsOneWidget);

    final next = find.text('Следующие товары');
    final previous = find.text('Предыдущие товары');
    await tester.tap(next);
    await tester.pumpAndSettle();
    expect(requests.last['offset'], pageSize);
    expect(find.text('Манты'), findsOneWidget);
    expect(next, findsNothing);

    await tester.tap(find.widgetWithText(FilterChip, 'В наличии'));
    await tester.pumpAndSettle();
    expect(requests.last['in_stock'], '1');
    expect(requests.last['offset'], isNull);
    await tester.tap(find.text('По умолчанию'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Сначала дешевле').last);
    await tester.pumpAndSettle();
    expect(requests.last['sort'], 'price_asc');
    expect(requests.last['site_id'], 'north');

    await tester.tap(next);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Манты'));
    await tester.pumpAndSettle();
    expect(find.text('Карточка товара'), findsOneWidget);
    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(find.text('Манты'), findsOneWidget);
    expect(find.text('Сначала дешевле'), findsOneWidget);
    expect(tester.widget<FilterChip>(find.byType(FilterChip)).selected, isTrue);
    expect(requests.last['offset'], pageSize);
    expect(requests.last['in_stock'], '1');
    expect(requests.last['sort'], 'price_asc');
    await tester.tap(previous);
    await tester.pumpAndSettle();
    expect(requests.last['offset'], isNull);

    await tester.tap(next);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Все категории'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Деликатесы'));
    await tester.pumpAndSettle();
    expect(requests.last['category'], 'Деликатесы');
    expect(requests.last['offset'], isNull);
    expect(find.text('Товары не найдены.'), findsOneWidget);
    expect(find.text('Деликатесы'), findsOneWidget);
    await tester.tap(find.text('Оптовик · Север'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Оптовик · Юг').last);
    await tester.pumpAndSettle();
    expect(requests.last, containsPair('site_id', 'south'));
    expect(requests.last['offset'], isNull);
    expect(requests.last['in_stock'], '1');
    expect(requests.last['sort'], 'price_asc');
    expect(requests.last['category'], isNull);
    expect(find.text('Деликатесы'), findsNothing);
    await tester.tap(find.text('Все категории'));
    await tester.pumpAndSettle();
    expect(find.text('Тесто'), findsOneWidget);
    expect(find.text('Деликатесы'), findsNothing);
    await tester.tap(find.text('Тесто'));
    await tester.pumpAndSettle();
    expect(requests.last['category'], 'Тесто');
    expect(previous, findsNothing);
    expect(find.text('Пельмени'), findsOneWidget);
    final priceList = find.byTooltip('Прайс PDF');
    await tester.tap(priceList);
    await tester.pumpAndSettle();
    expect(find.text('Не удалось загрузить прайс.'), findsOneWidget);
    expect(find.byType(DocumentPdfScreen), findsNothing);
    await tester.tap(priceList);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
    final preview =
        tester.widget<DocumentPdfScreen>(find.byType(DocumentPdfScreen));
    expect(String.fromCharCodes(preview.bytes), '%PDF-1.4');
    expect(priceListAttempts, 2);
    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(requests.last['category'], 'Тесто');
    expect(find.text('Тесто'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
