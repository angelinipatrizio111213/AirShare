#!/bin/bash
# Crea AirShare.app e il DMG (si esegue su macOS, dalla cartella principale del progetto)
set -euo pipefail
ARCH="${1:-$(uname -m)}"
python3 -m pip install --quiet flet==1.0.4 flet-cli==1.0.4 flet-desktop==1.0.4 aiohttp zeroconf ifaddr pyinstaller pillow
flet pack airshare_app.py --name AirShare -y --icon mac/AirShare.png --distpath dist \
  --product-name AirShare --product-version 0.3.0 --bundle-id com.patrizioangelini.airshare
APP=dist/AirShare.app
PLIST="$APP/Contents/Info.plist"
# macOS chiede il permesso "rete locale": serve spiegare il perche'
plutil -replace NSLocalNetworkUsageDescription -string "AirShare usa la rete locale per trovare il telefono e scambiare file." "$PLIST"
plutil -replace NSBonjourServices -json '["_airshare._tcp"]' "$PLIST"
codesign --force --deep -s - "$APP"
rm -rf dmg && mkdir dmg
cp -R "$APP" dmg/
ln -s /Applications dmg/Applications
hdiutil create -volname AirShare -srcfolder dmg -ov -format UDZO "dist/AirShare-$ARCH.dmg"
