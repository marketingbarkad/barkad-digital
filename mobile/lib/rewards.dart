// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'api.dart';
import 'order_details.dart' show orderEventTime;
import 'retail_strings.dart';

class RewardsScreen extends StatefulWidget {
  final BarkadApi api;

  const RewardsScreen({super.key, required this.api});

  @override
  State<RewardsScreen> createState() => _RewardsScreenState();
}

class _RewardsScreenState extends State<RewardsScreen> {
  String? selectedRound;
  Future<Json>? word;
  Future<Json>? referrals;

  Future<Json> loadWord() => widget.api.get(
        '/me/word-campaign',
        query: selectedRound == null
            ? null
            : {'campaign': selectedRound!},
      );

  Future<void> copy(String value) async {
    await Clipboard.setData(ClipboardData(text: value));
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
          content: Text(context.tr('Пригласительная ссылка скопирована.'))),
    );
  }

  @override
  Widget build(BuildContext context) {
    return DefaultTabController(
      length: 2,
      child: Scaffold(
        appBar: AppBar(
          title: Text(context.tr('Акции и бонусы')),
          bottom: TabBar(tabs: [
            Tab(
                child: Text(context.tr('Собери слово'),
                    textAlign: TextAlign.center)),
            Tab(
                child: Text(context.tr('Реферальные бонусы'),
                    textAlign: TextAlign.center)),
          ]),
        ),
        body: TabBarView(
          children: [
            Builder(
              builder: (_) => rewardPage(
                word ??= loadWord(),
                wordContents,
                () => setState(() => word = null),
              ),
            ),
            Builder(
              builder: (_) => rewardPage(
                referrals ??= widget.api.get('/me/referrals'),
                referralContents,
                () => setState(() => referrals = null),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget rewardPage(Future<Json> future, List<Widget> Function(Json) contents,
      VoidCallback refresh) {
    return FutureBuilder<Json>(
      future: future,
      builder: (context, snapshot) {
        if (snapshot.connectionState != ConnectionState.done) {
          return const Center(child: CircularProgressIndicator());
        }
        return ListView(
          padding: const EdgeInsets.all(16),
          children: [
            if (snapshot.hasError)
              Text(context.retailError(snapshot.error!))
            else
              ...contents(snapshot.data!),
            OutlinedButton(
                onPressed: refresh, child: Text(context.tr('Обновить'))),
          ],
        );
      },
    );
  }

  List<Widget> wordContents(Json data) {
    final campaign = data['campaign'] as Json?;
    if (campaign == null) return [Text(context.tr('Раунд ещё не открыт.'))];
    final slots = (data['slots'] as List).cast<Json>();
    final prize = campaign['prize'] as Json;
    return [
      rewardHeader(
        campaign['title'] as String,
        context.tr(
            'Одна буква за доставленный и оплаченный онлайн-заказ от {0} по товарам после скидок.',
            [formatSom(campaign['minimum_minor'] as int)]),
      ),
      const SizedBox(height: 12),
      Text(context.tr('Собрано букв: {0} / {1}', [
        slots.where((slot) => slot['collected'] == true).length,
        slots.length
      ])),
      Wrap(
        spacing: 8,
        runSpacing: 8,
        children: [
          for (final slot in slots)
            Semantics(
              label:
                  "${slot['letter']}, ${context.tr(slot['collected'] == true ? 'есть' : 'ожидается')}",
              excludeSemantics: true,
              child: Chip(
                backgroundColor: slot['collected'] == true
                    ? Theme.of(context).colorScheme.secondaryContainer
                    : null,
                label: Text(slot['letter'] as String),
              ),
            ),
        ],
      ),
      const SizedBox(height: 12),
      Text(prize['name'] as String,
          style: Theme.of(context).textTheme.titleMedium),
      if ((prize['details'] as String? ?? '').isNotEmpty)
        Text(prize['details'] as String),
      Text(context.tr(
        '«{0}» за каждую {1}-ю покупку, «{2}» за каждую {3}-ю. При совпадении первой выдаётся самая редкая буква.',
        [
          campaign['rare_letter'],
          campaign['rare_every'],
          campaign['rarest_letter'],
          campaign['rarest_every']
        ],
      )),
      if (campaign['accepting_orders'] != true)
        Text(context.tr('Начисление по этому раунду закрыто.')),
      if (data['prize'] case final Json won)
        Text(context.tr(won['status'] == 'handed_over'
            ? 'Приз вручён'
            : 'Вы собрали слово. Свяжитесь с BARKAD для получения приза.')),
      for (final round in (data['past_rounds'] as List).cast<Json>())
        TextButton(
          onPressed: () => setState(() {
            selectedRound = round['id'] as String;
            word = null;
          }),
          child: Text(round['title'] as String),
        ),
    ];
  }

  Widget rewardHeader(String title, [String? description]) {
    final theme = Theme.of(context);
    final foreground = theme.colorScheme.onPrimaryContainer;
    return Card(
      margin: EdgeInsets.zero,
      color: theme.colorScheme.primaryContainer,
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Semantics(
                header: true,
                child: Text(title,
                    style: theme.textTheme.headlineSmall
                        ?.copyWith(color: foreground))),
            if (description != null) ...[
              const SizedBox(height: 8),
              Text(description, style: TextStyle(color: foreground)),
            ],
          ],
        ),
      ),
    );
  }

  List<Widget> referralContents(Json data) {
    final entries = (data['entries'] as List).cast<Json>();
    return [
      rewardHeader(
          context.tr('Баланс: {0}', [formatSom(data['balance_minor'] as int)]),
          data['spend_enabled'] == true
              ? context
                  .tr('Бонусами можно оплатить часть или весь онлайн-заказ.')
              : null),
      const SizedBox(height: 12),
      if (data['invite_url'] case final String link) ...[
        Text(context.tr('За первую подходящую покупку друга: {0}',
            [formatSom(data['reward_minor'] as int)])),
        Text(context
            .tr('Приглашённых с начислением: {0}', [data['rewarded_count']])),
        SelectableText(link),
        TextButton(
            onPressed: () => copy(link),
            child: Text(context.tr('Скопировать ссылку'))),
      ] else
        Text(context.tr('Новые приглашения пока недоступны.')),
      const SizedBox(height: 12),
      Semantics(
          header: true,
          child: Text(context.tr('История операций'),
              style: Theme.of(context).textTheme.titleMedium)),
      if (entries.isEmpty) Text(context.tr('Операций пока нет.')),
      for (final entry in entries)
        ListTile(
          contentPadding: EdgeInsets.zero,
          title: Text(context.tr(switch (entry['kind']) {
            'reward' => 'Бонус за покупку друга',
            'spend' => 'Оплата заказа',
            _ => 'Возврат бонусов',
          })),
          subtitle: entry['created_at'] is String
              ? Text(orderEventTime(entry['created_at'] as String))
              : null,
          trailing: Text(formatSom(entry['delta_minor'] as int)),
        ),
    ];
  }
}
