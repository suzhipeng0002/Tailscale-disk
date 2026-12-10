#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_NAME="Tailscale Disk.app"
APP_DIR="$PROJECT_DIR/$APP_NAME"
BIN_DIR="$APP_DIR/Contents/MacOS"
RES_DIR="$APP_DIR/Contents/Resources"

rm -rf "$APP_DIR"
mkdir -p "$BIN_DIR" "$RES_DIR"

# 1. Generate 1024x1024 PNG and build standard macOS AppIcon.icns
TMP_ICON_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_ICON_DIR"' EXIT
ICON_PNG="$TMP_ICON_DIR/icon_1024.png"
ICONSET_DIR="$TMP_ICON_DIR/AppIcon.iconset"
mkdir -p "$ICONSET_DIR"

swift "$PROJECT_DIR/macos_app/make_icon.swift" "$PROJECT_DIR/macos_app/icon_source.jpg" "$ICON_PNG"

for s in 16 32 128 256 512; do
  sips -z "$s" "$s" "$ICON_PNG" --out "$ICONSET_DIR/icon_${s}x${s}.png" >/dev/null
  s2=$((s * 2))
  sips -z "$s2" "$s2" "$ICON_PNG" --out "$ICONSET_DIR/icon_${s}x${s}@2x.png" >/dev/null
done

iconutil -c icns "$ICONSET_DIR" -o "$RES_DIR/AppIcon.icns"

# 2. Compile native macOS Swift app
swiftc \
  -O \
  -framework Cocoa \
  -framework WebKit \
  "$PROJECT_DIR/macos_app/main.swift" \
  -o "$BIN_DIR/TailscaleDisk"

# 3. Write Info.plist with CFBundleIconFile
cat > "$APP_DIR/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key>
  <string>Tailscale Disk</string>
  <key>CFBundleDisplayName</key>
  <string>Tailscale Disk</string>
  <key>CFBundleIdentifier</key>
  <string>local.tailscale.disk</string>
  <key>CFBundleVersion</key>
  <string>1.0.1</string>
  <key>CFBundleShortVersionString</key>
  <string>1.0.1</string>
  <key>CFBundleExecutable</key>
  <string>TailscaleDisk</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>NSAppTransportSecurity</key>
  <dict>
    <key>NSAllowsLocalNetworking</key>
    <true/>
  </dict>
  <key>TailscaleDiskProjectDir</key>
  <string>$PROJECT_DIR</string>
</dict>
</plist>
EOF

chmod +x "$BIN_DIR/TailscaleDisk"

# 4. Install to /Applications and touch bundle to refresh macOS icon cache
rm -rf "/Applications/$APP_NAME"
cp -R "$APP_DIR" "/Applications/$APP_NAME"
touch "/Applications/$APP_NAME"

echo "Built:     $APP_DIR"
echo "Installed: /Applications/$APP_NAME"
