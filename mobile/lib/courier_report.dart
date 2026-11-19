// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';

class CourierReport extends StatefulWidget {
  final BarkadApi api;

  const CourierReport({super.key, required this.api});

  @override
  State<CourierReport> createState() => _CourierReportState();
}

class _CourierReportState extends State<CourierReport> {
  String? day;
  late Future<Json> report = load();

  Future<Json> load() => widget.api
      .get('/my/courier-report', query: day == null ? null : {'day': day!});

  Future<void> selectDay(String initial) async {
    final selected = await showDatePicker(
      context: context,
      initialDate: DateTime.parse(initial),
      firstDate: DateTime(2000),
      lastDate: DateTime(2100, 12, 31),
    );
    if (selected == null || !mounted) return;
    setState(() {
      day = selected.toIso8601String().split('T').first;
      report = load();
    });
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('Отчёт курьера')),
        body: FutureBuilder<Json>(
          future: report,
          builder: (context, snapshot) {
            if (snapshot.connectionState != ConnectionState.done) {
              return const Center(child: CircularProgressIndicator());
            }
            if (snapshot.hasError) {
              return Center(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Text(errorMessage(snapshot.error!)),
                    TextButton(
                        onPressed: () => setState(() => report = load()),
                        child: const Text('Повторить')),
                  ],
                ),
              );
            }
            final data = snapshot.data!;
            final reportDay = data['day'] as String;
            return ListView(
              padding: const EdgeInsets.all(16),
              children: [
                OutlinedButton.icon(
                    onPressed: () => selectDay(reportDay),
                    icon: const Icon(Icons.calendar_today_outlined),
                    label: Text('$reportDay · Бишкек')),
                _ReportTotals(title: 'Итого за день', data: data['totals']),
                for (final row in (data['routes'] as List).cast<Json>())
                  _ReportTotals(
                    title: row['plan_name'] == null
                        ? 'Без маршрута'
                        : "${row['plan_name']} · ${row['plan__shift']}",
                    data: row,
                  ),
              ],
            );
          },
        ),
      );
}

class _ReportTotals extends StatelessWidget {
  final String title;
  final Json data;

  const _ReportTotals({required this.title, required this.data});

  @override
  Widget build(BuildContext context) => Card(
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(title, style: Theme.of(context).textTheme.titleMedium),
              Text("Доставлено ${data['deliveries']}"),
              Text("Онлайн-заказов с GoPay ${data['online_deliveries']}"),
              Text(
                  'Ожидалось наличными ${formatSom(data['expected_cash_minor'] as int)}'),
              Text(
                  'Подтверждено по чекам ${formatSom(data['documented_cash_minor'] as int)}'),
              Text(
                  'Ожидает сверки ${formatSom(data['cash_needs_confirmation_minor'] as int)}'),
            ],
          ),
        ),
      );
}
