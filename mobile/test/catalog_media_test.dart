import 'package:barkad_digital/market.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys_test.dart' show fakeApi, item, respond, retail;

void main() {
  testWidgets('catalog uses only same origin product images', (tester) async {
    const path = '/media/content/3c0a9a63-6507-4799-8cd5-fcf2ed5af628/';
    final api = fakeApi((request) async {
      expect(request.url.path, '/api/v1/catalog/products');
      return respond({
        'items': [
          {
            ...item,
            'image': {'url': path, 'alt': 'Упаковка мантов'}
          },
          {
            ...item,
            'sku': 'SECOND',
            'name': 'Хинкали',
            'image': {'url': 'https://outside.example/package.png'}
          },
        ]
      });
    });
    addTearDown(api.close);
    await tester.pumpWidget(
        MaterialApp(home: Scaffold(body: Market(api: api, profile: retail))));
    await tester.pumpAndSettle();
    final image = tester.widget<Image>(find.byType(Image));
    expect(image.semanticLabel, 'Упаковка мантов');
    expect((image.image as NetworkImage).url, 'https://test.example$path');
  });

  testWidgets(
      'catalog selects the catalog rendition and ignores external variants',
      (tester) async {
    const base = '/media/content/3c0a9a63-6507-4799-8cd5-fcf2ed5af628/';
    final api = fakeApi((request) async => respond({
          'items': [
            {
              ...item,
              'image': {
                'url': base,
                'alt': 'Каталог',
                'variants': {'catalog': '${base}catalog/'}
              }
            },
            {
              ...item,
              'sku': 'OTHER',
              'image': {
                'url': base,
                'alt': 'Резервный адрес',
                'variants': {'catalog': 'https://outside.example/image.png'}
              }
            },
          ]
        }));
    addTearDown(api.close);
    await tester.pumpWidget(
        MaterialApp(home: Scaffold(body: Market(api: api, profile: retail))));
    await tester.pumpAndSettle();
    final images = tester.widgetList<Image>(find.byType(Image));
    expect(images.map((image) => (image.image as NetworkImage).url),
        ['https://test.example${base}catalog/', 'https://test.example$base']);
  });
}
