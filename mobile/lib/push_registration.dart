import 'dart:async';

import 'api.dart';

abstract interface class PushDevice {
  Stream<String> get registrationChanges;
  Future<String?> installationId({required bool requestPermission});
  Future<void> unregister();
}

class PushRegistration {
  final BarkadApi api;
  final PushDevice device;
  StreamSubscription<String>? _registrations;
  String? _session;
  bool _checking = false;
  bool _authorized = false;
  Future<void> _pending = Future.value();

  PushRegistration(this.api, this.device);

  Future<void> start() async {
    final session = api.token;
    if (session == null) return;
    if (_session != session) {
      _session = session;
      _authorized = false;
      await _registrations?.cancel();
      if (_session != session || api.token != session) return;
      _registrations = device.registrationChanges.listen((value) {
        // A manual Firebase register() also emits its result on this stream.
        if (_authorized && !_checking) unawaited(_sync(refreshedId: value));
      }, onError: (Object _) {});
    }
    await _sync();
  }

  Future<bool> enable() => _sync(requestPermission: true);

  Future<bool> _sync({bool requestPermission = false, String? refreshedId}) {
    final session = _session;
    final sync = _pending.then((_) async {
      if (session == null || session != _session || session != api.token) {
        return false;
      }
      try {
        String? fid = refreshedId;
        if (fid == null) {
          _checking = true;
          try {
            fid = await device.installationId(
                requestPermission: requestPermission);
          } finally {
            _checking = false;
          }
        }
        if (session != _session || session != api.token) return false;
        if (refreshedId != null && !_authorized) return false;
        _authorized = fid != null;
        final result = await api.post('/me/push-device', {'fid': fid});
        return result['registered'] == true;
      } catch (_) {
        return false;
      }
    });
    _pending = sync.then((_) {});
    return sync;
  }

  Future<void> stop() async {
    final session = _session;
    await dispose();
    await _pending;
    if (session == null || session != api.token) return;
    try {
      await api.post(
          '/me/push-device', {'fid': null}).timeout(const Duration(seconds: 3));
    } catch (_) {
      // Device-side revocation and server logout are independent fallbacks.
    }
    try {
      await device.unregister().timeout(const Duration(seconds: 3));
    } catch (_) {
      // Server logout removes the registration even when Firebase is offline.
    }
  }

  Future<void> dispose() async {
    _session = null;
    _authorized = false;
    await _registrations?.cancel();
    _registrations = null;
  }
}
