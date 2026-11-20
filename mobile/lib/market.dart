import 'dart:async';

import 'package:flutter/foundation.dart' show mapEquals;

// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'address_book.dart';
import 'api.dart';
import 'retail_strings.dart';
import 'buyer_home.dart';
import 'cart_storage.dart';
import 'customer.dart';
import 'gopay_panel.dart';
import 'inbox.dart';
import 'order_support.dart';
import 'rewards.dart';

class Market extends StatefulWidget {
  final BarkadApi api;
  final Json profile;
  final Future<void> Function()? buyerLogout;
  final ValueChanged<String>? onLanguageChanged;

  const Market(
      {super.key,
      required this.api,
      required this.profile,
      this.buyerLogout,
      this.onLanguageChanged});

  @override
  State<Market> createState() => _MarketState();
}

class _MarketState extends State<Market> with WidgetsBindingObserver {
  final search = TextEditingController();
  final cart = <String, int>{};
  final products = <String, Json>{};
  late final List<Json> sites = (widget.profile['sites'] as List).cast<Json>();
  late String? site = sites.isEmpty ? null : sites.first['id'] as String;
  Future<Json>? feed;
  Future<Json>? homeFeed;
  Future<Json>? homeCatalog;
  late String homeLanguage = widget.profile['language'] as String? ?? 'ru';
  String? query;
  String? category;
  String deliveryAddress = '';
  int tab = 0;
  int restoreVersion = 0;
  bool restoringCart = false;
  bool syncingCart = false;
  bool sharedLoaded = false;
  int? sharedVersion;
  Timer? cartPoll;

  bool get shared => buyer && widget.profile['cart_sync'] == true;
  bool get updatingCart => restoringCart || syncingCart;

  String? get cartKey => switch (widget.profile['account_id']) {
        final int id => CartStorage.key(widget.api.base, id, site),
        _ => null,
      };

