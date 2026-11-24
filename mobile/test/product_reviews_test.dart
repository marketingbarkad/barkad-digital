import 'dart:convert';

import 'package:barkad_digital/product_details.dart';
import 'package:barkad_digital/product_reviews.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show fakeApi, item, respond;

void main() {
  testWidgets('an unchanged rejected review can still be edited',
      (tester) async {
    const rejected = <String, Object?>{
      'rating': 4,
      'text': 'Упаковка целая',
      'status': 'rejected',
      'reason': 'Уточните отзыв',
    };
    var attempts = 0;
    final api = fakeApi((request) async {
      expect(request.method, 'POST');
      attempts++;
      return respond(rejected);
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: ProductReviews(
          api: api,
          productId: 'product-id',
          initial: {'items': [], 'own': rejected, 'can_submit': true},
        ),
      ),
    ));
    await tester.tap(find.byType(DropdownButtonFormField<int>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('4').last);
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextFormField), 'Упаковка целая');
    final submit = find.widgetWithText(FilledButton, 'Отправить отзыв');
    await tester.tap(submit);
    await tester.pumpAndSettle();
    expect(attempts, 1);
    expect(submit, findsOneWidget);
    expect(find.text('Упаковка целая'), findsOneWidget);
  });

  testWidgets(
      'buyer submits a rating and sees the public review after moderation',
      (tester) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(390, 844);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.view.resetPhysicalSize);
    const id = 'ed6f6c02-8f06-47c0-bd1d-ba9663fd97e4';
    const path = '/api/v1/catalog/products/$id';
    var submitted = false;
    var published = false;
    Map<String, Object?> own() => {
          'id': 'review-id',
          'rating': 4,
          'text': 'Упаковка целая',
          'status': published ? 'published' : 'pending',
          'reason': '',
          'version': 1
        };
    Map<String, Object?> reviews() => {
          'count': published ? 1 : 0,
          'average': published ? '4.0' : null,
          'items': [
            if (published) {'rating': 4, 'text': 'Упаковка целая'}
          ],
          'next_offset': null,
          'can_submit': !submitted,
          'own': submitted ? own() : null,
        };
    final api = fakeApi((request) async {
      if (request.url.path == path)
        return respond({...item, 'reviews': reviews()});
      if (request.url.path == '$path/reviews') {
        if (request.method == 'POST') {
          expect(jsonDecode(request.body),
              {'rating': 4, 'text': 'Упаковка целая'});
          submitted = true;
          return respond(own());
        }
        return respond(reviews());
      }
      throw StateError('Unexpected request: ${request.url}');
    });
    addTearDown(api.close);
    await tester.pumpWidget(MaterialApp(
      home: ProductDetailsScreen(
        api: api,
        productId: id,
        language: 'ru',
        cartQuantity: () => 0,
        add: (_, __) async => false,
        openRelated: (_) {},
        openCart: () {},
      ),
    ));
    await tester.pumpAndSettle();
    final field = find.byType(DropdownButtonFormField<int>);
    expect(field, findsOneWidget);
    await tester.ensureVisible(field);
    await tester.tap(field);
    await tester.pumpAndSettle();
    await tester.tap(find.text('4').last);
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextFormField), 'Упаковка целая');
    final submit = find.widgetWithText(FilledButton, 'Отправить отзыв');
    await tester.ensureVisible(submit);
    await tester.tap(submit);
    await tester.pumpAndSettle();
    expect(find.text('Отзыв на модерации'), findsOneWidget);
    expect(find.text('Упаковка целая'), findsNothing);
    published = true;
    final refresh = find.widgetWithText(TextButton, 'Обновить отзывы');
    await tester.ensureVisible(refresh);
    await tester.tap(refresh);
    await tester.pumpAndSettle();
    expect(find.text('Ваш отзыв опубликован'), findsOneWidget);
    expect(find.textContaining('4,0'), findsOneWidget);
    expect(find.text('Упаковка целая'), findsOneWidget);
  });
}
