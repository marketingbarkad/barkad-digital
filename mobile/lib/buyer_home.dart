import 'dart:typed_data';

// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'retail_strings.dart';

final _mediaPath = RegExp(
  r'^/media/content/[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}/$',
);

Widget? catalogImage(BarkadApi api, Object? image,
    {required double height,
    BoxFit fit = BoxFit.contain,
    String size = 'detail'}) {
  if (image case {'url': final String path, 'alt': final String alt}
      when _mediaPath.hasMatch(path)) {
    final variants = (image as Map)['variants'];
    final candidate = variants is Map ? variants[size] : null;
    final expected = size == 'detail' ? path : '$path$size/';
    final source = candidate == expected ? expected : path;
    if (image['requires_auth'] == true) {
      return _AudienceArtwork(
        key: ValueKey(source),
        api: api,
        path: source,
        alt: alt,
        height: height,
        fit: fit,
      );
    }
    return Image.network(
      api.base.resolve(source).toString(),
      height: height,
      width: double.infinity,
      fit: fit,
      semanticLabel: alt,
      errorBuilder: (_, __, ___) => const SizedBox.shrink(),
    );
  }
  return null;
}

class _AudienceArtwork extends StatefulWidget {
  const _AudienceArtwork(
      {super.key,
      required this.api,
      required this.path,
      required this.alt,
      required this.height,
      required this.fit});

  final BarkadApi api;
  final String path;
  final String alt;
  final double height;
  final BoxFit fit;

  @override
  State<_AudienceArtwork> createState() => _AudienceArtworkState();
}

class _AudienceArtworkState extends State<_AudienceArtwork> {
  late final Future<Uint8List?> artwork = widget.api.bannerArtwork(widget.path);

  @override
  Widget build(BuildContext context) => FutureBuilder<Uint8List?>(
        future: artwork,
        builder: (context, snapshot) {
          final bytes = snapshot.data;
          if (bytes == null) return const SizedBox.shrink();
          return Image.memory(bytes,
              height: widget.height,
              width: double.infinity,
              fit: widget.fit,
              semanticLabel: widget.alt,
              errorBuilder: (_, __, ___) => const SizedBox.shrink());
        },
      );
}

class CatalogProductCard extends StatelessWidget {
  const CatalogProductCard({
    super.key,
    required this.api,
    required this.product,
    required this.quantity,
    required this.change,
    this.onFavorite,
    this.onOpen,
    this.compact = false,
    this.updatingCart = false,
    this.wholesale = false,
  });