  @override
  void initState() {
    super.initState();
    if (shared) {
      WidgetsBinding.instance.addObserver(this);
      refreshShared();
      cartPoll = Timer.periodic(const Duration(seconds: 15), (_) {
        final lifecycle = WidgetsBinding.instance.lifecycleState;
        if ((lifecycle == null || lifecycle == AppLifecycleState.resumed) &&
            ModalRoute.of(context)?.isCurrent != false) refreshShared();
      });
    } else {
      restoreCart();
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (shared && state == AppLifecycleState.resumed) refreshShared();
  }

  Future<bool> runShared(Future<void> Function() action,
      {bool notify = false}) async {
    if (!mounted || syncingCart) return false;
    setState(() => syncingCart = true);
    try {
      await action();
      return true;
    } catch (error) {
      if (notify && mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text(context.retailError(error))));
      }
      return false;
    } finally {
      if (mounted) setState(() => syncingCart = false);
    }
  }

  void applyShared(Json snapshot) {
    if (!mounted) return;
    setState(() {
      sharedVersion = snapshot['version'] as int;
      cart.clear();
      products.clear();
      for (final line in (snapshot['lines'] as List).cast<Json>()) {
        final sku = line['sku'] as String;
        cart[sku] = line['quantity'] as int;
        products[sku] = {'sku': sku, 'name': line['name'], 'multiple': 1};
      }
    });
  }

  Future<void> loadShared() async {
    applyShared(await widget.api.get('/cart'));
    if (!mounted || sharedLoaded) return;
    final key = cartKey;
    if (key != null) {
      final local = await CartStorage.read(key);
      if (!mounted) return;
      if (sharedVersion == 0 && local.isNotEmpty) {
        await sendShared({
          'action': 'import',
          'lines': [
            for (final line in local)
              {'sku': line.sku, 'quantity': line.quantity}
          ],
        });
      }
      if (local.isNotEmpty) await CartStorage.write(key, []);
    }
    sharedLoaded = true;
  }

  Future<bool> refreshShared({bool notify = false}) =>
      runShared(loadShared, notify: notify);

  Future<void> sendShared(Json change) async {
    if (sharedVersion == null) await loadShared();
    if (!mounted) return;
    try {
      applyShared(await widget.api
          .post('/cart', {...change, 'version': sharedVersion}));
    } on ApiFailure catch (error) {
      if (error.code != 'version_conflict') rethrow;
      applyShared(await widget.api.get('/cart'));
      if (!mounted || change['action'] == 'import') return;
      if (change['action'] != 'adjust') rethrow;
      applyShared(await widget.api
          .post('/cart', {...change, 'version': sharedVersion}));
    }
  }

  Future<void> restoreCart() async {
    final key = cartKey;
    final version = ++restoreVersion;
    if (key == null) return;
    setState(() => restoringCart = true);
    final lines = await CartStorage.read(key);
    if (!mounted || version != restoreVersion) return;
    setState(() {
      for (final line in lines) {
        cart[line.sku] = line.quantity;
        products[line.sku] = {
          'sku': line.sku,
          'name': line.name,
          'multiple': line.multiple
        };
      }
      restoringCart = false;
    });
  }

  Future<void> saveCart() {
    final key = cartKey;
    if (key == null) return Future.value();
    return CartStorage.write(key, [
      for (final entry in cart.entries)
        (
          sku: entry.key,
          name: products[entry.key]!['name'] as String,
          quantity: entry.value,
          multiple: products[entry.key]!['multiple'] as int,
        ),
    ]);
  }

  void switchSite(String? value) {
    if (site == value) return;
    setState(() {
      site = value;
      cart.clear();
      products.clear();
      feed = null;
    });
    restoreCart();
  }

  bool get buyer => widget.buyerLogout != null;

  Future<Json> loadHome() => widget.api.get('/content/home',
      query: {'channel': 'mobile', 'language': homeLanguage});

  Future<void> refreshHome() async {
    final content = loadHome();
    setState(() {
      homeFeed = content;
      homeCatalog = null;
    });
    try {
      await content;
    } catch (_) {
      // The home widgets handle their respective request states.
    }
  }

  void changeLanguage(String language) {
    if (homeLanguage == language) return;
    widget.onLanguageChanged?.call(language);
    setState(() {
      homeLanguage = language;
      homeFeed = null;
    });
  }

  void openCatalog(String? selectedCategory) {
    setState(() {
      tab = 1;
      category = selectedCategory;
      query = null;
      search.clear();
      feed = null;
    });
  }

  Future<void> pickHomeAddress() async {
    final selected = await Navigator.of(context).push<String>(MaterialPageRoute(
      builder: (_) => AddressBook(api: widget.api, pick: true),
    ));
    if (mounted && selected != null) setState(() => deliveryAddress = selected);
  }

  void openPage(Widget page) =>
      Navigator.of(context).push<void>(MaterialPageRoute(builder: (_) => page));

  void openRewards() => openPage(RewardsScreen(api: widget.api));

  CatalogProductCard productCard(Json row, {bool compact = false}) =>
      CatalogProductCard(
        api: widget.api,
        product: row,
        quantity: cart[row['sku']] ?? 0,
        change: (amount) => change(row, amount),
        updatingCart: updatingCart,
        onFavorite: sites.isEmpty ? () => saveFavorite(row) : null,
        compact: compact,
      );

  Future<void> saveFavorite(Json row) async {
    try {
      await widget.api
          .post('/me/favorites', {'sku': row['sku'], 'selected': true});
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(content: Text(context.tr('Добавлено в избранное.'))));
      }
    } catch (error) {
      if (mounted)
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text(context.retailError(error))));
    }
  }

  Future<Json> load() => widget.api.get('/catalog/products', query: {
        if (site != null) 'site_id': site!,
        if (query != null) 'q': query!,
        if (category != null) 'category': category!,
        'limit': '100',
      });

  void change(Json product, int delta) {
    if (updatingCart) return;
    final sku = product['sku'] as String;
    if (shared) {
      runShared(
          () => sendShared({'action': 'adjust', 'sku': sku, 'delta': delta}),
          notify: true);
      return;
    }
    final quantity = (cart[sku] ?? 0) + delta;
    if (delta > 0 &&
        (quantity > (product['available'] as int) ||
            quantity > CartStorage.maxQuantity ||
            (!cart.containsKey(sku) && cart.length >= CartStorage.maxLines)))
      return;
    setState(() {
      if (quantity > 0) {
        products[sku] = product;
        cart[sku] = quantity;
      } else {
        products.remove(sku);
        cart.remove(sku);
      }
    });
    saveCart();
  }

  Future<void> checkout() async {
    if (shared) {
      final before = Map.of(cart);
      if (!await refreshShared(notify: true) || !mounted) return;
      if (!mapEquals(before, cart)) {
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(
            content:
                Text(context.tr('Корзина обновилась. Проверьте товары.'))));
        return;
      }
    }
    final checkoutSite = site;
    final submittedCart = Map.of(cart);
    final submittedProducts = Map.of(products);
    await Navigator.of(context).push<bool>(MaterialPageRoute(
      builder: (_) => CheckoutScreen(
        api: widget.api,
        site: checkoutSite,
        cart: submittedCart,
        products: submittedProducts,
        cartVersion: sharedVersion,
        initialAddress: deliveryAddress,
        initialContact: (widget.profile['username'] as String? ?? '')
            .replaceFirst(RegExp(r'^customer:'), ''),
        onAccepted: () async {
          if (shared) {
            if (!await refreshShared() && mounted) {
              setState(() {
                sharedVersion = null;
                cart.clear();
                products.clear();
              });
            }
            return;
          }
          if (!mounted ||
              site != checkoutSite ||
              !mapEquals(cart, submittedCart)) return;
          setState(() {
            cart.clear();
            products.clear();
            feed = null;
            homeCatalog = null;
          });
          await saveCart();
        },
      ),
    ));
    if (mounted && shared) await refreshShared();
  }

  Future<void> history() async {
    final draft = await Navigator.of(context).push<Json>(
      MaterialPageRoute(builder: (_) => OrderHistory(api: widget.api)),
    );
    if (!mounted || draft == null) return;
    final target = draft['site_id'] as String?;
    if (target != null && !sites.any((outlet) => outlet['id'] == target)) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
            content: Text(context.tr('Торговая точка больше недоступна.'))),
      );
      return;
    }
    if (shared) {
      final saved = await runShared(
          () => sendShared({
                'action': 'replace',
                'lines': [
                  for (final line in jsonItems(draft).where(canRepeat))
                    {'sku': line['sku'], 'quantity': line['quantity']},
                ],
              }),
          notify: true);
      if (saved && mounted) setState(() => tab = 2);
      return;
    }
    setState(() {
      site = target;
      restoreVersion++;
      restoringCart = false;
      if (buyer) tab = 2;
      cart.clear();
      products.clear();
      for (final row in jsonItems(draft).where(canRepeat)) {
        final sku = row['sku'] as String;
        products[sku] = row;
        cart[sku] = row['quantity'] as int;
      }
      feed = null;
    });
    await saveCart();
  }

  @override
  void dispose() {
    cartPoll?.cancel();
    if (shared) WidgetsBinding.instance.removeObserver(this);
    search.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    if (!buyer) return tab == 2 ? cartPane() : catalogPane();
    return Scaffold(
      appBar: AppBar(
        title: const Text('BARKAD',
            style: TextStyle(fontWeight: FontWeight.w900, letterSpacing: 1.1)),
        actions: [
          IconButton(
              tooltip: context.tr('Акции и бонусы'),
              icon: const Icon(Icons.redeem_outlined),
              onPressed: openRewards),
          IconButton(
              tooltip: context.tr('Выйти'),
              icon: const Icon(Icons.logout),
              onPressed: widget.buyerLogout),
        ],
      ),
      body: switch (tab) {
        1 => catalogPane(),
        2 => cartPane(),
        3 => profilePane(),
        _ => BuyerHome(
            api: widget.api,
            address: deliveryAddress,
            content: homeFeed ??= loadHome(),
            catalog: () => homeCatalog ??=
                widget.api.get('/catalog/products', query: {'limit': '3'}),
            refresh: refreshHome,
            pickAddress: pickHomeAddress,
            openCatalog: openCatalog,
            openRewards: openRewards,
            openOrders: history,
            openPublications: () =>
                openPage(PublicationsScreen(api: widget.api)),
            productCard: (row) => productCard(row, compact: true),
          ),
      },
      bottomNavigationBar: NavigationBar(
        selectedIndex: tab,
        onDestinationSelected: (index) {
          setState(() => tab = index);
          if (shared && index == 2) refreshShared(notify: true);
        },
        destinations: [
          NavigationDestination(
              icon: const Icon(Icons.home_outlined),
              selectedIcon: const Icon(Icons.home),
              label: context.tr('Главная')),
          NavigationDestination(
              icon: const Icon(Icons.grid_view_outlined),
              label: context.tr('Каталог')),
          NavigationDestination(
            icon: Badge(
              isLabelVisible: cart.isNotEmpty,
              label: Text(cart.values
                  .fold<int>(0, (total, count) => total + count)
                  .toString()),
              child: const Icon(Icons.shopping_basket_outlined),
            ),
            label: context.tr('Корзина'),
          ),
          NavigationDestination(
              icon: const Icon(Icons.person_outline),
              label: context.tr('Профиль')),
        ],
      ),
    );
  }

  Widget cartPane() {
    final theme = Theme.of(context);
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        if (!buyer)
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton.icon(
              onPressed: () => setState(() => tab = 1),
              icon: const Icon(Icons.arrow_back),
              label: Text(context.tr('К оптовому каталогу')),
            ),
          ),
        Text(context.tr('Корзина ({0})', [cart.length]),
            style: theme.textTheme.headlineSmall),
        const SizedBox(height: 10),
        if (updatingCart) const LinearProgressIndicator(),
        if (cart.isEmpty) ...[
          Text(context.tr('Корзина пуста.')),
          const SizedBox(height: 16),
          OutlinedButton(
              onPressed: () => openCatalog(null),
              child: Text(context.tr('Перейти в каталог'))),
        ] else ...[
          for (final entry in cart.entries)
            if (products[entry.key]!['unit_price_minor'] is int)
              productCard(products[entry.key]!, compact: true)
            else
              ListTile(
                title: Text(products[entry.key]!['name'] as String),
                subtitle: Text(context
                    .tr('Количество: {0} · цена при расчёте', [entry.value])),
                trailing: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    if (shared) ...[
                      IconButton(
                        tooltip: context.tr('Уменьшить количество'),
                        icon: const Icon(Icons.remove_circle_outline),
                        onPressed: updatingCart
                            ? null
                            : () => change(products[entry.key]!, -1),
                      ),
                      IconButton(
                        tooltip: context.tr('Увеличить количество'),
                        icon: const Icon(Icons.add_circle_outline),
                        onPressed: updatingCart ||
                                entry.value >= CartStorage.maxQuantity
                            ? null
                            : () => change(products[entry.key]!, 1),
                      ),
                    ],
                    IconButton(
                      tooltip: context.tr('Убрать товар'),
                      icon: const Icon(Icons.delete_outline),
                      onPressed: updatingCart
                          ? null
                          : () => change(products[entry.key]!, -entry.value),
                    ),
                  ],
                ),
              ),
          FilledButton(
              onPressed: updatingCart ? null : checkout,
              child: Text(context.tr('Оформить заказ'))),
        ],
      ],
    );
  }

  Widget profilePane() => ListView(
        padding: const EdgeInsets.all(16),
        children: [
          ListTile(
            leading: const Icon(Icons.person_outline),
            title: Text(context.tr('Настройки профиля')),
            onTap: () => openPage(CustomerProfileScreen(
                api: widget.api, onLanguageChanged: changeLanguage)),
          ),
          ListTile(
              leading: const Icon(Icons.receipt_long_outlined),
              title: Text(context.tr('Заказы')),
              onTap: history),
          ListTile(
              leading: const Icon(Icons.notifications_outlined),
              title: Text(context.tr('Уведомления')),
              onTap: () => openPage(InboxScreen(api: widget.api))),
          ListTile(
              leading: const Icon(Icons.favorite_border),
              title: Text(context.tr('Избранное')),
              onTap: () => openPage(FavoritesScreen(api: widget.api))),
          ListTile(
              leading: const Icon(Icons.location_on_outlined),
              title: Text(context.tr('Мои адреса')),
              onTap: () => openPage(AddressBook(api: widget.api))),
          ListTile(
              leading: const Icon(Icons.redeem_outlined),
              title: Text(context.tr('Акции и бонусы')),
              onTap: openRewards),
          ListTile(
              leading: const Icon(Icons.menu_book_outlined),
              title: Text(context.tr('Новости и рецепты')),
              onTap: () => openPage(PublicationsScreen(api: widget.api))),
        ],
      );

  Widget catalogPane() {
    return Column(
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 6, 16, 6),
          child: Column(
            children: [
              if (category case final String selected)
                Align(
                    alignment: Alignment.centerLeft,
                    child: InputChip(
                        label: Text(selected),
                        onDeleted: () => openCatalog(null))),
              if (sites.isNotEmpty)
                DropdownButton<String>(
                  value: site,
                  isExpanded: true,
                  onChanged: switchSite,
                  items: [
                    for (final outlet in sites)
                      DropdownMenuItem(
                        value: outlet['id'] as String,
                        child: Text('${outlet['company']} · ${outlet['name']}',
                            overflow: TextOverflow.ellipsis),
                      ),
                  ],
                ),
              Row(
                children: [
                  Expanded(
                      child: TextField(
                    controller: search,
                    textInputAction: TextInputAction.search,
                    maxLength: 100,
                    buildCounter: (_,
                            {required currentLength,
                            required isFocused,
                            maxLength}) =>
                        null,
                    decoration: InputDecoration(
                        labelText: context.tr('Название или артикул')),
                    onSubmitted: (_) => findProducts(),
                  )),
                  IconButton(
                      onPressed: findProducts,
                      tooltip: context.tr('Найти'),
                      icon: const Icon(Icons.search)),
                ],
              ),
            ],
          ),
        ),
        Expanded(
          child: FutureBuilder<Json>(
            future: feed ??= load(),
            builder: (context, snapshot) {
              if (snapshot.connectionState != ConnectionState.done) {
                return const Center(child: CircularProgressIndicator());
              }
              if (snapshot.hasError)
                return _LoadError(
                    snapshot.error!, () => setState(() => feed = load()));
              final items = jsonItems(snapshot.data!);
              if (items.isEmpty)
                return Center(child: Text(context.tr('Товары не найдены.')));
              return ListView.builder(
                padding: const EdgeInsets.all(12),
                itemCount: items.length,
                itemBuilder: (context, index) => productCard(items[index]),
              );
            },
          ),
        ),
        if (!buyer)
          SafeArea(
            top: false,
            minimum: const EdgeInsets.all(12),
            child: Wrap(
              spacing: 12,
              children: [
                OutlinedButton(
                  onPressed: history,
                  child: Text(context.tr('Заказы')),
                ),
                OutlinedButton(
                  onPressed: () => Navigator.of(context).push<void>(
                    MaterialPageRoute(
                        builder: (_) => InboxScreen(api: widget.api)),
                  ),
                  child: Text(context.tr('Уведомления')),
                ),
                if (sites.isEmpty)
                  OutlinedButton(
                    onPressed: () => Navigator.of(context).push<void>(
                      MaterialPageRoute(
                          builder: (_) =>
                              CustomerProfileScreen(api: widget.api)),
                    ),
                    child: Text(context.tr('Профиль')),
                  ),
                OutlinedButton(
                  onPressed: () => Navigator.of(context).push<void>(
                    MaterialPageRoute(
                        builder: (_) => PublicationsScreen(api: widget.api)),
                  ),
                  child: Text(context.tr('Новости и рецепты')),
                ),
                FilledButton(
                  onPressed: restoringCart || cart.isEmpty
                      ? null
                      : () => setState(() => tab = 2),
                  child: Text(context.tr('Корзина ({0})', [cart.length])),
                ),
              ],
            ),
          ),
      ],
    );
  }

  void findProducts() => setState(() {
        query = search.text.trim();
        feed = null;
      });
}

