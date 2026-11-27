import 'package:firebase_core/firebase_core.dart';
import 'package:firebase_messaging/firebase_messaging.dart';
import 'package:flutter/foundation.dart';

import 'push_registration.dart';

class FirebasePush implements PushDevice {
  final FirebaseMessaging _messaging;

  FirebasePush._(this._messaging);

  static Future<FirebasePush?> initialize() async {
    if (!const bool.fromEnvironment('BARKAD_FIREBASE_ENABLED') ||
        kIsWeb ||
        ![TargetPlatform.android, TargetPlatform.iOS]
            .contains(defaultTargetPlatform)) {
      return null;
    }
    try {
      await Firebase.initializeApp();
      return FirebasePush._(FirebaseMessaging.instance);
    } on FirebaseException catch (error) {
      debugPrint('BARKAD push initialization: ${error.code}');
      return null;
    }
  }

  @override
  Stream<String> get registrationChanges => _messaging.onRegistered;

  @override
  Future<String?> installationId({required bool requestPermission}) async {
    final settings = requestPermission
        ? await _messaging.requestPermission()
        : await _messaging.getNotificationSettings();
    if (settings.authorizationStatus != AuthorizationStatus.authorized &&
        settings.authorizationStatus != AuthorizationStatus.provisional) {
      return null;
    }
    if (defaultTargetPlatform == TargetPlatform.iOS &&
        await _messaging.getAPNSToken() == null) {
      throw StateError('APNs registration is pending.');
    }
    final results = await Future.wait<Object?>([
      registrationChanges.first.timeout(const Duration(seconds: 8)),
      _messaging
          .register()
          .timeout(const Duration(seconds: 8))
          .then((_) => null),
    ], eagerError: true);
    return results.first as String;
  }

  @override
  Future<void> unregister() async {
    if (defaultTargetPlatform != TargetPlatform.iOS ||
        await _messaging.getAPNSToken() != null) {
      await _messaging.unregister();
    }
  }

  Stream<RemoteMessage> get opened => FirebaseMessaging.onMessageOpenedApp;
  Stream<RemoteMessage> get foreground => FirebaseMessaging.onMessage;
  Future<RemoteMessage?> get initialMessage => _messaging.getInitialMessage();
}
