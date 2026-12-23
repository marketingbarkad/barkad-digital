// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';

import 'api.dart';
import 'claim_discussion.dart';
import 'claim_photos.dart';
import 'gopay_panel.dart';
import 'order_support.dart';
import 'partner_finance.dart';
import 'retail_strings.dart';

const orderStatusLabels = {
  'accepted': 'Принят',
  'confirmed': 'Подтверждён',
  'in_progress': 'В работе',
  'fulfilled': 'Выполнен',
  'exception': 'Исключение',
  'cancelled': 'Отменён',
};

String claimStatusLabel(Object? status) => switch (status) {
      'open' => 'Претензия зарегистрирована.',
      'reviewing' => 'Претензия рассматривается',
      'accepted' => 'Претензия одобрена',
      'rejected' => 'Претензия отклонена',
      _ => 'Статус обновляется',
    };

Future<bool> _launchClaimContact(Uri uri) =>
    launchUrl(uri, mode: LaunchMode.externalApplication);

class OrderDetailsScreen extends StatefulWidget {
  final BarkadApi api;
  final String id;
  final String? claimId;
  final bool allowRepeat;
  final bool showOrderDocuments;
  final Future<bool> Function(Uri) launchClaimContact;

  const OrderDetailsScreen({
    super.key,
    required this.api,
    required this.id,
    this.claimId,
    this.allowRepeat = true,
    this.showOrderDocuments = true,
    this.launchClaimContact = _launchClaimContact,
  });

  @override
  State<OrderDetailsScreen> createState() => _OrderDetailsScreenState();
}

class _OrderDetailsScreenState extends State<OrderDetailsScreen> {
  late Future<Json> details = loadDetails();

  Future<Json> loadDetails() async {
    final order = await widget.api.get('/orders/${widget.id}');
    final claimId = widget.claimId;
    final cases = (order['claim_cases'] as List?)?.cast<Json>();
    if (claimId == null ||
        cases == null ||
        cases.any((claim) => claim['id'] == claimId)) {
      return order;
    }
    // Older claims can be absent from the bounded order response.
    try {
      final claim = await widget.api.get('/claims/$claimId');
      if (claim['id'] == claimId && claim['order_id'] == widget.id) {
        final names = {
          for (final line in (order['lines'] as List).cast<Json>())
            line['sku']: line['name'],
        };
        return {
          ...order,
          'claim_cases': [
            {...claim, 'name': names[claim['sku']] ?? claim['sku']},
            ...cases,
          ],
        };
      }
    } on ApiFailure catch (error) {
      if (error.status != 404) rethrow;
    }
    return order;
  }

