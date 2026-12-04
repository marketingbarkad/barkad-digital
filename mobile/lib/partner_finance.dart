// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';

import 'api.dart';
import 'document_pdf_screen.dart';
import 'order_details.dart' show OrderDetailsScreen, orderEventTime, twoDigits;

class PartnerFinance extends StatefulWidget {
  final BarkadApi api;
  final List<Json> sites;

  final String? fixedSite;
  final String? orderId;
  final String? initialSite;

  const PartnerFinance(
      {super.key, required this.api, required this.sites, this.initialSite})
      : fixedSite = null,
        orderId = null;

  const PartnerFinance.forOrder(
      {super.key,
      required this.api,
      required String site,
      required String order})
      : fixedSite = site,
        initialSite = null,
        orderId = order,
        sites = const [];

  @override
  State<PartnerFinance> createState() => _PartnerFinanceState();
}

class _PartnerFinanceState extends State<PartnerFinance> {
  late String? site = resolveInitialSite();
  late Future<Json>? page = switch (site) {
    final String current => request(current, 0),
    _ => null,
  };

  String? resolveInitialSite() {
    if (widget.fixedSite case final String current) return current;
    if (widget.initialSite case final String current) {
      return widget.sites.any((row) => row['id'] == current) ? current : null;
    }
    return widget.sites.isEmpty ? null : widget.sites.first['id'] as String;
  }

  int offset = 0;
  final searchController = TextEditingController();
  String documentKind = '';
  String documentQuery = '';
  String documentStatus = '';
  DateTimeRange? issuePeriod;
  bool openingDocument = false;
  static const pageSize = 30;

  Future<Json> request(String current, int offset) => widget.api.get(
        '/partner/sites/${Uri.encodeComponent(current)}/finance',
        query: {
          'offset': '$offset',
          'limit': '$pageSize',
          ...documentFilters,
        },
      );

  Map<String, String> get documentFilters {
    final period = issuePeriod;
    return {
      if (widget.orderId case final String order) 'order_id': order,
      if (documentKind.isNotEmpty) 'kind': documentKind,
      if (documentQuery.isNotEmpty) 'q': documentQuery,
      if (documentStatus.isNotEmpty) 'status': documentStatus,
      if (period != null) 'issued_from': dateParam(period.start),
      if (period != null) 'issued_to': dateParam(period.end),
    };
  }

  bool get hasDocumentFilters =>
      documentQuery.isNotEmpty ||
      documentStatus.isNotEmpty ||
      issuePeriod != null;

  static String dateParam(DateTime date) =>
      '${date.year}-${twoDigits(date.month)}-${twoDigits(date.day)}';

  Future<void> chooseIssuePeriod() async {
    final selected = await showDateRangePicker(
      context: context,
      firstDate: DateTime(1900),
      lastDate: DateTime(2100, 12, 31),
      initialDateRange: issuePeriod,
      helpText: 'Дата документа',
      saveText: 'Применить',
      confirmText: 'Применить',
      builder: (context, child) => DatePickerTheme(
        data: DatePickerTheme.of(context).copyWith(
          rangePickerHeaderHeadlineStyle:
              Theme.of(context).textTheme.titleMedium,
        ),
        child: child!,
      ),
    );
    if (!mounted || selected == null) return;
    issuePeriod = selected;
    load(0);
  }

  @override
  void dispose() {
    searchController.dispose();
    super.dispose();
  }

  void searchDocuments() {
    FocusScope.of(context).unfocus();
    documentQuery = searchController.text.trim();
    load(0);
  }

  void load(int next) {
    final current = site;
    if (current == null) return;
    setState(() {
      offset = next;
      page = request(current, offset);
    });
  }

