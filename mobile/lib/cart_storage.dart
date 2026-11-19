import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';

typedef SavedCartLine = ({String sku, String name, int quantity, int multiple});

class CartStorage {
  static const maxLines = 50;
  static const maxQuantity = 10000;
  static const _device = FlutterSecureStorage();
  static Future<void>? _pendingWrite;

  static String key(Uri api, int account, String? site) =>
      'barkad.cart.v1:${jsonEncode([api.origin, api.path, account, site])}';

  static Future<List<SavedCartLine>> read(String key) async {
    final pending = _pendingWrite;
    if (pending != null) await pending;
    try {
      final raw = await _device.read(key: key);
      if (raw == null || raw.length > 40000) return const [];
      final data = jsonDecode(raw);
      if (data is! List) return const [];
      final seen = <String>{};
      final rows = <SavedCartLine>[];
      for (final entry in data.take(maxLines)) {
        if (entry
            case {
              'sku': final String sku,
              'name': final String name,
              'quantity': final int count,
              'multiple': final int step,
            }
            when sku.trim().isNotEmpty &&
                sku.length <= 64 &&
                count >= 1 &&
                count <= maxQuantity &&
                step >= 1 &&
                step <= maxQuantity &&
                seen.add(sku)) {
          rows.add((
            sku: sku,
            name: name.isEmpty || name.length > 180 ? sku : name,
            quantity: count,
            multiple: step,
          ));
        }
      }
      return rows;
    } catch (_) {
      return const [];
    }
  }

  static Future<void> write(String key, List<SavedCartLine> rows) {
    final value = rows.isEmpty
        ? null
        : jsonEncode([
            for (final row in rows)
              {
                'sku': row.sku,
                'name': row.name,
                'quantity': row.quantity,
                'multiple': row.multiple
              }
          ]);
    // Serialize writes so a delayed save cannot overwrite a newer state.
    final previous = _pendingWrite;
    final next = () async {
      if (previous != null) await previous;
      try {
        if (value == null) {
          await _device.delete(key: key);
        } else {
          await _device.write(key: key, value: value);
        }
      } catch (_) {
        // The in-memory basket still works if platform storage is unavailable.
      }
    }();
    _pendingWrite = next;
    return next.whenComplete(() {
      if (identical(_pendingWrite, next)) _pendingWrite = null;
    });
  }
}
