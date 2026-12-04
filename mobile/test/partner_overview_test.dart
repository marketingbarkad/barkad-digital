// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart' show RenderParagraph;
import 'package:flutter_test/flutter_test.dart';

import 'package:barkad_digital/workspace.dart';
import 'journeys_test.dart' show fakeApi, respond;

void main() {
  testWidgets('purchase figures precede compact shortcuts on a narrow phone',
      (tester) async {
    tester.view.physicalSize = const Size(320, 640);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final api = fakeApi((request) async {
      expect(request.url.path, '/api/v1/partner/sites/north/overview');
      return respond({
        'since': '2026-11-05',
        'until': '2026-12-04',
        'metrics': {
          'orders': 2,
          'ordered_total_minor': 27500,
          'in_progress': 1
        },
        'recent_orders': [],
      });
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: Workspace(
        api: api,
        logout: () async {},
        profile: const {
          'role': 'partner',
          'sites': [
            {'id': 'north', 'company': 'Оптовик', 'name': 'Север'}
          ],
        },
      ),
    ));
    await tester.pumpAndSettle();
    final amount = find.text('275,00 сом');
    expect(amount.hitTestable(), findsOneWidget);
    final catalog = find.text('Открыть оптовый каталог');
    final offers = find.text('Акции для партнёров');
    await tester.ensureVisible(catalog);
    expect(tester.getBottomLeft(amount).dy,
        lessThan(tester.getTopLeft(catalog).dy));
    expect(tester.getTopLeft(catalog).dy,
        closeTo(tester.getTopLeft(offers).dy, 12));
    expect(tester.takeException(), isNull);
  });

  testWidgets('partner home reloads the selected outlet and opens its order',
      (tester) async {
    tester.view.physicalSize = const Size(320, 1100);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    const orderId = '398bc5fb-ca73-4014-95c0-ed39348fc46e';
    var southReads = 0;
    final overview = {
      'since': '2026-11-05',
      'until': '2026-12-04',
      'metrics': {'orders': 0, 'ordered_total_minor': 0, 'in_progress': 0},
      'recent_orders': [],
    };
    final api = fakeApi((request) async {
      expect(request.headers['authorization'], 'Bearer partner-test');
      switch (request.url.path) {
        case '/api/v1/partner/sites/north/overview':
          return respond(overview);
        case '/api/v1/partner/sites/south/overview':
          if (++southReads == 1) return respond({}, 503);
          return respond({
            ...overview,
            'metrics': {
              'orders': 1,
              'ordered_total_minor': 27500,
              'in_progress': 1
            },
            'recent_orders': [
              {
                'id': orderId,
                'status': 'accepted',
                'total_minor': 27500,
                'created_at': '2026-12-04T08:15:00Z'
              },
            ],
          });
        case '/api/v1/orders':
          expect(request.url.queryParameters['site_id'], 'south');
          return respond({'items': []});
        case '/api/v1/orders/$orderId':
          return respond({
            'id': orderId,
            'address': 'Адрес на юге',
            'status': 'accepted',
            'total_minor': 27500,
            'lines': []
          });
        default:
          fail('Unexpected path ${request.url.path}');
      }
    })
      ..token = 'partner-test';
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
        builder: (context, child) => MediaQuery(
              data: MediaQuery.of(context)
                  .copyWith(textScaler: const TextScaler.linear(1.5)),
              child: child!,
            ),
        home: Workspace(
          api: api,
          logout: () async {},
          profile: const {
            'role': 'partner',
            'sites': [
              {'id': 'north', 'company': 'Оптовик', 'name': 'Север'},
              {'id': 'south', 'company': 'Оптовик', 'name': 'Юг'},
            ],
          },
        )));
    await tester.pumpAndSettle();
    expect(find.text('Обзор закупок'), findsOneWidget);
    expect(find.text('05.11.2026 – 04.12.2026'), findsOneWidget);
    expect(find.text('За этот период заказов нет.'), findsOneWidget);

    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Оптовик · Юг').last);
    await tester.pumpAndSettle();
    expect(find.text('За этот период заказов нет.'), findsNothing);
    expect(find.text('Не удалось загрузить обзор закупок.'), findsOneWidget);
    await tester.tap(find.text('Повторить'));
    await tester.pumpAndSettle();
    expect(find.text('275,00 сом'), findsOneWidget);
    final order = find.text('№ $orderId');
    await tester.ensureVisible(order);
    await tester.pumpAndSettle();
    final paragraph = tester.renderObject<RenderParagraph>(order);
    expect(paragraph.didExceedMaxLines, isFalse,
        reason: 'Partners must be able to read the complete order number.');
    expect(order.hitTestable(), findsOneWidget);
    await tester.tap(order);
    await tester.pumpAndSettle();
    expect(find.text('Карточка заказа'), findsOneWidget);
    expect(find.text('Адрес на юге'), findsOneWidget);
    await tester.pageBack();
    await tester.pumpAndSettle();
    final history = find.text('Вся история заказов');
    await tester.ensureVisible(history);
    await tester.tap(history);
    await tester.pumpAndSettle();
    expect(find.text('Заказов пока нет.'), findsOneWidget);
    expect(southReads, 2);
    expect(tester.takeException(), isNull);
  });
}
