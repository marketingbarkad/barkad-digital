// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'courier_report.dart';
import 'delivery_action_storage.dart';
import 'delivery_site.dart';
import 'expediter_reports.dart';
import 'inbox.dart';
import 'order_details.dart' show bishkekTime, clock, localInterval, twoDigits;

class DeliveryList extends StatefulWidget {
  final BarkadApi api;

  final bool showCourierReport;
  final int? accountId;
  final Future<void> Function() logout;

  const DeliveryList(
      {super.key,
      required this.api,
      required this.logout,
      this.accountId,
      required this.showCourierReport});

  @override
  State<DeliveryList> createState() => _DeliveryListState();
}

enum _TaskFilter {
  all('Все задания'),
  active('В работе'),
  finished('Завершённые');

  const _TaskFilter(this.label);
  final String label;
}

class _DeliveryListState extends State<DeliveryList> {
  late Future<Json> tasks =
      widget.api.get('/my/deliveries', query: {'limit': '100'});
  int tab = 0;
  _TaskFilter filter = _TaskFilter.all;
  bool busy = false;
  PendingDeliveryAction? pending;
  late final storage = widget.accountId == null
      ? null
      : DeliveryActionStorage(
          widget.api.base, widget.accountId!, widget.showCourierReport);
  bool restoring = false;
  Object? restoreError;

  @override
  void initState() {
    super.initState();
    if (storage != null) restorePending();
  }

  Future<void> restorePending() async {
    setState(() {
      restoring = true;
      restoreError = null;
    });
    try {
      final saved = await storage!.read();
      if (mounted) pending = saved;
    } catch (error) {
      if (mounted) restoreError = error;
    } finally {
      if (mounted) setState(() => restoring = false);
    }
  }

  Future<void> openSite(Json stop) async {
    await Navigator.of(context).push<void>(MaterialPageRoute(
      builder: (_) => DeliverySiteScreen(
        api: widget.api,
        planId: stop['plan_id'] as String,
        siteId: stop['site_id'] as String,
        siteName: stop['site_name'] as String,
      ),
    ));
    if (mounted) refresh();
  }

  Future<Json?> reviewedStop(Json item, String action) async {
    final point = await widget.api
        .get('/delivery-plans/${item['plan_id']}/sites/${item['site_id']}');
    if (!mounted) return null;
    for (final stop in (point['stops'] as List).cast<Json>()) {
      if (stop['id'] != item['id']) continue;
      if (!(stop['actions'] as List).contains(action)) break;
      if ((stop['review'] as Json?)?['required'] != false) {
        await openSite(stop);
        return null;
      }
      return stop;
    }
    refresh();
    throw const ApiFailure(409, 'Задание изменилось. Проверьте список заданий.');
  }

