import 'package:barkad_digital/workspace.dart';
import 'package:barkad_digital/partner_finance.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show fakeApi, item, respond;

void main() {
  testWidgets('finance changes context and pages without mixing balances',
      (tester) async {
    final paths = <String>[];
    final api = fakeApi((request) async {
      final site = request.url.pathSegments[4];
      final offset = request.url.queryParameters['offset'];
      paths.add('$site/$offset');
      final doc = {
        'kind_label': 'Счёт',
        'number': site == 'a'
            ? 'A'
            : offset == '0'
                ? 'B1'
                : 'B2',
        'status_label': 'Копия доступна',
        'download_path': '/private/file',
      };
      return respond({
        'balance': {
          'debt_minor': site == 'a' ? 100 : 200,
          'overdue_minor': 50,
          'credit_limit_minor': null,
          'as_of': '2026-11-19T04:00:00Z',
        },
        'documents': [doc],
        if (site == 'b' && offset == '0') 'next_offset': 30,
      });
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: PartnerFinance(api: api, sites: const [
          {'id': 'a', 'name': 'Утро', 'company': 'Тест'},
          {'id': 'b', 'name': 'Вечер', 'company': 'Тест'},
        ]),
      ),
    ));
    await tester.pumpAndSettle();
    expect(find.text('1,00 сом'), findsOneWidget);
    await tester.tap(find.text('Тест · Утро'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Тест · Вечер').last);
    await tester.pumpAndSettle();
    expect(find.text('1,00 сом'), findsNothing);
    expect(find.text('2,00 сом'), findsOneWidget);
    final next = find.text('Следующая страница');
    await tester.ensureVisible(next);
    await tester.tap(next);
    await tester.pumpAndSettle();
    expect(find.text('Счёт · B2'), findsOneWidget);
    expect(paths, ['a/0', 'b/0', 'b/30']);
  });

  testWidgets('partner finance uses only sites with a financial grant',
      (tester) async {
    final api = fakeApi((request) async {
      switch (request.url.path) {
        case '/api/v1/catalog/products':
          return respond({
            'items': [item]
          });
        case '/api/v1/partner/sites/finance-a/finance':
          expect(request.headers['authorization'], 'Bearer partner-session');
          return respond({
            'balance': null,
            'documents': [
              {
                'kind_label': 'Накладная',
                'number': 'ДЕМО-04',
                'status_label': 'Ошибка формирования',
              }
            ],
          });
      }
      throw StateError('Unexpected request: ${request.url}');
    })
      ..token = 'partner-session';
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: Workspace(
        api: api,
        profile: const {
          'role': 'partner',
          'sites': [
            {'id': 'ordering', 'name': 'Закупки', 'company': 'Тест'}
          ],
          'finance_sites': [
            {'id': 'finance-a', 'name': 'Разрешённая точка', 'company': 'Тест'}
          ],
        },
        logout: () async {},
      ),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Финансы и документы'));
    await tester.pumpAndSettle();
    expect(
        find.text('Данные о задолженности ещё не получены.'), findsOneWidget);
    expect(find.text('Накладная · ДЕМО-04'), findsOneWidget);
    expect(find.text('Ошибка формирования'), findsOneWidget);
    expect(find.text('Закупки'), findsNothing);
  });
}
