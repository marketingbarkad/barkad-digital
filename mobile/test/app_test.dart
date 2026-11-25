// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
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

  testWidgets('brand theme and sign-in fit a short window with large text',
      (tester) async {
    await tester.binding.setSurfaceSize(const Size(320, 360));
    addTearDown(() => tester.binding.setSurfaceSize(null));
    final api = BarkadApi(Uri.parse('https://example.test/api/v1'));
    addTearDown(api.close);
    await tester.pumpWidget(MediaQuery(
      data: const MediaQueryData(textScaler: TextScaler.linear(1.5)),
      child: BarkadApp(api: api, store: EmptySession()),
    ));
    await tester.pumpAndSettle();
    expect(find.bySemanticsLabel('BARKAD'), findsOneWidget);
    expect(
        tester
            .widget<MaterialApp>(find.byType(MaterialApp))
            .theme!
            .colorScheme
            .primary,
        const Color(0xff971333));
    expect(tester.takeException(), isNull);
    await tester.ensureVisible(find.text('Для бизнеса'));
    await tester.tap(find.text('Для бизнеса'));
    await tester.pumpAndSettle();
    expect(find.text('Магазины и HoReCa'), findsOneWidget);
  });

  test('checkout amounts use exact minor units', () {
    expect(formatSom(12990), '129,90 сом');
    expect(formatSom(500), '5,00 сом');
  });
}
