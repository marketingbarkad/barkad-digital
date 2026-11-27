import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:barkad_digital/main.dart';

import 'journeys_test.dart' show MemorySession, fakeApi, item, respond, retail;

void main() {
  testWidgets('cart reminder opens and refreshes the shared cart',
      (tester) async {
    FlutterSecureStorage.setMockInitialValues({});
    var quantity = 1;
    var readMarks = 0;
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
          return respond({
            'version': quantity,
            'lines': [
              {'sku': 'TEST', 'name': 'Манты', 'quantity': quantity}
            ]
          });
        case '/api/v1/notifications':
          return respond({
            'items': [
              {
                'id': 'campaign-reminder',
                'event': 'marketing',
                'read': false,
                'label': 'Незавершённая корзина',
                'message': 'В корзине есть товары',
                'destination': 'cart'
              }
            ]
          });
        case '/api/v1/notifications/campaign-reminder/read':
          readMarks++;
          return respond({'id': 'campaign-reminder', 'read': true});
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(BarkadApp(api: api, store: MemorySession('local')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Профиль'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Уведомления'));
    await tester.pumpAndSettle();
    quantity = 3;
    await tester.tap(find.text('Незавершённая корзина'));
    await tester.pumpAndSettle();
    expect(readMarks, 1);
    expect(find.textContaining('Количество: 3'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });
}
