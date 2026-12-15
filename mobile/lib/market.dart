import 'dart:async';
import 'dart:math' show min;

import 'package:flutter/foundation.dart' show mapEquals;

// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'address_book.dart';
import 'api.dart';
import 'brand_theme.dart';
import 'retail_strings.dart';
import 'buyer_home.dart';
import 'cart_storage.dart';
import 'customer.dart';
import 'inbox.dart';
import 'order_details.dart';
import 'partner_claims.dart';
import 'partner_finance.dart';
import 'partner_offers.dart';
import 'document_pdf_screen.dart';
import 'partner_overview.dart';
import 'partner_terms.dart';
import 'product_details.dart';
import 'rewards.dart';

class Market extends StatefulWidget {
  final BarkadApi api;
  final Json profile;
  final Future<void> Function()? buyerLogout;
  final Future<bool> Function()? enablePush;
  final ValueChanged<String>? onLanguageChanged;
  final Listenable? cartRequests;

  const Market(
      {super.key,
      required this.api,
      required this.profile,
      this.buyerLogout,
      this.enablePush,
      this.onLanguageChanged,
      this.cartRequests});

  @override
  State<Market> createState() => _MarketState();
}

class _MarketState extends State<Market> with WidgetsBindingObserver {
  final search = TextEditingController();
  final cart = <String, int>{};
  final products = <String, Json>{};
  late final List<Json> sites = (widget.profile['sites'] as List).cast<Json>();
  late String? site = sites.isEmpty ? null : sites.first['id'] as String;
  List<Json> get financeSites =>
      (widget.profile['finance_sites'] as List? ?? const []).cast<Json>();
  Future<Json>? feed;
  Future<Json>? homeFeed;
  Future<Json>? homeCatalog;
  late String homeLanguage = widget.profile['language'] as String? ?? 'ru';
  String? query;
  String? category;
  String? categoryLabel;
  String catalogSection = '';
  String catalogSort = '';
  bool catalogInStock = false;
  int catalogOffset = 0;
  String deliveryAddress = '';
  int tab = 0;
  int restoreVersion = 0;
  bool restoringCart = false;
  bool loadingPriceList = false;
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
    widget.cartRequests?.addListener(showCart);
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
        products[sku] = {
          'sku': sku,
          'name': line['name'],
          'multiple': 1,
          'unit_price_minor': line['unit_price_minor'],
        };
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
      if (change['action'] != 'adjust' && change['action'] != 'add_product') {
        rethrow;
      }
      applyShared(await widget.api
          .post('/cart', {...change, 'version': sharedVersion}));
    }
  }

  Future<void> restoreCart() async {
    final key = cartKey;
    final version = ++restoreVersion;
    if (key == null) return;
    setState(() => restoringCart = true);
    final outlet = site;
    final lines = await CartStorage.read(key);
    if (!mounted || version != restoreVersion) return;
    final current = partner && outlet != null && lines.isNotEmpty
        ? await wholesalePrices(outlet, lines.map((line) => line.sku).toList())
        : null;
    if (!mounted || version != restoreVersion) return;
    setState(() {
      for (final line in lines) {
        cart[line.sku] = line.quantity;
        products[line.sku] = current?[line.sku] ??
            {
              'sku': line.sku,
              'name': line.name,
              'multiple': line.multiple,
              if (current != null) 'unlisted': true,
            };
      }
      restoringCart = false;
    });
  }

  Future<Map<String, Json>?> wholesalePrices(
      String outlet, List<String> skus) async {
    try {
      final result = await widget.api.get('/catalog/products', query: {
        'site_id': outlet,
        'sku': skus,
        'limit': '${CartStorage.maxLines}',
      });
      return {
        for (final item in jsonItems(result)) item['sku'] as String: item
      };
    } catch (_) {
      // Preserve saved quantities and let checkout obtain a fresh quote.
      return null;
    }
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
      category = null;
      categoryLabel = null;
      cart.clear();
      products.clear();
      feed = null;
      catalogOffset = 0;
    });
    restoreCart();
  }

  bool get buyer => widget.buyerLogout != null;
  bool get partner => widget.profile['role'] == 'partner';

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
      homeCatalog = null;
      feed = null;
      category = null;
      categoryLabel = null;
      catalogOffset = 0;
    });
    if (shared) refreshShared();
  }

  void openCatalog(String? selectedCategory, {String? label}) {
    setState(() {
      tab = 1;
      category = selectedCategory;
      categoryLabel = label;
      query = null;
      search.clear();
      feed = null;
      catalogOffset = 0;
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

  void openPublications() => openPage(PublicationsScreen(
        api: widget.api,
        openProduct: buyer
            ? (id, sku, language) => openProduct(id, sku, language: language)
            : null,
      ));

  void openProduct(String id, String sku, {String? language, String? siteId}) =>
      openPage(ProductDetailsScreen(
        api: widget.api,
        productId: id,
        language: language ?? homeLanguage,
        siteId: siteId,
        cartQuantity: () => cart[sku] ?? 0,
        add: (product, amount) async {
          if (siteId != null && siteId != site) return false;
          return change(product, amount, checkAvailability: true);
        },
        openRelated: (product) => openProduct(
            product['id'] as String, product['sku'] as String,
            language: language, siteId: siteId),
        openCart: () {
          final market = ModalRoute.of(context);
          Navigator.of(context).popUntil((route) => route == market);
          setState(() => tab = 2);
        },
      ));

  CatalogProductCard productCard(Json row,
      {bool compact = false, bool checkCurrentPrice = false}) {
    final productSite = partner ? site : null;
    return CatalogProductCard(
      api: widget.api,
      product: row,
      quantity: cart[row['sku']] ?? 0,
      change: (amount) async {
        final checkPrice = checkCurrentPrice && amount > 0;
        final added = await change(row, amount,
            checkAvailability: checkPrice,
            expectedPrice: checkPrice ? row['unit_price_minor'] as int : null);
        if (checkPrice && !added && mounted) await refreshHome();
      },
      updatingCart: updatingCart,
      wholesale: partner,
      onFavorite: sites.isEmpty ? () => saveFavorite(row) : null,
      onOpen: (buyer || productSite != null) && row['id'] is String
          ? () => openProduct(row['id'] as String, row['sku'] as String,
              siteId: productSite)
          : null,
      compact: compact,
    );
  }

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

  int get catalogPageSize => buyer ? 30 : 100;

  Future<Json> load() => widget.api.get('/catalog/products', query: {
        if (buyer) 'language': homeLanguage,
        if (buyer) 'channel': 'mobile',
        if (site != null) 'site_id': site!,
        if (query != null) 'q': query!,
        if (category != null) 'category': category!,
        if (buyer && catalogSection.isNotEmpty) 'section': catalogSection,
        if ((buyer || partner) && catalogSort.isNotEmpty) 'sort': catalogSort,
        if ((buyer || partner) && catalogInStock) 'in_stock': '1',
        if (catalogOffset > 0) 'offset': '$catalogOffset',
        'limit': '$catalogPageSize',
      });

  Future<bool> change(Json product, int delta,
      {bool checkAvailability = false, int? expectedPrice}) async {
    if (updatingCart) return false;
    final sku = product['sku'] as String;
    if (shared) {
      return runShared(
          () => sendShared({
                'action': checkAvailability ? 'add_product' : 'adjust',
                'sku': sku,
                'delta': delta,
                if (expectedPrice != null)
                  'expected_unit_price_minor': expectedPrice,
              }),
          notify: true);
    }
    final quantity = (cart[sku] ?? 0) + delta;
    if (delta > 0 &&
        (quantity > (product['available'] as int) ||
            quantity > CartStorage.maxQuantity ||
            (!cart.containsKey(sku) && cart.length >= CartStorage.maxLines)))
      return false;
    setState(() {
      if (quantity > 0) {
        products[sku] = product;
        cart[sku] = quantity;
      } else {
        products.remove(sku);
        cart.remove(sku);
      }
    });
    await saveCart();
    return true;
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
      MaterialPageRoute(
        builder: (_) => OrderHistory(api: widget.api, siteId: site),
      ),
    );
    await applyRepeat(draft);
  }

  Future<void> openClaims(String siteId) async {
    final draft = await Navigator.of(context).push<Json>(MaterialPageRoute(
      builder: (_) => PartnerClaimsScreen(api: widget.api, siteId: siteId),
    ));
    await applyRepeat(draft);
  }

  void showCart() {
    setState(() => tab = 2);
    if (shared) refreshShared(notify: true);
  }

  Future<void> inbox() async {
    final draft = await Navigator.of(context).push<Json>(
      MaterialPageRoute(
        builder: (inboxContext) => InboxScreen(
          api: widget.api,
          enablePush: widget.enablePush,
          openCart: () {
            Navigator.of(inboxContext).pop();
            showCart();
          },
        ),
      ),
    );
    await applyRepeat(draft);
  }

  Future<void> applyRepeat(Json? draft) async {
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
      if (buyer || partner) tab = 2;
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
    widget.cartRequests?.removeListener(showCart);
    cartPoll?.cancel();
    if (shared) WidgetsBinding.instance.removeObserver(this);
    search.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    if (partner) return partnerWorkspace();
    if (!buyer) return tab == 2 ? cartPane() : catalogPane();
    return Scaffold(
      appBar: AppBar(
        title: const BarkadLogo(width: 104),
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
            catalog: () => homeCatalog ??= widget.api.get('/catalog/products',
                query: {'limit': '3', 'language': homeLanguage}),
            refresh: refreshHome,
            pickAddress: pickHomeAddress,
            openCatalog: openCatalog,
            openRewards: openRewards,
            openOrders: history,
            openPublications: openPublications,
            productCard: (row) => productCard(row, compact: true),
            checkedProductCard: (row) =>
                productCard(row, compact: true, checkCurrentPrice: true),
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

  Widget partnerWorkspace() => Scaffold(
        body: switch (tab) {
          1 => catalogPane(),
          2 => cartPane(),
          3 => OrderHistory(
              key: ValueKey(site),
              api: widget.api,
              siteId: site,
              onRepeat: applyRepeat,
              siteSelector: sitePicker(),
            ),
          4 => PartnerFinance(
              key: ValueKey(site),
              api: widget.api,
              sites: financeSites,
              initialSite: site,
            ),
          _ => partnerHome(),
        },
        bottomNavigationBar: NavigationBar(
          selectedIndex: tab,
          onDestinationSelected: (index) => setState(() => tab = index),
          destinations: [
            const NavigationDestination(
                icon: Icon(Icons.home_outlined), label: 'Главная'),
            const NavigationDestination(
                icon: Icon(Icons.grid_view_outlined), label: 'Каталог'),
            NavigationDestination(
                icon: const Icon(Icons.shopping_basket_outlined),
                label: 'Корзина (${cart.length})'),
            const NavigationDestination(
                icon: Icon(Icons.receipt_long_outlined), label: 'Заказы'),
            if (financeSites.isNotEmpty)
              const NavigationDestination(
                  icon: Icon(Icons.description_outlined), label: 'Документы'),
          ],
        ),
      );

  Widget partnerHome() {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final siteId = site;
    final shortcuts = partnerShortcuts(siteId);
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Card(
          color: colors.primary,
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Row(
              children: [
                Icon(Icons.storefront_outlined, color: colors.onPrimary),
                const SizedBox(width: 12),
                Expanded(
                  child: Semantics(
                    header: true,
                    child: Text('Кабинет партнёра',
                        style: theme.textTheme.titleLarge
                            ?.copyWith(color: colors.onPrimary)),
                  ),
                ),
              ],
            ),
          ),
        ),
        const SizedBox(height: 12),
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 4),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text('Торговая точка', style: theme.textTheme.titleSmall),
              sitePicker(),
            ],
          ),
        ),
        const SizedBox(height: 12),
        if (siteId == null)
          shortcuts
        else
          PartnerOverview(
            key: ValueKey(siteId),
            api: widget.api,
            siteId: siteId,
            shortcuts: shortcuts,
            openOrder: (id) async {
              final draft = await Navigator.of(context).push<Json>(
                MaterialPageRoute(
                    builder: (_) =>
                        OrderDetailsScreen(api: widget.api, id: id)),
              );
              await applyRepeat(draft);
            },
            openOrders: () => setState(() => tab = 3),
          ),
      ],
    );
  }

  Widget partnerShortcuts(String? siteId) {
    final actions = <(IconData, String, VoidCallback)>[
      (
        Icons.grid_view_outlined,
        'Открыть оптовый каталог',
        () => setState(() => tab = 1)
      ),
      if (siteId != null) ...[
        (
          Icons.local_offer_outlined,
          'Акции для партнёров',
          () => openPage(PartnerOffersScreen(
              api: widget.api, openCatalog: () => openCatalog(null)))
        ),
        (
          Icons.assignment_outlined,
          context.tr('Претензии'),
          () => openClaims(siteId)
        ),
        (
          Icons.article_outlined,
          'Условия сотрудничества',
          () => openPage(PartnerTermsScreen(api: widget.api, siteId: siteId))
        ),
      ],
      (Icons.notifications_outlined, 'Уведомления', inbox),
      (Icons.menu_book_outlined, 'Новости и рецепты', openPublications),
    ];
    const gap = 8.0;
    return LayoutBuilder(builder: (context, constraints) {
      final columns = constraints.maxWidth >= 520
          ? 3
          : constraints.maxWidth >= 250
              ? 2
              : 1;
      final width = (constraints.maxWidth - gap * (columns - 1)) / columns;
      const style = ButtonStyle(
        padding: WidgetStatePropertyAll(
            EdgeInsets.symmetric(vertical: 8, horizontal: 4)),
        minimumSize: WidgetStatePropertyAll(Size(0, 76)),
      );
      return Wrap(
        spacing: gap,
        runSpacing: gap,
        children: actions.indexed.map((entry) {
          final (index, (icon, label, open)) = entry;
          final content = Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(icon, size: 20),
              const SizedBox(height: 4),
              Text(label, textAlign: TextAlign.center),
            ],
          );
          return SizedBox(
            width: width,
            child: index == 0
                ? FilledButton(onPressed: open, style: style, child: content)
                : OutlinedButton(onPressed: open, style: style, child: content),
          );
        }).toList(),
      );
    });
  }

  Widget sitePicker() => DropdownButton<String>(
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
      );

  int wholesaleOrderableQuantity(Json product, int quantity) {
    if (product['unlisted'] == true) return 0;
    final stock = product['available'] as int?;
    if (stock == null) return quantity;
    final step = product['multiple'] as int;
    if (quantity < step && stock >= step && step <= CartStorage.maxQuantity) {
      return step;
    }
    final capacity = min(stock, quantity);
    return capacity - capacity % step;
  }

  Widget wholesaleCartIssue(Json product, int quantity) {
    final orderable = wholesaleOrderableQuantity(product, quantity);
    final unlisted = product['unlisted'] == true;
    return ListTile(
      title: Text(product['name'] as String),
      subtitle: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (unlisted)
            const Text('Товар недоступен для этой точки.')
          else ...[
            Text(
                "${formatSom(product['unit_price_minor'] as int)} / ${product['unit']}"),
            Text(
                "Количество: $quantity · кратность заказа: ${product['multiple']}"),
            Text("Доступно: ${product['available']} ${product['unit']}"),
            if (orderable > 0)
              TextButton(
                onPressed: updatingCart
                    ? null
                    : () => change(product, orderable - quantity),
                child: Text('Изменить количество на $orderable'),
              ),
          ],
        ],
      ),
      trailing: IconButton(
        tooltip: context.tr('Убрать товар'),
        onPressed: updatingCart ? null : () => change(product, -quantity),
        icon: const Icon(Icons.delete_outline),
      ),
    );
  }

  int? cartSubtotal() {
    var subtotal = 0;
    for (final entry in cart.entries) {
      final price = products[entry.key]!['unit_price_minor'] as int?;
      if (price == null) return null;
      subtotal += price * entry.value;
    }
    return subtotal;
  }

  Widget cartPane() {
    final theme = Theme.of(context);
    final invalidWholesale = partner &&
        cart.entries.any((entry) =>
            wholesaleOrderableQuantity(products[entry.key]!, entry.value) !=
            entry.value);
    final subtotal =
        (partner || shared) && !invalidWholesale ? cartSubtotal() : null;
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
        Text(
            partner
                ? 'Ваш оптовый заказ'
                : context.tr('Корзина ({0})', [cart.length]),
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
            if (partner &&
                wholesaleOrderableQuantity(products[entry.key]!, entry.value) !=
                    entry.value)
              wholesaleCartIssue(products[entry.key]!, entry.value)
            else if (!shared && products[entry.key]!['unit_price_minor'] is int)
              productCard(products[entry.key]!, compact: true)
            else
              ListTile(
                title: Text(products[entry.key]!['name'] as String),
                subtitle: switch (products[entry.key]!['unit_price_minor']) {
                  final int price => Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(context.tr('Количество: {0}', [entry.value])),
                        Text(context
                            .tr('Цена за единицу: {0}', [formatSom(price)])),
                        Text(context.tr('Сумма позиции: {0}',
                            [formatSom(price * entry.value)])),
                      ],
                    ),
                  _ => Text(context
                      .tr('Количество: {0} · цена при расчёте', [entry.value])),
                },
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
          if (partner || shared) ...[
            const Divider(),
            if (invalidWholesale)
              const Padding(
                padding: EdgeInsets.symmetric(vertical: 8),
                child: Text(
                    'Исправьте количество или уберите недоступные товары.'),
              )
            else
              ListTile(
                contentPadding: EdgeInsets.zero,
                title: Text(shared
                    ? context.tr('Предварительная сумма товаров')
                    : 'Сумма товаров'),
                subtitle: subtotal == null
                    ? Text(shared
                        ? context.tr('Сумма уточнится при расчёте заказа.')
                        : 'Сумма уточнится при расчёте заказа.')
                    : null,
                trailing: subtotal == null
                    ? null
                    : Text(formatSom(subtotal),
                        style: theme.textTheme.titleMedium),
              ),
          ],
          FilledButton(
              onPressed: updatingCart || invalidWholesale ? null : checkout,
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
              onTap: inbox),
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
              onTap: openPublications),
        ],
      );

  Future<void> openPriceList() async {
    final selectedSite = site;
    if (selectedSite == null || loadingPriceList) return;
    setState(() => loadingPriceList = true);
    try {
      final bytes = await widget.api.partnerPriceListBytes(selectedSite);
      if (!mounted || site != selectedSite || tab != 1) return;
      openPage(DocumentPdfScreen(title: 'Оптовый прайс', bytes: bytes));
    } catch (_) {
      if (!mounted || site != selectedSite || tab != 1) return;
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Не удалось загрузить прайс.')),
      );
    } finally {
      if (mounted) setState(() => loadingPriceList = false);
    }
  }

  Widget catalogPane() {
    final results = feed ??= load();
    return Column(
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 6, 16, 6),
          child: Column(
            children: [
              if (!partner && category != null)
                Align(
                    alignment: Alignment.centerLeft,
                    child: InputChip(
                        label: Text(categoryLabel ?? category!),
                        onDeleted: () => openCatalog(null))),
              if (partner)
                Row(children: [
                  Expanded(
                    child: Semantics(
                      header: true,
                      child: Text('Оптовый каталог',
                          style: Theme.of(context).textTheme.titleLarge),
                    ),
                  ),
                  if (site != null)
                    IconButton(
                      tooltip: 'Прайс PDF',
                      onPressed: loadingPriceList ? null : openPriceList,
                      icon: loadingPriceList
                          ? const SizedBox.square(
                              dimension: 20,
                              child: CircularProgressIndicator(strokeWidth: 2),
                            )
                          : const Icon(Icons.picture_as_pdf_outlined),
                    ),
                ]),
              if (sites.isNotEmpty) sitePicker(),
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
              if (buyer) catalogFilters(),
              if (partner) wholesaleCatalogFilters(results),
            ],
          ),
        ),
        Expanded(
          child: FutureBuilder<Json>(
            future: results,
            builder: (context, snapshot) {
              if (snapshot.connectionState != ConnectionState.done) {
                return const Center(child: CircularProgressIndicator());
              }
              if (snapshot.hasError)
                return _LoadError(
                    snapshot.error!, () => setState(() => feed = load()));
              final data = snapshot.data!;
              final items = jsonItems(data);
              final next = data['next_offset'] as int?;
              final productsList = items.isEmpty
                  ? Center(child: Text(context.tr('Товары не найдены.')))
                  : ListView.builder(
                      key: PageStorageKey((
                        'catalog',
                        site,
                        category,
                        query,
                        catalogSection,
                        catalogSort,
                        catalogInStock,
                        catalogOffset
                      )),
                      padding: const EdgeInsets.all(12),
                      itemCount: items.length,
                      itemBuilder: (context, index) =>
                          productCard(items[index]),
                    );
              if (!(buyer || partner) ||
                  catalogOffset == 0 && (next == null || next > 50000)) {
                return productsList;
              }
              return Column(children: [
                Expanded(child: productsList),
                Wrap(
                  children: [
                    if (catalogOffset > 0)
                      TextButton(
                        onPressed: () =>
                            changeCatalogPage(catalogOffset - catalogPageSize),
                        child: Text(context.tr('Предыдущие товары')),
                      ),
                    if (next != null && next <= 50000)
                      TextButton(
                        onPressed: () => changeCatalogPage(next),
                        child: Text(context.tr('Следующие товары')),
                      ),
                  ],
                ),
              ]);
            },
          ),
        ),
        if (!buyer && !partner)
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
                  onPressed: inbox,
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
                  onPressed: openPublications,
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

  static const catalogPriceSorts = {
    '': 'По умолчанию',
    'price_asc': 'Сначала дешевле',
    'price_desc': 'Сначала дороже',
  };

  Widget catalogAvailabilityFilter() => FilterChip(
        label: Text(context.tr('В наличии')),
        selected: catalogInStock,
        onSelected: (value) => updateCatalog(() => catalogInStock = value),
      );

  Widget wholesaleCatalogFilters(Future<Json> results) => Align(
        alignment: Alignment.centerLeft,
        child: Wrap(
          crossAxisAlignment: WrapCrossAlignment.center,
          spacing: 8,
          children: [
            wholesaleCategoryPicker(results),
            catalogAvailabilityFilter(),
            PopupMenuButton<String>(
              tooltip: context.tr('Сортировка'),
              initialValue: catalogSort,
              onSelected: (value) => updateCatalog(() => catalogSort = value),
              itemBuilder: (context) => [
                for (final sort in catalogPriceSorts.entries)
                  PopupMenuItem(
                      value: sort.key, child: Text(context.tr(sort.value))),
              ],
              child: Padding(
                padding:
                    const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
                child: Row(mainAxisSize: MainAxisSize.min, children: [
                  const Icon(Icons.sort, size: 18),
                  const SizedBox(width: 6),
                  Text(context.tr(catalogPriceSorts[catalogSort]!)),
                ]),
              ),
            ),
          ],
        ),
      );

  Widget wholesaleCategoryPicker(Future<Json> results) => FutureBuilder<Json>(
        key: ValueKey(site),
        future: results,
        builder: (context, snapshot) {
          final categories =
              (snapshot.data?['categories'] as List?)?.cast<String>() ?? [];
          if (categories.isEmpty && category == null) {
            return const SizedBox.shrink();
          }
          return PopupMenuButton<String>(
            tooltip: 'Категория товара',
            initialValue: category ?? '',
            onSelected: (value) => updateCatalog(() {
              category = value.isEmpty ? null : value;
            }),
            itemBuilder: (context) => [
              const PopupMenuItem(value: '', child: Text('Все категории')),
              for (final name in categories)
                PopupMenuItem(value: name, child: Text(name)),
            ],
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 12),
              child: Row(mainAxisSize: MainAxisSize.min, children: [
                const Icon(Icons.category_outlined, size: 18),
                const SizedBox(width: 6),
                Flexible(child: Text(category ?? 'Все категории')),
              ]),
            ),
          );
        },
      );

  Widget catalogFilters() => Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(
            spacing: 6,
            children: [
              for (final section in const {
                '': 'Все товары',
                'new': 'Новинки',
                'offers': 'Акции'
              }.entries)
                ChoiceChip(
                  label: Text(context.tr(section.value)),
                  selected: catalogSection == section.key,
                  onSelected: (_) =>
                      updateCatalog(() => catalogSection = section.key),
                ),
              catalogAvailabilityFilter(),
            ],
          ),
          Row(
            children: [
              Text(context.tr('Сортировка')),
              const SizedBox(width: 12),
              Expanded(
                child: DropdownButton<String>(
                  isExpanded: true,
                  value: catalogSort,
                  onChanged: (value) =>
                      updateCatalog(() => catalogSort = value ?? ''),
                  items: [
                    for (final sort in const {
                      ...catalogPriceSorts,
                      'popular': 'По популярности'
                    }.entries)
                      DropdownMenuItem(
                          value: sort.key, child: Text(context.tr(sort.value))),
                  ],
                ),
              ),
            ],
          ),
        ],
      );

  void changeCatalogPage(int offset) => setState(() {
        catalogOffset = offset;
        feed = null;
      });

  void updateCatalog(VoidCallback update) => setState(() {
        update();
        catalogOffset = 0;
        feed = null;
      });

  void findProducts() => updateCatalog(() {
        query = search.text.trim();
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
    if (!mounted || selected == null || selected == address.text) return;
    address.text = selected;
    if (delivery != null) setState(() => quote = null);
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
                readOnly: pending != null || busy,
                keyboardType: TextInputType.phone,
                decoration: InputDecoration(
                    labelText: context.tr('Телефон для доставки'))),
            TextField(
                controller: address,
                readOnly: pending != null || busy,
                maxLength: 400,
                decoration:
                    InputDecoration(labelText: context.tr('Адрес доставки')),
                onChanged: (_) {
                  if (delivery != null) setState(() => quote = null);
                }),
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
                readOnly: pending != null || busy,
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
            if (quote case final current?) _CheckoutSummary(quote: current),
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

class _CheckoutSummary extends StatelessWidget {
  final Json quote;

  const _CheckoutSummary({required this.quote});

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final subtotal = quote['subtotal_minor'] as int?;
    final discount = quote['discount_minor'] as int? ?? 0;
    final bonus = quote['bonus_minor'] as int? ?? 0;
    final delivery = quote['delivery_fee_minor'] as int? ?? 0;
    final total = formatSom(quote['total_minor'] as int);
    return Card(
      margin: const EdgeInsets.symmetric(vertical: 8),
      color: theme.colorScheme.primaryContainer,
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Semantics(
              header: true,
              child: Text(context.tr('Ваш заказ'),
                  style: theme.textTheme.titleMedium),
            ),
            if (subtotal != null)
              Text(context.tr('Товары {0}', [formatSom(subtotal)])),
            if (discount > 0)
              Text(context.tr('Скидка {0}', [formatSom(discount)])),
            if (bonus > 0)
              Text(context.tr('Оплата бонусами {0}', [formatSom(bonus)])),
            if (quote['delivery_window'] != null || delivery > 0)
              Text(context.tr('Доставка {0}', [formatSom(delivery)])),
            const Divider(),
            Semantics(
              liveRegion: true,
              child: Text(context.tr('К оплате {0}', [total]),
                  style: theme.textTheme.titleLarge),
            ),
          ],
        ),
      ),
    );
  }
}

