#!/bin/bash
# MAC_APP_V1: the Mac installer keeps the owner's two lines, sets the build number, and changes nothing on a bad input.
set -u
R="$(cd "$(dirname "$0")/.." && pwd)"; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "FAIL: $1"; exit 1; }
A="$T/My App"; mkdir -p "$A/ios/VIGILApp.xcodeproj" "$T/src"
cp "$R/ios-app/App.tsx" "$T/src/App.tsx"
old() { printf "old code\nconst DEFAULT_IP    = '10.0.0.9';\nconst VIGIL_KEY     = 'k&/\\\\1y';\nmore\n" > "$A/App.tsx"
        printf "CURRENT_PROJECT_VERSION = 7;\nx\nCURRENT_PROJECT_VERSION = 7;\n" > "$A/ios/VIGILApp.xcodeproj/project.pbxproj"; }
run() { VIGIL_APP="$A" VIGIL_SRC="file://$T/src" bash "$R/tools/mac_app.sh"; }
old; run > "$T/out" 2>&1 || fail "$(cat "$T/out")"
B=$(grep -o "'1.0 ([0-9]*)'" "$R/ios-app/App.tsx" | grep -o "([0-9]*)" | tr -d "()")
[ "$(grep -c "CURRENT_PROJECT_VERSION = $B;" "$A/ios/VIGILApp.xcodeproj/project.pbxproj")" = 2 ] || fail "build number"
grep -qF "const DEFAULT_IP    = '10.0.0.9';" "$A/App.tsx" || fail "address line lost"
grep -qF "const VIGIL_KEY     = 'k&/\\1y';" "$A/App.tsx" || fail "key line lost"
[ "$(diff "$A/App.tsx" "$R/ios-app/App.tsx" | grep -c '^<')" = 2 ] || fail "more than two lines differ"
grep -q "k&" "$T/out" && fail "the key was printed"
grep -q "old code" "$A/Claude outputs/before-build$B/App.tsx" || fail "no copy of the old file"
run > /dev/null 2>&1 || fail "second run"
grep -q "old code" "$A/Claude outputs/before-build$B/App.tsx" || fail "second run replaced the old copy"
for bad in missing_line placeholder no_download; do
  old
  case $bad in
    missing_line) sed -i.b '/VIGIL_KEY/d' "$A/App.tsx" ;;
    placeholder) sed -i.b "s/10.0.0.9/your-jetson-ip/" "$A/App.tsx" ;;
    no_download) mv "$T/src/App.tsx" "$T/src/away" ;;
  esac
  cp "$A/App.tsx" "$T/was"
  run > /dev/null 2>&1 && fail "$bad was accepted"
  cmp -s "$T/was" "$A/App.tsx" || fail "$bad changed the file"
  grep -q "= 7;" "$A/ios/VIGILApp.xcodeproj/project.pbxproj" || fail "$bad changed the build number"
done
echo ok
