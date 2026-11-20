// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'retail_strings.dart';

class InboxScreen extends StatefulWidget {
  final BarkadApi api;

  const InboxScreen({super.key, required this.api});

  @override
  State<InboxScreen> createState() => _InboxScreenState();
}

class _InboxScreenState extends State<InboxScreen> {
  late Future<Json> feed = widget.api.get('/notifications');
  final pending = <int>{};
  final confirmedRead = <int>{};

  void reload() => setState(() => feed = widget.api.get('/notifications'));

  Future<void> markRead(int id) async {
    if (!pending.add(id)) return;
    try {
      await widget.api.post('/notifications/$id/read', {});
      if (mounted) setState(() => confirmedRead.add(id));
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text(context.retailError(error))));
      }
    } finally {
      pending.remove(id);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: Text(context.tr('Уведомления'))),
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
                    title: Text(context.tr(item['label'] as String)),
                    subtitle: item['order_id'] is String
                        ? Text(item['order_id'] as String)
                        : null,
                    trailing: Text(isRead(item)
                        ? context.tr('Прочитано')
                        : context.tr('Новое')),
                    onTap:
                        isRead(item) ? null : () => markRead(item['id'] as int),
                  ),
              ],
            );
          },
        ),
      );
  bool isRead(Json item) =>
      item['read'] == true || confirmedRead.contains(item['id']);
}