  Future<void> perform(Json item, String action) async {
    if (busy || pending != null) return;
    setState(() => busy = true);
    try {
      if (!widget.showCourierReport &&
          item['plan_id'] != null &&
          item['site_id'] != null &&
          (action == 'deliver' || action == 'partial')) {
        final current = await reviewedStop(item, action);
        if (current == null || !mounted) return;
        item = current;
      }
      Json evidence = {};
      if (action == 'collect') {
        final result = await showDialog<Json>(
          context: context,
          builder: (_) => _WarehouseReceipt(
            lines: (item['lines'] as List).cast<Json>(),
          ),
        );
        if (result == null || !mounted) return;
        evidence = result;
      } else if (action == 'deliver' ||
          action == 'fail' ||
          action == 'partial') {
        final result = await showDialog<Json>(
          context: context,
          builder: (context) => DeliveryConfirmation(
            action: action,
            address: item['address'] as String,
            plannedAcceptance: action == 'partial' &&
                !widget.showCourierReport &&
                item['plan_id'] != null,
            lines: action == 'partial'
                ? (item['lines'] as List).cast<Json>()
                : const [],
          ),
        );
        if (result == null || !mounted) return;
        evidence = result;
      }
      final request = (
        path: '/deliveries/${item['id']}/actions',
        key: newOperationKey(),
        body: {'version': item['version'], 'action': action, ...evidence},
      );
      await storage?.write(request);
      if (!mounted) return;
      pending = request;
      await sendPending();
    } catch (error) {
      showFailure(error);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> resend() async {
    if (busy || pending == null) return;
    setState(() => busy = true);
    try {
      await sendPending();
    } catch (error) {
      showFailure(error);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> sendPending() async {
    final request = pending!;
    try {
      await widget.api.post(request.path, request.body, key: request.key);
    } on ApiFailure catch (error) {
      if (error.status >= 400 &&
          error.status < 500 &&
          !const {401, 408, 429}.contains(error.status)) {
        await finishPending();
      }
      rethrow;
    }
    await finishPending();
  }

  Future<void> finishPending() async {
    await storage?.clear();
    if (!mounted) return;
    pending = null;
    refresh();
  }

  void showFailure(Object error) {
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(content: Text(errorMessage(error))),
    );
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

  void refresh() => setState(() {
        tasks = widget.api.get('/my/deliveries', query: {'limit': '100'});
      });

  Widget card(Json item) {
    final labels = {
      'collect': 'Получить со склада',
      'depart': 'Выехать',
      'deliver': widget.showCourierReport
          ? 'Подтвердить доставку'
          : 'Подтвердить передачу',
      'partial': 'Частичная приёмка',
      'fail': 'Доставить не удалось',
    };
    return _DeliveryCard(
      key: ValueKey(item['id']),
      item: item,
      statusLabel:
          deliveryStatusLabels[item['status']] ?? item['status'].toString(),
      paymentLabel: paymentLabel(item),
      actionLabels: labels,
      locked: busy || pending != null,
      onAction: (action) => perform(item, action),
    );
  }

  List<Widget> jobs(List<Json> records) {
    const finished = {'delivered', 'partial', 'failed'};
    final visible = records.where((item) => switch (filter) {
          _TaskFilter.all => true,
          _TaskFilter.active => !finished.contains(item['status']),
          _TaskFilter.finished => finished.contains(item['status']),
        });
    return [
      Wrap(
        spacing: 8,
        children: [
          for (final option in _TaskFilter.values)
            ChoiceChip(
              label: Text(option.label),
              selected: filter == option,
              onSelected: (_) => setState(() => filter = option),
            ),
        ],
      ),
      if (visible.isEmpty)
        empty(records.isEmpty
            ? 'Назначенных доставок пока нет.'
            : 'В этом разделе пока нет заданий.'),
      ...visible.map(card),
    ];
  }

  Widget empty(String message) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 20),
        child: Text(message),
      );

  Widget routeHeading(String name, {String? day}) {
    final date = DateTime.tryParse(day ?? '');
    final theme = Theme.of(context);
    return Card(
      color: theme.colorScheme.primaryContainer,
      child: ListTile(
        leading: Icon(Icons.route_outlined,
            color: theme.colorScheme.onPrimaryContainer),
        title: Semantics(header: true, child: Text(name)),
        subtitle: date == null
            ? null
            : Text(
                '${twoDigits(date.day)}.${twoDigits(date.month)}.${date.year}'),
        textColor: theme.colorScheme.onPrimaryContainer,
      ),
    );
  }

  List<Widget> routeStops(List<Json> stops) {
    stops.sort((a, b) =>
        (a['position'] as int? ?? 0).compareTo(b['position'] as int? ?? 0));
    if (widget.showCourierReport) return stops.map(card).toList();

    final sites = <String, List<Json>>{};
    for (final stop in stops) {
      if (stop['site_id'] case final String id) {
        (sites[id] ??= []).add(stop);
      }
    }
    final tiles = <Widget>[];
    for (final stop in stops) {
      final id = stop['site_id'] as String?;
      if (id == null) {
        tiles.add(card(stop));
        continue;
      }
      final orders = sites.remove(id);
      if (orders == null) continue;
      tiles.add(Card(
        child: ListTile(
          leading: const Icon(Icons.storefront_outlined),
          title: Text(stop['site_name'] as String),
          subtitle: Text(
              'Остановки ${orders.map((row) => row['position']).join(', ')}'),
          trailing: const Icon(Icons.chevron_right),
          onTap: () => openSite(stop),
        ),
      ));
    }
    return tiles;
  }

  List<Widget> routes(List<Json> records) {
    if (records.isEmpty) return [empty('Назначенных доставок пока нет.')];
    final groups = <String?, List<Json>>{};
    for (final item in records) {
      (groups[item['plan_id'] as String?] ??= []).add(item);
    }
    final unplanned = groups.remove(null);
    return [
      for (final stops in groups.values) ...[
        routeHeading(stops.first['plan_name'] as String? ?? 'Маршрут',
            day: stops.first['plan_day'] as String?),
        ...routeStops(stops),
        const SizedBox(height: 12),
      ],
      if (unplanned != null) ...[
        routeHeading('Вне маршрута'),
        ...unplanned.map(card),
      ],
    ];
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Scaffold(
      appBar: AppBar(
        title: Text(widget.showCourierReport ? 'Курьер' : 'Экспедитор'),
        actions: [
          IconButton(
            tooltip: 'Уведомления',
            icon: const Icon(Icons.notifications_outlined),
            onPressed: busy ||
                    restoring ||
                    restoreError != null ||
                    pending != null
                ? null
                : () async {
                    await Navigator.of(context).push<void>(MaterialPageRoute(
                      builder: (_) =>
                          InboxScreen(api: widget.api, openOrders: false),
                    ));
                    if (mounted) refresh();
                  },
          ),
          IconButton(
              onPressed: busy || restoring ? null : widget.logout,
              tooltip: 'Выйти',
              icon: const Icon(Icons.logout)),
        ],
      ),
      bottomNavigationBar: NavigationBar(
        selectedIndex: tab,
        onDestinationSelected: (index) => setState(() => tab = index),
        destinations: const [
          NavigationDestination(
              icon: Icon(Icons.assignment_outlined), label: 'Задания'),
          NavigationDestination(
              icon: Icon(Icons.route_outlined), label: 'Маршрут'),
        ],
      ),
      body: Column(children: [
        if (pending != null)
          FilledButton(
            onPressed: busy ? null : resend,
            child: const Text('Проверить результат отправки'),
          ),
        Expanded(
            child: FutureBuilder<Json>(
          future: tasks,
          builder: (context, snapshot) {
            if (restoring) {
              return const Center(child: CircularProgressIndicator());
            }
            if (restoreError case final error?) {
              return RetryPanel(error: error, onRetry: restorePending);
            }
            if (snapshot.connectionState != ConnectionState.done) {
              return const Center(child: CircularProgressIndicator());
            }
            if (snapshot.hasError) {
              return RetryPanel(error: snapshot.error!, onRetry: refresh);
            }
            final records = jsonItems(snapshot.data!);
            return ListView(
              key: PageStorageKey(tab),
              padding: const EdgeInsets.all(12),
              children: [
                Semantics(
                  header: true,
                  child: Text(
                      tab == 0 ? 'Назначенные доставки' : 'Маршрутные точки',
                      style: theme.textTheme.titleLarge),
                ),
                Wrap(
                  spacing: 8,
                  children: [
                    OutlinedButton.icon(
                      onPressed: busy || pending != null ? null : refresh,
                      icon: const Icon(Icons.refresh),
                      label: const Text('Обновить'),
                    ),
                    if (widget.showCourierReport)
                      TextButton(
                        onPressed: busy
                            ? null
                            : () => Navigator.of(context).push(
                                  MaterialPageRoute<void>(
                                      builder: (_) =>
                                          CourierReport(api: widget.api)),
                                ),
                        child: const Text('Отчёт курьера'),
                      ),
                    if (!widget.showCourierReport && tab == 1)
                      TextButton(
                        onPressed: busy || pending != null
                            ? null
                            : () => Navigator.of(context).push(
                                  MaterialPageRoute<void>(
                                      builder: (_) =>
                                          ExpediterReports(api: widget.api)),
                                ),
                        child: const Text('Отчёты по рейсам'),
                      ),
                  ],
                ),
                const SizedBox(height: 8),
                ...(tab == 0 ? jobs(records) : routes(records)),
              ],
            );
          },
        )),
      ]),
    );
  }
}

class _DeliveryCard extends StatelessWidget {
  final Json item;
  final String statusLabel;
  final String? paymentLabel;
  final Map<String, String> actionLabels;
  final bool locked;
  final ValueChanged<String> onAction;

  const _DeliveryCard({
    super.key,
    required this.item,
    required this.statusLabel,
    required this.paymentLabel,
    required this.actionLabels,
    required this.locked,
    required this.onAction,
  });

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final status = item['status'];
    final (icon, background, foreground) = switch (status) {
      'delivered' => (
          Icons.check_circle_outline,
          const Color(0xffe7f3e9),
          const Color(0xff225237)
        ),
      'failed' => (
          Icons.error_outline,
          theme.colorScheme.errorContainer,
          theme.colorScheme.onErrorContainer
        ),
      'in_transit' => (
          Icons.local_shipping_outlined,
          const Color(0xffe9effb),
          const Color(0xff244673)
        ),
      'partial' => (
          Icons.inventory_2_outlined,
          const Color(0xffffefd7),
          const Color(0xff693d0e)
        ),
      _ => (
          Icons.schedule,
          theme.colorScheme.secondaryContainer,
          theme.colorScheme.onSecondaryContainer
        ),
    };
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Wrap(
              spacing: 12,
              runSpacing: 8,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                Text(item['address'] as String,
                    style: theme.textTheme.titleMedium),
                DecoratedBox(
                  key: ValueKey('delivery-state-$status'),
                  decoration: BoxDecoration(
                      color: background,
                      borderRadius: BorderRadius.circular(8)),
                  child: Padding(
                    padding:
                        const EdgeInsets.symmetric(horizontal: 8, vertical: 5),
                    child: Wrap(
                      spacing: 5,
                      crossAxisAlignment: WrapCrossAlignment.center,
                      children: [
                        Icon(icon, size: 16, color: foreground),
                        Text(statusLabel,
                            style: theme.textTheme.labelMedium
                                ?.copyWith(color: foreground)),
                      ],
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 8),
            if (item['plan_name'] is String && item['position'] is int)
              Text('${item['plan_name']} · остановка ${item['position']}'),
            if (item['site_name'] case final String site when site.isNotEmpty)
              Text(site, style: theme.textTheme.titleSmall),
            if (item['delivery_window'] case final Json window)
              Text(localInterval(window)),
            if (item['contact'] case final String contact
                when contact.isNotEmpty)
              Text(contact),
            if (paymentLabel case final label?) Text(label),
            if (status == 'assigned' && item['handoff_scheduled_at'] is String)
              Text(
                  'Выдача на складе · ${pickupTime(item['handoff_scheduled_at'] as String)} (Бишкек)'),
            if (item['transport_notes'] case final String notes
                when notes.isNotEmpty)
              Text(notes),
            if (item['handoff_retry_status'] == 'pending')
              const Text('Ожидает согласования повторной передачи')
            else if (item['handoff_retry_status'] == 'approved')
              const Text('Повторное получение согласовано'),
            if (item['handoff'] case final Json receipt) ...[
              if (receipt['status'] == 'waiting')
                const Text('Ожидает подтверждения склада')
              else if (receipt['status'] == 'discrepancy') ...[
                const Text('Расхождение при получении'),
                if (receipt['reason'] case final String reason
                    when reason.isNotEmpty)
                  Text(reason),
              ],
              if (receipt['collector_temperature_c']
                  case final String temperature)
                Text(
                    "Температура при получении ${temperature.replaceAll('.', ',')} °C"),
            ],
            if (item['completion_temperature_c'] case final String temperature)
              Text(
                  "Температура при завершении доставки ${temperature.replaceAll('.', ',')} °C"),
            if (item['ready_for_handoff'] == false)
              const Text('Склад ещё не подтвердил готовность'),
            if ((item['actions'] as List).isNotEmpty)
              const SizedBox(height: 12),
            Wrap(
              spacing: 8,
              runSpacing: 6,
              children: [
                for (final action in (item['actions'] as List)
                    .whereType<String>()
                    .where(actionLabels.containsKey))
                  if (action == 'partial' || action == 'fail')
                    OutlinedButton(
                        onPressed: locked ? null : () => onAction(action),
                        child: Text(actionLabels[action]!))
                  else
                    FilledButton(
                        onPressed: locked ? null : () => onAction(action),
                        child: Text(actionLabels[action]!)),
              ],
            ),
          ],
        ),
      ),
    );
  }
}

