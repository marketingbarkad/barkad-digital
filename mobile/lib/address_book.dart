// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'retail_strings.dart';

class AddressBook extends StatefulWidget {
  final BarkadApi api;
  final bool pick;

  const AddressBook({super.key, required this.api, this.pick = false});

  @override
  State<AddressBook> createState() => _AddressBookState();
}

class _AddressBookState extends State<AddressBook> {
  late Future<Json> feed = widget.api.get('/me/addresses');
  bool busy = false;

  Future<void> change(Future<Object?> Function() action) async {
    if (busy) return;
    setState(() => busy = true);
    try {
      await action();
      if (mounted) setState(() => feed = widget.api.get('/me/addresses'));
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text(context.retailError(error))));
      }
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> edit([Json? row]) async {
    final value = await showDialog<Json>(
      context: context,
      builder: (_) => AddressEditor(row: row),
    );
    if (!mounted || value == null) return;
    await change(() => widget.api
        .post('/me/addresses${row == null ? '' : '/${row['id']}'}', value));
  }

  Future<void> archive(Json row) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(context.tr('Убрать адрес «{0}»?', [row['label']])),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: Text(context.tr('Назад'))),
          FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: Text(context.tr('Убрать'))),
        ],
      ),
    );
    if (!mounted || confirmed != true) return;
    await change(() => widget.api.post(
        '/me/addresses/${row['id']}/archive', {'version': row['version']}));
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(
            title: Text(widget.pick
                ? context.tr('Выбрать адрес')
                : context.tr('Мои адреса'))),
        body: FutureBuilder<Json>(
          future: feed,
          builder: (context, snapshot) {
            if (snapshot.connectionState != ConnectionState.done)
              return const Center(child: CircularProgressIndicator());
            if (snapshot.hasError)
              return Center(
                  child: TextButton(
                onPressed: () =>
                    setState(() => feed = widget.api.get('/me/addresses')),
                child: Text(context.retailError(snapshot.error!)),
              ));
            final rows = jsonItems(snapshot.data!);
            return ListView(padding: const EdgeInsets.all(16), children: [
              if (rows.isEmpty)
                Text(context.tr('Сохранённых адресов пока нет.')),
              for (final row in rows)
                ListTile(
                  title: Text(row['label'] as String),
                  subtitle: Text(
                      '${row['address']}${row['is_default'] == true ? ' · Основной' : ''}'),
                  onTap: widget.pick
                      ? () => Navigator.pop(context, row['address'] as String)
                      : null,
                  trailing: PopupMenuButton<String>(
                    enabled: !busy,
                    onSelected: (action) {
                      if (action == 'edit') {
                        edit(row);
                      } else {
                        archive(row);
                      }
                    },
                    itemBuilder: (_) => [
                      PopupMenuItem(
                          value: 'edit', child: Text(context.tr('Изменить'))),
                      PopupMenuItem(
                          value: 'archive', child: Text(context.tr('Убрать'))),
                    ],
                  ),
                ),
              OutlinedButton(
                  onPressed: busy ? null : () => edit(),
                  child: Text(context.tr('Добавить адрес'))),
            ]);
          },
        ),
      );
}

class AddressEditor extends StatefulWidget {
  final Json? row;

  const AddressEditor({super.key, this.row});

  @override
  State<AddressEditor> createState() => _AddressEditorState();
}

class _AddressEditorState extends State<AddressEditor> {
  late final label =
      TextEditingController(text: widget.row?['label'] as String?);
  late final address =
      TextEditingController(text: widget.row?['address'] as String?);
  late bool preferred = widget.row?['is_default'] == true;

  @override
  void dispose() {
    label.dispose();
    address.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
        title: Text(widget.row == null
            ? context.tr('Новый адрес')
            : context.tr('Изменить адрес')),
        scrollable: true,
        content: Column(mainAxisSize: MainAxisSize.min, children: [
          TextField(
              controller: label,
              maxLength: 80,
              decoration:
                  InputDecoration(labelText: context.tr('Название адреса')),
              onChanged: (_) => setState(() {})),
          TextField(
              controller: address,
              maxLength: 400,
              decoration:
                  InputDecoration(labelText: context.tr('Адрес доставки')),
              onChanged: (_) => setState(() {})),
          SwitchListTile(
              title: Text(context.tr('Сделать основным')),
              value: preferred,
              onChanged: (value) => setState(() => preferred = value)),
        ]),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context),
              child: Text(context.tr('Назад'))),
          FilledButton(
            onPressed: label.text.trim().isEmpty || address.text.trim().isEmpty
                ? null
                : () => Navigator.pop(context, {
                      'label': label.text.trim(),
                      'address': address.text.trim(),
                      'is_default': preferred,
                      if (widget.row != null) 'version': widget.row!['version'],
                    }),
            child: Text(context.tr('Сохранить адрес')),
          ),
        ],
      );
}
