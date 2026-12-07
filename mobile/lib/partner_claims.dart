// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'order_details.dart';
import 'retail_strings.dart';

class PartnerClaimsScreen extends StatefulWidget {
  final BarkadApi api;
  final String siteId;

  const PartnerClaimsScreen(
      {super.key, required this.api, required this.siteId});

  @override
  State<PartnerClaimsScreen> createState() => _PartnerClaimsScreenState();
}

class _PartnerClaimsScreenState extends State<PartnerClaimsScreen> {
  static const pageSize = 25;
  static const statusLabels = {
    '': 'Все статусы',
    'open': 'Новые',
    'reviewing': 'На рассмотрении',
    'accepted': 'Одобренные',
    'rejected': 'Отклонённые',
  };

  String status = '';
  int offset = 0;
  late Future<Json> feed = fetch();

  Future<Json> fetch() => widget.api.get('/claims', query: {
        'site_id': widget.siteId,
        if (status.isNotEmpty) 'status': status,
        'limit': '$pageSize',
        'offset': '$offset',
      });

  void loadPage(int start) => setState(() {
        offset = start;
        feed = fetch();
      });

  Future<void> openClaim(Json claim) async {
    final draft = await Navigator.of(context).push<Json>(MaterialPageRoute(
      builder: (_) => OrderDetailsScreen(
        api: widget.api,
        id: claim['order_id'] as String,
        claimId: claim['id'] as String,
      ),
    ));
    if (mounted && draft != null) Navigator.of(context).pop(draft);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(
          title: Text(context.tr('Претензии')),
          bottom: PreferredSize(
            preferredSize: const Size.fromHeight(52),
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 16),
              child: DropdownButton<String>(
                value: status,
                isExpanded: true,
                items: [
                  for (final option in statusLabels.entries)
                    DropdownMenuItem(
                      value: option.key,
                      child: Text(context.tr(option.value)),
                    ),
                ],
                onChanged: (value) {
                  if (value == null || value == status) return;
                  setState(() {
                    status = value;
                    offset = 0;
                    feed = fetch();
                  });
                },
              ),
            ),
          ),
          actions: [
            IconButton(
              onPressed: () => loadPage(0),
              tooltip: context.tr('Обновить'),
              icon: const Icon(Icons.refresh),
            ),
          ],
        ),
        body: FutureBuilder<Json>(
          future: feed,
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
                      onPressed: () => loadPage(offset),
                      child: Text(context.tr('Повторить')),
                    ),
                  ],
                ),
              );
            }
            final rows = jsonItems(snapshot.data!);
            final next = snapshot.data!['next_offset'] as int?;
            return ListView(
              padding: const EdgeInsets.all(12),
              children: [
                if (rows.isEmpty)
                  Text(context.tr('Претензий на этой странице нет.')),
                for (final claim in rows)
                  Card(
                    child: ListTile(
                      title: Text(claim['reason'] as String),
                      subtitle: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                              "${claim['name'] ?? claim['sku']} × ${claim['quantity']}"),
                          if (claim['name'] is String)
                            Text(claim['sku'] as String),
                          Text(context.tr(claimStatusLabel(claim['status']))),
                          if (claim['created_at'] case final String created)
                            Text(orderEventTime(created)),
                        ],
                      ),
                      trailing: const Icon(Icons.chevron_right),
                      onTap: () => openClaim(claim),
                    ),
                  ),
                Wrap(
                  spacing: 12,
                  children: [
                    if (offset > 0)
                      TextButton(
                        onPressed: () => loadPage(offset - pageSize),
                        child: Text(context.tr('Предыдущая страница')),
                      ),
                    if (next != null)
                      TextButton(
                        onPressed: () => loadPage(next),
                        child: Text(context.tr('Следующая страница')),
                      ),
                  ],
                ),
              ],
            );
          },
        ),
      );
}