  final BarkadApi api;
  final Json product;
  final int quantity;
  final ValueChanged<int> change;
  final VoidCallback? onFavorite;
  final VoidCallback? onOpen;
  final bool compact;
  final bool updatingCart;
  final bool wholesale;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final stock = product['available'] as int;
    final step = product['multiple'] as int;
    final price = product['unit_price_minor'] as int;
    final previousPrice = product['previous_unit_price_minor'] as int?;
    final description = product['description'] as String? ?? '';
    final photo = catalogImage(api, product['image'],
        height: compact ? 104 : 144, size: compact ? 'thumbnail' : 'catalog');
    return Card(
      margin: const EdgeInsets.only(bottom: 10),
      elevation: 0,
      color: theme.colorScheme.surface,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(18),
        side: BorderSide(color: theme.colorScheme.outlineVariant),
      ),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            if (photo != null) photo,
            if ((product['category_label'] ?? product['category'])
                case final String category when category.isNotEmpty)
              Text(category, style: theme.textTheme.labelMedium),
            if (onOpen == null)
              Text(product['name'] as String,
                  style: theme.textTheme.titleMedium)
            else
              TextButton(
                onPressed: onOpen,
                style: TextButton.styleFrom(
                  padding: EdgeInsets.zero,
                  alignment: Alignment.centerLeft,
                  textStyle: theme.textTheme.titleMedium,
                ),
                child: Text(product['name'] as String),
              ),
            if (wholesale)
              Text("Арт. ${product['sku']}", style: theme.textTheme.bodySmall),
            if (!compact && description.isNotEmpty) Text(description),
            Text('${formatSom(price)} / ${product['unit']}',
                style: theme.textTheme.titleSmall),
            if (previousPrice != null && previousPrice != price)
              Text(
                  context.tr('Цена в прошлой покупке: {0}',
                      [formatSom(previousPrice)]),
                  style: theme.textTheme.bodySmall),
            Text(
                stock > 0
                    ? context
                        .tr('В наличии · {0} {1}', [stock, product['unit']])
                    : context.tr('Временно нет'),
                style: theme.textTheme.bodySmall),
            if (wholesale)
              Text('Кратность заказа: $step', style: theme.textTheme.bodySmall),
            Wrap(
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                IconButton(
                  tooltip: context.tr('Уменьшить количество'),
                  onPressed: updatingCart || quantity == 0
                      ? null
                      : () => change(-step),
                  icon: const Icon(Icons.remove_circle_outline),
                ),
                Text('$quantity'),
                IconButton(
                  tooltip: context.tr('Добавить в корзину'),
                  onPressed: updatingCart || quantity + step > stock
                      ? null
                      : () => change(step),
                  icon: const Icon(Icons.add_circle_outline),
                ),
                if (onFavorite != null)
                  IconButton(
                    tooltip: context.tr('В избранное'),
                    onPressed: onFavorite,
                    icon: const Icon(Icons.favorite_border),
                  ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}

class BuyerHome extends StatelessWidget {
  const BuyerHome({
    super.key,
    required this.api,
    required this.content,
    required this.catalog,
    required this.address,
    required this.refresh,
    required this.pickAddress,
    required this.openCatalog,
    required this.openRewards,
    required this.openOrders,
    required this.openPublications,
    required this.productCard,
    required this.checkedProductCard,
  });

  final BarkadApi api;
  final Future<Json> content;
  final Future<Json> Function() catalog;
  final String address;
  final Future<void> Function() refresh;
  final VoidCallback pickAddress;
  final void Function(String? category, {String? label}) openCatalog;
  final VoidCallback openRewards;
  final VoidCallback openOrders;
  final VoidCallback openPublications;
  final Widget Function(Json) productCard;
  final Widget Function(Json) checkedProductCard;

  @override
  Widget build(BuildContext context) {
    return FutureBuilder<Json>(
      future: content,
      builder: (context, snapshot) {
        final blocks =
            (snapshot.data?['blocks'] as List? ?? const []).cast<Json>();
        final offers = snapshot.connectionState == ConnectionState.done
            ? (snapshot.data?['personal_offers'] as List? ?? const [])
                .cast<Json>()
            : const <Json>[];
        final purchases =
            (snapshot.data?['buy_again'] as List? ?? const []).cast<Json>();
        final recommendations =
            (snapshot.data?['recommendations'] as List? ?? const [])
                .cast<Json>();
        final categories = [
          if (snapshot.data?['category_items'] case final List localized)
            for (final row in localized.cast<Json>())
              (key: row['key'] as String, label: row['label'] as String)
          else
            for (final key
                in (snapshot.data?['categories'] as List? ?? const [])
                    .cast<String>())
              (key: key, label: key),
        ];
        final hero = blocks.isNotEmpty && blocks.first['type'] == 'banner'
            ? blocks.first
            : null;
        return RefreshIndicator(
          onRefresh: refresh,
          child: ListView(
            physics: const AlwaysScrollableScrollPhysics(),
            padding: const EdgeInsets.fromLTRB(16, 4, 16, 20),
            children: [
              ListTile(
                contentPadding: EdgeInsets.zero,
                leading: const Icon(Icons.location_on_outlined),
                title: Text(
                    address.isEmpty
                        ? context.tr('Выбрать адрес доставки')
                        : address,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis),
                trailing: const Icon(Icons.chevron_right),
                onTap: pickAddress,
              ),
              OutlinedButton.icon(
                onPressed: () => openCatalog(null),
                icon: const Icon(Icons.search),
                label: Text(context.tr('Найти продукты')),
              ),
              const SizedBox(height: 12),
              _HomeBanner(
                api: api,
                block: hero,
                featured: true,
                onOpen: hero?['target'] == 'rewards'
                    ? openRewards
                    : () => openCatalog(null),
              ),
              if (snapshot.connectionState != ConnectionState.done)
                const LinearProgressIndicator(),
              if (snapshot.hasError)
                TextButton(
                    onPressed: refresh,
                    child: Text(context.tr('Обновить подборки'))),
              if (categories.isNotEmpty) ...[
                _SectionTitle(context.tr('Категории')),
                Wrap(
                  spacing: 8,
                  runSpacing: 4,
                  children: [
                    for (final category in categories)
                      ActionChip(
                          label: Text(category.label),
                          onPressed: () =>
                              openCatalog(category.key, label: category.label)),
                  ],
                ),
              ],
              if (offers.isNotEmpty) ...[
                _SectionTitle(context.tr('Персональные предложения')),
                for (final offer in offers)
                  Card(
                    child: ListTile(
                      title: Text(offer['name'] as String),
                      subtitle: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(context.tr('Промокод')),
                          SelectableText(offer['code'] as String),
                        ],
                      ),
                    ),
                  ),
              ],
              if (purchases.isNotEmpty)
                Column(
                  key: const Key('buy-again'),
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    _SectionTitle(context.tr('Купить снова')),
                    for (final row in purchases)
                      if (row['withdrawn'] == true)
                        Card(
                          child: ListTile(
                            title: Text(row['name'] as String),
                            subtitle: Text(context.tr('Товар снят с продажи')),
                          ),
                        )
                      else
                        checkedProductCard(row),
                  ],
                ),
              if (recommendations.isNotEmpty)
                Column(
                  key: const Key('recommendations'),
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    _SectionTitle(context.tr('Рекомендуем вам')),
                    for (final item in recommendations)
                      checkedProductCard(item),
                  ],
                ),
              for (final block in blocks.skip(hero == null ? 0 : 1))
                if (block['type'] == 'collection') ...[
                  _SectionTitle(block['title'] as String),
                  if (block['body'] case final String caption
                      when caption.isNotEmpty)
                    Padding(
                        padding: const EdgeInsets.only(bottom: 8),
                        child: Text(caption)),
                  for (final row
                      in (block['products'] as List? ?? const []).cast<Json>())
                    productCard(row),
                ] else if (block['type'] == 'banner')
                  Padding(
                    padding: const EdgeInsets.only(top: 12),
                    child: _HomeBanner(
                      api: api,
                      block: block,
                      onOpen: block['target'] == 'rewards'
                          ? openRewards
                          : () => openCatalog(null),
                    ),
                  ),
              if (snapshot.connectionState == ConnectionState.done &&
                  !blocks.any((block) => block['type'] == 'collection'))
                FutureBuilder<Json>(
                  future: catalog(),
                  builder: (context, items) {
                    final products =
                        items.hasData ? jsonItems(items.data!) : const <Json>[];
                    if (products.isEmpty) return const SizedBox.shrink();
                    return Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        _SectionTitle(context.tr('Из каталога')),
                        for (final product in products.take(3))
                          productCard(product),
                      ],
                    );
                  },
                ),
              const SizedBox(height: 12),
              Wrap(
                spacing: 8,
                runSpacing: 8,
                children: [
                  OutlinedButton.icon(
                    onPressed: openRewards,
                    icon: const Icon(Icons.redeem_outlined),
                    label: Text(context.tr('Акции и бонусы')),
                  ),
                  OutlinedButton.icon(
                    onPressed: openOrders,
                    icon: const Icon(Icons.replay),
                    label: Text(context.tr('Мои заказы')),
                  ),
                  OutlinedButton.icon(
                    onPressed: openPublications,
                    icon: const Icon(Icons.menu_book_outlined),
                    label: Text(context.tr('Новости и рецепты')),
                  ),
                ],
              ),
            ],
          ),
        );
      },
    );
  }
}

