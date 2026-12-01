import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import 'api.dart';

typedef PendingDeliveryAction = ({String path, String key, Json body});

class DeliveryActionStorage {
  static const _device = FlutterSecureStorage();
  final String _scope;

  DeliveryActionStorage(Uri api, int account, bool courier)
      : _scope = 'barkad.delivery-action.v1:${jsonEncode([
              api.origin,
              api.path,
              account,
              courier
            ])}';

  Future<PendingDeliveryAction?> read() async {
    final raw = await _device.read(key: _scope);
    if (raw == null) return null;
    final data = jsonDecode(raw);
    if (data
        case {
          'path': final String path,
          'key': final String key,
          'body': final Json body,
        }
        when RegExp(r'^/deliveries/[A-Za-z0-9-]+/actions$').hasMatch(path) &&
            RegExp(r'^[a-f0-9]{48}$').hasMatch(key)) {
      return (path: path, key: key, body: body);
    }
    throw const FormatException('Не удалось прочитать сохранённое действие.');
  }

  Future<void> write(PendingDeliveryAction action) => _device.write(
      key: _scope,
      value: jsonEncode(
          {'path': action.path, 'key': action.key, 'body': action.body}));

  Future<void> clear() => _device.delete(key: _scope);
}
