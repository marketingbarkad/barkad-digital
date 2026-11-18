import 'package:barkad_digital/api.dart';
import 'package:barkad_digital/main.dart';
import 'package:flutter_test/flutter_test.dart';

class EmptySession implements SessionStore {
  @override
  Future<String?> read() async => null;

  @override
  Future<void> write(String? token) async {}
}

void main() {
  testWidgets('start shows both entry points and distinct business modes',
      (tester) async {
    final api = BarkadApi(Uri.parse('https://example.test/api/v1'));
    addTearDown(api.close);
    await tester.pumpWidget(BarkadApp(api: api, store: EmptySession()));
    await tester.pumpAndSettle();
    expect(find.text('Войти или начать'), findsOneWidget);
    expect(find.text('Для бизнеса'), findsOneWidget);
    await tester.tap(find.text('Для бизнеса'));
    await tester.pumpAndSettle();
    expect(find.text('Магазины и HoReCa'), findsOneWidget);
    expect(find.text('Курьер'), findsOneWidget);
    expect(find.text('Экспедитор'), findsOneWidget);
  });

  test('checkout amounts use exact minor units', () {
    expect(formatSom(12990), '129,90 сом');
    expect(formatSom(500), '5,00 сом');
  });
}