  void refresh() => setState(() {
        details = loadDetails();
      });

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(
          title: Text(context.tr('Карточка заказа')),
          actions: [
            IconButton(
              onPressed: refresh,
              tooltip: context.tr('Обновить'),
              icon: const Icon(Icons.refresh),
            ),
          ],
        ),
        body: FutureBuilder<Json>(
          future: details,
          builder: (context, snapshot) {
            if (snapshot.connectionState != ConnectionState.done) {
              return const Center(child: CircularProgressIndicator());
            }
            if (snapshot.hasError) {
              return Center(child: Text(context.retailError(snapshot.error!)));
            }
            final order = snapshot.data!;
            final support = order['claim_support'] as Json?;
            final cases =
                (order['claim_cases'] as List?)?.cast<Json>() ?? const <Json>[];
            final ownedClaimIds = {
              for (final row
                  in (order['claim_photo_cases'] as List? ?? []).cast<Json>())
                row['id'] as String,
            };
            final claimIdsWithPhotoActions = {
              for (final claim in cases)
                if (ownedClaimIds.contains(claim['id'])) claim['id'] as String,
            };
            final claimId = widget.claimId;
            final focusedIndex = claimId == null
                ? -1
                : cases.indexWhere((claim) => claim['id'] == claimId);
            final tracking = order['tracking'] as Json?;
            final bonusPayment = order['bonus_payment'] as Json?;
            final partialDeliveryLines =
                (order['partial_delivery_lines'] as List?)?.cast<Json>() ??
                    const <Json>[];
            return ListView(
              padding: const EdgeInsets.all(16),
              children: [
                SelectableText(widget.id),
                Text(order['address'] as String),
                Text(context.tr(
                    'Сумма: {0}', [formatSom(order['total_minor'] as int)])),
                if (order['site_id'] case final String site
                    when widget.showOrderDocuments &&
                        order['documents_path'] is String)
                  OutlinedButton(
                    onPressed: () => Navigator.of(context).push<void>(
                      MaterialPageRoute(
                        builder: (_) => Scaffold(
                          appBar: AppBar(title: const Text('Документы заказа')),
                          body: PartnerFinance.forOrder(
                              api: widget.api, site: site, order: widget.id),
                        ),
                      ),
                    ),
                    child: const Text('Документы заказа'),
                  ),
                if (bonusPayment != null) ...[
                  Text(context.tr('Списано бонусов: {0}',
                      [formatSom(bonusPayment['spent_minor'] as int)])),
                  if ((bonusPayment['restored_minor'] as int) > 0)
                    Text(context.tr('Возвращено бонусов: {0}',
                        [formatSom(bonusPayment['restored_minor'] as int)])),
                ],
                if (focusedIndex >= 0)
                  ...claimWidgets(
                      context,
                      [
                        cases[focusedIndex],
                        ...cases.take(focusedIndex),
                        ...cases.skip(focusedIndex + 1),
                      ],
                      claimIdsWithPhotoActions,
                      support,
                      order['site_id'] is String),
                if (tracking != null) ...trackingWidgets(context, tracking),
                for (final line in (order['lines'] as List).cast<Json>())
                  ListTile(
                      title: Text(line['name'] as String),
                      trailing: Text('× ${line['quantity']}')),
                if (partialDeliveryLines.isNotEmpty) ...[
                  const SizedBox(height: 16),
                  Semantics(
                    header: true,
                    child: Text(context.tr('Итоги частичной приёмки'),
                        style: Theme.of(context).textTheme.titleMedium),
                  ),
                  for (final line in partialDeliveryLines)
                    Card(
                      child: Padding(
                        padding: const EdgeInsets.all(12),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(context.tr('Артикул: {0}', [line['sku']])),
                            Text(context
                                .tr('Отгружено: {0}', [line['shipped']])),
                            Text(
                                context.tr('Принято: {0}', [line['accepted']])),
                            Text(context
                                .tr('К возврату: {0}', [line['return_due']])),
                          ],
                        ),
                      ),
                    ),
                ],
                if (widget.allowRepeat)
                  OutlinedButton(
                    onPressed: () => showRepeat(context, widget.id),
                    child: Text(context.tr('Повторить заказ')),
                  ),
                if (focusedIndex < 0 && cases.isNotEmpty)
                  ...claimWidgets(context, cases, claimIdsWithPhotoActions,
                      support, order['site_id'] is String),
                OrderSupport(
                  api: widget.api,
                  orderId: widget.id,
                  order: order,
                  claimIdsWithPhotoActions: claimIdsWithPhotoActions,
                  onOpenClaim: order['site_id'] is String ? openClaim : null,
                ),
                if (order['payment_method'] == 'gopay')
                  GoPayPanel(
                      api: widget.api,
                      orderId: widget.id,
                      acknowledged: order['exchange_status'] == 'acknowledged'),
              ],
            );
          },
        ),
      );

  void openClaim(String claimId) {
    Navigator.push<void>(
      context,
      MaterialPageRoute(
        builder: (_) => OrderDetailsScreen(
          api: widget.api,
          id: widget.id,
          claimId: claimId,
          allowRepeat: widget.allowRepeat,
          showOrderDocuments: widget.showOrderDocuments,
          launchClaimContact: widget.launchClaimContact,
        ),
      ),
    );
  }

  Future<void> openClaimContact(Uri uri) async {
    try {
      if (await widget.launchClaimContact(uri)) return;
    } catch (_) {
      // Report failures from the platform and missing handlers the same way.
    }
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('Не удалось открыть приложение для связи.')),
    );
  }

  List<Widget> claimWidgets(BuildContext context, List<Json> cases,
      Set<String> claimIdsWithPhotoActions, Json? support, bool partner) {
    final phone = support?['phone'] as String? ?? '';
    final email = support?['email'] as String? ?? '';
    final isManager = support?['recipient'] == 'manager';
    final headings = Theme.of(context).textTheme;
    return [
      const SizedBox(height: 16),
      Semantics(
        header: true,
        child: Text(context.tr('Претензии по заказу'),
            style: headings.titleMedium),
      ),
      for (final claim in cases)
        Card(
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text("${claim['name']} × ${claim['quantity']}",
                    style: headings.titleSmall),
                Text(context.tr(claimStatusLabel(claim['status']))),
                Text(claim['reason'] as String),
                if (phone.isNotEmpty || email.isNotEmpty)
                  Wrap(
                    spacing: 8,
                    children: [
                      if (phone.isNotEmpty)
                        TextButton(
                          onPressed: () =>
                              openClaimContact(Uri(scheme: 'tel', path: phone)),
                          child: Text(isManager
                              ? 'Позвонить менеджеру'
                              : 'Позвонить в поддержку'),
                        ),
                      if (email.isNotEmpty)
                        TextButton(
                          onPressed: () {
                            final address = Uri.encodeComponent(email)
                                .replaceAll('%40', '@');
                            final subject = Uri.encodeComponent(
                                "BARKAD claim ${claim['id']}");
                            openClaimContact(
                                Uri.parse('mailto:$address?subject=$subject'));
                          },
                          child: Text(isManager
                              ? 'Написать менеджеру'
                              : 'Написать в поддержку'),
                        ),
                    ],
                  ),
                if ((claim['history'] as List).isNotEmpty) ...[
                  const SizedBox(height: 8),
                  Text(context.tr('История рассмотрения'),
                      style: headings.titleSmall),
                  for (final event
                      in (claim['history'] as List).cast<Json>()) ...[
                    Text(
                        "${context.tr(claimStatusLabel(event['state']))} · ${orderEventTime(event['created_at'] as String)}"),
                    Text(event['reason'] as String),
                  ],
                ],
                if (partner && claimIdsWithPhotoActions.contains(claim['id']))
                  TextButton(
                    onPressed: () => Navigator.push<void>(
                      context,
                      MaterialPageRoute(
                        builder: (_) => ClaimDiscussionScreen(
                          api: widget.api,
                          claimId: claim['id'] as String,
                        ),
                      ),
                    ),
                    child: const Text('Обсуждение претензии'),
                  ),
                if (claimIdsWithPhotoActions.contains(claim['id']))
                  TextButton(
                    onPressed: () => Navigator.push<void>(
                      context,
                      MaterialPageRoute(
                        builder: (_) => ClaimPhotosScreen(
                          api: widget.api,
                          claimId: claim['id'] as String,
                        ),
                      ),
                    ),
                    child: Text(context.tr('Фото претензии')),
                  ),
              ],
            ),
          ),
        ),
    ];
  }

  List<Widget> trackingWidgets(BuildContext context, Json tracking) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final window = tracking['delivery_window'] as Json?;
    final originalWindowName = window?['name'];
    final kyrgyzWindowName = window?['name_ky'];
    final windowName = context.retailLocale == 'ky'
        ? kyrgyzWindowName ?? originalWindowName
        : originalWindowName;
    final events = (tracking['events'] as List).cast<Json>();
    final (icon, background, foreground) = switch (tracking['stage']) {
      'delivered' => (
          Icons.check_circle_outline,
          colors.secondaryContainer,
          colors.onSecondaryContainer
        ),
      'failed' => (
          Icons.error_outline,
          colors.errorContainer,
          colors.onErrorContainer
        ),
      _ => (
          Icons.local_shipping_outlined,
          colors.primaryContainer,
          colors.onPrimaryContainer
        ),
    };
    return [
      const SizedBox(height: 16),
      Semantics(
        header: true,
        child: Text(context.tr('Отслеживание заказа'),
            style: theme.textTheme.titleMedium),
      ),
      Card(
        margin: const EdgeInsets.symmetric(vertical: 8),
        color: background,
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(children: [
                Icon(icon, color: foreground),
                const SizedBox(width: 8),
                Expanded(
                    child: Text(context.tr(tracking['label'] as String),
                        style: theme.textTheme.titleMedium
                            ?.copyWith(color: foreground))),
              ]),
              const SizedBox(height: 8),
              if (tracking['payment_label'] case final String label)
                Text(context.tr(label)),
              if (tracking['payment_status_label'] case final String label) ...[
                Text(context.tr('Статус оплаты'),
                    style: theme.textTheme.titleSmall),
                Text(context.tr(label)),
              ],
              Text(context.tr('Интервал доставки'),
                  style: theme.textTheme.titleSmall),
              Text(window == null
                  ? context.tr('Интервал не указан')
                  : '$windowName · ${localInterval(window)}'),
            ],
          ),
        ),
      ),
      Semantics(
        header: true,
        child: Text(context.tr('История заказа'),
            style: theme.textTheme.titleMedium),
      ),
      if (events.isEmpty) Text(context.tr('Событий пока нет.')),
      for (final (index, event) in events.indexed)
        ListTile(
          contentPadding: EdgeInsets.zero,
          leading: Icon(
              index == events.length - 1
                  ? Icons.radio_button_checked
                  : Icons.radio_button_unchecked,
              color: colors.primary,
              size: 18),
          title: Text(context.tr(event['label'] as String)),
          subtitle: Text(orderEventTime(event['created_at'] as String)),
        ),
    ];
  }

  Future<void> showRepeat(BuildContext screen, String id) async {
    const labels = {
      'price_changed': 'изменилась цена',
      'product_unavailable': 'товар снят с продажи',
      'price_unavailable': 'нет согласованной цены',
      'multiple_changed': 'изменилась кратность',
      'insufficient_stock': 'доступно меньше товара',
    };
    final request = widget.api.get('/orders/$id/repeat');
    final draft = await showDialog<Json>(
      context: screen,
      builder: (context) => FutureBuilder<Json>(
        future: request,
        builder: (context, snapshot) {
          final draft = snapshot.data;
          final items = draft == null ? <Json>[] : jsonItems(draft);
          final hasAvailableItems = items.any(canRepeat);
          return AlertDialog(
            title: Text(context.tr('Позиции повторного заказа')),
            scrollable: true,
            content: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                if (snapshot.connectionState != ConnectionState.done)
                  const CircularProgressIndicator(),
                if (snapshot.hasError)
                  Text(context.retailError(snapshot.error!)),
                if (draft != null && !hasAvailableItems)
                  Text(context.tr('В исходном заказе нет доступных позиций.')),
                for (final row in items) ...[
                  Text('${row['name']} × ${row['quantity']}'),
                  if (row['unit_price_minor'] case final int price)
                    Text(switch (row['previous_unit_price_minor']) {
                      final int previous when previous != price => context.tr(
                          'Цена: {0} → {1}',
                          [formatSom(previous), formatSom(price)]),
                      _ => formatSom(price),
                    }),
                  for (final change in (row['changes'] as List))
                    Text(context.tr(labels[change] ?? 'Статус обновляется')),
                  if (!canRepeat(row)) Text(context.tr('Не попадёт в корзину')),
                ],
              ],
            ),
            actions: [
              TextButton(
                  onPressed: () => Navigator.pop(context),
                  child: Text(context.tr('Назад'))),
              FilledButton(
                onPressed: hasAvailableItems
                    ? () => Navigator.pop(context, draft)
                    : null,
                child: Text(context.tr('Заменить корзину')),
              ),
            ],
          );
        },
      ),
    );
    if (screen.mounted && draft != null) Navigator.pop(screen, draft);
  }
}

String orderEventTime(String timestamp) {
  final time = bishkekTime(timestamp);
  return '${twoDigits(time.day)}.${twoDigits(time.month)}.${time.year} ${clock(time)}';
}

DateTime bishkekTime(String value) =>
    DateTime.parse(value).toUtc().add(const Duration(hours: 6));

String twoDigits(int value) => value.toString().padLeft(2, '0');

String clock(DateTime value) =>
    '${twoDigits(value.hour)}:${twoDigits(value.minute)}';

String localInterval(Json row) {
  final start = bishkekTime(row['starts_at'] as String);
  final end = bishkekTime(row['ends_at'] as String);
  final nextDay = end.day == start.day
      ? ''
      : '${twoDigits(end.day)}.${twoDigits(end.month)} ';
  return '${twoDigits(start.day)}.${twoDigits(start.month)} ${clock(start)} – $nextDay${clock(end)} (Бишкек)';
}

bool canRepeat(Json row) {
  final quantity = row['quantity'] as int;
  return row['unit_price_minor'] != null &&
      quantity <= (row['available'] as int) &&
      quantity % (row['multiple'] as int) == 0;
}
