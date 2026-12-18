import 'dart:math';

// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'buyer_home.dart';
import 'cart_storage.dart';
import 'product_reviews.dart';
import 'retail_strings.dart';

const _characteristics = {
  'package': 'Вес и фасовка',
  'ingredients': 'Состав',
  'nutrition': 'Пищевая ценность',
  'storage': 'Условия хранения',
  'shelf_life': 'Срок годности',
  'preparation': 'Способ приготовления',
};

class ProductDetailsScreen extends StatefulWidget {
  const ProductDetailsScreen({
    super.key,
    required this.api,
    required this.productId,
    required this.language,
    this.siteId,
    required this.cartQuantity,
    required this.add,
    required this.openRelated,
    required this.openCart,
  });

  final BarkadApi api;
  final String productId;
  final String language;
  final String? siteId;
  final int Function() cartQuantity;
  final Future<bool> Function(Json product, int amount) add;
  final ValueChanged<Json> openRelated;
  final VoidCallback openCart;

  @override
  State<ProductDetailsScreen> createState() => _ProductDetailsScreenState();
}

class _ProductDetailsScreenState extends State<ProductDetailsScreen> {
  Future<Json>? details;
  bool adding = false;
  int? quantity;

  Future<Json> load() =>
      widget.api.get('/catalog/products/${widget.productId}', query: {
        'language': widget.language,
        if (widget.siteId != null) 'site_id': widget.siteId!,
      });

  Future<void> addToCart(Json product, int amount) async {
    setState(() => adding = true);
    try {
      if (await widget.add(product, amount)) quantity = null;
    } finally {
      if (mounted) setState(() => adding = false);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: Text(context.tr('Карточка товара'))),
        body: FutureBuilder<Json>(
          future: details ??= load(),
          builder: (context, snapshot) {
            if (snapshot.connectionState != ConnectionState.done) {
              return const Center(child: CircularProgressIndicator());
            }
            if (snapshot.hasError) {
              return Center(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Text(context.retailError(snapshot.error!)),
                    TextButton(
                      onPressed: () => setState(() => details = null),
                      child: Text(context.tr('Повторить')),
                    ),
                  ],
                ),
              );
            }
            final product = snapshot.data;
            if (product == null) {
              return const Center(child: CircularProgressIndicator());
            }
            return productBody(context, product);
          },
        ),
      );

  Widget productBody(BuildContext context, Json product) {
    final theme = Theme.of(context);
    final stock = product['available'] as int;
    final inCart = widget.cartQuantity();
    final wholesale = widget.siteId != null;
    final unit = product['unit'] as String;
    final unitPrice = product['unit_price_minor'] as int;
    final step = wholesale ? product['multiple'] as int : 1;
    final capacity = max(0, min(stock, CartStorage.maxQuantity) - inCart);
    final remaining = capacity - capacity % step;
    final amount = min(quantity ?? step, remaining);
    final image = catalogImage(widget.api, product['image'], height: 230);
    final description = product['description'] as String? ?? '';
    final characteristics = product['characteristics'] as Json? ?? {};
    final related = (product['related_products'] as List?)?.cast<Json>() ?? [];
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Text((product['category_label'] ?? product['category']) as String),
        Text(product['name'] as String, style: theme.textTheme.headlineSmall),
        if (image != null) image,
        Text("${context.tr('Артикул')} ${product['sku']}"),
        Text('${formatSom(unitPrice)} / $unit',
            style: theme.textTheme.titleMedium),
        Text(stock > 0
            ? context.tr('В наличии · {0} {1}', [stock, product['unit']])
            : context.tr('Временно нет')),
        if (description.isNotEmpty) ...[
          const SizedBox(height: 12),
          Text(description),
        ],
        const SizedBox(height: 16),
        Semantics(
            liveRegion: true,
            child: Text(context.tr('В корзине: {0}', [inCart]))),
        if (wholesale) ...[
          Text('Минимум для заказа: $step $unit'),
          Text('Кратность заказа: $step $unit'),
        ],
        if (remaining > 0)
          Row(children: [
            IconButton(
              tooltip: context.tr('Уменьшить количество'),
              onPressed: adding || amount <= step
                  ? null
                  : () => setState(() => quantity = amount - step),
              icon: const Icon(Icons.remove_circle_outline),
            ),
            Text("${context.tr('Количество')}: $amount"),
            IconButton(
              tooltip: context.tr('Увеличить количество'),
              onPressed: adding || amount >= remaining
                  ? null
                  : () => setState(() => quantity = amount + step),
              icon: const Icon(Icons.add_circle_outline),
            ),
          ]),
        if (wholesale && stock > 0)
          Semantics(
            liveRegion: true,
            child: Text(
              switch (remaining) {
                0 when capacity > 0 =>
                  'Остаток для добавления: $capacity $unit · минимум $step $unit',
                0 => 'Достигнут предел количества для этой позиции.',
                _ =>
                  'За выбранное количество: ${formatSom(unitPrice * amount)}',
              },
              style: theme.textTheme.titleSmall,
            ),
          ),
        FilledButton(
          onPressed: adding || remaining == 0
              ? null
              : () => addToCart(product, amount),
          child: Text(context.tr('Добавить в корзину')),
        ),
        if (inCart > 0)
          TextButton(
            onPressed: adding ? null : widget.openCart,
            child: Text(context.tr('Перейти в корзину')),
          ),
        if (characteristics.isNotEmpty) ...[
          const SizedBox(height: 16),
          Text(context.tr('Характеристики'),
              style: theme.textTheme.titleMedium),
          for (final entry in _characteristics.entries)
            if (characteristics[entry.key] case final String value)
              Padding(
                padding: const EdgeInsets.only(top: 8),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(context.tr(entry.value),
                        style: theme.textTheme.labelLarge),
                    Text(value),
                  ],
                ),
              ),
        ],
        if (related.isNotEmpty) ...[
          const SizedBox(height: 16),
          Text(context.tr('Похожие товары'),
              style: theme.textTheme.titleMedium),
          for (final item in related)
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton(
                onPressed: () => widget.openRelated(item),
                child: Text(item['name'] as String),
              ),
            ),
        ],
        if (product['reviews'] case final Json reviews) ...[
          const SizedBox(height: 16),
          ProductReviews(
              api: widget.api, productId: widget.productId, initial: reviews),
        ],
      ],
    );
  }
}