class OrderHistory extends StatefulWidget {
  final BarkadApi api;

  final String? siteId;

  final Future<void> Function(Json?)? onRepeat;
  final Widget? siteSelector;

  const OrderHistory({
    super.key,
    required this.api,
    this.siteId,
    this.onRepeat,
    this.siteSelector,
  });

  @override
  State<OrderHistory> createState() => _OrderHistoryState();
}

class _OrderHistoryState extends State<OrderHistory> {
  static const partnerPageSize = 25;
  final search = TextEditingController();
  String status = '';
  String query = '';
  DateTimeRange? period;
  int offset = 0;
  late Future<Json> feed = fetch();

  Future<Json> fetch() => widget.api.get('/orders', query: {
        'limit': widget.siteId == null ? '100' : '$partnerPageSize',
        if (widget.siteId case final String siteId) ...{
          'site_id': siteId,
          'offset': '$offset',
          if (status.isNotEmpty) 'status': status,
          if (query.isNotEmpty) 'q': query,
          if (period case final range?) ...{
            'start': dateParam(range.start),
            'end': dateParam(range.end),
          },
        },
      });

  void loadPage(int start) => setState(() {
        offset = start;
        feed = fetch();
      });

  void submitSearch() {
    query = search.text.trim();
    loadPage(0);
  }

