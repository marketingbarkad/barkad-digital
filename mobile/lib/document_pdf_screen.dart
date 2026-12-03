import 'dart:math' as math;
import 'dart:typed_data';

// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:pdfx/pdfx.dart';

class DocumentPdfScreen extends StatefulWidget {
  final String title;
  final Uint8List bytes;

  const DocumentPdfScreen(
      {super.key, required this.title, required this.bytes});

  @override
  State<DocumentPdfScreen> createState() => _DocumentPdfScreenState();
}

class _DocumentPdfScreenState extends State<DocumentPdfScreen> {
  int pageNumber = 1;
  late Future<({Uint8List image, int count})> preview = renderPage(pageNumber);

  Future<({Uint8List image, int count})> renderPage(int number) async {
    final document = await PdfDocument.openData(widget.bytes);
    try {
      final page = await document.getPage(number);
      try {
        final scale = 2000 / math.max(page.width, page.height);
        final image = await page.render(
          width: math.max(1, (page.width * scale).round()).toDouble(),
          height: math.max(1, (page.height * scale).round()).toDouble(),
          backgroundColor: '#FFFFFF',
        );
        if (image == null) throw StateError('PDF page unavailable');
        return (image: image.bytes, count: document.pagesCount);
      } finally {
        await page.close();
      }
    } finally {
      await document.close();
    }
  }

  void selectPage(int number) => setState(() {
        pageNumber = number;
        preview = renderPage(number);
      });

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: Text(widget.title)),
        body: SafeArea(
          child: FutureBuilder<({Uint8List image, int count})>(
            future: preview,
            builder: (context, snapshot) {
              if (snapshot.connectionState != ConnectionState.done) {
                return const Center(child: CircularProgressIndicator());
              }
              if (!snapshot.hasData) {
                return const Center(child: Text('Не удалось открыть PDF.'));
              }
              final result = snapshot.data!;
              return Column(children: [
                Expanded(
                  child: InteractiveViewer(
                    key: ValueKey(pageNumber),
                    maxScale: 4,
                    child: Center(child: Image.memory(result.image)),
                  ),
                ),
                if (result.count > 1)
                  Row(mainAxisAlignment: MainAxisAlignment.center, children: [
                    IconButton(
                      icon: const Icon(Icons.chevron_left),
                      tooltip: 'Предыдущая страница',
                      onPressed: pageNumber > 1
                          ? () => selectPage(pageNumber - 1)
                          : null,
                    ),
                    Text('$pageNumber / ${result.count}'),
                    IconButton(
                      icon: const Icon(Icons.chevron_right),
                      tooltip: 'Следующая страница',
                      onPressed: pageNumber < result.count
                          ? () => selectPage(pageNumber + 1)
                          : null,
                    ),
                  ]),
              ]);
            },
          ),
        ),
      );
}
