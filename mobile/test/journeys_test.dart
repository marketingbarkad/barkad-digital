import 'dart:convert';

import 'package:barkad_digital/api.dart';
import 'package:barkad_digital/claim_photos.dart';
import 'package:barkad_digital/main.dart';
import 'package:barkad_digital/order_support.dart';
import 'package:file_selector/file_selector.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

class MemorySession implements SessionStore {
  String? token;

  MemorySession([this.token]);

  @override
  Future<String?> read() async => token;

  @override
  Future<void> write(String? token) async => this.token = token;
}

http.Response respond(Json body, [int status = 200]) =>
    http.Response.bytes(utf8.encode(jsonEncode(body)), status);

BarkadApi fakeApi(Future<http.Response> Function(http.Request) handler) =>
    BarkadApi(Uri.parse('https://test.example/api/v1'),
        client: MockClient(handler));

const retail = {
  'username': 'customer:+996555010105',
  'role': 'customer',
  'sites': []
};
const item = {
  'sku': 'TEST',
  'name': 'Манты',
  'category': 'Заморозка',
  'description': 'На пару',
  'unit': 'уп.',
  'unit_price_minor': 12990,
  'multiple': 1,
  'available': 4,
};

void main() {
  testWidgets('claim photo retry keeps the other photo and only retries the failed file',
      (tester) async {
    final requests = <String>[];
    const collection = '/api/v1/claims/claim-one/photos';
    const failedFile = '$collection/photo-one/file';
    const availableFile = '$collection/photo-two/file';
    final api = fakeApi((request) async {
      expect(request.headers['Authorization'], 'Bearer buyer-session');
      expect(request.method, 'GET');
      requests.add(request.url.path);
      switch (request.url.path) {
        case collection:
          return respond({
            'items': [
              {'id': 'photo-one'},
              {'id': 'photo-two'},
            ]
          });
        case failedFile:
          if (requests.where((path) => path == failedFile).length <= 2) {
            return respond({'message': 'Photo unavailable'}, 503);
          }
          return MockClient.pngResponse();
        case availableFile:
          return MockClient.pngResponse();
      }
      throw StateError('Unexpected request: ${request.url}');
    })..token = 'buyer-session';
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: ClaimPhotosScreen(api: api, claimId: 'claim-one'),
    ));
    await tester.pumpAndSettle();
    final retry = find.text('Повторить загрузку фото');
    expect(find.byType(Image), findsOneWidget);
    expect(retry, findsOneWidget);
    await tester.tap(retry);
    expect(tester.takeException(), isNull);
    await tester.pumpAndSettle();
    expect(retry, findsOneWidget);
    expect(find.byType(Image), findsOneWidget);
    await tester.tap(retry);
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
    expect(retry, findsNothing);
    expect(find.byType(Image), findsNWidgets(2));
    expect(requests.where((path) => path == collection), hasLength(1));
    expect(requests.where((path) => path == availableFile), hasLength(1));
    expect(requests.where((path) => path == failedFile), hasLength(3));
  });

  testWidgets('claim photos use the current account for listing and viewing',
      (tester) async {
    final paths = <String>[];
    final api = fakeApi((request) async {
      expect(request.headers['Authorization'], 'Bearer buyer-session');
      paths.add(request.url.path);
      if (request.url.path.endsWith('/file')) {
        return MockClient.pngResponse();
      }
      return respond({
        'items': [
          {'id': 'photo-one'}
        ]
      });
    })
      ..token = 'buyer-session';
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: OrderSupport(api: api, orderId: 'order-one', order: const {
          'lines': [],
          'claim_photo_cases': [
            {'id': 'claim-one', 'sku': 'TEST'}
          ],
        }),
      ),
    ));
    await tester.tap(find.text('Фото претензии · TEST'));
    await tester.pumpAndSettle();
    expect(find.text('Добавить фото'), findsOneWidget);
    expect(find.byType(Image), findsOneWidget);
    expect(paths, [
      '/api/v1/claims/claim-one/photos',
      '/api/v1/claims/claim-one/photos/photo-one/file',
    ]);
    expect(tester.takeException(), isNull);
  });

  testWidgets('claim photo list recovers after a refresh fails following upload',
      (tester) async {
    var uploads = 0;
    var listReads = 0;
    final bytes = MockClient.pngResponse().bodyBytes;
    final api = fakeApi((request) async {
      if (request.url.path.endsWith('/file')) {
        return MockClient.pngResponse();
      }
      expect(request.url.path, '/api/v1/claims/claim-one/photos');
      if (request.method == 'POST') {
        uploads++;
        return respond({'id': 'photo-one'}, 201);
      }
      if (++listReads == 2) {
        return respond({'message': 'Photo list unavailable'}, 503);
      }
      return respond({
        'items': [
          if (uploads > 0) {'id': 'photo-one'}
        ]
      });
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: ClaimPhotosScreen(
        api: api,
        claimId: 'claim-one',
        selectPhoto: () async =>
            XFile.fromData(bytes, name: 'proof.png', path: 'proof.png'),
      ),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Добавить фото'));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
    expect(find.text('Photo list unavailable'), findsOneWidget);
    await tester.tap(find.text('Повторить загрузку фото'));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
    expect(find.byType(Image), findsOneWidget);
    expect(uploads, 1);
    expect(listReads, 3);
  });
  testWidgets('claim photo picker uploads multipart and refreshes the list',
      (tester) async {
    var uploaded = false;
    final bytes = MockClient.pngResponse().bodyBytes;
    final api = fakeApi((request) async {
      expect(request.headers['Authorization'], 'Bearer buyer-session');
      if (request.url.path.endsWith('/file')) {
        return http.Response.bytes(bytes, 200,
            headers: {'content-type': 'image/png'});
      }
      expect(request.url.path, '/api/v1/claims/claim-one/photos');
      if (request.method == 'POST') {
        expect(request.headers['content-type'],
            startsWith('multipart/form-data;'));
        expect(latin1.decode(request.bodyBytes),
            contains('name="file"; filename="proof.png"'));
        uploaded = true;
        return respond({'id': 'new-photo'}, 201);
      }
      return respond({
        'items': [
          if (uploaded) {'id': 'new-photo'}
        ],
      });
    })
      ..token = 'buyer-session';
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: OrderSupport(
          api: api,
          orderId: 'order-one',
          order: const {
            'lines': [],
            'claim_photo_cases': [
              {'id': 'claim-one', 'sku': 'TEST'}
            ],
          },
          selectPhoto: () async =>
              XFile.fromData(bytes, name: 'proof.png', path: 'proof.png'),
        ),
      ),
    ));
    await tester.tap(find.text('Фото претензии · TEST'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Добавить фото'));
    await tester.pumpAndSettle();
    expect(uploaded, isTrue);
    expect(find.text('Проверьте подключение к сети.'), findsNothing);
    expect(find.byType(Image), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('OTP buyer quotes, confirms and opens order history',
      (tester) async {
    final store = MemorySession();
    final hits = <String>[];
    final api = fakeApi((request) async {
      final path = request.url.path;
      hits.add('${request.method} $path');
      switch (path) {
        case '/api/v1/auth/challenges':
          return respond({'id': 'challenge', 'demo_code': '042100'});
        case '/api/v1/auth/verify':
          expect(jsonDecode(request.body)['code'], '042100');
          return respond({...retail, 'token': 'local-session'});
        case '/api/v1/content/home':
          return respond({'blocks': [], 'categories': []});
        case '/api/v1/catalog/products':
          expect(request.headers['authorization'], 'Bearer local-session');
          return respond({
            'items': [item]
          });
        case '/api/v1/cart/quote':
          return respond({'quote': 'signed', 'total_minor': 12990});
        case '/api/v1/orders':
          if (request.method == 'GET') {
            return respond({
              'items': [
                {'id': 'order-abc', 'status': 'accepted', 'total_minor': 12990}
              ]
            });
          }
          expect(request.headers['idempotency-key'], isNotEmpty);
          expect(jsonDecode(request.body)['address'], 'Бишкек, тест');
          return respond({'id': 'order-abc'}, 201);
        case '/api/v1/orders/order-abc':
          return respond({
            'address': 'Бишкек, тест',
            'total_minor': 12990,
            'lines': [
              {'name': 'Манты', 'quantity': 1}
            ]
          });
        case '/api/v1/auth/logout':
          return respond({'signed_out': true});
      }
      throw StateError('Unexpected request: $path');
    });
    addTearDown(api.close);
    await tester.pumpWidget(BarkadApp(api: api, store: store));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Войти или начать'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField).first, '+996555010105');
    await tester.tap(find.text('Запросить код'));
    await tester.pumpAndSettle();
    expect(find.text('Тестовый код: 042100'), findsOneWidget);
    await tester.enterText(find.byType(TextField).last, '042100');
    await tester.tap(find.text('Войти'));
    await tester.pumpAndSettle();
    expect(store.token, 'local-session');
    expect(find.text('Домашний вкус с доставкой'), findsOneWidget);
    await tester.tap(find.text('Каталог'));
    await tester.pumpAndSettle();
    expect(find.text('Манты'), findsOneWidget);
    await tester.tap(find.byTooltip('Добавить в корзину'));
    await tester.tap(find.byTooltip('Найти'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Корзина'));
    await tester.pumpAndSettle();
    expect(find.text('Корзина (1)'), findsOneWidget);
    await tester.tap(find.text('Оформить заказ'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField).last, 'Бишкек, тест');
    await tester.tap(find.text('Рассчитать'));
    await tester.pumpAndSettle();
    expect(find.text('К оплате 129,90 сом'), findsOneWidget);
    final confirm = find.text('Подтвердить заказ');
    await tester.scrollUntilVisible(confirm.hitTestable(), 100,
        scrollable: find.byType(Scrollable).first);
    await tester.tap(confirm);
    await tester.pumpAndSettle();
    expect(find.text('Заказ принят'), findsOneWidget);
    await tester.tap(find.text('Готово'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Профиль'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Заказы'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('order-abc'));
    await tester.pumpAndSettle();
    expect(find.text('Бишкек, тест'), findsOneWidget);
    await tester.tap(find.byTooltip('Назад'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Назад'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Выйти'));
    await tester.pumpAndSettle();
    expect(store.token, isNull);
    expect(hits, contains('POST /api/v1/orders'));
  });

  testWidgets('server restores role and shows partial receipt for an expediter',
      (tester) async {
    var sent = false;
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond({'role': 'expediter', 'sites': []});
        case '/api/v1/my/deliveries':
          return respond({
            'items': [
              {
                'id': 'delivery',
                'address': 'Тестовая точка',
                'contact': '+996555010106',
                'status': sent ? 'partial' : 'in_transit',
                'version': 3,
                'lines': [
                  {'sku': 'test', 'name': 'Манты', 'quantity': 4, 'unit': 'уп.'}
                ],
                'actions': sent ? [] : ['partial'],
              }
            ]
          });
        case '/api/v1/deliveries/delivery/actions':
          final body = jsonDecode(request.body);
          expect(body['action'], 'partial');
          expect(body['version'], 3);
          expect(body['actual_lines'], [
            {'sku': 'test', 'quantity': 3}
          ]);
          sent = true;
          return respond({'status': 'partial'});
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester
        .pumpWidget(BarkadApp(api: api, store: MemorySession('session')));
    await tester.pumpAndSettle();
    expect(find.text('Экспедитор'), findsOneWidget);
    expect(find.byKey(const ValueKey('delivery-state-in_transit')),
        findsOneWidget);
    expect(find.widgetWithText(OutlinedButton, 'Частичная приёмка'),
        findsOneWidget);
    await tester.tap(find.text('Частичная приёмка'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField).first, '3');
    await tester.enterText(find.byType(TextField).last, 'Повреждена коробка');
    await tester.pumpAndSettle();
    await tester.tap(find.text('Подтвердить'));
    await tester.pumpAndSettle();
    expect(sent, isTrue);
    expect(find.text('Частично принято'), findsOneWidget);
  });

  testWidgets('courier retries the same submission after losing the response',
      (tester) async {
    final submissions = <(String?, String)>[];
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/me/contexts':
          return respond({'role': 'courier', 'sites': []});
        case '/api/v1/my/deliveries':
          return respond({
            'items': [
              {
                'id': 'delivery',
                'address': 'Адрес заказа',
                'contact': '+996555010106',
                'status': submissions.length > 1 ? 'delivered' : 'in_transit',
                'version': 3,
                'lines': [],
                'actions': submissions.length > 1 ? [] : ['deliver'],
                'payment': {
                  'method': 'cash_on_delivery',
                  'status': 'unpaid',
                  'cash_due_minor': 8600,
                },
              },
            ],
          });
        case '/api/v1/deliveries/delivery/actions':
          submissions.add((request.headers['Idempotency-Key'], request.body));
          if (submissions.length == 1) {
            return respond({'message': 'Ответ потерян'}, 502);
          }
          return respond({'status': 'delivered'});
        case '/api/v1/my/courier-report':
          return respond({
            'day': '2026-11-19',
            'totals': {
              'deliveries': 1,
              'expected_cash_minor': 8600,
              'documented_cash_minor': 0,
              'cash_needs_confirmation_minor': 8600,
              'online_deliveries': 0,
            },
            'routes': [],
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester
        .pumpWidget(BarkadApp(api: api, store: MemorySession('session')));
    await tester.pumpAndSettle();
    expect(find.text('Наличными по заказу 86,00 сом'), findsOneWidget);
    expect(find.widgetWithText(FilledButton, 'Подтвердить доставку'),
        findsOneWidget);
    await tester.tap(find.text('Подтвердить доставку'));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.widgetWithText(TextField, 'Получатель'), 'Принято покупателем');
    await tester.pumpAndSettle();
    await tester.tap(find.text('Подтвердить'));
    await tester.pumpAndSettle();
    expect(submissions.single.$1, isNotEmpty);
    await tester.tap(find.text('Проверить результат отправки'));
    await tester.pumpAndSettle();
    expect(submissions, hasLength(2));
    expect(submissions.last, submissions.first);
    expect(find.text('Доставлено'), findsOneWidget);
    await tester.tap(find.text('Отчёт курьера'));
    await tester.pumpAndSettle();
    expect(find.text('Ожидает сверки 86,00 сом'), findsOneWidget);
  });

  test('API preserves server errors and converts non-JSON responses', () async {
    final api = fakeApi((request) async {
      if (request.url.path.endsWith('/conflict')) {
        return respond(
            {'code': 'version_conflict', 'message': 'Обновите карточку.'}, 409);
      }
      return http.Response('No response from upstream', 502);
    });
    addTearDown(api.close);
    await expectLater(
        api.get('/conflict'),
        throwsA(isA<ApiFailure>()
            .having((failure) => failure.status, 'status', 409)
            .having((failure) => failure.code, 'code', 'version_conflict')));
    await expectLater(
        api.get('/unavailable'),
        throwsA(isA<ApiFailure>()
            .having((failure) => failure.status, 'status', 502)));
  });
}
