#!/bin/sh
set -eu

export HOME=/config/home

mkdir -p /config/home /config/lockdown /config/secrets
chmod 700 /config/secrets

# Debian's usbmuxd package creates /var/lib/lockdown as a real directory;
# remove it first so ln -sfn replaces it cleanly instead of nesting inside.
if [ -d /var/lib/lockdown ] && [ ! -L /var/lib/lockdown ]; then
  rm -rf /var/lib/lockdown
fi
ln -sfn /config/lockdown /var/lib/lockdown

cmd="${1:-}"
case "$cmd" in
  serve)
    if [ ! -S /var/run/usbmuxd ] && [ -d /dev/bus/usb ] && command -v usbmuxd >/dev/null 2>&1; then
      (
        while true; do
          rm -f /var/run/usbmuxd /var/run/usbmuxd.pid
          usbmuxd -f || true
          rm -f /var/run/usbmuxd /var/run/usbmuxd.pid
          sleep 1
        done
      ) &
    fi
    ;;
  pair|enable-encryption|usb-backup)
    if [ ! -S /var/run/usbmuxd ] && [ -d /dev/bus/usb ] && command -v usbmuxd >/dev/null 2>&1; then
      usbmuxd >/dev/null 2>&1 || true
    fi
    ;;
esac

exec ios-backup-vault "$@"
