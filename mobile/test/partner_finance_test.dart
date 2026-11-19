import 'package:barkad_digital/workspace.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show fakeApi, item, respond;

void main() {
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
