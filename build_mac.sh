#!/bin/bash
set -e
cd "$(dirname "$0")"
python3 -m pip install --upgrade pip pyinstaller -r requirements_mac.txt
pyinstaller --noconfirm --windowed --name PCRemote \
  --add-data "index.html:." \
  --add-data "CHANGELOG.json:." \
  --add-data "PRIVACY.md:." \
  --add-data "SECURITY.md:." \
  app.py
echo "Built: dist/PCRemote.app"