String pickupTime(String value) {
  final date = bishkekTime(value);
  return '${twoDigits(date.day)}.${twoDigits(date.month)} ${clock(date)}';
}

final _temperatureFormat = RegExp(r'^[+-]?[0-9]{1,3}(?:[.,][0-9]{1,2})?$');

bool _validTemperature(String value) =>
    value.isEmpty || _temperatureFormat.hasMatch(value);

class _TemperatureField extends StatelessWidget {
  const _TemperatureField(
      {super.key, required this.valid, required this.onChanged});

  final bool valid;
  final ValueChanged<String> onChanged;

  @override
  Widget build(BuildContext context) => TextField(
        decoration: InputDecoration(
          labelText: 'Фактическая температура, °C (необязательно)',
          errorText:
              valid ? null : 'Укажите температуру с точностью до двух знаков',
        ),
        keyboardType:
            const TextInputType.numberWithOptions(signed: true, decimal: true),
        onChanged: (value) => onChanged(value.trim()),
      );
}

class _WarehouseReceipt extends StatefulWidget {
  final List<Json> lines;

  const _WarehouseReceipt({required this.lines});

  @override
  State<_WarehouseReceipt> createState() => _WarehouseReceiptState();
}

class _WarehouseReceiptState extends State<_WarehouseReceipt> {
  int places = -1;
  String temperature = '';
  String reason = '';
  late final quantities = {
    for (final row in widget.lines)
      row['sku'] as String: row['quantity'] as int,
  };

