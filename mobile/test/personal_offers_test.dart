// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:barkad_digital/main.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, respond, retail;

void main() {
  for (final eligible in [true, false]) {
    testWidgets('home renders personal offer only when returned ($eligible)',
        (tester) async {
      FlutterSecureStorage.setMockInitialValues({});
      tester.view.devicePixelRatio = 1;
      tester.view.physicalSize = const Size(390, 1000);
      addTearDown(tester.view.resetDevicePixelRatio);
      addTearDown(tester.view.resetPhysicalSize);
      final api = fakeApi((request) async {
        switch (request.url.path) {
          case '/api/v1/me/contexts':
            return respond({...retail, 'account_id': 42});
          case '/api/v1/content/home':
            return respond({
              'categories': [],
              'blocks': [],
              'personal_offers': [
                if (eligible) {'name': 'Первая покупка', 'code': 'FIRST10'},
              ],
            });
          case '/api/v1/catalog/products':
            return respond({'items': []});
          default:
            throw StateError('Unexpected: ${request.url}');
        }
      });
      addTearDown(api.close);
      await tester
          .pumpWidget(BarkadApp(api: api, store: MemorySession('buyer')));
      await tester.pumpAndSettle();
      expect(find.text('Персональные предложения'),
          eligible ? findsOneWidget : findsNothing);
      expect(find.text('Первая покупка'),
          eligible ? findsOneWidget : findsNothing);
      expect(find.text('FIRST10'), eligible ? findsOneWidget : findsNothing);
      await tester.pumpWidget(const SizedBox.shrink());
    });
  }
}
