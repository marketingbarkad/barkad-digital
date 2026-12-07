import 'package:file_selector/file_selector.dart';
// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'claim_photos.dart';
import 'retail_strings.dart';

class OrderSupport extends StatefulWidget {
  final BarkadApi api;
  final String orderId;
  final Json order;
  final Set<String> claimIdsWithPhotoActions;
  final Future<XFile?> Function() selectPhoto;
  final ValueChanged<String>? onOpenClaim;

  const OrderSupport(
      {super.key,
      required this.api,
      required this.orderId,
      required this.order,
      this.claimIdsWithPhotoActions = const {},
      this.onOpenClaim,
      this.selectPhoto = selectClaimPhoto});

  @override
  State<OrderSupport> createState() => _OrderSupportState();
}

class _OrderSupportState extends State<OrderSupport> {
  ({String path, Json fields, String key, bool cancellation})? pending;
  String? message;
  bool busy = false;
  bool cancelledRequest = false;
  final createdClaims = <String, String>{};
  Json? claimAvailability;

  Map<String, String> get photoCases => {
        for (final row
            in (widget.order['claim_photo_cases'] as List? ?? []).cast<Json>())
          row['id'] as String: row['sku'] as String,
        ...createdClaims,
      };

  bool get canCancel =>
      widget.order['can_request_cancellation'] == true && !cancelledRequest;
  Json get eligible =>
      claimAvailability ??
      (widget.order['claim_eligible_lines'] as Json?) ??
      const {};

  Future<void> prepare({Json? line}) async {
    final cancellation = line == null;
    final fields = await showDialog<Json>(
      context: context,
      builder: (_) => SupportEditor(
        line: line,
        maximum: line == null ? 0 : eligible[line['sku']] as int,
      ),
    );
    if (!mounted || fields == null) return;
    if (cancellation) {
      fields['version'] = widget.order['version'];
    } else {
      fields['order_id'] = widget.orderId;
      fields['sku'] = line['sku'];
    }
    pending = (
      path: cancellation ? '/orders/${widget.orderId}/cancel' : '/claims',
      fields: fields,
      key: newOperationKey(),
      cancellation: cancellation,
    );
    await send();
  }

  Future<void> send() async {
    final request = pending;
    if (busy || request == null) return;
    setState(() {
      busy = true;
      message = null;
    });
    try {
      final result =
          await widget.api.post(request.path, request.fields, key: request.key);
      if (mounted) {
        setState(() {
          pending = null;
          if (request.cancellation) {
            cancelledRequest = true;
          } else {
            claimAvailability = result['claim_eligible_lines'] as Json?;
            if (result['id'] is String) {
              createdClaims[result['id'] as String] =
                  request.fields['sku'] as String;
            }
          }
          message = request.cancellation
              ? context.tr('Запрос на отмену принят.')
              : context.tr('Претензия зарегистрирована.');
        });
      }
    } catch (error) {
      if (mounted) {
        setState(() {
          if (error is ApiFailure && error.status >= 400 && error.status < 500)
            pending = null;
          message = context.retailError(error);
        });
      }
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (canCancel && pending == null)
            OutlinedButton(
                onPressed: busy ? null : () => prepare(),
                child: Text(context.tr('Запросить отмену'))),
          if (pending == null)
            for (final line in (widget.order['lines'] as List)
                .cast<Json>()
                .where((line) => (eligible[line['sku']] as int? ?? 0) > 0))
              TextButton(
                  onPressed: busy ? null : () => prepare(line: line),
                  child: Text(
                      context.tr('Подать претензию · {0}', [line['name']]))),
          for (final entry in photoCases.entries.where(
              (entry) => !widget.claimIdsWithPhotoActions.contains(entry.key)))
            TextButton(
              onPressed: () => Navigator.push<void>(
                context,
                MaterialPageRoute(
                  builder: (_) => ClaimPhotosScreen(
                    api: widget.api,
                    claimId: entry.key,
                    selectPhoto: widget.selectPhoto,
                  ),
                ),
              ),
              child: Text(context.tr('Фото претензии · {0}', [entry.value])),
            ),
          if (pending != null && !busy)
            TextButton(
                onPressed: send,
                child: Text(context.tr('Повторить тот же запрос'))),
          if (busy) const LinearProgressIndicator(),
          if (message != null)
            Semantics(liveRegion: true, child: Text(message!)),
          if (widget.onOpenClaim != null && createdClaims.isNotEmpty)
            TextButton(
              onPressed: () => widget.onOpenClaim!(createdClaims.keys.last),
              child: const Text('Открыть претензию'),
            ),
        ],
      );
}

class SupportEditor extends StatefulWidget {
  final Json? line;
  final int maximum;

  const SupportEditor({super.key, required this.line, required this.maximum});

  @override
  State<SupportEditor> createState() => _SupportEditorState();
}

class _SupportEditorState extends State<SupportEditor> {
  String reason = '';
  int quantity = 1;

  @override
  Widget build(BuildContext context) => AlertDialog(
        title: Text(widget.line == null
            ? context.tr('Запрос на отмену')
            : context.tr('Претензия по позиции')),
        scrollable: true,
        content: Column(mainAxisSize: MainAxisSize.min, children: [
          if (widget.line == null)
            Text(context.tr(
                'Запрос поступит менеджеру. Статусы заказа и оплаты изменятся после проверки.'))
          else
            TextFormField(
              initialValue: '1',
              keyboardType: TextInputType.number,
              decoration: InputDecoration(
                  labelText: context.tr('Количество до {0}', [widget.maximum])),
              onChanged: (value) =>
                  setState(() => quantity = int.tryParse(value) ?? 0),
            ),
          TextField(
              maxLength: 400,
              decoration: InputDecoration(labelText: context.tr('Причина')),
              onChanged: (value) => setState(() => reason = value.trim())),
        ]),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context),
              child: Text(context.tr('Назад'))),
          FilledButton(
            onPressed: reason.isEmpty ||
                    (widget.line != null &&
                        (quantity < 1 || quantity > widget.maximum))
                ? null
                : () => Navigator.pop(context, {
                      'reason': reason,
                      if (widget.line != null) 'quantity': quantity
                    }),
            child: Text(context.tr('Отправить запрос')),
          ),
        ],
      );
}