  static String dateParam(DateTime date) =>
      date.toIso8601String().split('T').first;

  Future<void> choosePeriod() async {
    final selected = await showDateRangePicker(
      context: context,
      firstDate: DateTime(2000),
      lastDate: DateTime(2100, 12, 31),
      initialDateRange: period,
      helpText: 'Период заказов',
      saveText: 'Применить',
      confirmText: 'Применить',
    );
    if (!mounted || selected == null) return;
    final start = selected.start;
    final end = selected.end;
    final days = DateTime.utc(end.year, end.month, end.day)
        .difference(DateTime.utc(start.year, start.month, start.day))
        .inDays;
    if (days > 365) {
      ScaffoldMessenger.of(context).showSnackBar(const SnackBar(
        content: Text('Между датами может быть не больше 365 дней.'),
      ));
      return;
    }
    period = selected;
    submitSearch();
  }

  @override
  void dispose() {
    search.dispose();
    super.dispose();
  }

  Future<void> showDetails(Json row) async {
    final draft = await Navigator.of(context).push<Json>(MaterialPageRoute(
      builder: (_) =>
          OrderDetailsScreen(api: widget.api, id: row['id'] as String),
    ));
    if (!mounted || draft == null) return;
    if (widget.onRepeat case final repeat?) {
      await repeat(draft);
    } else {
      Navigator.of(context).pop(draft);
    }
  }

