// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'order_details.dart';

class PartnerOverview extends StatefulWidget {
  final BarkadApi api;
  final String siteId;
  final ValueChanged<String> openOrder;
  final VoidCallback openOrders;

  const PartnerOverview({
    super.key,
    required this.api,
    required this.siteId,
    required this.openOrder,
    required this.openOrders,
  });

  @override
  State<PartnerOverview> createState() => _PartnerOverviewState();
}

class _PartnerOverviewState extends State<PartnerOverview> {
  late Future<Json> overview = load();

  Future<Json> load() =>
      widget.api.get('/partner/sites/${widget.siteId}/overview');

  String dateLabel(String value) {
    final date = DateTime.parse(value);
    return '${twoDigits(date.day)}.${twoDigits(date.month)}.${date.year}';
  }

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Semantics(
                header: true,
                child: Text('Обзор закупок', style: text.titleLarge)),
            const SizedBox(height: 8),
            FutureBuilder<Json>(
              future: overview,
              builder: (context, snapshot) {
                if (snapshot.connectionState != ConnectionState.done) {
                  return const LinearProgressIndicator(
                      semanticsLabel: 'Загрузка обзора закупок');
                }
                if (snapshot.hasError) {
                  return Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      const Text('Не удалось загрузить обзор закупок.'),
                      TextButton(
                        onPressed: () => setState(() {
                          overview = load();
                        }),
                        child: const Text('Повторить'),
                      ),
                    ],
                  );
                }
                final data = snapshot.data!;
                final metrics = data['metrics'] as Json;
                final orders = (data['recent_orders'] as List).cast<Json>();
                final figures = {
                  'Всего заказов': '${metrics['orders']}',
                  'Сумма заказов без отменённых':
                      formatSom(metrics['ordered_total_minor'] as int),
                  'Заказов в работе': '${metrics['in_progress']}',
                };
                return Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                        '${dateLabel(data['since'] as String)} – ${dateLabel(data['until'] as String)}'),
                    const SizedBox(height: 12),
                    Wrap(
                      spacing: 20,
                      runSpacing: 8,
                      children: [
                        for (final entry in figures.entries)
                          Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(entry.value, style: text.titleMedium),
                              Text(entry.key, style: text.bodySmall),
                            ],
                          ),
                      ],
                    ),
                    const Divider(height: 24),
                    Semantics(
                        header: true,
                        child:
                            Text('Последние заказы', style: text.titleMedium)),
                    if (orders.isEmpty)
                      const Text('За этот период заказов нет.'),
                    for (final order in orders)
                      ListTile(
                        contentPadding: EdgeInsets.zero,
                        title: Text('№ ${order['id']}',
                            maxLines: 1, overflow: TextOverflow.ellipsis),
                        subtitle: Text(
                            '${orderEventTime(order['created_at'] as String)}\n'
                            '${orderStatusLabels[order['status']] ?? 'Статус обновляется'} · '
                            '${formatSom(order['total_minor'] as int)}'),
                        trailing: const Icon(Icons.chevron_right),
                        onTap: () => widget.openOrder(order['id'] as String),
                      ),
                    TextButton(
                        onPressed: widget.openOrders,
                        child: const Text('Вся история заказов')),
                  ],
                );
              },
            ),
          ],
        ),
      ),
    );
  }
}
