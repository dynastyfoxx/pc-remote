#!/bin/bash
cd "$(dirname "$0")"
echo 'Starting PC Remote (macOS Host)...'
python3 -m pip install -r requirements_mac.txt
# Auto-setup BlackHole 2ch for Mac -> Phone/PC audio (requires one-time macOS password)
if [ ! -d "/Library/Audio/Plug-Ins/HAL/BlackHole2ch.driver" ] && [ ! -d "/Library/Audio/Plug-Ins/HAL/BlackHole16ch.driver" ]; then
  BREW_BIN="$(command -v brew || true)"
  [ -z "$BREW_BIN" ] && [ -x /opt/homebrew/bin/brew ] && BREW_BIN="/opt/homebrew/bin/brew"
  [ -z "$BREW_BIN" ] && [ -x /usr/local/bin/brew ] && BREW_BIN="/usr/local/bin/brew"
  if [ -n "$BREW_BIN" ]; then
    echo ""
    echo "[صوت الماك] جاري تثبيت BlackHole 2ch تلقائياً لتفعيل بث صوت الماك إلى جوالك والبي سي."
    echo "[ملاحظة] قد يطلب منك الماك إدخال كلمة المرور مرة واحدة فقط للسماح بإضافة تعريف الصوت للنظام."
    echo ""
    "$BREW_BIN" install blackhole-2ch || echo "[تنبيه] تعذّر تثبيت BlackHole الآن — يمكنك تثبيته لاحقاً من داخل تبويب المزيد."
  fi
fi
if command -v caffeinate >/dev/null 2>&1; then
  caffeinate -i python3 app.py
else
  python3 app.py
fi