  @override
  Widget build(BuildContext context) {
    final range = period;
    final dates = MaterialLocalizations.of(context);
    return Scaffold(
      appBar: widget.onRepeat == null
          ? AppBar(title: Text(context.tr('Заказы')))
          : null,
      body: Column(children: [
        if (widget.siteId != null)
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 4, 16, 0),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (widget.siteSelector case final selector?) selector,
                TextField(
                  controller: search,
                  maxLength: 100,
                  textInputAction: TextInputAction.search,
                  decoration: InputDecoration(
                    labelText: 'ID заказа, название или артикул товара',
                    counterText: '',
                    suffixIcon: IconButton(
                      tooltip: 'Найти',
                      icon: const Icon(Icons.search),
                      onPressed: submitSearch,
                    ),
                  ),
                  onSubmitted: (_) => submitSearch(),
                ),
                DropdownButton<String>(
                  value: status,
                  isExpanded: true,
                  items: [
                    const DropdownMenuItem(
                        value: '', child: Text('Все статусы')),
                    for (final entry in orderStatusLabels.entries)
                      DropdownMenuItem(
                          value: entry.key, child: Text(entry.value)),
                  ],
                  onChanged: (value) {
                    status = value ?? '';
                    submitSearch();
                  },
                ),
                Wrap(
                  crossAxisAlignment: WrapCrossAlignment.center,
                  children: [
                    OutlinedButton.icon(
                      onPressed: choosePeriod,
                      icon: const Icon(Icons.date_range_outlined),
                      label: Text(range == null
                          ? 'Выбрать период'
                          : '${dates.formatCompactDate(range.start)} – ${dates.formatCompactDate(range.end)}'),
                    ),
                    if (range != null)
                      IconButton(
                        tooltip: 'Сбросить период',
                        icon: const Icon(Icons.close),
                        onPressed: () {
                          period = null;
                          submitSearch();
                        },
                      ),
                  ],
                ),
              ],
            ),
          ),
        Expanded(
            child: FutureBuilder<Json>(
          future: feed,
          builder: (context, snapshot) {
            if (snapshot.connectionState != ConnectionState.done) {
              return const Center(child: CircularProgressIndicator());
            }
            if (snapshot.hasError) {
              return _LoadError(snapshot.error!, () => loadPage(offset));
            }
            final items = jsonItems(snapshot.data!);
            final next = widget.siteId == null
                ? null
                : snapshot.data!['next_offset'] as int?;
            final hasPages = offset > 0 || next != null;
            if (items.isEmpty && !hasPages) {
              return Center(
                  child: Text(context.tr(
                      query.isEmpty && status.isEmpty && period == null
                          ? 'Заказов пока нет.'
                          : 'По заданным условиям заказов нет.')));
            }
            return ListView.builder(
              padding: const EdgeInsets.all(12),
              itemCount: items.length + (hasPages ? 1 : 0),
              itemBuilder: (context, index) {
                if (index == items.length) {
                  return Wrap(
                    alignment: WrapAlignment.spaceBetween,
                    children: [
                      if (offset > 0)
                        TextButton(
                          onPressed: () => loadPage(offset - partnerPageSize),
                          child: const Text('Предыдущая страница'),
                        ),
                      if (next != null)
                        TextButton(
                          onPressed: () => loadPage(next),
                          child: const Text('Следующая страница'),
                        ),
                    ],
                  );
                }
                final row = items[index];
                final theme = Theme.of(context);
                return Card(
                  clipBehavior: Clip.antiAlias,
                  child: InkWell(
                    onTap: () => showDetails(row),
                    child: Padding(
                      padding: const EdgeInsets.all(12),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Wrap(
                            spacing: 12,
                            runSpacing: 4,
                            children: [
                              Text(
                                  context.tr(orderStatusLabels[row['status']] ??
                                      'Статус обновляется'),
                                  style: theme.textTheme.titleSmall?.copyWith(
                                      color: theme.colorScheme.primary)),
                              Text(formatSom(row['total_minor'] as int),
                                  style: theme.textTheme.titleSmall),
                            ],
                          ),
                          const SizedBox(height: 4),
                          if (row['created_at'] case final String timestamp)
                            Text(orderEventTime(timestamp),
                                style: theme.textTheme.bodySmall),
                          Text(row['id'] as String,
                              style: theme.textTheme.bodySmall),
                        ],
                      ),
                    ),
                  ),
                );
              },
            );
          },
        )),
      ]),
    );
  }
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