  @override
  Widget build(BuildContext context) {
    final mismatch = widget.lines.any(
      (row) => quantities[row['sku']] != row['quantity'],
    );
    final validTemperature = _validTemperature(temperature);
    final valid = validTemperature &&
        quantities.values.every((quantity) => quantity >= 0) &&
        places >= (mismatch ? 0 : 1) &&
        (!mismatch || reason.isNotEmpty);
    return AlertDialog(
      title: const Text('Получение со склада'),
      scrollable: true,
      content: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text('Сверьте товары и укажите количество грузовых мест.'),
          TextField(
            key: const ValueKey('handoff-places'),
            decoration: const InputDecoration(labelText: 'Грузовых мест'),
            keyboardType: TextInputType.number,
            onChanged: (value) =>
                setState(() => places = int.tryParse(value) ?? -1),
          ),
          for (final row in widget.lines)
            TextFormField(
              key: ValueKey('handoff-quantity-${row['sku']}'),
              initialValue: row['quantity'].toString(),
              decoration: InputDecoration(
                labelText:
                    "${row['name']} · собрано ${row['quantity']} ${row['unit']}",
              ),
              keyboardType: TextInputType.number,
              onChanged: (value) => setState(() {
                quantities[row['sku'] as String] = int.tryParse(value) ?? -1;
              }),
            ),
          _TemperatureField(
            key: const ValueKey('handoff-temperature'),
            valid: validTemperature,
            onChanged: (value) => setState(() => temperature = value),
          ),
          if (mismatch)
            TextFormField(
              key: const ValueKey('handoff-reason'),
              initialValue: reason,
              decoration:
                  const InputDecoration(labelText: 'Причина расхождения'),
              maxLength: 400,
              onChanged: (value) => setState(() => reason = value.trim()),
            ),
        ],
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('Назад'),
        ),
        FilledButton(
          onPressed: !valid
              ? null
              : () => Navigator.pop(context, {
                    'places': places,
                    if (temperature.isNotEmpty) 'temperature_c': temperature,
                    'reason': mismatch ? reason : '',
                    'actual_lines': [
                      for (final entry in quantities.entries)
                        {'sku': entry.key, 'quantity': entry.value},
                    ],
                  }),
          child: const Text('Подтвердить получение'),
        ),
      ],
    );
  }
}

