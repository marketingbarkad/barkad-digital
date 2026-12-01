// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'delivery_workspace.dart';
import 'market.dart';
import 'partner_finance.dart';

class Workspace extends StatelessWidget {
  final BarkadApi api;
  final Json profile;
  final Future<void> Function() logout;
  final Future<bool> Function()? enablePush;
  final ValueChanged<String>? onLanguageChanged;
  final Listenable? cartRequests;

  const Workspace(
      {super.key,
      required this.api,
      required this.profile,
      required this.logout,
      this.enablePush,
      this.onLanguageChanged,
      this.cartRequests});

  @override
  Widget build(BuildContext context) {
    final role = profile['role'] as String;
    if (role == 'customer') {
      return Market(
          api: api,
          profile: profile,
          buyerLogout: logout,
          enablePush: enablePush,
          onLanguageChanged: onLanguageChanged,
          cartRequests: cartRequests);
    }
    if (role == 'courier' || role == 'expediter') {
      return DeliveryList(
          key: ValueKey((role, profile['account_id'])),
          api: api,
          logout: logout,
          accountId: profile['account_id'] as int?,
          showCourierReport: role == 'courier');
    }
    final finance =
        (profile['finance_sites'] as List? ?? const []).cast<Json>();
    final financeOnly = role == 'partner' &&
        finance.isNotEmpty &&
        (profile['sites'] as List).isEmpty;
    final Widget page = switch (role) {
      'partner' when financeOnly => PartnerFinance(api: api, sites: finance),
      'partner' => Market(api: api, profile: profile),
      _ => const Center(child: Text('Откройте рабочее место в Back Office.')),
    };
    final appBar = AppBar(
      title: Text(switch (role) {
        'partner' => financeOnly ? 'Финансы и документы' : 'Оптовые закупки',
        _ => 'Barkad Digital',
      }),
      actions: [
        if (role == 'partner' && finance.isNotEmpty && !financeOnly)
          IconButton(
            tooltip: 'Финансы и документы',
            icon: const Icon(Icons.receipt_long_outlined),
            onPressed: () => Navigator.of(context).push<void>(
              MaterialPageRoute(
                builder: (_) => Scaffold(
                  appBar: AppBar(title: const Text('Финансы и документы')),
                  body: PartnerFinance(api: api, sites: finance),
                ),
              ),
            ),
          ),
        IconButton(
            onPressed: logout, tooltip: 'Выйти', icon: const Icon(Icons.logout))
      ],
    );
    return Scaffold(appBar: appBar, body: page);
  }
}
