import 'package:flutter/foundation.dart';
// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';

import 'api.dart';
import 'brand_theme.dart';
import 'partner_application.dart';
import 'retail_strings.dart';
import 'workspace.dart';

void main() {
  const url = String.fromEnvironment(
    'BARKAD_API',
    defaultValue: 'http://10.0.2.2:8000/api/v1',
  );
  final uri = Uri.parse(url);
  if (!kDebugMode && uri.scheme != 'https') {
    throw StateError('Set BARKAD_API to an HTTPS URL for a release build.');
  }
  runApp(BarkadApp(api: BarkadApi(uri), store: SecureSessionStore()));
}

class BarkadApp extends StatefulWidget {
  final BarkadApi api;
  final SessionStore store;

  const BarkadApp({super.key, required this.api, required this.store});

  @override
  State<BarkadApp> createState() => _BarkadAppState();
}

class _BarkadAppState extends State<BarkadApp> {
  Json? contextData;
  String language = 'ru';
  bool restoring = true;
  String? restoreError;

  @override
  void initState() {
    super.initState();
    restore();
  }

  Future<void> restore() async {
    try {
      final token = await widget.store.read();
      if (token == null) return;
      widget.api.token = token;
      final result = await widget.api.get('/me/contexts');
      if (mounted) enterWorkspace(result);
    } on ApiFailure catch (error) {
      if (error.status == 401) {
        widget.api.token = null;
        await widget.store.write(null);
      } else {
        if (mounted) setState(() => restoreError = error.message);
      }
    } catch (error) {
      if (mounted) setState(() => restoreError = errorMessage(error));
    } finally {
      if (mounted) setState(() => restoring = false);
    }
  }

  void enterWorkspace(Json profile) {
    setState(() {
      contextData = profile;
      setLanguage(profile['role'] == 'customer' ? profile['language'] : 'ru');
    });
  }

  void setLanguage(Object? selected) {
    language = retailLanguage(selected);
    widget.api.language = language;
  }

  Future<void> switchAccount() async {
    try {
      await widget.api.post('/auth/logout', {});
    } catch (_) {
      // The local session can still be erased when the device is offline.
    }
    widget.api.token = null;
    await widget.store.write(null);
    if (mounted) {
      setState(() {
        restoreError = null;
        contextData = null;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'Barkad Digital',
      locale: Locale(language),
      supportedLocales: retailLocales,
      // Keep the bundled delegates for the same SDK range as Material widgets.
      // ignore: deprecated_member_use
      localizationsDelegates: GlobalMaterialLocalizations.delegates,
      theme: barkadTheme(),
      home: restoring
          ? const Scaffold(body: Center(child: CircularProgressIndicator()))
          : restoreError != null
              ? Scaffold(
                  body: SafeArea(
                    child: Center(
                      child: Column(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Text(retailText(language, restoreError!)),
                          FilledButton(
                            onPressed: () {
                              setState(() {
                                restoring = true;
                                restoreError = null;
                              });
                              restore();
                            },
                            child: Text(retailText(language, 'Повторить')),
                          ),
                          TextButton(
                            onPressed: switchAccount,
                            child: Text(retailText(language, 'Выйти')),
                          ),
                        ],
                      ),
                    ),
                  ),
                )
              : contextData == null
                  ? StartScreen(
                      api: widget.api,
                      onLanguageChanged: (value) =>
                          setState(() => setLanguage(value)),
                      onLogin: (session) async {
                        final token = session['token'] as String;
                        await widget.store.write(token);
                        widget.api.token = token;
                        if (mounted) enterWorkspace(session);
                      },
                    )
                  : Workspace(
                      api: widget.api,
                      profile: contextData!,
                      logout: switchAccount,
                      onLanguageChanged: (value) =>
                          setState(() => setLanguage(value)),
                    ),
    );
  }
}

class StartScreen extends StatelessWidget {
  final BarkadApi api;
  final Future<void> Function(Json) onLogin;
  final ValueChanged<String> onLanguageChanged;

  const StartScreen(
      {super.key,
      required this.api,
      required this.onLogin,
      required this.onLanguageChanged});

