// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';

class PartnerTermsScreen extends StatefulWidget {
  const PartnerTermsScreen(
      {super.key, required this.api, required this.siteId});

  final BarkadApi api;
  final String siteId;

  @override
  State<PartnerTermsScreen> createState() => _PartnerTermsScreenState();
}

class _PartnerTermsScreenState extends State<PartnerTermsScreen> {
  late Future<Json> terms = fetch();

  Future<Json> fetch() => widget.api
      .get('/partner/sites/${Uri.encodeComponent(widget.siteId)}/terms');

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('Условия сотрудничества')),
        body: FutureBuilder<Json>(
          future: terms,
          builder: (context, snapshot) {
            if (snapshot.connectionState != ConnectionState.done) {
              return const Center(child: CircularProgressIndicator());
            }
            if (snapshot.hasError) {
              return Center(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    const Text('Не удалось загрузить условия.'),
                    TextButton(
                      onPressed: () => setState(() {
                        terms = fetch();
                      }),
                      child: const Text('Повторить'),
                    ),
                  ],
                ),
              );
            }
            final result = snapshot.data!;
            return ListView(
              padding: const EdgeInsets.all(16),
              children: [
                Text('${result['company']} · ${result['site']}',
                    style: Theme.of(context).textTheme.titleMedium),
                const SizedBox(height: 12),
                termsCard(
                  context,
                  'Закупки и поставки',
                  result['cooperation_terms'] as String,
                  'Условия сотрудничества пока не опубликованы.',
                ),
                termsCard(
                  context,
                  'Возвраты',
                  result['return_terms'] as String,
                  'Условия возврата пока не опубликованы.',
                ),
              ],
            );
          },
        ),
      );

  Widget termsCard(
          BuildContext context, String title, String body, String empty) =>
      Card(
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Semantics(
                header: true,
                child:
                    Text(title, style: Theme.of(context).textTheme.titleMedium),
              ),
              const SizedBox(height: 8),
              Text(body.isEmpty ? empty : body),
            ],
          ),
        ),
      );
}
