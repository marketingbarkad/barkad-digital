import 'dart:convert';

// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;

import 'package:barkad_digital/inbox.dart';
import 'package:barkad_digital/main.dart';
import 'package:barkad_digital/market.dart';
import 'package:barkad_digital/order_details.dart';
import 'journeys_test.dart' show MemorySession, fakeApi, respond, retail, item;

void main() {
  for (final (phone, isManager) in [
    ('+996555010024', false),
    ('', false),
    ('+996555010020', true)
  ]) {
    testWidgets('partner claim shows only configured support channels ($phone)',
        (tester) async {
      final api = fakeApi((request) async {
        expect(request.url.path, '/api/v1/orders/partner-order');
        return respond({
          'address': 'Бишкек',
          'total_minor': 10000,
          'lines': [],
          'claim_support': {
            'phone': phone,
            'email': 'claims+partner@example.com',
            if (isManager) 'recipient': 'manager',
          },
          'claim_cases': [
            {
              'id': 'claim-01',
              'name': 'Манты',
              'quantity': 1,
              'status': 'open',
              'reason': 'Повреждение упаковки',
              'history': [],
            },
          ],
        });
      });
      addTearDown(api.close);
      final launched = <String>[];
      await tester.pumpWidget(MaterialApp(
          home: OrderDetailsScreen(
              api: api,
              id: 'partner-order',
              claimId: 'claim-01',
              launchClaimContact: (uri) async {
                launched.add(uri.toString());
                return phone.isNotEmpty;
              })));
      await tester.pumpAndSettle();
      final emailAction =
          find.text(isManager ? 'Написать менеджеру' : 'Написать в поддержку');
      final phoneAction = find
          .text(isManager ? 'Позвонить менеджеру' : 'Позвонить в поддержку');
      expect(emailAction, findsOneWidget);
      expect(phoneAction, phone.isEmpty ? findsNothing : findsOneWidget);
      await tester.tap(emailAction);
      await tester.pumpAndSettle();
      expect(launched.single,
          'mailto:claims%2Bpartner@example.com?subject=BARKAD%20claim%20claim-01');
      if (phone.isNotEmpty) {
        await tester.tap(phoneAction);
        await tester.pumpAndSettle();
        expect(launched.last, 'tel:$phone');
      } else {
        expect(find.text('Не удалось открыть приложение для связи.'),
            findsOneWidget);
      }
    });
  }

  testWidgets('partner order filters and paging use the selected site',
      (tester) async {
    final queries = <Map<String, String>>[];
    final api = fakeApi((request) async {
      if (request.url.path == '/api/v1/orders/older') {
        return respond({
          'address': 'Бишкек',
          'total_minor': 10000,
          'lines': [],
          'claim_cases': []
        });
      }
      expect(request.url.path, '/api/v1/orders');
      final params = request.url.queryParameters;
      queries.add(params);
      final older = params['offset'] == '25';
      return respond({
        'items': [
          {
            'id': older ? 'older' : 'latest',
            'status': 'fulfilled',
            'total_minor': 10000
          }
        ],
        'next_offset': older ? null : 25,
      });
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
        home: Market(api: api, profile: const {
      'role': 'partner',
      'sites': [
        {'id': 'site-one', 'company': 'Баркад', 'name': 'Точка 1'},
        {'id': 'site-two', 'company': 'Баркад', 'name': 'Точка 2'},
      ],
    })));
    await tester.pumpAndSettle();
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Баркад · Точка 2').last);
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(NavigationDestination, 'Заказы'));
    await tester.pumpAndSettle();
    expect(queries.single['site_id'], 'site-two');
    await tester.enterText(find.byType(TextField), 'TEST');
    await tester.tap(find.text('Все статусы'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Выполнен').last);
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Найти'));
    await tester.pumpAndSettle();
    expect(queries.last, containsPair('status', 'fulfilled'));
    expect(queries.last, containsPair('q', 'TEST'));
    await tester.tap(find.text('Выбрать период'));
    await tester.pumpAndSettle();
    final dialog = find.byType(DateRangePickerDialog);
    final localizations = MaterialLocalizations.of(tester.element(dialog));
    await tester.tap(find.byTooltip(localizations.inputDateModeButtonLabel));
    await tester.pumpAndSettle();
    final dates = find.descendant(
        of: find.byType(DateRangePickerDialog),
        matching: find.byType(TextField));
    await tester.enterText(dates.at(0), '06/02/2026');
    await tester.enterText(dates.at(1), '06/04/2026');
    await tester.tap(find.text('Применить'));
    await tester.pumpAndSettle();
    expect(queries.last, containsPair('start', '2026-06-02'));
    expect(queries.last, containsPair('end', '2026-06-04'));
    expect(queries.last, containsPair('offset', '0'));
    await tester.tap(find.text('Следующая страница'));
    await tester.pumpAndSettle();
    expect(queries.last, containsPair('offset', '25'));
    expect(queries.last, containsPair('start', '2026-06-02'));
    expect(queries.last, containsPair('end', '2026-06-04'));
    expect(queries.last, containsPair('site_id', 'site-two'));
    expect(queries.last, containsPair('q', 'TEST'));
    await tester.tap(find.text('older'));
    await tester.pumpAndSettle();
    expect(find.text('Карточка заказа'), findsOneWidget);
    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(find.text('older'), findsOneWidget);
    expect(find.text('TEST'), findsOneWidget);
    expect(find.byTooltip('Сбросить период'), findsOneWidget);
    await tester.tap(find.text('Предыдущая страница'));
    await tester.pumpAndSettle();
    expect(queries.last, containsPair('offset', '0'));
    expect(queries.last, containsPair('status', 'fulfilled'));
    expect(queries.last, containsPair('end', '2026-06-04'));
    await tester.tap(find.byTooltip('Сбросить период'));
    await tester.pumpAndSettle();
    expect(queries.last.containsKey('start'), isFalse);
    expect(queries.last.containsKey('end'), isFalse);
    expect(queries.last, containsPair('q', 'TEST'));
    expect(queries.last, containsPair('status', 'fulfilled'));
    final requestsBeforeInvalidPeriod = queries.length;
    await tester.tap(find.text('Выбрать период'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip(localizations.inputDateModeButtonLabel));
    await tester.pumpAndSettle();
    await tester.enterText(dates.at(0), '06/02/2026');
    await tester.enterText(dates.at(1), '06/04/2028');
    await tester.tap(find.text('Применить'));
    await tester.pumpAndSettle();
    expect(find.text('Между датами может быть не больше 365 дней.'),
        findsOneWidget);
    expect(queries.length, requestsBeforeInvalidPeriod);
  });

  testWidgets('partner opens a claim from the active site and second page',
      (tester) async {
    var secondSiteAttempts = 0;
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/claims':
          final site = request.url.queryParameters['site_id'];
          if (site == 'site-two') {
            secondSiteAttempts++;
            return secondSiteAttempts == 1
                ? respond({'message': 'Сбой загрузки'}, 503)
                : respond({'items': [], 'next_offset': null});
          }
          expect(site, 'site-one');
          final params = request.url.queryParameters;
          final filtered = params['status'] == 'reviewing';
          final first = params['offset'] == '0' && !filtered;
          expect(params['offset'], first || filtered ? '0' : '25');
          return respond({
            'items': [
              {
                'id': first ? 'first' : 'second',
                'order_id': 'partner-order',
                'sku': 'TEST',
                'quantity': 1,
                'name': 'Манты семейные',
                'reason': first ? 'Недовес' : 'Повреждена упаковка',
                'status': first ? 'open' : 'reviewing',
              },
            ],
            'next_offset': first ? 25 : null,
          });
        case '/api/v1/orders/partner-order':
          return respond({
            'address': 'Бишкек',
            'total_minor': 10000,
            'lines': [
              {'sku': 'TEST', 'name': 'Манты', 'quantity': 2},
            ],
            'claim_cases': [
              {
                'id': 'first',
                'name': 'Манты',
                'quantity': 1,
                'reason': 'Недовес',
                'status': 'open',
                'history': [],
              },
            ],
          });
        case '/api/v1/claims/second':
          return respond({
            'id': 'second',
            'order_id': 'partner-order',
            'sku': 'TEST',
            'quantity': 1,
            'reason': 'Повреждена упаковка',
            'status': 'reviewing',
            'history': [],
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: Market(api: api, profile: const {
        'role': 'partner',
        'sites': [
          {'id': 'site-one', 'company': 'Баркад', 'name': 'Точка 1'},
          {'id': 'site-two', 'company': 'Баркад', 'name': 'Точка 2'},
        ],
      }),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Претензии'));
    await tester.pumpAndSettle();
    expect(find.text('Недовес'), findsOneWidget);
    await tester.tap(find.text('Следующая страница'));
    await tester.pumpAndSettle();
    expect(find.text('Недовес'), findsNothing);
    expect(find.text('Претензия рассматривается'), findsOneWidget);
    await tester.tap(find.text('Все статусы'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('На рассмотрении').last);
    await tester.pumpAndSettle();
    expect(find.text('Предыдущая страница'), findsNothing);
    expect(find.text('Следующая страница'), findsNothing);
    expect(find.text('Манты семейные × 1'), findsOneWidget);
    await tester.tap(find.text('Повреждена упаковка'));
    await tester.pumpAndSettle();
    expect(tester.getTopLeft(find.text('Повреждена упаковка')).dy,
        lessThan(tester.getTopLeft(find.text('Недовес')).dy));
    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(find.text('На рассмотрении'), findsOneWidget);
    expect(find.text('Повреждена упаковка'), findsOneWidget);
    await tester.tap(find.text('На рассмотрении'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Все статусы').last);
    await tester.pumpAndSettle();
    expect(find.text('Недовес'), findsOneWidget);
    await tester.pageBack();
    await tester.pumpAndSettle();
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Баркад · Точка 2').last);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Претензии'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Повторить'));
    await tester.pumpAndSettle();
    expect(secondSiteAttempts, 2);
    expect(find.text('Претензий на этой странице нет.'), findsOneWidget);
  });

  testWidgets(
      'order detail submits a cancellation request with a stable operation key',
      (tester) async {
    var asked = false;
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
        case '/api/v1/orders':
          return respond({
            'items': [
              {'id': 'order', 'status': 'accepted', 'total_minor': 12990}
            ]
          });
        case '/api/v1/orders/order':
          return respond({
            'address': 'Бишкек',
            'total_minor': 12990,
            'version': 3,
            'status': 'accepted',
            'can_request_cancellation': true,
            'lines': []
          });
        case '/api/v1/orders/order/cancel':
          expect(request.headers['idempotency-key'], isNotEmpty);
          final fields = jsonDecode(request.body);
          expect(fields, {'version': 3, 'reason': 'Изменился адрес'});
          asked = true;
          return respond({'id': 'cancel-id', 'status': 'pending_review'}, 202);
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester
        .pumpWidget(BarkadApp(api: api, store: MemorySession('session')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Профиль'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Заказы'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('order'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Запросить отмену'));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.widgetWithText(TextField, 'Причина'), 'Изменился адрес');
    await tester.pumpAndSettle();
    await tester.tap(find.text('Отправить запрос'));
    await tester.pumpAndSettle();
    expect(asked, isTrue);
    expect(find.text('Запрос на отмену принят.'), findsOneWidget);
  });

  testWidgets(
      'claim receipt updates available quantities without reopening the order',
      (tester) async {
    final claimKeys = <String>[];
    var orderReads = 0;
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/orders/partner-order':
          orderReads++;
          return respond({
            'address': 'Бишкек',
            'total_minor': 56000,
            'lines': [
              {'sku': 'TEST', 'name': 'Манты', 'quantity': 4},
            ],
            'claim_eligible_lines': {'TEST': 4},
          });
        case '/api/v1/claims':
          expect(request.method, 'POST');
          claimKeys.add(request.headers['idempotency-key']!);
          expect(jsonDecode(request.body), {
            'order_id': 'partner-order',
            'sku': 'TEST',
            'reason': 'Повреждена упаковка',
            'quantity': claimKeys.length < 3 ? 2 : 1,
          });
          if (claimKeys.length == 1) {
            return respond({'message': 'Временный сбой'}, 503);
          }
          if (claimKeys.length == 2) {
            return respond({
              'id': 'claim-first',
              'claim_eligible_lines': {'TEST': 1},
            });
          }
          return respond({'id': 'claim-last', 'claim_eligible_lines': {}}, 201);
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: OrderDetailsScreen(api: api, id: 'partner-order'),
    ));
    await tester.pumpAndSettle();
    final open = find.text('Подать претензию · Манты');
    final submit = find.text('Отправить запрос');
    await tester.tap(open);
    await tester.pumpAndSettle();
    await tester.enterText(
        find.widgetWithText(TextFormField, 'Количество до 4'), '2');
    await tester.enterText(
        find.widgetWithText(TextField, 'Причина'), 'Повреждена упаковка');
    await tester.pumpAndSettle();
    await tester.tap(submit);
    await tester.pumpAndSettle();
    expect(find.text('Временный сбой'), findsOneWidget);
    await tester.tap(find.text('Повторить тот же запрос'));
    await tester.pumpAndSettle();
    expect(claimKeys[0], claimKeys[1]);
    expect(find.text('Претензия зарегистрирована.'), findsOneWidget);
    expect(find.text('Фото претензии · TEST'), findsOneWidget);

    await tester.tap(open);
    await tester.pumpAndSettle();
    expect(find.text('Количество до 1'), findsOneWidget);
    await tester.enterText(
        find.widgetWithText(TextField, 'Причина'), 'Повреждена упаковка');
    await tester.pumpAndSettle();
    await tester.tap(submit);
    await tester.pumpAndSettle();
    expect(claimKeys[2], isNot(claimKeys[1]));
    expect(open, findsNothing);
    expect(find.text('Фото претензии · TEST'), findsNWidgets(2));
    expect(orderReads, 1);
  });

  testWidgets('partner can open the registered claim from its confirmation',
      (tester) async {
    const reason = 'Повреждение при доставке';
    const claim = {
      'id': 'new-claim',
      'order_id': 'partner-order',
      'sku': 'TEST',
      'name': 'Манты',
      'quantity': 1,
      'reason': reason,
      'status': 'open',
    };
    var submissions = 0;
    var orderReads = 0;
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/orders/partner-order':
          orderReads++;
          return respond({
            'site_id': 'site-one',
            'address': 'Бишкек',
            'total_minor': 10000,
            'lines': [
              {'sku': 'TEST', 'name': 'Манты', 'quantity': 1},
            ],
            'claim_cases': [
              if (submissions > 0) {...claim, 'history': []},
            ],
            'claim_photo_cases': [
              if (submissions > 0) {'id': 'new-claim', 'sku': 'TEST'},
            ],
            'claim_eligible_lines': {if (submissions == 0) 'TEST': 1},
          });
        case '/api/v1/claims':
          expect(request.method, 'POST');
          submissions++;
          return respond({...claim, 'claim_eligible_lines': {}}, 201);
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(
        MaterialApp(home: OrderDetailsScreen(api: api, id: 'partner-order')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Подать претензию · Манты'));
    await tester.pumpAndSettle();
    await tester.enterText(find.widgetWithText(TextField, 'Причина'), reason);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Отправить запрос'));
    await tester.pumpAndSettle();
    expect(find.text('Претензия зарегистрирована.'), findsOneWidget);
    expect(orderReads, 1);
    final viewClaim = find.text('Открыть претензию');
    expect(viewClaim, findsOneWidget);
    await tester.tap(viewClaim);
    await tester.pumpAndSettle();
    expect(find.text(reason), findsOneWidget);
    expect(find.text('Фото претензии'), findsOneWidget);
    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(find.text('Претензия зарегистрирована.'), findsOneWidget);
    expect(submissions, 1);
    expect(orderReads, 2);
  });

  testWidgets(
      'claim discussion shows manager replies and sends partner comments',
      (tester) async {
    const path = '/api/v1/claims/claim-01/comments';
    const reply = {
      'id': 'manager-comment',
      'author': 'manager',
      'body': 'Проверили поставку',
      'created_at': '2026-12-07T10:00:00Z',
    };
    const sent = {
      'id': 'partner-comment',
      'author': 'partner',
      'body': 'Упаковка повреждена',
      'created_at': '2026-12-07T10:10:00Z',
    };
    String? sentKey;
    final api = fakeApi((request) async {
      if (request.url.path == '/api/v1/orders/partner-order') {
        return respond({
          'site_id': 'site-one',
          'address': 'Бишкек',
          'total_minor': 10000,
          'lines': [],
          'claim_cases': [
            {
              'id': 'claim-01',
              'name': 'Манты',
              'quantity': 1,
              'status': 'open',
              'reason': 'Повреждение',
              'history': [],
            },
          ],
          'claim_photo_cases': [
            {'id': 'claim-01', 'sku': 'TEST'},
          ],
        });
      }
      expect(request.url.path, path);
      if (request.method == 'GET') {
        return respond({
          'items': [reply],
          'next_offset': null
        });
      }
      expect(request.headers['idempotency-key'], isNotEmpty);
      expect(jsonDecode(request.body), {'body': sent['body']});
      final key = request.headers['idempotency-key'];
      if (sentKey == null) {
        sentKey = key;
        throw http.ClientException('Response lost after save');
      }
      expect(key, sentKey);
      return respond(sent, 200);
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
        home: OrderDetailsScreen(
            api: api, id: 'partner-order', claimId: 'claim-01')));
    await tester.pumpAndSettle();
    final discussion = find.text('Обсуждение претензии');
    expect(discussion, findsOneWidget);
    await tester.tap(discussion);
    await tester.pumpAndSettle();
    expect(find.text('Проверили поставку'), findsOneWidget);
    expect(find.text('Менеджер'), findsOneWidget);
    await tester.enterText(find.byType(TextField), sent['body']!);
    await tester.pump();
    await tester.tap(find.text('Отправить'));
    await tester.pumpAndSettle();
    expect(find.text('Проверьте подключение к сети.'), findsOneWidget);
    expect(sentKey, isNotEmpty);
    expect(tester.widget<TextField>(find.byType(TextField)).controller!.text,
        sent['body']);
    await tester.tap(find.text('Отправить'));
    await tester.pumpAndSettle();
    expect(find.text('Упаковка повреждена'), findsOneWidget);
    expect(tester.widget<TextField>(find.byType(TextField)).controller!.text,
        isEmpty);
  });

  testWidgets('claim comment notice opens the discussion and marks it read',
      (tester) async {
    final requests = <String>[];
    final api = fakeApi((request) async {
      final path = request.url.path;
      requests.add('${request.method} $path');
      switch (path) {
        case '/api/v1/notifications':
          return respond({
            'items': [
              {
                'id': 10,
                'order_id': 'partner-order',
                'claim_id': 'claim-1',
                'event': 'claim_comment',
                'destination': 'claim_discussion',
                'label': 'Новый комментарий к претензии',
                'read': false,
              },
            ],
          });
        case '/api/v1/notifications/10/read':
          return respond({'id': 10, 'read': true});
        case '/api/v1/claims/claim-1/comments':
          return respond({
            'items': [],
            'claim': {
              'id': 'claim-1',
              'order_id': 'partner-order',
              'name': 'Манты',
              'quantity': 1,
              'reason': 'Повреждение упаковки',
            },
          });
        default:
          return respond({}, 404);
      }
    });
    await tester.pumpWidget(MaterialApp(home: InboxScreen(api: api)));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Новый комментарий к претензии'));
    await tester.pumpAndSettle();
    expect(find.text('Обсуждение претензии'), findsOneWidget);
    expect(find.text('Заказ № partner-order'), findsOneWidget);
    expect(find.text('Манты × 1'), findsOneWidget);
    expect(find.text('Повреждение упаковки'), findsOneWidget);
    expect(requests, [
      'GET /api/v1/notifications',
      'POST /api/v1/notifications/10/read',
      'GET /api/v1/claims/claim-1/comments',
    ]);
    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(find.text('Прочитано'), findsOneWidget);
  });

  testWidgets('partner opens the claim decision history from a notification',
      (tester) async {
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/notifications':
          return respond({
            'items': [
              {
                'id': 9,
                'order_id': 'partner-order',
                'claim_id': 'claim-1',
                'event': 'claim_reject',
                'label': 'Претензия отклонена',
                'read': false
              },
            ],
          });
        case '/api/v1/notifications/9/read':
          expect(request.method, 'POST');
          return respond({'id': 9, 'read': true});
        case '/api/v1/claims/claim-1/photos':
          return respond({'items': []});
        case '/api/v1/orders/partner-order':
          return respond({
            'address': 'Бишкек',
            'total_minor': 56000,
            'lines': [
              {'sku': 'TEST', 'name': 'Манты', 'quantity': 4}
            ],
            'claim_photo_cases': [
              {'id': 'claim-1', 'sku': 'TEST'},
            ],
            'claim_cases': [
              {
                'id': 'claim-2',
                'name': 'Манты',
                'quantity': 1,
                'status': 'open',
                'reason': 'Другая претензия по этому заказу',
                'history': [],
              },
              {
                'id': 'claim-1',
                'sku': 'TEST',
                'name': 'Манты',
                'quantity': 2,
                'status': 'rejected',
                'reason': 'Нарушена упаковка',
                'history': [
                  {
                    'state': 'reviewing',
                    'reason': 'Запросили фото',
                    'created_at': '2026-12-02T08:00:00Z'
                  },
                  {
                    'state': 'rejected',
                    'reason': 'Проверили упаковку',
                    'created_at': '2026-12-02T09:00:00Z'
                  },
                ]
              },
            ],
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(home: InboxScreen(api: api)));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Претензия отклонена'));
    await tester.pumpAndSettle();
    expect(find.text('Претензии по заказу'), findsOneWidget);
    expect(find.text('Манты × 2'), findsOneWidget);
    expect(find.text('Манты × 1'), findsOneWidget);
    expect(tester.getTopLeft(find.text('Манты × 2')).dy,
        lessThan(tester.getTopLeft(find.text('Манты × 1')).dy));
    expect(find.text('Нарушена упаковка'), findsOneWidget);
    expect(find.text('История рассмотрения'), findsOneWidget);
    expect(find.text('Претензия рассматривается · 02.12.2026 14:00'),
        findsOneWidget);
    expect(find.text('Запросили фото'), findsOneWidget);
    expect(find.text('Претензия отклонена · 02.12.2026 15:00'), findsOneWidget);
    expect(find.text('Проверили упаковку'), findsOneWidget);
    final ownCard =
        find.ancestor(of: find.text('Манты × 2'), matching: find.byType(Card));
    final colleagueCard =
        find.ancestor(of: find.text('Манты × 1'), matching: find.byType(Card));
    final photoAction = find.text('Фото претензии');
    expect(find.descendant(of: colleagueCard, matching: photoAction),
        findsNothing);
    final ownPhotoAction = find.descendant(of: ownCard, matching: photoAction);
    expect(ownPhotoAction, findsOneWidget);
    expect(find.text('Фото претензии · TEST'), findsNothing);
    await tester.tap(ownPhotoAction);
    await tester.pumpAndSettle();
    expect(find.text('Добавить фото'), findsOneWidget);
  });

  testWidgets('customer can save and remove a favorite', (tester) async {
    var favorite = false;
    var favoriteReads = 0;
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
          return respond({
            'name': '',
            'language': 'ru',
            'marketing_opt_in': false,
            'version': 1
          });
        case '/api/v1/me/favorites':
          if (request.method == 'POST') {
            final fields = jsonDecode(request.body);
            expect(fields['sku'], 'TEST');
            favorite = fields['selected'] as bool;
          } else if (++favoriteReads == 1) {
            return respond({'message': 'Favorites unavailable'}, 503);
          }
          return respond({
            'items': favorite ? [item] : []
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester
        .pumpWidget(BarkadApp(api: api, store: MemorySession('session')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Каталог'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('В избранное'));
    await tester.pumpAndSettle();
    expect(favorite, isTrue);
    await tester.tap(find.text('Профиль'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Избранное'));
    await tester.pumpAndSettle();
    expect(find.text('Favorites unavailable'), findsOneWidget);
    await tester.tap(find.text('Favorites unavailable'));
    expect(tester.takeException(), isNull);
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Убрать из избранного'));
    await tester.pumpAndSettle();
    expect(favorite, isFalse);
    expect(find.text('Избранных товаров пока нет.'), findsOneWidget);
    expect(find.text('Проверьте подключение к сети.'), findsNothing);
  });
}
