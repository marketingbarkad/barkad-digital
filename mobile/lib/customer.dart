// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'retail_strings.dart';
import 'address_book.dart';

class CustomerProfileScreen extends StatefulWidget {
  final BarkadApi api;
  final ValueChanged<String>? onLanguageChanged;

  const CustomerProfileScreen(
      {super.key, required this.api, this.onLanguageChanged});

  @override
  State<CustomerProfileScreen> createState() => _CustomerProfileScreenState();
}

class _CustomerProfileScreenState extends State<CustomerProfileScreen> {
  final name = TextEditingController();
  Json? profile;
  String language = 'ru';
  bool marketing = false;
  bool busy = true;
  String? error;

  @override
  void initState() {
    super.initState();
    load();
  }

  void fill(Json data) {
    profile = data;
    name.text = data['name'] as String;
    language = data['language'] as String;
    marketing = data['marketing_opt_in'] == true;
  }

  Future<void> perform(Future<Json> Function() action) async {
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final result = await action();
      if (mounted) setState(() => fill(result));
    } catch (failure) {
      if (mounted) setState(() => error = context.retailError(failure));
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> load() => perform(() => widget.api.get('/me/profile'));

  Future<void> save() => perform(() async {
        final result = await widget.api.post('/me/profile', {
          'version': profile!['version'],
          'name': name.text,
          'language': language,
          'marketing_opt_in': marketing,
        });
        if (mounted)
          widget.onLanguageChanged?.call(result['language'] as String);
        return result;
      });

  @override
  void dispose() {
    name.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: Text(context.tr('Профиль'))),
        body: ListView(
          padding: const EdgeInsets.all(16),
          children: [
            if (busy) const LinearProgressIndicator(),
            if (error != null) ...[
              Text(error!, semanticsLabel: context.tr('Ошибка. {0}', [error])),
              TextButton(
                  onPressed: busy ? null : load,
                  child: Text(context.tr('Обновить профиль'))),
            ],
            if (profile != null) ...[
              if (profile!['phone'] case final String phone) Text(phone),
              TextField(
                  controller: name,
                  enabled: !busy,
                  maxLength: 120,
                  decoration: InputDecoration(labelText: context.tr('Имя'))),
              DropdownButton<String>(
                value: language,
                onChanged:
                    busy ? null : (value) => setState(() => language = value!),
                items: languageChoices,
              ),
              SwitchListTile(
                  value: marketing,
                  title: Text(context.tr('Рекламные уведомления')),
                  onChanged: busy
                      ? null
                      : (value) => setState(() => marketing = value)),
              FilledButton(
                  onPressed: busy ? null : save,
                  child: Text(context.tr('Сохранить профиль'))),
              OutlinedButton(
                onPressed: () => Navigator.push<void>(
                    context,
                    MaterialPageRoute(
                        builder: (_) => AddressBook(api: widget.api))),
                child: Text(context.tr('Мои адреса')),
              ),
              OutlinedButton(
                onPressed: () => Navigator.push<void>(
                    context,
                    MaterialPageRoute(
                        builder: (_) => FavoritesScreen(api: widget.api))),
                child: Text(context.tr('Избранное')),
              ),
            ],
          ],
        ),
      );
}

const languageChoices = [
  DropdownMenuItem(value: 'ru', child: Text('Русский')),
  DropdownMenuItem(value: 'ky', child: Text('Кыргызча')),
];

class PublicationsScreen extends StatefulWidget {
  final BarkadApi api;

  const PublicationsScreen({super.key, required this.api});

  @override
  State<PublicationsScreen> createState() => _PublicationsScreenState();
}

class _PublicationsScreenState extends State<PublicationsScreen> {
  String language = 'ru';
  late Future<Json> feed = load();

  Future<Json> load() => widget.api.get('/content/public',
      query: {'channel': 'mobile', 'language': language});

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: Text(context.tr('Новости и рецепты'))),
        body: FutureBuilder<Json>(
          future: feed,
          builder: (context, snapshot) {
            final rows =
                snapshot.hasData ? jsonItems(snapshot.data!) : <Json>[];
            return ListView(padding: const EdgeInsets.all(16), children: [
              DropdownButton<String>(
                  value: language,
                  items: languageChoices,
                  onChanged: (value) {
                    setState(() {
                      language = value!;
                      feed = load();
                    });
                  }),
              if (snapshot.connectionState != ConnectionState.done)
                const LinearProgressIndicator()
              else if (snapshot.hasError) ...[
                Text(context.retailError(snapshot.error!)),
                TextButton(
                    onPressed: () => setState(() => feed = load()),
                    child: Text(context.tr('Повторить'))),
              ] else if (rows.isEmpty)
                Text(context.tr('На этом языке пока нет публикаций.'))
              else
                for (final row in rows)
                  Card(
                      child: ExpansionTile(
                          title: Text(row['title'] as String),
                          children: [
                        Padding(
                            padding: const EdgeInsets.all(16),
                            child: SelectableText(row['body'] as String)),
                      ])),
            ]);
          },
        ),
      );
}

class FavoritesScreen extends StatefulWidget {
  final BarkadApi api;

  const FavoritesScreen({super.key, required this.api});

  @override
  State<FavoritesScreen> createState() => _FavoritesScreenState();
}

class _FavoritesScreenState extends State<FavoritesScreen> {
  late Future<Json> feed = widget.api.get('/me/favorites');

  void reload() => setState(() => feed = widget.api.get('/me/favorites'));

  Future<void> remove(String sku) async {
    try {
      await widget.api.post('/me/favorites', {'sku': sku, 'selected': false});
      if (mounted) reload();
    } catch (error) {
      if (mounted)
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text(context.retailError(error))));
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: Text(context.tr('Избранное'))),
        body: FutureBuilder<Json>(
          future: feed,
          builder: (context, snapshot) {
            if (snapshot.connectionState != ConnectionState.done)
              return const Center(child: CircularProgressIndicator());
            if (snapshot.hasError)
              return Center(
                  child: TextButton(
                      onPressed: reload,
                      child: Text(context.retailError(snapshot.error!))));
            final rows = jsonItems(snapshot.data!);
            if (rows.isEmpty)
              return Center(
                  child: Text(context.tr('Избранных товаров пока нет.')));
            return ListView(children: [
              for (final row in rows)
                ListTile(
                  title: Text(row['name'] as String),
                  subtitle: Text(formatSom(row['unit_price_minor'] as int)),
                  trailing: IconButton(
                      tooltip: context.tr('Убрать из избранного'),
                      icon: const Icon(Icons.favorite),
                      onPressed: () => remove(row['sku'] as String)),
                ),
            ]);
          },
        ),
      );
}
