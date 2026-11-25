// Keep Flutter's bundled Material API for the supported SDK range.
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

const _barkadRed = Color(0xff971333);
const _ink = Color(0xff2b2025);
const _border = Color(0xffeadde2);
const _canvas = Color(0xfffcf9fa);
const _rose = Color(0xfff8edef);

ThemeData barkadTheme() {
  final colors = ColorScheme.fromSeed(seedColor: _barkadRed).copyWith(
    primary: _barkadRed,
    onPrimary: Colors.white,
    surface: Colors.white,
    onSurface: _ink,
    secondaryContainer: _rose,
    onSecondaryContainer: const Color(0xff720c29),
    outline: const Color(0xff987d87),
    outlineVariant: _border,
  );
  final rounded =
      RoundedRectangleBorder(borderRadius: BorderRadius.circular(12));
  return ThemeData(
    colorScheme: colors,
    scaffoldBackgroundColor: _canvas,
    appBarTheme: const AppBarTheme(
      backgroundColor: Colors.white,
      foregroundColor: _ink,
      surfaceTintColor: Colors.transparent,
      scrolledUnderElevation: 0,
      shape: Border(bottom: BorderSide(color: _border)),
    ),
    cardTheme: CardThemeData(
      color: Colors.white,
      elevation: 0,
      shape: rounded.copyWith(side: const BorderSide(color: _border)),
    ),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(
          minimumSize: const Size(48, 48), shape: rounded),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
          minimumSize: const Size(48, 48), shape: rounded),
    ),
    inputDecorationTheme: const InputDecorationTheme(
      filled: true,
      fillColor: Colors.white,
      border: OutlineInputBorder(
          borderRadius: BorderRadius.all(Radius.circular(12))),
    ),
    navigationBarTheme: const NavigationBarThemeData(
      backgroundColor: Colors.white,
      indicatorColor: _rose,
      elevation: 0,
    ),
    dividerColor: _border,
  );
}

class BarkadLogo extends StatelessWidget {
  final double width;

  const BarkadLogo({super.key, this.width = 152});

  @override
  Widget build(BuildContext context) => ClipRRect(
        borderRadius: BorderRadius.circular(8),
        child: Image.asset(
          'assets/brand-logo.webp',
          semanticLabel: 'BARKAD',
          width: width,
          height: width * .39,
          fit: BoxFit.cover,
        ),
      );
}