class CheckoutScreen extends StatefulWidget {
  final BarkadApi api;
  final String? site;
  final Map<String, int> cart;
  final Map<String, Json> products;
  final String initialContact;
  final String initialAddress;
  final Future<void> Function()? onAccepted;
  final int? cartVersion;

  const CheckoutScreen({
    super.key,
    required this.api,
    required this.site,
    required this.cart,
    required this.products,
    required this.initialContact,
    this.initialAddress = '',
    this.onAccepted,
    this.cartVersion,
  });

  @override
  State<CheckoutScreen> createState() => _CheckoutScreenState();
}

class _CheckoutScreenState extends State<CheckoutScreen> {
  late final address = TextEditingController(text: widget.initialAddress);
  final promo = TextEditingController();
  final bonus = TextEditingController();
  late final contact = TextEditingController(
    text: widget.initialContact.startsWith('+996')
        ? widget.initialContact
        : '+996',
  );
  Json? quote;
  Json? pending;
  Json? delivery;
  String paymentMethod = 'cash_on_delivery';
  String? key;
  String? error;
  bool busy = false;
  int? bonusBalance;

  @override
  void dispose() {
    address.dispose();
    contact.dispose();
    promo.dispose();
    bonus.dispose();
    super.dispose();
  }

  Future<void> perform(Future<void> Function() action) async {
    setState(() {
      busy = true;
      error = null;
    });
    try {
      await action();
    } catch (failure) {
      if (mounted) setState(() => error = context.retailError(failure));
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> calculate() => perform(() async {
        setState(() => quote = null);
        final bonusText = bonus.text.trim();
        final selectedBonus = bonusText.isEmpty ? 0 : somToMinor(bonusText);
        if (selectedBonus == null || selectedBonus > (bonusBalance ?? 0)) {
          throw ApiFailure(
              400, context.tr('Проверьте сумму списания и баланс бонусов.'));
        }
        final result = await widget.api.post('/cart/quote', {
          if (widget.cartVersion != null) 'cart_version': widget.cartVersion,
          if (widget.site != null) 'site_id': widget.site,
          if (promo.text.trim().isNotEmpty) 'promo_code': promo.text.trim(),
          if (delivery != null) 'delivery_window_id': delivery!['id'],
          if (delivery != null && address.text.trim().isNotEmpty)
            'address': address.text.trim(),
          if (selectedBonus > 0) 'bonus_minor': selectedBonus,
          'lines': [
            for (final entry in widget.cart.entries)
              {'sku': entry.key, 'quantity': entry.value},
          ],
        });
        if (mounted) setState(() => quote = result);
      });

  Future<void> showBonusBalance() => perform(() async {
        final data = await widget.api.get('/checkout/capabilities');
        if (!mounted) return;
        setState(() {
          bonusBalance = data['bonus_spend_enabled'] == true
              ? data['bonus_balance_minor'] as int? ?? 0
              : 0;
          if (bonusBalance == 0) {
            if (bonus.text.isNotEmpty) quote = null;
            bonus.clear();
          }
        });
      });

  Future<void> chooseAddress() async {
    final selected = await Navigator.of(context).push<String>(
      MaterialPageRoute(
          builder: (_) => AddressBook(api: widget.api, pick: true)),
    );
    if (mounted && selected != null) address.text = selected;
  }

  Future<void> chooseDelivery() async {
    final request = widget.api.get('/delivery/windows', query: {
      if (widget.site != null) 'site_id': widget.site!,
    });
    final result = await showDialog<Json>(
      context: context,
      builder: (context) => FutureBuilder<Json>(
        future: request,
        builder: (context, snapshot) => AlertDialog(
          title: Text(context.tr('Интервалы доставки')),
          scrollable: true,
          content: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              if (snapshot.connectionState != ConnectionState.done)
                const CircularProgressIndicator(),
              if (snapshot.hasError) Text(context.retailError(snapshot.error!)),
              if (snapshot.hasData && jsonItems(snapshot.data!).isEmpty)
                Text(context.tr('Нет опубликованных интервалов.')),
              if (snapshot.hasData)
                for (final entry in jsonItems(snapshot.data!))
                  ListTile(
                    title: Text(entry['name'] as String),
                    subtitle: Text(
                        '${localInterval(entry)} · ${formatSom(entry['fee_minor'] as int)}'),
                    enabled: (entry['remaining'] as int) > 0,
                    onTap: () => Navigator.pop(context, entry),
                  ),
            ],
          ),
          actions: [
            if (delivery != null)
              TextButton(
                  onPressed: () => Navigator.pop(context, <String, dynamic>{}),
                  child: Text(context.tr('Убрать выбранный интервал'))),
            TextButton(
                onPressed: () => Navigator.pop(context),
                child: Text(context.tr('Закрыть'))),
          ],
        ),
      ),
    );
    if (!mounted || result == null) return;
    setState(() {
      delivery = result.isEmpty ? null : result;
      quote = null;
    });
  }

