#!/usr/bin/env bash
# Open the actual Fanqie page for manual verification through a loopback SSH tunnel.
set -euo pipefail

wal_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
wal_runtime="${WAL_FANQIE_RUNTIME:-${PLAYWRIGHT_BROWSERS_PATH:-$HOME/.cache/ms-playwright}}"
wal_profile="$wal_root/config/fanqie-browser"
wal_browser=("$wal_runtime"/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell)
if [[ ! -x "${wal_browser[0]}" ]]; then
    wal_browser=("$wal_runtime"/browsers/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell)
fi
if [[ ${#wal_browser[@]} != 1 || ! -x "${wal_browser[0]}" ]]; then
    printf '%s\n' 'Fanqie Chromium runtime not found.' >&2
    exit 1
fi
umask 077
mkdir -p "$wal_profile"
if [[ -f "$wal_runtime/fonts.conf" ]]; then export FONTCONFIG_FILE="$wal_runtime/fonts.conf"; fi
if [[ -d "$wal_runtime/libs/usr/lib/x86_64-linux-gnu" ]]; then
    export LD_LIBRARY_PATH="$wal_runtime/libs/usr/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
exec timeout --signal=TERM 15m "${wal_browser[0]}" --no-sandbox --disable-dev-shm-usage \
    --user-data-dir="$wal_profile" --remote-debugging-address=127.0.0.1 \
    --remote-debugging-port=18767 --window-size=1200,900 \
    'https://fanqienovel.com/main/writer/home'
