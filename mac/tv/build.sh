#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
APP="$ROOT/Wall.app"
mkdir -p "$APP/Contents/MacOS"
swiftc -O -parse-as-library "$ROOT/Wall.swift" -framework AppKit -framework CoreImage -framework AVFoundation -o "$APP/Contents/MacOS/Wall"
cat > "$APP/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleExecutable</key>
	<string>Wall</string>
	<key>CFBundleIdentifier</key>
	<string>com.zoro.tvwall</string>
	<key>CFBundleName</key>
	<string>TV Wall</string>
	<key>CFBundlePackageType</key>
	<string>APPL</string>
	<key>LSUIElement</key>
	<true/>
	<key>LSBackgroundOnly</key>
	<false/>
	<key>NSHighResolutionCapable</key>
	<true/>
</dict>
</plist>
EOF
chmod +x "$ROOT/tv" "$ROOT/bridge.py" "$APP/Contents/MacOS/Wall"
echo "built $APP"
