#!/bin/bash
# LOCK_SSH_V1: only a computer whose key the box knows can log in; a password typed over the network never works.
# Matters most in a care home, where many strangers share the Wi-Fi the box is on.
#
#   sudo bash /opt/vigil-src/relay/lock_ssh.sh          turn it on (refuses if the box knows no key yet)
#   sudo bash /opt/vigil-src/relay/lock_ssh.sh --undo   passwords work again
#
# Keep this window open and log in from a second one before closing it.
set -euo pipefail
CONF="${VIGIL_SSHD_CONF:-/etc/ssh/sshd_config.d/01-vigil.conf}"      # 01: the first setting sshd reads wins
if [ -z "${VIGIL_SSHD_CONF:-}" ] && [ "$(id -u)" != 0 ]; then echo "Run with sudo."; exit 1; fi
reload() { [ -n "${VIGIL_SSHD_CONF:-}" ] || systemctl reload ssh; }
if [ "${1:-}" = "--undo" ]; then rm -f "${CONF:?}"; reload; echo "Passwords work again over the network."; exit 0; fi
KEYS="${VIGIL_KEYS:-$(getent passwd "${SUDO_USER:-vigil}" | cut -d: -f6)/.ssh/authorized_keys}"
if ! grep -qE '^(ssh-(ed25519|rsa)|ecdsa-sha2-|sk-)' "$KEYS" 2>/dev/null; then
  echo "This box knows no computer's key yet, so this would lock you out. On the Mac first:"
  echo "  ssh-copy-id $(id -un "${SUDO_USER:-0}" 2>/dev/null || echo vigil)@$(hostname).local"
  exit 1
fi
mkdir -p "$(dirname "$CONF")"
printf '%s\n' "# LOCK_SSH_V1 (relay/lock_ssh.sh)" "PasswordAuthentication no" "KbdInteractiveAuthentication no" "PermitRootLogin no" > "$CONF"
if [ -z "${VIGIL_SSHD_CONF:-}" ] && ! sshd -t; then rm -f "${CONF:?}"; echo "Not changed: the box's SSH settings did not check out."; exit 1; fi
reload
echo "Done: only computers with a known key can log in. Keep this window open and try it now from a second one."