  Future<void> choosePayment() async {
    final request = widget.api.get('/checkout/capabilities');
    final chosen = await showDialog<String>(
      context: context,
      builder: (context) => FutureBuilder<Json>(
        future: request,
        builder: (context, state) => SimpleDialog(
          title: Text(context.tr('Способ оплаты')),
          children: [
            SimpleDialogOption(
              onPressed: () => Navigator.pop(context, 'cash_on_delivery'),
              child: Text(context.tr('При получении')),
            ),
            if (state.hasData &&
                state.data!['gopay_test_mode'] == true &&
                (state.data!['payment_methods'] as List).contains('gopay'))
              SimpleDialogOption(
                onPressed: () => Navigator.pop(context, 'gopay'),
                child: Text(context.tr('GoPay · тестовая оплата')),
              ),
            if (state.connectionState != ConnectionState.done)
              const LinearProgressIndicator(),
            if (state.hasError)
              Padding(
                  padding: const EdgeInsets.all(16),
                  child: Text(context.retailError(state.error!))),
          ],
        ),
      ),
    );
    if (mounted && chosen != null) setState(() => paymentMethod = chosen);
  }

  Future<void> confirm() => perform(() async {
        if (pending == null) {
          key = newOperationKey();
          pending = {
            'quote': quote!['quote'],
            'address': address.text.trim(),
            'contact': contact.text,
            'payment_method': paymentMethod,
          };
        }
        final onAccepted = widget.onAccepted;
        final Json order;
        try {
          order = await widget.api.post('/orders', pending!, key: key);
        } on ApiFailure catch (problem) {
          if (problem.status >= 400 && problem.status < 500) {
            pending = null;
            quote = null;
          }
          rethrow;
        }
        await onAccepted?.call();
        if (!mounted) return;
        pending = null;
        await showDialog<void>(
          context: context,
          builder: (context) => AlertDialog(
            title: Text(context.tr('Заказ принят')),
            content: SelectableText(order['id'] as String),
            actions: [
              FilledButton(
                  onPressed: () => Navigator.pop(context),
                  child: Text(context.tr('Готово'))),
            ],
          ),
        );
        if (mounted) Navigator.pop(context, true);
      });

