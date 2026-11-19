// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'courier_report.dart';
import 'market.dart';
import 'partner_finance.dart';
import 'rewards.dart';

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
    final finance =
        (profile['finance_sites'] as List? ?? const []).cast<Json>();
    final financeOnly = role == 'partner' &&
        finance.isNotEmpty &&
        (profile['sites'] as List).isEmpty;
    final Widget page = switch (role) {
      'courier' ||
      'expediter' =>
        DeliveryList(api: api, showCourierReport: role == 'courier'),
      'partner' when financeOnly => PartnerFinance(api: api, sites: finance),
      'partner' || 'customer' => Market(api: api, profile: profile),
      _ => const Center(child: Text('Откройте рабочее место в Back Office.')),
    };
    return Scaffold(
      appBar: AppBar(
        title: Text(switch (role) {
          'courier' => 'Курьер',
          'expediter' => 'Экспедитор',
          'partner' => financeOnly ? 'Финансы и документы' : 'Оптовые закупки',
          _ => 'Barkad Digital',
        }),
        actions: [
          if (role == 'customer')
            IconButton(
              tooltip: 'Акции и бонусы',
              icon: const Icon(Icons.redeem_outlined),
              onPressed: () => Navigator.of(context).push<void>(
                MaterialPageRoute(builder: (_) => RewardsScreen(api: api)),
              ),
            ),
          if (role == 'partner' && finance.isNotEmpty && !financeOnly)
            IconButton(
              tooltip: 'Финансы и документы',
              icon: const Icon(Icons.receipt_long_outlined),
              onPressed: () => Navigator.of(context).push<void>(
                MaterialPageRoute(
                  builder: (_) => Scaffold(
                    appBar: AppBar(title: const Text('Финансы и документы')),
                    body: PartnerFinance(api: api, sites: finance),
                  ),
                ),
              ),
            ),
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

  final bool showCourierReport;

  const DeliveryList(
      {super.key, required this.api, this.showCourierReport = false});

  @override
  State<DeliveryList> createState() => _DeliveryListState();
}

class _DeliveryListState extends State<DeliveryList> {
  late Future<Json> tasks =
      widget.api.get('/my/deliveries', query: {'limit': '100'});
  bool busy = false;
  ({String path, String key, Json body})? pending;

  Future<void> perform(Json item, String action) async {
    if (busy || pending != null) return;
    setState(() => busy = true);
    try {
      Json evidence = {};
      if (action == 'deliver' || action == 'fail' || action == 'partial') {
        final result = await showDialog<Json>(
          context: context,
          builder: (context) => DeliveryConfirmation(
            action: action,
            lines: action == 'partial'
                ? (item['lines'] as List).cast<Json>()
                : const [],
          ),
        );
        if (result == null || !mounted) return;
        evidence = result;
      }
      pending = (
        path: '/deliveries/${item['id']}/actions',
        key: newOperationKey(),
        body: {'version': item['version'], 'action': action, ...evidence},
      );
      await sendPending();
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> resend() async {
    if (busy || pending == null) return;
    setState(() => busy = true);
    try {
      await sendPending();
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> sendPending() async {
    final request = pending!;
    try {
      await widget.api.post(request.path, request.body, key: request.key);
      pending = null;
      if (mounted) refresh();
    } catch (error) {
      if (!mounted) return;
      if (error is ApiFailure &&
          error.status >= 400 &&
          error.status < 500 &&
          error.status != 408 &&
          error.status != 429) {
        pending = null;
        refresh();
      }
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(errorMessage(error))),
      );
    }
  }

  String? paymentLabel(Json item) {
    final payment = item['payment'] as Json?;
    if (payment == null) return null;
    return switch (payment['method']) {
      'cash_on_delivery' when payment['cash_receipt_recorded'] == true =>
        'Наличные подтверждены по чеку',
      'cash_on_delivery' when (payment['cash_due_minor'] as int) > 0 =>
        'Наличными по заказу ${formatSom(payment['cash_due_minor'] as int)}',
      'cash_on_delivery' => 'Наличными к получению 0 сом',
      'bonuses' => 'Оплачено бонусами',
      'gopay' when payment['status'] == 'test_paid' =>
        'GoPay · тестовая оплата подтверждена',
      'gopay' when payment['status'] == 'paid' => 'GoPay · оплата подтверждена',
      'gopay' => 'GoPay · ожидается подтверждение оплаты',
      _ => null,
    };
  }

  void refresh() => setState(
      () => tasks = widget.api.get('/my/deliveries', query: {'limit': '100'}));

  @override
  Widget build(BuildContext context) {
    const labels = {
      'collect': 'Получить со склада',
      'depart': 'Выехать',
      'deliver': 'Подтвердить доставку',
      'partial': 'Частичная приёмка',
      'fail': 'Доставить не удалось'
    };
    const states = {
      'assigned': 'Назначено',
      'collected': 'Получено со склада',
      'in_transit': 'В пути',
      'delivered': 'Доставлено',
      'partial': 'Частично принято',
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
                onPressed: busy || pending != null ? null : refresh,
                child: const Text('Обновить')),
            if (pending != null)
              FilledButton(
                onPressed: busy ? null : resend,
                child: const Text('Проверить результат отправки'),
              ),
            if (widget.showCourierReport)
              TextButton(
                onPressed: busy
                    ? null
                    : () => Navigator.of(context).push(
                          MaterialPageRoute<void>(
                              builder: (_) => CourierReport(api: widget.api)),
                        ),
                child: const Text('Отчёт курьера'),
              ),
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
                      if (item['plan_name'] is String &&
                          item['position'] is int)
                        Text(
                            '${item['plan_name']} · остановка ${item['position']}'),
                      Text(item['contact'] as String),
                      Text(states[item['status']] ?? item['status'].toString()),
                      if (paymentLabel(item) case final label?) Text(label),
                      for (final action in (item['actions'] as List)
                          .where(labels.containsKey))
                        TextButton(
                            onPressed: busy || pending != null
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

class DeliveryConfirmation extends StatefulWidget {
  final String action;
  final List<Json> lines;

  const DeliveryConfirmation(
      {super.key, required this.action, required this.lines});

  @override
  State<DeliveryConfirmation> createState() => _DeliveryConfirmationState();
}

class _DeliveryConfirmationState extends State<DeliveryConfirmation> {
  String reason = '';
  late final quantities = {
    for (final row in widget.lines)
      row['sku'] as String: row['quantity'] as int,
  };

  @override
  Widget build(BuildContext context) {
    final title = switch (widget.action) {
      'fail' => 'Причина неуспешной доставки',
      'partial' => 'Фактически принято',
      _ => 'Кто принял заказ?',
    };
    final valid = reason.isNotEmpty &&
        (widget.lines.isEmpty ||
            (quantities.values.any((quantity) => quantity > 0) &&
                widget.lines.every((row) =>
                    quantities[row['sku']]! >= 0 &&
                    quantities[row['sku']]! <= (row['quantity'] as int)) &&
                widget.lines
                    .any((row) => quantities[row['sku']] != row['quantity'])));
    return AlertDialog(
      title: Text(title),
      scrollable: true,
      content: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          for (final row in widget.lines)
            TextFormField(
              initialValue: row['quantity'].toString(),
              decoration: InputDecoration(
                labelText:
                    "${row['name']} (до ${row['quantity']} ${row['unit']})",
              ),
              keyboardType: TextInputType.number,
              onChanged: (value) => setState(() {
                quantities[row['sku'] as String] = int.tryParse(value) ?? -1;
              }),
            ),
          TextField(
            decoration: InputDecoration(
                labelText: widget.lines.isEmpty ? 'Подтверждение' : 'Причина'),
            onChanged: (value) => setState(() => reason = value.trim()),
            maxLength: 400,
          ),
        ],
      ),
      actions: [
        TextButton(
            onPressed: () => Navigator.pop(context),
            child: const Text('Назад')),
        FilledButton(
            onPressed: !valid
                ? null
                : () => Navigator.pop(context, {
                      'reason': reason,
                      if (widget.lines.isNotEmpty)
                        'actual_lines': [
                          for (final entry in quantities.entries)
                            {'sku': entry.key, 'quantity': entry.value},
                        ],
                    }),
            child: const Text('Подтвердить')),
      ],
    );
  }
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
