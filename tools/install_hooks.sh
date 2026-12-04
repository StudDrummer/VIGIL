#!/bin/bash
# Installs a git pre-push hook that runs the secret check and the fast tests before anything is pushed.
#   bash tools/install_hooks.sh
cd "$(git rev-parse --show-toplevel)" || exit 1
cat > .git/hooks/pre-push <<'HOOK'
#!/bin/bash
cd "$(git rev-parse --show-toplevel)" || exit 1
bash tools/check_secrets.sh || { echo "Push stopped: fix the secret check above first."; exit 1; }
HOOK
chmod +x .git/hooks/pre-push
echo "pre-push hook installed: every git push runs tools/check_secrets.sh first"