  @override
  Widget build(BuildContext context) {
    return PopScope(
      canPop: !busy && pending == null,
      child: Scaffold(
        appBar: AppBar(title: Text(context.tr('Корзина'))),
        body: ListView(
          padding: const EdgeInsets.all(16),
          children: [
            for (final item in widget.cart.entries)
              ListTile(
                title: Text(widget.products[item.key]!['name'] as String),
                trailing: Text('× ${item.value}'),
              ),
            if (widget.site == null)
              TextField(
                controller: promo,
                readOnly: pending != null || busy,
                decoration: InputDecoration(labelText: context.tr('Промокод')),
                onChanged: (_) => setState(() => quote = null),
              ),
            TextField(
                controller: contact,
                readOnly: pending != null,
                keyboardType: TextInputType.phone,
                decoration: InputDecoration(
                    labelText: context.tr('Телефон для доставки'))),
            TextField(
                controller: address,
                readOnly: pending != null,
                maxLength: 400,
                decoration:
                    InputDecoration(labelText: context.tr('Адрес доставки'))),
            if (widget.site == null)
              TextButton(
                onPressed: busy || pending != null ? null : chooseAddress,
                child: Text(context.tr('Выбрать сохранённый адрес')),
              ),
            Text(paymentMethod == 'gopay'
                ? context.tr('GoPay · тестовая оплата')
                : context.tr('Оплата при получении')),
            Wrap(
              children: [
                TextButton(
                  onPressed: busy || pending != null ? null : choosePayment,
                  child: Text(context.tr('Способ оплаты')),
                ),
                if (widget.site == null)
                  TextButton(
                    onPressed:
                        busy || pending != null ? null : showBonusBalance,
                    child: Text(context.tr('Использовать бонусы')),
                  ),
              ],
            ),
            if (bonusBalance == 0) Text(context.tr('Доступных бонусов нет.')),
            if ((bonusBalance ?? 0) > 0) ...[
              Text(context
                  .tr('Доступно бонусов: {0}', [formatSom(bonusBalance!)])),
              TextField(
                controller: bonus,
                readOnly: pending != null,
                keyboardType:
                    const TextInputType.numberWithOptions(decimal: true),
                decoration: InputDecoration(
                    labelText: context.tr('Списать бонусов, сом')),
                onChanged: (_) => setState(() => quote = null),
              ),
            ],
            OutlinedButton(
              onPressed: busy || pending != null ? null : chooseDelivery,
              child: Text(delivery == null
                  ? context.tr('Выбрать интервал')
                  : localInterval(delivery!)),
            ),
            const SizedBox(height: 12),
            OutlinedButton(
                onPressed: busy || pending != null ? null : calculate,
                child: Text(context.tr('Рассчитать'))),
            if ((quote?['discount_minor'] as int? ?? 0) > 0)
              Text(context.tr(
                  'Скидка {0}', [formatSom(quote!['discount_minor'] as int)])),
            if ((quote?['bonus_minor'] as int? ?? 0) > 0)
              Text(context.tr('Оплата бонусами {0}',
                  [formatSom(quote!['bonus_minor'] as int)])),
            if (quote?['delivery_window'] != null ||
                (quote?['delivery_fee_minor'] as int? ?? 0) > 0)
              Text(context.tr('Доставка {0}',
                  [formatSom(quote!['delivery_fee_minor'] as int)])),
            if (quote != null)
              Text(
                  context.tr('К оплате {0}',
                      [formatSom(quote!['total_minor'] as int)]),
                  style: Theme.of(context).textTheme.titleLarge),
            FilledButton(
                onPressed: busy || quote == null ? null : confirm,
                child: Text(pending == null
                    ? context.tr('Подтвердить заказ')
                    : context.tr('Проверить подтверждение'))),
            if (error != null) Semantics(liveRegion: true, child: Text(error!)),
          ],
        ),
      ),
    );
  }
}

