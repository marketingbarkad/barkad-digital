// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'delivery_site.dart' show deliveryStatusLabels;

class ExpediterReports extends StatefulWidget {
  final BarkadApi api;

  const ExpediterReports({super.key, required this.api});

  @override
  State<ExpediterReports> createState() => _ExpediterReportsState();
}

class _ExpediterReportsState extends State<ExpediterReports> {
  static const pageSize = 25;
  int offset = 0;
  late Future<Json> reports = fetch();

  Future<Json> fetch() => widget.api.get('/delivery-plans', query: {
        'limit': '$pageSize',
        'offset': '$offset',
      });

  void loadPage(int start) => setState(() {
        offset = start;
        reports = fetch();
      });

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('Отчёты по рейсам')),
        body: FutureBuilder<Json>(
          future: reports,
          builder: (context, snapshot) {
            if (snapshot.connectionState != ConnectionState.done) {
              return const Center(child: CircularProgressIndicator());
            }
            if (snapshot.hasError) {
              return _ReportError(
                  error: snapshot.error!, retry: () => loadPage(offset));
            }
            final rows = jsonItems(snapshot.data!);
            final next = snapshot.data!['next_offset'] as int?;
            return ListView(padding: const EdgeInsets.all(12), children: [
              if (rows.isEmpty) const Text('Маршрутов на этой странице нет.'),
              for (final route in rows)
                ListTile(
                  title: Text(route['name'] as String),
                  subtitle: Text(route['day'] as String),
                  trailing: const Icon(Icons.chevron_right),
                  onTap: () =>
                      Navigator.of(context).push<void>(MaterialPageRoute(
                    builder: (_) =>
                        _ExpediterReport(api: widget.api, route: route),
                  )),
                ),
              Wrap(spacing: 12, children: [
                if (offset > 0)
                  TextButton(
                      onPressed: () => loadPage(offset - pageSize),
                      child: const Text('Назад')),
                if (next != null)
                  TextButton(
                      onPressed: () => loadPage(next),
                      child: const Text('Дальше')),
              ]),
            ]);
          },
        ),
      );
}

class _ExpediterReport extends StatefulWidget {
  final BarkadApi api;
  final Json route;

  const _ExpediterReport({required this.api, required this.route});

  @override
  State<_ExpediterReport> createState() => _ExpediterReportState();
}

class _ExpediterReportState extends State<_ExpediterReport> {
  String get routePath => '/delivery-plans/${widget.route['id']}';
  late Future<Json> report = widget.api.get('$routePath/expediter-report');
  bool closing = false;

  void refresh() => setState(() {
        report = widget.api.get('$routePath/expediter-report');
      });

  Future<void> close(int version) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Закрыть рейс?'),
        content: const Text(
            'Несданные возвраты и заказы без подтверждённой оплаты останутся в отчёте.'),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: const Text('Назад')),
          FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: const Text('Подтвердить закрытие')),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    setState(() => closing = true);
    try {
      final result =
          await widget.api.post('$routePath/close', {'version': version});
      if (mounted)
        setState(() {
          report = Future.value(result);
        });
    } catch (error) {
      if (!mounted) return;
      // The server may have committed the closure before the response was lost.
      Json? latest;
      try {
        latest = await widget.api.get('$routePath/expediter-report');
      } catch (_) {
        // Keep the last loaded report and show the original closure error.
      }
      if (!mounted) return;
      if (latest != null) {
        final recovered = latest;
        setState(() {
          report = Future.value(recovered);
        });
        if (recovered['closed_at'] != null) return;
      }
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(errorMessage(error))));
    } finally {
      if (mounted) setState(() => closing = false);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(
          title: Text(widget.route['name'] as String),
          actions: [
            IconButton(
                onPressed: closing ? null : refresh,
                icon: const Icon(Icons.refresh),
                tooltip: 'Обновить')
          ],
        ),
        body: FutureBuilder<Json>(
          future: report,
          builder: (context, snapshot) {
            if (snapshot.connectionState != ConnectionState.done) {
              return const Center(child: CircularProgressIndicator());
            }
            if (snapshot.hasError) {
              return _ReportError(error: snapshot.error!, retry: refresh);
            }
            final data = snapshot.data!;
            final counts = data['counts'] as Json;
            return ListView(padding: const EdgeInsets.all(16), children: [
              if (closing) const LinearProgressIndicator(),
              Semantics(
                  header: true,
                  child: Text(
                      data['closed_at'] == null ? 'Рейс открыт' : 'Рейс закрыт',
                      style: Theme.of(context).textTheme.titleLarge)),
              Text(
                  "В работе ${counts['active']} · Передано ${counts['delivered']}"),
              Text(
                  "Частично принято ${counts['partial']} · Сбой ${counts['failed']}"),
              if (data['can_close'] == true)
                FilledButton(
                    onPressed:
                        closing ? null : () => close(data['version'] as int),
                    child: const Text('Закрыть рейс')),
              for (final stop in (data['stops'] as List).cast<Json>())
                _StopReport(stop: stop),
            ]);
          },
        ),
      );
}

class _StopReport extends StatelessWidget {
  final Json stop;

  const _StopReport({required this.stop});

  @override
  Widget build(BuildContext context) {
    final outstanding = stop['outstanding_return'] as Json;
    return Card(
        child: Padding(
      padding: const EdgeInsets.all(12),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text("${stop['position']} · ${stop['site_name']}",
            style: Theme.of(context).textTheme.titleMedium),
        Text("Заказ ${stop['order_id']}"),
        Text(deliveryStatusLabels[stop['status']] ?? stop['status'] as String),
        if (outstanding.isNotEmpty) ...[
          const Text('Остаток к сдаче'),
          for (final line in outstanding.entries)
            Text('${line.key} × ${line.value}'),
        ],
        if (stop['payment_unconfirmed'] == true)
          const Text('Оплата заказа не подтверждена'),
      ]),
    ));
  }
}

class _ReportError extends StatelessWidget {
  final Object error;
  final VoidCallback retry;

  const _ReportError({required this.error, required this.retry});

  @override
  Widget build(BuildContext context) => Center(
          child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(mainAxisSize: MainAxisSize.min, children: [
          Text(errorMessage(error)),
          TextButton(onPressed: retry, child: const Text('Повторить')),
        ]),
      ));
}