class DeliveryConfirmation extends StatefulWidget {
  final String action;
  final String address;
  final List<Json> lines;
  final bool plannedAcceptance;

  const DeliveryConfirmation(
      {super.key,
      required this.action,
      required this.address,
      required this.lines,
      this.plannedAcceptance = false});

  @override
  State<DeliveryConfirmation> createState() => _DeliveryConfirmationState();
}

class _DeliveryConfirmationState extends State<DeliveryConfirmation> {
  String reason = '';
  String recipient = '';
  String temperature = '';
  final returnReasons = <String, String>{};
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
    final returned = widget.lines.where((row) {
      final actual = quantities[row['sku']]!;
      return actual >= 0 && actual < (row['quantity'] as int);
    });
    final evidenceReady = widget.plannedAcceptance
        ? recipient.isNotEmpty &&
            returned
                .every((row) => returnReasons[row['sku']]?.isNotEmpty == true)
        : reason.isNotEmpty;
    final validTemperature = _validTemperature(temperature);
    final valid = evidenceReady &&
        validTemperature &&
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
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(widget.address),
          const SizedBox(height: 12),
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
          _TemperatureField(
            key: const ValueKey('completion-temperature'),
            valid: validTemperature,
            onChanged: (value) => setState(() => temperature = value),
          ),
          if (widget.plannedAcceptance) ...[
            TextField(
              key: const ValueKey('acceptance-recipient'),
              decoration: const InputDecoration(labelText: 'Получатель'),
              onChanged: (value) => setState(() => recipient = value.trim()),
              maxLength: 120,
            ),
            for (final row in returned)
              TextFormField(
                key: ValueKey('return-reason-${row['sku']}'),
                initialValue: returnReasons[row['sku']],
                decoration: InputDecoration(
                    labelText: 'Причина возврата · ${row['name']}'),
                onChanged: (value) => setState(() {
                  returnReasons[row['sku'] as String] = value.trim();
                }),
                maxLength: 300,
              ),
          ] else
            TextField(
              decoration: InputDecoration(
                  labelText:
                      widget.action == 'deliver' ? 'Получатель' : 'Причина'),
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
                      if (temperature.isNotEmpty) 'temperature_c': temperature,
                      'reason': widget.plannedAcceptance
                          ? 'Частичная приёмка'
                          : reason,
                      if (widget.plannedAcceptance)
                        'acceptance': {
                          'recipient': recipient,
                          'line_reasons': {
                            for (final row in returned)
                              row['sku'] as String: returnReasons[row['sku']]!,
                          },
                        },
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