String localInterval(Json row) {
  DateTime time(String field) => DateTime.parse(row[field] as String)
      .toUtc()
      .add(const Duration(hours: 6));
  String two(int value) => value.toString().padLeft(2, '0');
  String clock(DateTime value) => '${two(value.hour)}:${two(value.minute)}';
  final start = time('starts_at');
  final end = time('ends_at');
  final nextDay =
      end.day == start.day ? '' : '${two(end.day)}.${two(end.month)} ';
  return '${two(start.day)}.${two(start.month)} ${clock(start)} – $nextDay${clock(end)} (Бишкек)';
}

class OrderHistory extends StatefulWidget {
  final BarkadApi api;

  const OrderHistory({super.key, required this.api});

  @override
  State<OrderHistory> createState() => _OrderHistoryState();
}

class _OrderHistoryState extends State<OrderHistory> {
  late Future<Json> feed = widget.api.get('/orders', query: {'limit': '100'});

  Future<void> showDetails(Json row) async {
    final id = row['id'] as String;
    final details = widget.api.get('/orders/$id');
    final draft = await Navigator.of(context).push<Json>(MaterialPageRoute(
      builder: (context) => Scaffold(
        appBar: AppBar(title: Text(context.tr('Карточка заказа'))),
        body: FutureBuilder<Json>(
          future: details,
          builder: (context, snapshot) {
            if (snapshot.connectionState != ConnectionState.done) {
              return const Center(child: CircularProgressIndicator());
            }
            if (snapshot.hasError)
              return Center(child: Text(context.retailError(snapshot.error!)));
            final order = snapshot.data!;
            return ListView(
              padding: const EdgeInsets.all(16),
              children: [
                SelectableText(id),
                Text(order['address'] as String),
                Text(context.tr(
                    'Сумма: {0}', [formatSom(order['total_minor'] as int)])),
                for (final line in (order['lines'] as List).cast<Json>())
                  ListTile(
                      title: Text(line['name'] as String),
                      trailing: Text('× ${line['quantity']}')),
                OutlinedButton(
                  onPressed: () => showRepeat(context, id),
                  child: Text(context.tr('Повторить заказ')),
                ),
                OrderSupport(api: widget.api, orderId: id, order: order),
                if (order['payment_method'] == 'gopay')
                  GoPayPanel(
                      api: widget.api,
                      orderId: id,
                      acknowledged: order['exchange_status'] == 'acknowledged'),
              ],
            );
          },
        ),
      ),
    ));
    if (mounted && draft != null) Navigator.of(context).pop(draft);
  }

