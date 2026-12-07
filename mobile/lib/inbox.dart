// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'claim_discussion.dart';
import 'order_details.dart';
import 'retail_strings.dart';

class InboxScreen extends StatefulWidget {
  final BarkadApi api;
  final bool openOrders;
  final Future<bool> Function()? enablePush;
  final VoidCallback? openCart;

  const InboxScreen(
      {super.key,
      required this.api,
      this.openOrders = true,
      this.enablePush,
      this.openCart});

  @override
  State<InboxScreen> createState() => _InboxScreenState();
}

class _InboxScreenState extends State<InboxScreen> {
  late Future<Json> feed = widget.api.get('/notifications');
  final confirmedRead = <Object>{};
  bool opening = false;
  bool enablingPush = false;

  Future<void> enableDevicePush() async {
    setState(() => enablingPush = true);
    final enabled = await widget.enablePush!();
    if (!mounted) return;
    setState(() => enablingPush = false);
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(
        content: Text(context.tr(enabled
            ? 'Push-уведомления включены'
            : 'Не удалось включить push. Проверьте разрешение в настройках телефона и попробуйте снова.'))));
  }

  void reload() => setState(() {
        feed = widget.api.get('/notifications');
      });

  Future<void> markRead(Object id) async {
    try {
      await widget.api.post('/notifications/$id/read', {});
      if (mounted) setState(() => confirmedRead.add(id));
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text(context.retailError(error))));
      }
    }
  }

  Future<void> open(Json item) async {
    if (opening) return;
    opening = true;
    try {
      if (!isRead(item)) await markRead(item['id'] as Object);
      if (!mounted) return;
      if (item['destination'] == 'cart' && widget.openCart != null) {
        widget.openCart!();
        return;
      }
      if (opensDiscussion(item)) {
        await Navigator.of(context).push<void>(MaterialPageRoute(
          builder: (_) => ClaimDiscussionScreen(
            api: widget.api,
            claimId: item['claim_id'] as String,
          ),
        ));
        return;
      }
      if (!widget.openOrders || item['order_id'] is! String) {
        return;
      }
      final draft = await Navigator.of(context).push<Json>(MaterialPageRoute(
        builder: (_) => OrderDetailsScreen(
          api: widget.api,
          id: item['order_id'] as String,
          claimId: item['claim_id'] as String?,
        ),
      ));
      if (mounted && draft != null) Navigator.of(context).pop(draft);
    } finally {
      opening = false;
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(
          title: Text(context.tr('Уведомления')),
          actions: [
            if (widget.enablePush != null)
              IconButton(
                onPressed: enablingPush ? null : enableDevicePush,
                tooltip: context.tr('Включить push-уведомления'),
                icon: const Icon(Icons.notifications_active_outlined),
              ),
            IconButton(
              onPressed: reload,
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
                      onPressed: reload, child: Text(context.tr('Повторить'))),
                ],
              ));
            }
            final items = jsonItems(snapshot.data!);
            if (items.isEmpty)
              return Center(child: Text(context.tr('Уведомлений пока нет.')));
            return ListView(
              children: [
                for (final item in items)
                  ListTile(
                    title: Text(item['event'] == 'marketing'
                        ? item['label'] as String
                        : context.tr(item['label'] as String)),
                    subtitle: Column(
                      mainAxisSize: MainAxisSize.min,
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        if (item['order_id'] case final String id)
                          Text(id,
                              maxLines: 1, overflow: TextOverflow.ellipsis),
                        if (item['message'] case final String message)
                          Text(message),
                        if (item['created_at'] case final String created)
                          Text(orderEventTime(created)),
                      ],
                    ),
                    isThreeLine: (item['order_id'] is String ||
                            item['message'] is String) &&
                        item['created_at'] is String,
                    trailing: Text(isRead(item)
                        ? context.tr('Прочитано')
                        : context.tr('Новое')),
                    onTap: !isRead(item) ||
                            opensDiscussion(item) ||
                            (widget.openCart != null &&
                                item['destination'] == 'cart') ||
                            (widget.openOrders && item['order_id'] is String)
                        ? () => open(item)
                        : null,
                  ),
              ],
            );
          },
        ),
      );
  bool opensDiscussion(Json item) =>
      widget.openOrders &&
      item['destination'] == 'claim_discussion' &&
      item['claim_id'] is String;

  bool isRead(Json item) =>
      item['read'] == true || confirmedRead.contains(item['id']);
}
