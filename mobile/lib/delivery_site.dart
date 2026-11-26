import 'dart:math' as math;
import 'dart:typed_data';

// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:pdfx/pdfx.dart';

import 'api.dart';
import 'order_details.dart' show localInterval;

const deliveryStatusLabels = {
  'assigned': 'Назначено',
  'collected': 'Получено со склада',
  'in_transit': 'В пути',
  'delivered': 'Доставлено',
  'partial': 'Частично принято',
  'failed': 'Неуспешная попытка',
};

class DeliverySiteScreen extends StatefulWidget {
  final BarkadApi api;
  final String planId;
  final String siteId;
  final String siteName;

  const DeliverySiteScreen({
    super.key,
    required this.api,
    required this.planId,
    required this.siteId,
    required this.siteName,
  });

  @override
  State<DeliverySiteScreen> createState() => _DeliverySiteScreenState();
}

class _DeliverySiteScreenState extends State<DeliverySiteScreen> {
  late Future<Json> site = fetch();
  bool busy = false;
  String? notice;

  Future<Json> fetch() =>
      widget.api.get('/delivery-plans/${widget.planId}/sites/${widget.siteId}');

  void refresh({String? message}) => setState(() {
        site = fetch();
        notice = message;
      });

  Future<void> withPointRequest(Future<void> Function() request) async {
    setState(() {
      busy = true;
      notice = null;
    });
    try {
      await request();
      if (mounted) refresh();
    } on ApiFailure catch (error) {
      if (!mounted) return;
      if (error.status == 404 || error.status == 409) {
        refresh(message: error.message);
      } else {
        setState(() => notice = error.message);
      }
    } catch (error) {
      if (mounted) setState(() => notice = errorMessage(error));
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> open(String deliveryId, Json document, String title) =>
      withPointRequest(() async {
        final bytes = await widget.api.deliveryDocumentBytes(
            deliveryId, document['id'] as String, document['version'] as int);
        if (!mounted) return;
        await Navigator.of(context).push<void>(MaterialPageRoute(
          builder: (_) => _DeliveryPdf(title: title, bytes: bytes),
        ));
      });

  Future<void> confirmReview(String deliveryId, String fingerprint) =>
      withPointRequest(() async {
        await widget.api.post('/deliveries/$deliveryId/review', {
          'fingerprint': fingerprint,
        });
      });

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(
          title: Text(widget.siteName),
          actions: [
            IconButton(
              onPressed: busy ? null : () => refresh(),
              tooltip: 'Обновить',
              icon: const Icon(Icons.refresh),
            ),
          ],
        ),
        body: FutureBuilder<Json>(
          future: site,
          builder: (context, snapshot) {
            if (snapshot.connectionState != ConnectionState.done) {
              return const Center(child: CircularProgressIndicator());
            }
            if (snapshot.hasError) {
              return Center(
                child: Padding(
                  padding: const EdgeInsets.all(16),
                  child: Column(mainAxisSize: MainAxisSize.min, children: [
                    Text(errorMessage(snapshot.error!)),
                    TextButton(
                        onPressed: () => refresh(),
                        child: const Text('Повторить')),
                  ]),
                ),
              );
            }
            final theme = Theme.of(context);
            return ListView(padding: const EdgeInsets.all(16), children: [
              if (busy) const LinearProgressIndicator(),
              if (notice case final message?)
                Padding(
                  padding: const EdgeInsets.only(bottom: 12),
                  child: Semantics(liveRegion: true, child: Text(message)),
                ),
              for (final stop in (snapshot.data!['stops'] as List).cast<Json>())
                Card(
                  margin: const EdgeInsets.only(bottom: 14),
                  child: Padding(
                    padding: const EdgeInsets.all(14),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Semantics(
                          header: true,
                          child: Text('Заказ ${stop['order_id']}',
                              style: theme.textTheme.titleMedium),
                        ),
                        Text('Остановка ${stop['position']} · '
                            '${deliveryStatusLabels[stop['status']] ?? stop['status']}'),
                        const SizedBox(height: 8),
                        Text(stop['address'] as String),
                        if (stop['delivery_window'] case final Json window)
                          Text(localInterval(window)),
                        if (stop['contact'] case final String contact
                            when contact.isNotEmpty)
                          Text('Контакт приёмщика $contact'),
                        const Divider(),
                        Text('Состав поставки',
                            style: theme.textTheme.titleSmall),
                        for (final line in (stop['lines'] as List).cast<Json>())
                          Text(
                              '${line['name']} × ${line['quantity']} ${line['unit']}'),
                        const Divider(),
                        Text('Документы', style: theme.textTheme.titleSmall),
                        if ((stop['documents'] as List).isEmpty)
                          const Text('Документы ещё не поступили.'),
                        for (final document
                            in (stop['documents'] as List).cast<Json>())
                          documentTile(stop['id'] as String, document),
                        if (stop['acceptance'] case final Json acceptance) ...[
                          const Divider(),
                          Text('Приёмка на точке',
                              style: theme.textTheme.titleSmall),
                          Text('Получатель ${acceptance['recipient']}'),
                          for (final line in (acceptance['lines'] as List)
                              .cast<Json>()) ...[
                            Text(
                                '${line['sku']} · принято ${line['accepted']} из ${line['shipped']}'),
                            if ((line['return_due'] as int) > 0)
                              Text(
                                  "К возврату ${line['return_due']} · ${line['reason']}"),
                          ],
                        ],
                        if (stop['review'] case final Json review) ...[
                          const SizedBox(height: 12),
                          if (review['required'] == true) ...[
                            const Text(
                                'Проверьте текущий состав и документы перед передачей.'),
                            FilledButton.tonal(
                              onPressed: busy
                                  ? null
                                  : () => confirmReview(stop['id'] as String,
                                      review['fingerprint'] as String),
                              child: const Text('Подтвердить проверку'),
                            ),
                          ] else
                            const Text('Состав и документы проверены'),
                        ],
                      ],
                    ),
                  ),
                ),
            ]);
          },
        ),
      );

  Widget documentTile(String deliveryId, Json document) {
    final title = '${document['kind_label']} № ${document['number']}';
    final available = document['status'] == 'available';
    return ListTile(
      contentPadding: EdgeInsets.zero,
      leading: const Icon(Icons.picture_as_pdf_outlined),
      title: Text(title),
      subtitle:
          Text('Версия ${document['version']} · ${document['status_label']}'),
      trailing: available ? const Icon(Icons.chevron_right) : null,
      onTap:
          available && !busy ? () => open(deliveryId, document, title) : null,
    );
  }
}

