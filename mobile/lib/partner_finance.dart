// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';

import 'api.dart';

class PartnerFinance extends StatefulWidget {
  final BarkadApi api;
  final List<Json> sites;

  const PartnerFinance({super.key, required this.api, required this.sites});

  @override
  State<PartnerFinance> createState() => _PartnerFinanceState();
}

class _PartnerFinanceState extends State<PartnerFinance> {
  late String site = widget.sites.first['id'] as String;
  late Future<Json> page = request(0);
  int offset = 0;
  static const pageSize = 30;

  Future<Json> request(int offset) => widget.api.get(
        '/partner/sites/${Uri.encodeComponent(site)}/finance',
        query: {'offset': '$offset', 'limit': '$pageSize'},
      );

  void load(int next) {
    setState(() {
      offset = next;
      page = request(offset);
    });
  }

  Future<void> openWebCabinet() async {
    final url = widget.api.base
        .resolve('/business/account/finance/')
        .replace(queryParameters: {'site': site});
    try {
      if (await launchUrl(url, mode: LaunchMode.externalApplication)) return;
    } catch (_) {
      // The external browser may be unavailable.
    }
    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Не удалось открыть веб-кабинет.')),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    return Column(children: [
      Padding(
        padding: const EdgeInsets.all(16),
        child: DropdownButtonFormField<String>(
          initialValue: site,
          decoration: const InputDecoration(labelText: 'Торговая точка'),
          isExpanded: true,
          items: [
            for (final row in widget.sites)
              DropdownMenuItem(
                value: row['id'] as String,
                child: Text('${row['company']} · ${row['name']}'),
              ),
          ],
          onChanged: (value) {
            if (value == null || value == site) return;
            site = value;
            load(0);
          },
        ),
      ),
      Expanded(
        child: FutureBuilder<Json>(
          future: page,
          builder: (context, snapshot) {
            if (snapshot.connectionState != ConnectionState.done) {
              return const Center(child: CircularProgressIndicator());
            }
            if (snapshot.hasError) {
              return Center(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Text(errorMessage(snapshot.error!)),
                    TextButton(
                      onPressed: () => load(0),
                      child: const Text('Обновить'),
                    ),
                  ],
                ),
              );
            }
            final result = snapshot.data!;
            final balance = result['balance'] as Json?;
            final documents = (result['documents'] as List).cast<Json>();
            return ListView(
              padding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
              children: [
                const ListTile(title: Text('Задолженность')),
                if (balance == null)
                  const ListTile(
                      title: Text('Данные о задолженности ещё не получены.'))
                else ...[
                  for (final (key, label) in const [
                    ('debt_minor', 'Задолженность'),
                    ('overdue_minor', 'Просрочено'),
                    ('credit_limit_minor', 'Кредитный лимит'),
                    ('available_credit_minor', 'Доступный кредит'),
                  ])
                    if (balance[key] case final int amount)
                      ListTile(
                          title: Text(label),
                          trailing: Text(formatSom(amount))),
                  if (balance['as_of'] case final String date)
                    ListTile(
                      title: const Text('Дата сведений из 1С'),
                      subtitle: Text(date),
                    ),
                ],
                const Divider(),
                const ListTile(title: Text('Документы')),
                if (documents.isEmpty)
                  const ListTile(title: Text('Документы ещё не получены.')),
                for (final row in documents)
                  ListTile(
                    title: Text('${row['kind_label']} · ${row['number']}'),
                    subtitle: Text(row['status_label'] as String),
                  ),
                if (documents.any((row) => row['download_path'] is String))
                  OutlinedButton(
                    onPressed: openWebCabinet,
                    child: const Text('Скачать PDF в веб-кабинете'),
                  ),
                Wrap(
                  children: [
                    if (offset > 0)
                      TextButton(
                        onPressed: () => load(offset - pageSize),
                        child: const Text('Предыдущая страница'),
                      ),
                    if (result['next_offset'] case final int next)
                      TextButton(
                        onPressed: () => load(next),
                        child: const Text('Следующая страница'),
                      ),
                  ],
                ),
              ],
            );
          },
        ),
      ),
    ]);
  }
}
