#!/bin/bash
# MAC_APP_V1: put the newest app code from GitHub main into the Mac's app folder, on the owner's Mac.
#   curl -fsSL https://raw.githubusercontent.com/StudDrummer/vigil/main/tools/mac_app.sh | bash
# Keeps this Mac's own address and key lines, keeps a copy of the old App.tsx, and changes nothing unless
# every check passes. It does not build: press Run or Archive in Xcode afterwards.
set -euo pipefail
APP="${VIGIL_APP:-$HOME/Documents/Coding/VIGIL/VIGILApp}"
SRC="${VIGIL_SRC:-https://raw.githubusercontent.com/StudDrummer/vigil/main/ios-app}"
PBX="$APP/ios/VIGILApp.xcodeproj/project.pbxproj"
stop() { echo "STOPPED, nothing was changed: $1"; exit 1; }
[ -f "$APP/App.tsx" ] && [ -f "$PBX" ] || stop "no VIGIL app in $APP"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
curl -fsSL "$SRC/App.tsx" -o "$T/new.tsx" || stop "could not download the app code"
for k in "const DEFAULT_IP " "const VIGIL_KEY "; do
  for f in "$APP/App.tsx" "$T/new.tsx"; do
    [ "$(grep -c "^$k" "$f")" = 1 ] || stop "expected one line starting '$k' in $f"
  done
done
awk '
  FNR == NR { if (/^const DEFAULT_IP /) ip = $0; if (/^const VIGIL_KEY /) key = $0; next }
  /^const DEFAULT_IP / { print ip; next }
  /^const VIGIL_KEY /  { print key; next }
  { print }' "$APP/App.tsx" "$T/new.tsx" > "$T/merged.tsx"
own() { grep -v "^const DEFAULT_IP \|^const VIGIL_KEY " "$1" | cksum; }
[ "$(own "$T/merged.tsx")" = "$(own "$T/new.tsx")" ] || stop "the merged file does not match GitHub"
if grep -q "^const DEFAULT_IP .*your-jetson-ip\|^const VIGIL_KEY .*YOUR_VIGIL_API_KEY" "$T/merged.tsx"; then
  stop "this Mac's App.tsx has no real address or key in it"
fi
B=$(sed -n "s/^const APP_VERSION .*(\([0-9][0-9]*\)).*/\1/p" "$T/new.tsx")
[ -n "$B" ] || stop "no build number in the new code"
sed "s/CURRENT_PROJECT_VERSION = [0-9][0-9]*;/CURRENT_PROJECT_VERSION = $B;/" "$PBX" > "$T/pbx"
[ "$(grep -c "CURRENT_PROJECT_VERSION = $B;" "$T/pbx")" -ge 1 ] || stop "no build number in the Xcode project"
mkdir -p "$APP/Claude outputs/before-build$B"
[ -f "$APP/Claude outputs/before-build$B/App.tsx" ] || cp "$APP/App.tsx" "$APP/Claude outputs/before-build$B/App.tsx"
cat "$T/merged.tsx" > "$APP/App.tsx"
cat "$T/pbx" > "$PBX"
echo "Ready: build $B is in $APP. Now press Run in Xcode."
