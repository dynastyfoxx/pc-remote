# PC Remote 5.0 — تطبيق الماك الزجاجي (SwiftUI + ScreenCaptureKit)

هذا مجلد مشروع Xcode / SwiftPM الأصلي للماك بواجهة زجاجية حقيقية (`NSVisualEffectView` + `ultraThinMaterial`) ومعه محرك `ScreenCaptureKit`.

## طريقة التشغيل على الماك
1. افتح Terminal داخل مجلد `mac_swiftui` وشغّل:
   ```bash
   open Package.swift
   ```
2. بعد ما يفتح Xcode، اضغط **`Cmd + R`** لتشغيل التطبيق.
3. أول مرة يشتغل **ScreenCaptureKit**، وافق على إذن **تسجيل الشاشة (Screen Recording)** من:
   `System Settings → Privacy & Security → Screen Recording`

> ملاحظة: SwiftUI خاص بأجهزة Apple فقط (macOS / iOS) ولا يعمل مباشرة على Windows. على Windows يستمر التطبيق عبر Python + تسريع كرت الشاشة `NVENC` + دعم `ddagrab` التلقائي.
