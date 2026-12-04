#!/bin/bash
# SECRETS_CHECK_V1: this repository is public. Run before every push (CI runs it on every push too):
#   bash tools/check_secrets.sh            check what git tracks
#   bash tools/install_hooks.sh            run it by itself before every git push
# Fails (exit 1) on: a private Tailscale address, the app's real Jetson address or key in place of the
# placeholders, private keys, cloud/API tokens, personal email addresses, .env / key / database files.
cd "$(dirname "$0")/.." && cd "$(git rev-parse --show-toplevel)" || exit 2
bad=0
hit() { echo "SECRET CHECK FAILED: $1"; echo "$2" | head -5 | sed 's/^/    /'; bad=1; }

# 1. Tailscale addresses (100.64.0.0/10), except the documentation example 100.64.0.10
out=$(git grep -nE '\b100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}\b' -- . ':!tools/check_secrets.sh' \
      | grep -v '100\.64\.0\.10\b')
[ -n "$out" ] && hit "a private Tailscale address is in the code (use your-jetson-ip)" "$out"

# 2. The app must ship the placeholders; deploy.sh puts the real values only into the Mac's copy
grep -q "const DEFAULT_IP    = 'your-jetson-ip'" ios-app/App.tsx || hit "ios-app/App.tsx DEFAULT_IP is not the placeholder your-jetson-ip" "$(grep -n 'const DEFAULT_IP' ios-app/App.tsx)"
grep -q "const VIGIL_KEY     = 'YOUR_VIGIL_API_KEY'" ios-app/App.tsx || hit "ios-app/App.tsx VIGIL_KEY is not the placeholder YOUR_VIGIL_API_KEY" "$(grep -n 'const VIGIL_KEY' ios-app/App.tsx | cut -c1-60)"

# 3. Keys and tokens
out=$(git grep -nE 'BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY|sk-ant-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{36}|xox[abpr]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{35}|vt_[A-Za-z0-9_-]{30,}|tskey-[A-Za-z0-9-]{20,}' -- . ':!tools/check_secrets.sh')
[ -n "$out" ] && hit "a private key or API token is in the code" "$out"

# 4. Personal email addresses (VIGIL's own addresses are fine)
out=$(git grep -nE '[A-Za-z0-9._%+-]+@(gmail|googlemail|icloud|me|outlook|hotmail|yahoo|proton|protonmail)\.(com|me)' -- . ':!tools/check_secrets.sh')
[ -n "$out" ] && hit "a personal email address is in the code" "$out"

# 5. Files that hold secrets or private data
out=$(git ls-files | grep -E '(^|/)\.env$|\.env\.|\.p8$|\.p12$|\.pem$|\.key$|\.mobileprovision$|(^|/)relay\.env$|vigil-relay\.env$|gateway\.db|feedback\.jsonl$' | grep -v '\.example$')
[ -n "$out" ] && hit "a secrets or private-data file is tracked by git" "$out"

if [ $bad = 0 ]; then echo "secret check: clean"; fi
exit $bad