class _DeliveryPdf extends StatefulWidget {
  final String title;
  final Uint8List bytes;

  const _DeliveryPdf({required this.title, required this.bytes});

  @override
  State<_DeliveryPdf> createState() => _DeliveryPdfState();
}

class _DeliveryPdfState extends State<_DeliveryPdf> {
  int pageNumber = 1;
  late Future<({Uint8List image, int count})> preview = renderPage(pageNumber);

  Future<({Uint8List image, int count})> renderPage(int number) async {
    final document = await PdfDocument.openData(widget.bytes);
    try {
      final page = await document.getPage(number);
      try {
        final scale = 2000 / math.max(page.width, page.height);
        final image = await page.render(
          width: math.max(1, (page.width * scale).round()).toDouble(),
          height: math.max(1, (page.height * scale).round()).toDouble(),
          backgroundColor: '#FFFFFF',
        );
        if (image == null) throw StateError('PDF page unavailable');
        return (image: image.bytes, count: document.pagesCount);
      } finally {
        await page.close();
      }
    } finally {
      await document.close();
    }
  }

  void selectPage(int number) => setState(() {
        pageNumber = number;
        preview = renderPage(number);
      });

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: Text(widget.title)),
        body: SafeArea(
          child: FutureBuilder<({Uint8List image, int count})>(
            future: preview,
            builder: (context, snapshot) {
              if (snapshot.connectionState != ConnectionState.done) {
                return const Center(child: CircularProgressIndicator());
              }
              if (!snapshot.hasData) {
                return const Center(child: Text('Не удалось открыть PDF.'));
              }
              final result = snapshot.data!;
              return Column(children: [
                Expanded(
                  child: InteractiveViewer(
                    key: ValueKey(pageNumber),
                    maxScale: 4,
                    child: Center(child: Image.memory(result.image)),
                  ),
                ),
                if (result.count > 1)
                  Row(mainAxisAlignment: MainAxisAlignment.center, children: [
                    IconButton(
                      icon: const Icon(Icons.chevron_left),
                      tooltip: 'Предыдущая страница',
                      onPressed: pageNumber > 1
                          ? () => selectPage(pageNumber - 1)
                          : null,
                    ),
                    Text('$pageNumber / ${result.count}'),
                    IconButton(
                      icon: const Icon(Icons.chevron_right),
                      tooltip: 'Следующая страница',
                      onPressed: pageNumber < result.count
                          ? () => selectPage(pageNumber + 1)
                          : null,
                    ),
                  ]),
              ]);
            },
          ),
        ),
      );
}
