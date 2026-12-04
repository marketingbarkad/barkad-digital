// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:barkad_digital/workspace.dart';
import 'journeys_test.dart' show fakeApi, respond;

void main() {
  testWidgets('partner terms use the selected company and reload on request',
      (tester) async {
    tester.view.physicalSize = const Size(320, 780);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    var southReads = 0;
    final api = fakeApi((request) async {
      expect(request.headers['authorization'], 'Bearer partner-test');
      if (request.url.path == '/api/v1/partner/sites/north/terms') {
        return respond({
          'company': 'Склад',
          'site': 'Север',
          'cooperation_terms': '',
          'return_terms': ''
        });
      }
      expect(request.url.path, '/api/v1/partner/sites/south/terms');
      if (++southReads == 1) return respond({}, 503);
      return respond({
        'company': 'Магазины',
        'site': 'Юг',
        'cooperation_terms': 'Доставка по средам.',
        'return_terms': 'Возврат по накладной.',
      });
    })
      ..token = 'partner-test';
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
        home: Workspace(
      api: api,
      logout: () async {},
      profile: const {
        'role': 'partner',
        'sites': [
          {'id': 'north', 'company': 'Склад', 'name': 'Север'},
          {'id': 'south', 'company': 'Магазины', 'name': 'Юг'},
        ],
      },
    )));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Условия сотрудничества'));
    await tester.pumpAndSettle();
    expect(find.text('Условия сотрудничества пока не опубликованы.'),
        findsOneWidget);
    expect(find.text('Условия возврата пока не опубликованы.'), findsOneWidget);
    await tester.pageBack();
    await tester.pumpAndSettle();
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Магазины · Юг').last);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Условия сотрудничества'));
    await tester.pumpAndSettle();
    expect(find.text('Не удалось загрузить условия.'), findsOneWidget);
    await tester.tap(find.text('Повторить'));
    await tester.pumpAndSettle();
    expect(find.text('Магазины · Юг'), findsOneWidget);
    expect(find.text('Доставка по средам.'), findsOneWidget);
    expect(find.text('Возврат по накладной.'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