  Future<void> openDocument(
      String documentId, int version, String title) async {
    final documentSite = site;
    if (documentSite == null) return;
    setState(() => openingDocument = true);
    try {
      final bytes = await widget.api
          .partnerDocumentBytes(documentSite, documentId, version);
      if (!mounted || documentSite != site) return;
      await Navigator.of(context).push<void>(MaterialPageRoute(
        builder: (_) => DocumentPdfScreen(title: title, bytes: bytes),
      ));
    } catch (error) {
      if (!mounted || documentSite != site) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(errorMessage(error)),
          action: error is ApiFailure && error.status == 404
              ? SnackBarAction(
                  label: 'Обновить список',
                  onPressed: () {
                    if (mounted && documentSite == site) load(offset);
                  },
                )
              : null,
        ),
      );
    } finally {
      if (mounted) setState(() => openingDocument = false);
    }
  }

  Future<void> openWebCabinet() async {
    final current = site;
    if (current == null) return;
    final url = widget.api.base
        .resolve('/business/account/finance/')
        .replace(queryParameters: {
      'site': current,
      ...documentFilters,
    }, fragment: 'finance-documents');
    try {
      if (await launchUrl(url, mode: LaunchMode.externalApplication)) return;
    } catch (_) {
      // The external browser may be unavailable.
    }
    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Не удалось открыть веб-кабинет.')),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    return Column(children: [
      if (widget.fixedSite == null)
        Padding(
          padding: const EdgeInsets.all(16),
          child: DropdownButtonFormField<String>(
            initialValue: site,
            decoration: const InputDecoration(labelText: 'Торговая точка'),
            isExpanded: true,
            items: [
              for (final row in widget.sites)
                DropdownMenuItem(
                  value: row['id'] as String,
                  child: Text('${row['company']} · ${row['name']}',
                      overflow: TextOverflow.ellipsis),
                ),
            ],
            onChanged: (value) {
              if (value == null || value == site) return;
              site = value;
              load(0);
            },
          ),
        ),
      Expanded(
        child: FutureBuilder<Json>(
          future: page,
          builder: (context, snapshot) {
            if (site == null) {
              return const Center(
                  child: Text('Выберите точку с доступом к документам.'));
            }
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
                      onPressed: () => load(0),
                      child: const Text('Обновить'),
                    ),
                  ],
                ),
              );
            }
            final result = snapshot.data!;
            final balance = result['balance'] as Json?;
            final documents = (result['documents'] as List).cast<Json>();
            final kinds =
                (result['document_kinds'] as List? ?? []).cast<Json>();
            final period = issuePeriod;
            final dates = MaterialLocalizations.of(context);
            final statuses =
                (result['document_statuses'] as List? ?? []).cast<Json>();
            return ListView(
              padding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
              children: [
                if (widget.orderId == null) ...[
                  sectionTitle(context, 'Взаиморасчёты'),
                  if (balance == null)
                    const ListTile(
                        title: Text('Данные о задолженности ещё не получены.'))
                  else ...[
                    if (balance['as_of'] case final String date)
                      Padding(
                        padding: const EdgeInsets.only(bottom: 8),
                        child: Wrap(spacing: 4, children: [
                          const Text('Последние данные 1С ·'),
                          Text(orderEventTime(date)),
                          const Text('(Бишкек)'),
                        ]),
                      ),
                    balanceTiles(context, balance),
                  ],
                  const SizedBox(height: 12),
                  sectionTitle(context, 'Документы'),
                ],
                if (kinds.isNotEmpty)
                  Wrap(
                    spacing: 8,
                    runSpacing: 4,
                    children: [
                      documentFilter('', 'Все документы'),
                      for (final kind in kinds)
                        documentFilter(
                            kind['value'] as String, kind['label'] as String),
                    ],
                  ),
                const SizedBox(height: 8),
                TextField(
                  controller: searchController,
                  maxLength: 100,
                  textInputAction: TextInputAction.search,
                  onSubmitted: (_) => searchDocuments(),
                  decoration: InputDecoration(
                    labelText: 'Номер документа',
                    counterText: '',
                    suffixIcon: IconButton(
                      onPressed: searchDocuments,
                      tooltip: 'Найти документ',
                      icon: const Icon(Icons.search),
                    ),
                  ),
                ),
                if (statuses.isNotEmpty)
                  DropdownButton<String>(
                    value: documentStatus,
                    isExpanded: true,
                    items: [
                      const DropdownMenuItem(
                          value: '', child: Text('Все статусы')),
                      for (final status in statuses)
                        DropdownMenuItem(
                          value: status['value'] as String,
                          child: Text(status['label'] as String),
                        ),
                    ],
                    onChanged: (value) {
                      if (value == null || value == documentStatus) return;
                      documentStatus = value;
                      load(0);
                    },
                  ),
                Align(
                  alignment: AlignmentDirectional.centerStart,
                  child: OutlinedButton.icon(
                    onPressed: chooseIssuePeriod,
                    icon: const Icon(Icons.date_range),
                    label: Text(period == null
                        ? 'Выбрать период документов'
                        : 'Дата документа: ${dates.formatCompactDate(period.start)} – '
                            '${dates.formatCompactDate(period.end)}'),
                  ),
                ),
                if (hasDocumentFilters)
                  Align(
                    alignment: AlignmentDirectional.centerStart,
                    child: TextButton(
                      onPressed: () {
                        searchController.clear();
                        documentStatus = '';
                        issuePeriod = null;
                        searchDocuments();
                      },
                      child: const Text('Сбросить фильтры'),
                    ),
                  ),
                if (documents.isEmpty)
                  Padding(
                    padding: const EdgeInsets.symmetric(vertical: 12),
                    child: Text(documentEmptyMessage),
                  ),
                for (final row in documents) documentCard(context, row),
                if (documents.any((row) => row['download_path'] is String))
                  OutlinedButton(
                    onPressed: openWebCabinet,
                    child: const Text('Скачать PDF в веб-кабинете'),
                  ),
                Wrap(
                  children: [
                    if (offset > 0)
                      TextButton(
                        onPressed: () => load(offset - pageSize),
                        child: const Text('Предыдущая страница'),
                      ),
                    if (result['next_offset'] case final int next)
                      TextButton(
                        onPressed: () => load(next),
                        child: const Text('Следующая страница'),
                      ),
                  ],
                ),
              ],
            );
          },
        ),
      ),
    ]);
  }

  Widget sectionTitle(BuildContext context, String title) => Padding(
        padding: const EdgeInsets.only(bottom: 8),
        child: Semantics(
            header: true,
            child: Text(title, style: Theme.of(context).textTheme.titleLarge)),
      );

  Widget balanceTiles(BuildContext context, Json balance) {
    final theme = Theme.of(context);
    return LayoutBuilder(builder: (context, constraints) {
      const gap = 8.0;
      final width = constraints.maxWidth;
      final tileWidth = width >= 320 ? (width - gap) / 2 : width;
      return Wrap(
        spacing: gap,
        runSpacing: gap,
        children: [
          for (final (key, label) in const [
            ('debt_minor', 'Задолженность'),
            ('overdue_minor', 'Просрочено'),
            ('credit_limit_minor', 'Кредитный лимит'),
            ('available_credit_minor', 'Доступный кредит'),
          ])
            if (balance[key] case final int amount)
              SizedBox(
                width: tileWidth,
                child: Card(
                  margin: EdgeInsets.zero,
                  child: Padding(
                    padding: const EdgeInsets.all(12),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(label),
                        Text(formatSom(amount),
                            style: theme.textTheme.titleMedium
                                ?.copyWith(color: theme.colorScheme.primary)),
                      ],
                    ),
                  ),
                ),
              ),
        ],
      );
    });
  }

  String get documentEmptyMessage {
    if (hasDocumentFilters) {
      return 'По заданным условиям документов нет.';
    }
    if (documentKind.isNotEmpty) return 'Документов этого вида пока нет.';
    return widget.orderId == null
        ? 'Документы ещё не получены.'
        : 'Документы по этому заказу ещё не получены.';
  }

  Widget documentFilter(String value, String label) => ChoiceChip(
        label: Text(label),
        selected: documentKind == value,
        onSelected: (_) {
          if (documentKind == value) return;
          documentKind = value;
          load(0);
        },
      );

  Widget documentCard(BuildContext context, Json row) {
    final theme = Theme.of(context);
    final title = "${row['kind_label']} · ${row['number']}";
    final issued = DateTime.tryParse(row['issued_on'] as String? ?? '');
    final metadata = [
      if (issued != null)
        '${twoDigits(issued.day)}.${twoDigits(issued.month)}.${issued.year}',
      if (row['version'] case final int version) 'Версия $version',
    ];
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Icon(Icons.description_outlined, color: theme.colorScheme.primary),
            const SizedBox(width: 10),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(title, style: theme.textTheme.titleSmall),
                  if (metadata.isNotEmpty) Text(metadata.join(' · ')),
                  Text(row['status_label'] as String,
                      style: theme.textTheme.bodySmall),
                  if (row['order_id'] case final String orderId
                      when row['order_path'] is String)
                    TextButton(
                      onPressed: () => Navigator.of(context).push<void>(
                        MaterialPageRoute(
                          builder: (_) => OrderDetailsScreen(
                            api: widget.api,
                            id: orderId,
                            allowRepeat: false,
                            showOrderDocuments: false,
                          ),
                        ),
                      ),
                      child: Text('Открыть заказ',
                          semanticsLabel: 'Открыть заказ по документу $title'),
                    ),
                ],
              ),
            ),
            if (row['id'] case final String id
                when row['download_path'] is String)
              if (row['version'] case final int version)
                IconButton(
                  tooltip: 'Открыть PDF',
                  onPressed: openingDocument
                      ? null
                      : () => openDocument(id, version, title),
                  icon: const Icon(Icons.picture_as_pdf_outlined),
                ),
          ],
        ),
      ),
    );
  }
}
