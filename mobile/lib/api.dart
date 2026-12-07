import 'dart:convert';
import 'dart:math';
import 'dart:typed_data';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:http/http.dart' as http;

typedef Json = Map<String, dynamic>;

String newOperationKey() {
  final random = Random.secure();
  return List.generate(
      24, (_) => random.nextInt(256).toRadixString(16).padLeft(2, '0')).join();
}

abstract interface class SessionStore {
  Future<String?> read();
  Future<void> write(String? token);
}

class SecureSessionStore implements SessionStore {
  static const _key = 'barkad_digital.access';
  final _storage = const FlutterSecureStorage();

  @override
  Future<String?> read() => _storage.read(key: _key);

  @override
  Future<void> write(String? token) async {
    if (token == null) {
      await _storage.delete(key: _key);
    } else {
      await _storage.write(key: _key, value: token);
    }
  }
}

class ApiFailure implements Exception {
  final int status;
  final String message;
  final String? code;

  const ApiFailure(this.status, this.message, [this.code]);

  @override
  String toString() => message;
}

class BarkadApi {
  final Uri base;
  final http.Client _client;
  String? token;
  String language = 'ru';

  BarkadApi(this.base, {http.Client? client})
      : _client = client ?? http.Client();

  Future<Json> get(String path, {Map<String, Object>? query}) =>
      _request('GET', path, query: query);

  Future<Json> post(String path, Json body, {String? key}) =>
      _request('POST', path, body: body, key: key);

  Future<void> uploadClaimPhoto(
      String claimId, Uint8List bytes, String filename) async {
    final request = http.MultipartRequest(
        'POST', _uri('/claims/$claimId/photos'))
      ..files
          .add(http.MultipartFile.fromBytes('file', bytes, filename: filename));
    _decode(await _send(request));
  }

  Future<Uint8List?> bannerArtwork(String mediaPath) async {
    final uri =
        base.replace(path: mediaPath, queryParameters: {'channel': 'mobile'});
    final result = await _send(http.Request('GET', uri), accept: 'image/png');
    if (result.statusCode != 200 ||
        result.headers['content-type'] != 'image/png') return null;
    return result.bodyBytes;
  }

  Future<Uint8List> claimPhotoBytes(String claimId, String photoId) async {
    final request =
        http.Request('GET', _uri('/claims/$claimId/photos/$photoId/file'));
    final result = await _send(request, accept: 'image/png');
    if (result.statusCode != 200) _decode(result);
    if (result.statusCode != 200 ||
        result.headers['content-type'] != 'image/png') {
      throw ApiFailure(result.statusCode, 'Не удалось открыть фото.');
    }
    return result.bodyBytes;
  }

  Future<Uint8List> deliveryDocumentBytes(
      String deliveryId, String documentId, int version) async {
    final path =
        '/deliveries/$deliveryId/documents/$documentId/versions/$version/file';
    return _pdfBytes(_uri(path));
  }

  Future<Uint8List> partnerDocumentBytes(
      String siteId, String documentId, int version) {
    final site = Uri.encodeComponent(siteId);
    final document = Uri.encodeComponent(documentId);
    return _pdfBytes(_uri(
        '/partner/sites/$site/finance/documents/$document/file',
        query: {'version': '$version'}));
  }

  Future<Uint8List> partnerPriceListBytes(String siteId) =>
      _pdfBytes(_uri('/partner/sites/$siteId/price-list/pdf'));

  Future<Uint8List> _pdfBytes(Uri uri) async {
    final result =
        await _send(http.Request('GET', uri), accept: 'application/pdf');
    if (result.statusCode != 200) _decode(result);
    if (result.statusCode != 200 ||
        result.headers['content-type'] != 'application/pdf') {
      throw ApiFailure(result.statusCode, 'Не удалось открыть PDF.');
    }
    return result.bodyBytes;
  }

  Uri _uri(String path, {Map<String, Object>? query}) => base.replace(
        path: base.path.replaceFirst(RegExp(r'/$'), '') + path,
        queryParameters: query,
      );

  Future<Json> _request(
    String method,
    String path, {
    Map<String, Object>? query,
    Json? body,
    String? key,
  }) async {
    final request = http.Request(method, _uri(path, query: query));
    if (body != null) {
      request.headers['Content-Type'] = 'application/json';
      request.body = jsonEncode(body);
    }
    if (key != null) request.headers['Idempotency-Key'] = key;
    return _decode(await _send(request));
  }

  Future<http.Response> _send(http.BaseRequest request,
      {String accept = 'application/json'}) {
    request.followRedirects = false;
    request.headers['Accept'] = accept;
    request.headers['Accept-Language'] = language;
    if (token case final access?) {
      request.headers['Authorization'] = 'Bearer $access';
    }
    return _client
        .send(request)
        .then(http.Response.fromStream)
        .timeout(const Duration(seconds: 15));
  }

  Json _decode(http.Response result) {
    final Json payload;
    try {
      payload = jsonDecode(utf8.decode(result.bodyBytes)) as Json;
    } on FormatException {
      throw ApiFailure(result.statusCode, 'Сервер вернул непонятный ответ.');
    } on TypeError {
      throw ApiFailure(result.statusCode, 'Сервер вернул непонятный ответ.');
    }
    if (result.statusCode < 200 || result.statusCode >= 300) {
      throw ApiFailure(
        result.statusCode,
        payload['message'] as String? ?? 'Не удалось выполнить запрос.',
        payload['code'] as String?,
      );
    }
    return payload;
  }

  void close() => _client.close();
}

List<Json> jsonItems(Json envelope) => (envelope['items'] as List).cast<Json>();

String formatSom(int minor) {
  final amount = minor.abs();
  final sign = minor < 0 ? '−' : '';
  return '$sign${amount ~/ 100},${(amount % 100).toString().padLeft(2, '0')} сом';
}

int? somToMinor(String input) {
  final match =
      RegExp(r'^([0-9]{1,9})(?:[.,]([0-9]{1,2}))?$').firstMatch(input.trim());
  if (match == null) return null;
  return int.parse(match[1]!) * 100 +
      int.parse((match[2] ?? '').padRight(2, '0'));
}

String errorMessage(Object error) =>
    error is ApiFailure ? error.message : 'Проверьте подключение к сети.';
