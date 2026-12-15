// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'retail_strings.dart';

class ClaimDiscussionScreen extends StatefulWidget {
  final BarkadApi api;
  final String claimId;

  const ClaimDiscussionScreen(
      {super.key, required this.api, required this.claimId});

  @override
  State<ClaimDiscussionScreen> createState() => _ClaimDiscussionScreenState();
}

class _ClaimDiscussionScreenState extends State<ClaimDiscussionScreen> {
  final draft = TextEditingController();
  Json? claim;
  List<Json>? comments;
  int? nextOffset;
  bool busy = false;
  String? error;
  ({String body, String key})? pending;

  String get path => '/claims/${widget.claimId}/comments';

  @override
  void initState() {
    super.initState();
    loadComments();
  }

  @override
  void dispose() {
    draft.dispose();
    super.dispose();
  }

  Future<void> loadComments({int? offset}) async {
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final response = await widget.api
          .get(path, query: offset == null ? null : {'offset': offset});
      final incoming = (response['items'] as List).cast<Json>();
      if (!mounted) return;
      setState(() {
        final existing = offset == null ? const <Json>[] : comments!;
        final knownIds = existing.map((comment) => comment['id']).toSet();
        comments = [
          ...existing,
          ...incoming.where((comment) => knownIds.add(comment['id']))
        ];
        claim = response['claim'] as Json?;
        nextOffset = response['next_offset'] as int?;
      });
    } catch (failure) {
      if (mounted) setState(() => error = context.retailError(failure));
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> send() async {
    final body = draft.text.trim();
    if (busy || body.isEmpty) return;
    final previous = pending;
    final request = previous?.body == body
        ? previous!
        : (body: body, key: newOperationKey());
    setState(() {
      pending = request;
      busy = true;
      error = null;
    });
    try {
      final sent =
          await widget.api.post(path, {'body': request.body}, key: request.key);
      if (!mounted) return;
      setState(() {
        if (!comments!.any((comment) => comment['id'] == sent['id'])) {
          comments = [sent, ...comments!];
          if (nextOffset != null) nextOffset = nextOffset! + 1;
        }
        pending = null;
        draft.clear();
      });
    } catch (failure) {
      if (mounted) setState(() => error = context.retailError(failure));
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Widget commentTile(BuildContext context, Json comment) {
    final timestamp = DateTime.parse(comment['created_at'] as String).toLocal();
    final format = MaterialLocalizations.of(context);
    return ListTile(
      title: Text(comment['author'] == 'manager' ? 'Менеджер' : 'Партнёр'),
      subtitle: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(comment['body'] as String),
        Text(
            '${format.formatCompactDate(timestamp)} · ${format.formatTimeOfDay(TimeOfDay.fromDateTime(timestamp))}'),
      ]),
    );
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(
          title: const Text('Обсуждение претензии'),
          actions: [
            IconButton(
              tooltip: 'Обновить комментарии',
              onPressed: busy ? null : () => loadComments(),
              icon: const Icon(Icons.refresh),
            ),
          ],
        ),
        body: ListView(
          padding: const EdgeInsets.all(16),
          children: [
            if (error != null) Semantics(liveRegion: true, child: Text(error!)),
            if (busy) const LinearProgressIndicator(),
            if (claim case final summary?)
              Card(
                margin: const EdgeInsets.only(bottom: 16),
                child: Padding(
                  padding: const EdgeInsets.all(16),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text('Заказ № ${summary['order_id']}',
                          style: Theme.of(context).textTheme.titleSmall),
                      const SizedBox(height: 4),
                      Text('${summary['name']} × ${summary['quantity']}'),
                      Text(summary['reason'] as String),
                    ],
                  ),
                ),
              ),
            if (comments != null) ...[
              TextField(
                controller: draft,
                enabled: !busy,
                maxLength: 1000,
                maxLines: 3,
                decoration: const InputDecoration(labelText: 'Комментарий'),
                onChanged: (_) => setState(() {}),
              ),
              FilledButton(
                onPressed: busy || draft.text.trim().isEmpty ? null : send,
                child: const Text('Отправить'),
              ),
              if (comments!.isEmpty) const Text('Комментариев пока нет.'),
              for (final comment in comments!) commentTile(context, comment),
              if (nextOffset case final offset?)
                TextButton(
                  onPressed: busy ? null : () => loadComments(offset: offset),
                  child: const Text('Более ранние комментарии'),
                ),
            ],
          ],
        ),
      );
}
