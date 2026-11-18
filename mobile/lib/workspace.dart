// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'market.dart';

const orderLabels = {
  'accepted': 'Принят',
  'confirmed': 'Подтверждён',
  'in_progress': 'В работе',
  'fulfilled': 'Выполнен',
  'exception': 'Исключение',
};

class Workspace extends StatelessWidget {
  final BarkadApi api;
  final Json profile;
  final Future<void> Function() logout;

  const Workspace(
      {super.key,
      required this.api,
      required this.profile,
      required this.logout});

  @override
  Widget build(BuildContext context) {
    final role = profile['role'] as String;
    final Widget page = switch (role) {
      'courier' || 'expediter' => DeliveryList(api: api),
      'partner' || 'customer' => Market(api: api, profile: profile),
      _ => const Center(child: Text('Откройте рабочее место в Back Office.')),
    };
    return Scaffold(
      appBar: AppBar(
        title: Text(switch (role) {
          'courier' => 'Курьер',
          'expediter' => 'Экспедитор',
          'partner' => 'Оптовые закупки',
          _ => 'Barkad Digital',
        }),
        actions: [
          IconButton(
              onPressed: logout,
              tooltip: 'Выйти',
              icon: const Icon(Icons.logout))
        ],
      ),
      body: page,
    );
  }
}

class DeliveryList extends StatefulWidget {
  final BarkadApi api;

  const DeliveryList({super.key, required this.api});

  @override
  State<DeliveryList> createState() => _DeliveryListState();
}

class _DeliveryListState extends State<DeliveryList> {
  late Future<Json> tasks =
      widget.api.get('/my/deliveries', query: {'limit': '100'});
  bool busy = false;

  Future<void> perform(Json item, String action) async {
    if (busy) return;
    setState(() => busy = true);
    try {
      String? reason;
      if (action == 'deliver' || action == 'fail') {
        reason = await showDialog<String>(
          context: context,
          builder: (context) => ReasonDialog(failed: action == 'fail'),
        );
        if (reason == null) return;
      }
      await widget.api.post('/deliveries/${item['id']}/actions', {
        'version': item['version'],
        'action': action,
        if (reason != null) 'reason': reason,
      });
      if (mounted) refresh();
    } catch (error) {
      if (!mounted) return;
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(errorMessage(error))));
      if (error is ApiFailure && error.status == 409) refresh();
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  void refresh() => setState(
      () => tasks = widget.api.get('/my/deliveries', query: {'limit': '100'}));

  @override
  Widget build(BuildContext context) {
    const labels = {
      'collect': 'Получить со склада',
      'depart': 'Выехать',
      'deliver': 'Подтвердить доставку',
      'fail': 'Доставить не удалось'
    };
    const states = {
      'assigned': 'Назначено',
      'collected': 'Получено со склада',
      'in_transit': 'В пути',
      'delivered': 'Доставлено',
      'failed': 'Неуспешная попытка'
    };
    return FutureBuilder<Json>(
      future: tasks,
      builder: (context, snapshot) {
        if (snapshot.connectionState != ConnectionState.done) {
          return const Center(child: CircularProgressIndicator());
        }
        if (snapshot.hasError)
          return RetryPanel(error: snapshot.error!, onRetry: refresh);
        final records = jsonItems(snapshot.data!);
        return ListView(
          padding: const EdgeInsets.all(12),
          children: [
            OutlinedButton(
                onPressed: busy ? null : refresh,
                child: const Text('Обновить')),
            if (records.isEmpty)
              const Padding(
                  padding: EdgeInsets.all(16),
                  child: Text('Назначенных доставок пока нет.')),
            for (final item in records)
              Card(
                child: Padding(
                  padding: const EdgeInsets.all(12),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(item['address'] as String,
                          style: Theme.of(context).textTheme.titleMedium),
                      Text(item['contact'] as String),
                      Text(states[item['status']] ?? item['status'].toString()),
                      for (final action in (item['actions'] as List)
                          .where(labels.containsKey))
                        TextButton(
                            onPressed: busy
                                ? null
                                : () => perform(item, action as String),
                            child: Text(labels[action]!)),
                    ],
                  ),
                ),
              ),
          ],
        );
      },
    );
  }
}

class ReasonDialog extends StatefulWidget {
  final bool failed;

  const ReasonDialog({super.key, required this.failed});

  @override
  State<ReasonDialog> createState() => _ReasonDialogState();
}

class _ReasonDialogState extends State<ReasonDialog> {
  String reason = '';

  @override
  Widget build(BuildContext context) => AlertDialog(
        title: Text(widget.failed
            ? 'Причина неуспешной доставки'
            : 'Кто принял заказ?'),
        content: TextField(
          onChanged: (value) => setState(() => reason = value.trim()),
          maxLength: 400,
          autofocus: true,
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context),
              child: const Text('Назад')),
          FilledButton(
              onPressed:
                  reason.isEmpty ? null : () => Navigator.pop(context, reason),
              child: const Text('Подтвердить')),
        ],
      );
}

class RetryPanel extends StatelessWidget {
  final Object error;
  final VoidCallback onRetry;

  const RetryPanel({super.key, required this.error, required this.onRetry});

  @override
  Widget build(BuildContext context) => Center(
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Text(errorMessage(error)),
              TextButton(onPressed: onRetry, child: const Text('Повторить'))
            ],
          ),
        ),
      );
}
