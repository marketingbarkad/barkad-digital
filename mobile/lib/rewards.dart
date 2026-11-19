// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'api.dart';

class RewardsScreen extends StatefulWidget {
  final BarkadApi api;

  const RewardsScreen({super.key, required this.api});

  @override
  State<RewardsScreen> createState() => _RewardsScreenState();
}

class _RewardsScreenState extends State<RewardsScreen> {
  late Future<Json> word = widget.api.get('/me/word-campaign');
  late Future<Json> referrals = widget.api.get('/me/referrals');

  Future<void> copy(String value) async {
    await Clipboard.setData(ClipboardData(text: value));
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('Пригласительная ссылка скопирована.')),
    );
  }

  @override
  Widget build(BuildContext context) {
    return DefaultTabController(
      length: 2,
      child: Scaffold(
        appBar: AppBar(
          title: const Text('Акции и бонусы'),
          bottom: const TabBar(tabs: [
            Tab(text: 'Собери слово'),
            Tab(text: 'Реферальные бонусы'),
          ]),
        ),
        body: TabBarView(
          children: [
            rewardPage(
              word,
              wordContents,
              () => setState(() => word = widget.api.get('/me/word-campaign')),
            ),
            rewardPage(
              referrals,
              referralContents,
              () => setState(() => referrals = widget.api.get('/me/referrals')),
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
              Text(errorMessage(snapshot.error!))
            else
              ...contents(snapshot.data!),
            OutlinedButton(onPressed: refresh, child: const Text('Обновить')),
          ],
        );
      },
    );
  }

  List<Widget> wordContents(Json data) {
    final campaign = data['campaign'] as Json?;
    if (campaign == null) return [const Text('Раунд ещё не открыт.')];
    final slots = (data['slots'] as List).cast<Json>();
    final prize = campaign['prize'] as Json;
    return [
      Text(campaign['title'] as String,
          style: Theme.of(context).textTheme.headlineSmall),
      const SizedBox(height: 8),
      Text(
        'Одна буква за доставленный и оплаченный онлайн-заказ от '
        '${formatSom(campaign['minimum_minor'] as int)} по товарам после скидок.',
      ),
      const SizedBox(height: 12),
      Wrap(
        spacing: 8,
        runSpacing: 8,
        children: [
          for (final slot in slots)
            Semantics(
              label:
                  '${slot['letter']}, ${slot['collected'] == true ? 'есть' : 'ожидается'}',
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
      Text(
        '«${campaign['rare_letter']}» за каждую ${campaign['rare_every']}-ю покупку, '
        '«${campaign['rarest_letter']}» за каждую ${campaign['rarest_every']}-ю. '
        'При совпадении первой выдаётся самая редкая буква.',
      ),
      if (campaign['accepting_orders'] != true)
        const Text('Начисление по этому раунду закрыто.'),
      if (data['prize'] case final Json won)
        Text(won['status'] == 'handed_over'
            ? 'Приз вручён'
            : 'Вы собрали слово. Свяжитесь с BARKAD для получения приза.'),
      for (final round in (data['past_rounds'] as List).cast<Json>())
        TextButton(
          onPressed: () => setState(() => word = widget.api.get(
                '/me/word-campaign',
                query: {'campaign': round['id'] as String},
              )),
          child: Text(round['title'] as String),
        ),
    ];
  }

  List<Widget> referralContents(Json data) {
    return [
      Text('Баланс: ${formatSom(data['balance_minor'] as int)}',
          style: Theme.of(context).textTheme.headlineSmall),
      if (data['invite_url'] case final String link) ...[
        Text('За первую подходящую покупку друга: '
            '${formatSom(data['reward_minor'] as int)}'),
        Text('Приглашённых с начислением: ${data['rewarded_count']}'),
        SelectableText(link),
        TextButton(
            onPressed: () => copy(link),
            child: const Text('Скопировать ссылку')),
      ] else
        const Text('Новые приглашения пока недоступны.'),
      for (final entry in (data['entries'] as List).cast<Json>())
        ListTile(
          title: Text(switch (entry['kind']) {
            'reward' => 'Бонус за покупку друга',
            'spend' => 'Оплата заказа',
            _ => 'Возврат бонусов',
          }),
          trailing: Text(formatSom(entry['delta_minor'] as int)),
        ),
    ];
  }
}
