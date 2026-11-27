import 'dart:async';
import 'dart:convert';

import 'package:barkad_digital/api.dart';
import 'package:barkad_digital/push_registration.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

class FakePushDevice implements PushDevice {
  final changes = StreamController<String>.broadcast();
  bool allowed = false;
  bool deleted = false;
  int prompts = 0;

  @override
  Stream<String> get registrationChanges => changes.stream;

  @override
  Future<String?> installationId({required bool requestPermission}) async {
    if (requestPermission) {
      prompts++;
      allowed = true;
    }
    return allowed ? 'demo-fcm-token' : null;
  }

  @override
  Future<void> unregister() async => deleted = true;
}

void main() {
  test('push registration requests permission on demand, rotates and signs out',
      () async {
    final requests = <Object?>[];
    final api = BarkadApi(Uri.parse('https://example.test/api/v1'),
        client: MockClient((request) async {
      expect(request.url.path, '/api/v1/me/push-device');
      expect(request.headers['authorization'], 'Bearer demo-session');
      final payload = jsonDecode(request.body) as Map<String, dynamic>;
      requests.add(payload['fid']);
      return http.Response(
          jsonEncode({'registered': payload['fid'] != null}), 200);
    }))
      ..token = 'demo-session';
    final device = FakePushDevice();
    final registration = PushRegistration(api, device);
    addTearDown(device.changes.close);
    addTearDown(registration.dispose);

    await registration.start();
    expect(device.prompts, 0);
    expect(await registration.enable(), isTrue);
    expect(device.prompts, 1);
    device.changes.add('rotated-fcm-token');
    await Future<void>.delayed(Duration.zero);
    await registration.stop();
    device.changes.add('late-fcm-token');
    await Future<void>.delayed(Duration.zero);
    expect(requests, [null, 'demo-fcm-token', 'rotated-fcm-token', null]);
    expect(device.deleted, isTrue);
  });
}