  Future<void> openLogin(BuildContext context, String title,
      {bool byPhone = false}) async {
    final result = await Navigator.of(context).push<Json>(
      MaterialPageRoute(
          builder: (_) =>
              LoginScreen(api: api, title: title, byPhone: byPhone)),
    );
    if (result == null || !context.mounted) return;
    Navigator.of(context).popUntil((route) => route.isFirst);
    try {
      await onLogin(result);
    } catch (_) {
      if (!context.mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
            content:
                Text(context.tr('Не удалось сохранить сессию на устройстве.'))),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  const Align(
                    alignment: Alignment.centerLeft,
                    child: BarkadLogo(width: 196),
                  ),
                  const SizedBox(height: 12),
                  Align(
                    alignment: Alignment.centerLeft,
                    child: Semantics(
                      label: context.tr('Язык приложения'),
                      container: true,
                      child: Wrap(children: [
                        for (final entry in const {
                          'ru': 'Русский',
                          'ky': 'Кыргызча'
                        }.entries)
                          Semantics(
                            selected: context.retailLocale == entry.key,
                            child: TextButton(
                              onPressed: () => onLanguageChanged(entry.key),
                              child: Text(entry.value),
                            ),
                          ),
                      ]),
                    ),
                  ),
                  const SizedBox(height: 24),
                  FilledButton(
                      onPressed: () => openLogin(
                          context, context.tr('Вход покупателя'),
                          byPhone: true),
                      child: Text(context.tr('Войти или начать'))),
                  const SizedBox(height: 8),
                  OutlinedButton(
                    onPressed: () => Navigator.of(context).push<void>(
                      MaterialPageRoute(
                          builder: (_) =>
                              BusinessScreen(api: api, openLogin: openLogin)),
                    ),
                    child: Text(context.tr('Для бизнеса')),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class BusinessScreen extends StatelessWidget {
  final BarkadApi api;
  final Future<void> Function(BuildContext, String) openLogin;

  const BusinessScreen({super.key, required this.api, required this.openLogin});

  @override
  Widget build(BuildContext context) {
    const modes = {
      'Магазины и HoReCa': ('Оптовые закупки', Icons.storefront_outlined),
      'Курьер': ('Розничная доставка', Icons.delivery_dining_outlined),
      'Экспедитор': ('Оптовые поставки', Icons.local_shipping_outlined),
    };
    return Scaffold(
      appBar: AppBar(title: const Text('Для бизнеса')),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          for (final mode in modes.entries)
            Card(
              child: ListTile(
                leading: Icon(mode.value.$2,
                    color: Theme.of(context).colorScheme.primary),
                title: Text(mode.key),
                subtitle: Text(mode.value.$1),
                trailing: const Icon(Icons.chevron_right),
                onTap: () => openLogin(context, mode.key),
              ),
            ),
          ListTile(
            title: const Text('Стать партнёром'),
            onTap: () => Navigator.of(context).push<void>(
              MaterialPageRoute(
                  builder: (_) => PartnerApplicationScreen(api: api)),
            ),
          ),
        ],
      ),
    );
  }
}

class LoginScreen extends StatefulWidget {
  final BarkadApi api;
  final String title;
  final bool byPhone;

  const LoginScreen(
      {super.key,
      required this.api,
      required this.title,
      required this.byPhone});

  @override
  State<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<LoginScreen> {
  final user = TextEditingController();
  final secret = TextEditingController();
  final referral = TextEditingController();
  String? challenge;
  String? message;
  bool busy = false;

  @override
  void dispose() {
    user.dispose();
    secret.dispose();
    referral.dispose();
    super.dispose();
  }

  Future<void> submit({bool resend = false}) async {
    setState(() {
      busy = true;
      message = null;
    });
    try {
      final invite = widget.byPhone ? referralCode() : null;
      if (widget.byPhone && (challenge == null || resend)) {
        final result =
            await widget.api.post('/auth/challenges', {'phone': user.text});
        if (!mounted) return;
        challenge = result['id'] as String;
        final demo = result['demo_code'] as String?;
        setState(() => message = demo == null
            ? context.tr('Код отправлен.')
            : context.tr('Тестовый код: {0}', [demo]));
        return;
      }
      final result = widget.byPhone
          ? await widget.api.post('/auth/verify', {
              'id': challenge,
              'code': secret.text,
              'language': context.retailLocale,
              if (invite != null) 'referral_code': invite,
            })
          : await widget.api.post(
              '/auth/login', {'username': user.text, 'password': secret.text});
      if (mounted) Navigator.of(context).pop(result);
    } catch (error) {
      if (mounted) setState(() => message = context.retailError(error));
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  String? referralCode() {
    final raw = referral.text.trim();
    if (raw.isEmpty) return null;
    final pattern = RegExp(r'^[0-9a-f]{32}$');
    if (pattern.hasMatch(raw)) return raw;
    final uri = Uri.tryParse(raw);
    final base = widget.api.base;
    final link = RegExp(r'^/invite/([0-9a-f]{32})/?$');
    if (uri != null &&
        uri.scheme == base.scheme &&
        uri.host == base.host &&
        uri.port == base.port &&
        uri.userInfo.isEmpty) {
      final captured = link.firstMatch(uri.path);
      if (captured != null) return captured[1];
    }
    throw ApiFailure(
        400, context.tr('Проверьте пригласительный код или ссылку.'));
  }

  @override
  Widget build(BuildContext context) {
    final enteringCode = widget.byPhone && challenge != null;
    return Scaffold(
      appBar: AppBar(title: Text(widget.title)),
      body: ListView(
        padding: const EdgeInsets.all(20),
        children: [
          TextField(
            controller: user,
            readOnly: enteringCode,
            keyboardType:
                widget.byPhone ? TextInputType.phone : TextInputType.text,
            decoration: InputDecoration(
                labelText: widget.byPhone
                    ? context.tr('Телефон +996…')
                    : context.tr('Логин')),
          ),
          if (widget.byPhone && !enteringCode)
            TextField(
              controller: referral,
              maxLength: 320,
              decoration: InputDecoration(
                  labelText: context.tr('Пригласительный код или ссылка')),
            ),
          if (!widget.byPhone || enteringCode)
            TextField(
              controller: secret,
              obscureText: !enteringCode,
              keyboardType:
                  enteringCode ? TextInputType.number : TextInputType.text,
              autofillHints: [
                enteringCode
                    ? AutofillHints.oneTimeCode
                    : AutofillHints.password
              ],
              decoration: InputDecoration(
                  labelText: enteringCode
                      ? context.tr('Код подтверждения')
                      : context.tr('Пароль')),
            ),
          const SizedBox(height: 18),
          FilledButton(
            onPressed: busy ? null : () => submit(),
            child: Text(widget.byPhone && !enteringCode
                ? context.tr('Запросить код')
                : context.tr('Войти')),
          ),
          if (enteringCode)
            TextButton(
                onPressed: busy ? null : () => submit(resend: true),
                child: Text(context.tr('Отправить снова'))),
          if (message != null)
            Semantics(liveRegion: true, child: Text(message!)),
        ],
      ),
    );
  }
}
