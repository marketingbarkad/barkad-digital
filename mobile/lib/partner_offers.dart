// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'buyer_home.dart' show catalogImage;

class PartnerOffersScreen extends StatefulWidget {
  const PartnerOffersScreen(
      {super.key, required this.api, required this.openCatalog});

  final BarkadApi api;
  final VoidCallback openCatalog;

  @override
  State<PartnerOffersScreen> createState() => _PartnerOffersScreenState();
}

class _PartnerOffersScreenState extends State<PartnerOffersScreen> {
  static const pageSize = 20;
  int offset = 0;
  late Future<Json> offers = fetchPage();

  Future<Json> fetchPage() => widget.api.get('/partner/offers', query: {
        'offset': '$offset',
        'limit': '$pageSize',
      });

  void loadPage(int nextOffset) {
    setState(() {
      offset = nextOffset;
      offers = fetchPage();
    });
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('Акции для партнёров')),
        body: FutureBuilder<Json>(
          future: offers,
          builder: (context, snapshot) {
            if (snapshot.connectionState != ConnectionState.done) {
              return const Center(child: CircularProgressIndicator());
            }
            if (snapshot.hasError) {
              return Center(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    const Text('Не удалось загрузить акции.'),
                    TextButton(
                        onPressed: () => loadPage(offset),
                        child: const Text('Повторить')),
                  ],
                ),
              );
            }
            final rows = (snapshot.data!['items'] as List).cast<Json>();
            final nextOffset = snapshot.data!['next_offset'] as int?;
            return ListView(
              key: ValueKey(offset),
              padding: const EdgeInsets.all(16),
              children: [
                FilledButton.icon(
                  onPressed: () {
                    Navigator.of(context).pop();
                    widget.openCatalog();
                  },
                  icon: const Icon(Icons.grid_view_outlined),
                  label: const Text('Открыть оптовый каталог'),
                ),
                if (rows.isEmpty)
                  const Padding(
                    padding: EdgeInsets.symmetric(vertical: 24),
                    child: Text('Активных акций пока нет.'),
                  ),
                for (final row in rows) _OfferCard(api: widget.api, offer: row),
                if (offset > 0 || nextOffset != null)
                  Wrap(
                    alignment: WrapAlignment.spaceBetween,
                    children: [
                      if (offset > 0)
                        OutlinedButton(
                          onPressed: () => loadPage(offset - pageSize),
                          child: const Text('Предыдущая'),
                        ),
                      if (nextOffset != null)
                        OutlinedButton(
                          onPressed: () => loadPage(nextOffset),
                          child: const Text('Следующая'),
                        ),
                    ],
                  ),
              ],
            );
          },
        ),
      );
}

class _OfferCard extends StatelessWidget {
  const _OfferCard({required this.api, required this.offer});

  final BarkadApi api;
  final Json offer;
  static final _date = RegExp(r'^(\d{4})-(\d{2})-(\d{2})T');

  @override
  Widget build(BuildContext context) {
    final artwork = catalogImage(
        api,
        {
          'url': offer['image_url'],
          'alt': offer['image_alt'],
          'requires_auth': true,
        },
        height: 160);
    final ends = _date.firstMatch(offer['ends_at'] as String? ?? '');
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            if (artwork != null) artwork,
            Semantics(
              header: true,
              child: Text(offer['title'] as String,
                  style: Theme.of(context).textTheme.titleLarge),
            ),
            const SizedBox(height: 8),
            Text(offer['body'] as String),
            if (ends != null) ...[
              const SizedBox(height: 8),
              Text('Действует до ${ends[3]}.${ends[2]}.${ends[1]}'),
            ],
          ],
        ),
      ),
    );
  }
}
