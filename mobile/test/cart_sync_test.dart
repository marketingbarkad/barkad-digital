import 'dart:convert';

import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import 'package:barkad_digital/main.dart';
import 'journeys_test.dart' show MemorySession, fakeApi, item, respond, retail;

void main() {
  for (final (tooltip, delta) in const [
    ('Уменьшить количество', -1),
    ('Увеличить количество', 1),
  ]) {
    testWidgets('synced cart line adjusts by $delta after a version conflict',
        (tester) async {
      FlutterSecureStorage.setMockInitialValues({});
      var version = 0;
      var quantity = 0;
      var writes = 0;
      var conflict = true;

      final api = fakeApi((request) async {
        switch (request.url.path) {
          case '/api/v1/me/contexts':
            return respond({...retail, 'account_id': 1, 'cart_sync': true});
          case '/api/v1/catalog/products':
            return respond({
              'items': [item]
            });
          case '/api/v1/content/home':
            return respond({'blocks': [], 'categories': []});
          case '/api/v1/cart':
            if (request.method == 'POST') {
              final change = jsonDecode(request.body) as Map<String, dynamic>;
              expect(change['action'], 'adjust');
              expect(change['sku'], 'TEST');
              expect(change['delta'], delta);
              writes++;
              if (conflict) {
                conflict = false;
                quantity++;
                return respond(
                    {'code': 'version_conflict', 'current_version': ++version},
                    409);
              }
              expect(change['version'], version);
              quantity += delta;
              version++;
            }
            return respond({
              'version': version,
              'lines': [
                if (quantity > 0)
                  {'sku': 'TEST', 'name': 'Манты', 'quantity': quantity}
              ]
            });
        }
        throw StateError('Unexpected request: ${request.url}');
      });
      addTearDown(api.close);
      await tester
          .pumpWidget(BarkadApp(api: api, store: MemorySession('local')));
      await tester.pumpAndSettle();
      version = 1;
      quantity = 2;
      await tester.tap(find.text('Корзина'));
      await tester.pumpAndSettle();
      expect(find.text('Манты'), findsOneWidget);
      expect(find.textContaining('Количество: 2'), findsOneWidget);
      final quantityControl = find.byTooltip(tooltip);
      expect(quantityControl, findsOneWidget);
      await tester.tap(quantityControl);
      await tester.pumpAndSettle();
      expect(find.textContaining('Количество: ${3 + delta}'), findsOneWidget);
      expect(writes, 2);
      expect(version, 3);
      await tester.pumpWidget(const SizedBox.shrink());
    });
  }
}
