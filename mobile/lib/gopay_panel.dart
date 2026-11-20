// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';

import 'api.dart';
import 'retail_strings.dart';

class GoPayPanel extends StatefulWidget {
  final BarkadApi api;
  final String orderId;
  final bool acknowledged;

  const GoPayPanel({
    super.key,
    required this.api,
    required this.orderId,
    required this.acknowledged,
  });

  @override
  State<GoPayPanel> createState() => _GoPayPanelState();
}

class _GoPayPanelState extends State<GoPayPanel> {
  Json? payment;
  String? error;
  bool busy = true;

  String get path => '/orders/${widget.orderId}/payment';

  @override
  void initState() {
    super.initState();
    load(() => widget.api.get(path), allowMissing: true);
  }

  Future<void> load(Future<Json> Function() request,
      {bool allowMissing = false}) async {
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final result = await request();
      if (mounted) setState(() => payment = result);
    } catch (failure) {
      if (mounted &&
          !(allowMissing && failure is ApiFailure && failure.status == 404)) {
        setState(() => error = context.retailError(failure));
      }
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> open(String href) async {
    final uri = Uri.tryParse(href);
    if (uri == null ||
        uri.scheme != 'https' ||
        uri.host != 'pay.gopay.kg' ||
        uri.port != 443 ||
        uri.userInfo.isNotEmpty ||
        uri.hasQuery ||
        uri.hasFragment ||
        !RegExp(r'^/p/[0-9a-f]{32}/?$').hasMatch(uri.path)) {
      setState(() => error = context.tr('Ссылка GoPay недействительна.'));
      return;
    }
    try {
      if (await launchUrl(uri, mode: LaunchMode.externalApplication)) return;
    } catch (_) {
      // Surface the same failure when a browser is unavailable.
    }
    if (mounted)
      setState(() => error = context.tr('Не удалось открыть страницу GoPay.'));
  }

  @override
  Widget build(BuildContext context) {
    final status = payment?['status'];
    final terminal =
        const {'committed', 'expired', 'failed', 'cancelled'}.contains(status);
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(context.tr('GoPay · тестовая оплата')),
      if (busy) const LinearProgressIndicator(),
      if (error != null) Text(error!),
      if (!busy && payment == null)
        if (widget.acknowledged)
          OutlinedButton(
              onPressed: () => load(() => widget.api.post(path, {})),
              child: Text(context.tr('Открыть тестовую оплату GoPay')))
        else
          Text(context.tr(
              'Оплата станет доступна после подтверждения обмена по заказу.')),
      if (status == 'committed')
        Text(context.tr('Тестовая оплата подтверждена.'))
      else if (terminal)
        Text(context.tr('Платёж закрыт без успешного завершения.')),
      if (payment?['checkout_url'] case final String link)
        FilledButton(
            onPressed: busy ? null : () => open(link),
            child: Text(context.tr('Перейти на GoPay'))),
      if (!busy && payment != null && !terminal)
        TextButton(
            onPressed: () => load(() => widget.api.post('$path/refresh', {})),
            child: Text(context.tr('Проверить статус GoPay'))),
    ]);
  }
}
