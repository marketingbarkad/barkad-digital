// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'retail_strings.dart';

class ProductReviews extends StatefulWidget {
  const ProductReviews({
    super.key,
    required this.api,
    required this.productId,
    required this.initial,
  });

  final BarkadApi api;
  final String productId;
  final Json initial;

  @override
  State<ProductReviews> createState() => _ProductReviewsState();
}

class _ProductReviewsState extends State<ProductReviews> {
  final form = GlobalKey<FormState>();
  final text = TextEditingController();
  late Json data = widget.initial;
  int? rating;
  Object? error;
  bool loading = false;

  String get path => '/catalog/products/${widget.productId}/reviews';

  @override
  void dispose() {
    text.dispose();
    super.dispose();
  }

  Future<void> request(
      Future<Json> Function() send, ValueChanged<Json> apply) async {
    setState(() {
      loading = true;
      error = null;
    });
    try {
      final result = await send();
      if (mounted) setState(() => apply(result));
    } catch (failure) {
      if (mounted) setState(() => error = failure);
    } finally {
      if (mounted) setState(() => loading = false);
    }
  }

  Future<void> refresh([int offset = 0]) => request(
        () => widget.api.get(path, query: {'offset': '$offset', 'limit': '10'}),
        (result) => data = offset == 0
            ? result
            : {
                ...result,
                'items': [...jsonItems(data), ...jsonItems(result)]
              },
      );

  Future<void> submit() async {
    if (!form.currentState!.validate()) return;
    await request(
      () => widget.api.post(path, {'rating': rating, 'text': text.text.trim()}),
      (own) {
        final rejected = own['status'] == 'rejected';
        data = {...data, 'can_submit': rejected, 'own': own};
        if (rejected) return;
        rating = null;
        text.clear();
      },
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final own = data['own'] as Json?;
    final canSubmit = data['can_submit'] == true;
    final ownStatus = switch (own?['status']) {
      'pending' => context.tr('Отзыв на модерации'),
      'published' => context.tr('Ваш отзыв опубликован'),
      'rejected' => "${context.tr('Отзыв отклонён')}. ${own!['reason']}",
      _ => null,
    };
    final average = data['average'] as String?;
    final next = data['next_offset'] as int?;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(context.tr('Оценки и отзывы'), style: theme.textTheme.titleMedium),
        Text(average == null
            ? context.tr('Пока нет опубликованных отзывов.')
            : context.tr('Средняя оценка: {0} из 5 · оценок: {1}', [
                average.replaceAll('.', ','),
                data['count'],
              ])),
        if (ownStatus != null)
          Semantics(liveRegion: true, child: Text(ownStatus)),
        if (error != null)
          Semantics(liveRegion: true, child: Text(context.retailError(error!))),
        if (loading) const LinearProgressIndicator(),
        if (canSubmit)
          Form(
            key: form,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                DropdownButtonFormField<int>(
                  initialValue: rating,
                  decoration: InputDecoration(labelText: context.tr('Оценка')),
                  validator: (value) =>
                      value == null ? context.tr('Выберите оценку') : null,
                  items: [
                    for (var value = 1; value <= 5; value++)
                      DropdownMenuItem(value: value, child: Text('$value')),
                  ],
                  onChanged: loading ? null : (value) => rating = value,
                ),
                TextFormField(
                  controller: text,
                  enabled: !loading,
                  maxLength: 1000,
                  minLines: 2,
                  maxLines: 4,
                  decoration:
                      InputDecoration(labelText: context.tr('Текст отзыва')),
                ),
                FilledButton(
                  onPressed: loading ? null : submit,
                  child: Text(context.tr('Отправить отзыв')),
                ),
              ],
            ),
          )
        else if (own == null)
          Text(context.tr(
              'Оставить отзыв можно после доставки заказа с этим товаром.')),
        for (final row in jsonItems(data))
          ListTile(
            contentPadding: EdgeInsets.zero,
            title: Text(
                "${row['rating']} / 5 · ${context.tr('Подтверждённая покупка')}"),
            subtitle: (row['text'] as String).isEmpty
                ? null
                : Text(row['text'] as String),
          ),
        Wrap(children: [
          TextButton(
            onPressed: loading ? null : () => refresh(),
            child: Text(context.tr('Обновить отзывы')),
          ),
          if (next != null && next <= 50000)
            TextButton(
              onPressed: loading ? null : () => refresh(next),
              child: Text(context.tr('Следующие отзывы')),
            ),
        ]),
      ],
    );
  }
}