class _SectionTitle extends StatelessWidget {
  const _SectionTitle(this.title);

  final String title;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.only(top: 18, bottom: 9),
        child: Semantics(
          header: true,
          child: Text(title, style: Theme.of(context).textTheme.titleLarge),
        ),
      );
}

class _HomeBanner extends StatelessWidget {
  const _HomeBanner(
      {required this.api,
      required this.block,
      required this.onOpen,
      this.featured = false});

  final BarkadApi api;
  final Json? block;
  final VoidCallback onOpen;
  final bool featured;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final photo = catalogImage(api, block?['image'],
            height: featured ? 168 : 132, fit: BoxFit.cover) ??
        (featured && block == null
            ? Image.asset('assets/home-dinner.webp',
                height: 168,
                width: double.infinity,
                fit: BoxFit.cover,
                semanticLabel: context.tr('Манты с зеленью на тарелке'))
            : null);
    final title =
        block?['title'] as String? ?? context.tr('Домашний вкус с доставкой');
    final body = block?['body'] as String? ??
        context.tr('Манты, пельмени, вареники и тесто с доставкой по Бишкеку.');
    return Card(
      clipBehavior: Clip.antiAlias,
      margin: EdgeInsets.zero,
      elevation: 0,
      color: const Color(0xfff6e9db),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(22)),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (photo != null) photo,
          Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Semantics(
                    header: true,
                    child: Text(title, style: theme.textTheme.headlineSmall)),
                if (body.isNotEmpty) ...[const SizedBox(height: 6), Text(body)],
                const SizedBox(height: 10),
                FilledButton(
                    onPressed: onOpen,
                    child: Text(block?['button_label'] as String? ??
                        context.tr('Смотреть каталог'))),
              ],
            ),
          ),
        ],
      ),
    );
  }
}
