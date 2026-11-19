// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';

class PartnerApplicationScreen extends StatefulWidget {
  final BarkadApi api;

  const PartnerApplicationScreen({super.key, required this.api});

  @override
  State<PartnerApplicationScreen> createState() =>
      _PartnerApplicationScreenState();
}

class _PartnerApplicationScreenState extends State<PartnerApplicationScreen> {
  static const mandatory = {
    'company_name': ('Название компании', 180, TextInputType.text),
    'tax_id': ('ИНН', 14, TextInputType.number),
    'contact_name': ('Контактное лицо', 160, TextInputType.text),
    'phone': ('Телефон', 32, TextInputType.phone),
    'site_name': ('Торговая точка', 180, TextInputType.text),
    'delivery_address': ('Адрес доставки', 400, TextInputType.streetAddress),
  };
  static const optional = {
    'email': ('Email', 254, TextInputType.emailAddress),
    'legal_address': ('Юридический адрес', 400, TextInputType.streetAddress),
    'expected_volume': ('Ожидаемый объём закупок', 180, TextInputType.text),
    'comment': ('Запрос условий сотрудничества', 1000, TextInputType.multiline),
  };
  final fields = {
    for (final field in [...mandatory.keys, ...optional.keys])
      field: TextEditingController(),
  };
  String kind = 'store';
  String? key;
  Json? pending;
  String? receipt;
  String? error;
  bool busy = false;

  @override
  void dispose() {
    for (final controller in fields.values) {
      controller.dispose();
    }
    super.dispose();
  }

  Future<void> submit() async {
    if (busy) return;
    if (pending == null &&
        mandatory.keys.any((field) => fields[field]!.text.trim().isEmpty)) {
      setState(() => error = 'Заполните обязательные поля.');
      return;
    }
    pending ??= {
      for (final entry in fields.entries) entry.key: entry.value.text.trim(),
      'kind': kind,
    };
    key ??= newOperationKey();
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final result =
          await widget.api.post('/partner-applications', pending!, key: key);
      if (mounted) setState(() => receipt = result['id'] as String);
    } catch (failure) {
      if (mounted) {
        setState(() {
          error = errorMessage(failure);
          if (failure is ApiFailure &&
              failure.status >= 400 &&
              failure.status < 500) {
            pending = null;
            key = null;
          }
        });
      }
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('Стать партнёром')),
        body: ListView(
          padding: const EdgeInsets.all(16),
          children: receipt != null
              ? [
                  const Text('Заявка принята'),
                  SelectableText('Номер: $receipt'),
                  const Text('Менеджер проверит данные для подключения.'),
                ]
              : [
                  DropdownButton<String>(
                    value: kind,
                    onChanged: pending == null
                        ? (value) => setState(() => kind = value!)
                        : null,
                    items: const [
                      DropdownMenuItem(value: 'store', child: Text('Магазин')),
                      DropdownMenuItem(
                          value: 'chain', child: Text('Торговая сеть')),
                      DropdownMenuItem(value: 'horeca', child: Text('HoReCa')),
                      DropdownMenuItem(
                          value: 'distributor', child: Text('Дистрибьютор')),
                      DropdownMenuItem(value: 'other', child: Text('Другое')),
                    ],
                  ),
                  for (final entry in {...mandatory, ...optional}.entries)
                    TextField(
                      controller: fields[entry.key],
                      maxLength: entry.value.$2,
                      keyboardType: entry.value.$3,
                      readOnly: pending != null,
                      decoration: InputDecoration(labelText: entry.value.$1),
                    ),
                  if (error != null)
                    Semantics(liveRegion: true, child: Text(error!)),
                  FilledButton(
                      onPressed: busy ? null : submit,
                      child: Text(pending == null
                          ? 'Отправить заявку'
                          : 'Повторить отправку')),
                ],
        ),
      );
}