  Future<void> showRepeat(BuildContext screen, String id) async {
    const labels = {
      'price_changed': 'изменилась цена',
      'product_unavailable': 'товар снят с продажи',
      'price_unavailable': 'нет согласованной цены',
      'multiple_changed': 'изменилась кратность',
      'insufficient_stock': 'доступно меньше товара',
    };
    final request = widget.api.get('/orders/$id/repeat');
    final draft = await showDialog<Json>(
      context: screen,
      builder: (context) => FutureBuilder<Json>(
        future: request,
        builder: (context, snapshot) {
          final draft = snapshot.data;
          final items = draft == null ? <Json>[] : jsonItems(draft);
          return AlertDialog(
            title: Text(context.tr('Позиции повторного заказа')),
            scrollable: true,
            content: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                if (snapshot.connectionState != ConnectionState.done)
                  const CircularProgressIndicator(),
                if (snapshot.hasError)
                  Text(context.retailError(snapshot.error!)),
                for (final row in items) ...[
                  Text('${row['name']} × ${row['quantity']}'),
                  if (row['unit_price_minor'] case final int price)
                    Text(formatSom(price)),
                  for (final change in (row['changes'] as List))
                    Text(context.tr(labels[change] ?? 'Статус обновляется')),
                ],
              ],
            ),
            actions: [
              TextButton(
                  onPressed: () => Navigator.pop(context),
                  child: Text(context.tr('Назад'))),
              FilledButton(
                onPressed: items.any(canRepeat)
                    ? () => Navigator.pop(context, draft)
                    : null,
                child: Text(context.tr('Заменить корзину')),
              ),
            ],
          );
        },
      ),
    );
    if (screen.mounted && draft != null) Navigator.pop(screen, draft);
  }

  @override
  Widget build(BuildContext context) {
    const labels = {
      'accepted': 'Принят',
      'confirmed': 'Подтверждён',
      'in_progress': 'В работе',
      'fulfilled': 'Выполнен',
      'exception': 'Исключение',
      'cancelled': 'Отменён',
    };
    return Scaffold(
      appBar: AppBar(title: Text(context.tr('Заказы'))),
      body: FutureBuilder<Json>(
        future: feed,
        builder: (context, snapshot) {
          if (snapshot.connectionState != ConnectionState.done) {
            return const Center(child: CircularProgressIndicator());
          }
          if (snapshot.hasError)
            return _LoadError(
                snapshot.error!,
                () => setState(() =>
                    feed = widget.api.get('/orders', query: {'limit': '100'})));
          final items = jsonItems(snapshot.data!);
          if (items.isEmpty)
            return Center(child: Text(context.tr('Заказов пока нет.')));
          return ListView(
            children: [
              for (final row in items)
                ListTile(
                  title: Text(context
                      .tr(labels[row['status']] ?? 'Статус обновляется')),
                  subtitle: Text(row['id'] as String),
                  trailing: Text(formatSom(row['total_minor'] as int)),
                  onTap: () => showDetails(row),
                ),
            ],
          );
        },
      ),
    );
  }
}

bool canRepeat(Json row) {
  final quantity = row['quantity'] as int;
  return row['unit_price_minor'] != null &&
      quantity <= (row['available'] as int) &&
      quantity % (row['multiple'] as int) == 0;
}

class _LoadError extends StatelessWidget {
  final Object error;
  final VoidCallback retry;

  const _LoadError(this.error, this.retry);

  @override
  Widget build(BuildContext context) => Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(context.retailError(error)),
            TextButton(onPressed: retry, child: Text(context.tr('Повторить'))),
          ],
        ),
      );
}
