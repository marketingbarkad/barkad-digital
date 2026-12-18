import 'dart:typed_data';

import 'package:file_selector/file_selector.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'retail_strings.dart';

const _maxPhotos = 3;
const _maxPhotoBytes = 3 * 1024 * 1024;

Future<XFile?> selectClaimPhoto() => openFile(acceptedTypeGroups: const [
      XTypeGroup(
        label: 'Images',
        extensions: ['jpg', 'jpeg', 'png', 'webp'],
        mimeTypes: ['image/jpeg', 'image/png', 'image/webp'],
        uniformTypeIdentifiers: [
          'public.jpeg',
          'public.png',
          'org.webmproject.webp'
        ],
      ),
    ]);

class ClaimPhotosScreen extends StatefulWidget {
  final BarkadApi api;
  final String claimId;
  final Future<XFile?> Function() selectPhoto;

  const ClaimPhotosScreen({
    super.key,
    required this.api,
    required this.claimId,
    this.selectPhoto = selectClaimPhoto,
  });

  @override
  State<ClaimPhotosScreen> createState() => _ClaimPhotosScreenState();
}

class _ClaimPhotosScreenState extends State<ClaimPhotosScreen> {
  late Future<List<Json>> photos;
  final images = <String, Future<Uint8List>>{};
  bool uploading = false;
  String? uploadError;

  @override
  void initState() {
    super.initState();
    photos = loadPhotos();
  }

  Future<List<Json>> loadPhotos() async =>
      jsonItems(await widget.api.get('/claims/${widget.claimId}/photos'));

  void refreshPhotos() {
    setState(() {
      photos = loadPhotos();
    });
  }

  Future<void> addPhoto() async {
    setState(() {
      uploading = true;
      uploadError = null;
    });
    try {
      final file = await widget.selectPhoto();
      if (!mounted || file == null) return;
      final length = await file.length();
      if (length == 0 || length > _maxPhotoBytes) {
        throw const ApiFailure(400, 'Выберите фото размером до 3 МБ.');
      }
      await widget.api.uploadClaimPhoto(
        widget.claimId,
        await file.readAsBytes(),
        file.name,
      );
      if (mounted) refreshPhotos();
    } catch (error) {
      if (mounted) setState(() => uploadError = context.retailError(error));
    } finally {
      if (mounted) setState(() => uploading = false);
    }
  }

  Widget photo(BuildContext context, Json row, int index) {
    final id = row['id'] as String;
    return FutureBuilder<Uint8List>(
      future: images.putIfAbsent(
          id, () => widget.api.claimPhotoBytes(widget.claimId, id)),
      builder: (context, snapshot) {
        if (snapshot.hasError) {
          return TextButton(
            onPressed: () => setState(() => images.remove(id)),
            child: Text(context.tr('Повторить загрузку фото')),
          );
        }
        if (!snapshot.hasData) return const LinearProgressIndicator();
        return Image.memory(
          snapshot.data!,
          height: 220,
          fit: BoxFit.contain,
          semanticLabel: context.tr('Фото {0}', [index + 1]),
          errorBuilder: (context, error, stackTrace) =>
              Text(context.tr('Не удалось открыть фото.')),
        );
      },
    );
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: Text(context.tr('Фото претензии'))),
        body: SafeArea(
          child: FutureBuilder<List<Json>>(
            future: photos,
            builder: (context, snapshot) {
              if (snapshot.connectionState != ConnectionState.done) {
                return const Center(child: CircularProgressIndicator());
              }
              if (snapshot.hasError) {
                return Center(
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Text(context.retailError(snapshot.error!)),
                      TextButton(
                        onPressed: refreshPhotos,
                        child: Text(context.tr('Повторить загрузку фото')),
                      ),
                    ],
                  ),
                );
              }
              final rows = snapshot.data!;
              return ListView(
                padding: const EdgeInsets.all(16),
                children: [
                  for (final (index, row) in rows.indexed)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 12),
                      child: photo(context, row, index),
                    ),
                  if (rows.length < _maxPhotos) ...[
                    Text(context.tr(
                        'До трёх фото. JPEG, PNG или WebP, до 3 МБ каждое.')),
                    FilledButton(
                      onPressed: uploading ? null : addPhoto,
                      child: Text(context.tr('Добавить фото')),
                    ),
                  ],
                  if (uploading) const LinearProgressIndicator(),
                  if (uploadError != null)
                    Semantics(liveRegion: true, child: Text(uploadError!)),
                ],
              );
            },
          ),
        ),
      );
}
