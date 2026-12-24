#!/bin/sh
# Invoked by python.cmd. Keep diagnostics off stdout (hooks and MCP use JSON).
set -eu
unset PYTHONHOME PYTHONPATH
export PYTHONUTF8=1 PYTHONNOUSERSITE=1
build=3.12.16+20261215
case "$(uname -s)-$(uname -m)" in
  Darwin-arm64) target=aarch64-apple-darwin; hash=608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255 ;;
  Darwin-x86_64) target=x86_64-apple-darwin; hash=c6383b7e07bfda82bde259e716b1a66b57e794601bc883c4a60a14d5685fa995 ;;
  Linux-x86_64) target=x86_64-unknown-linux-gnu; hash=482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad ;;
  Linux-aarch64|Linux-arm64) target=aarch64-unknown-linux-gnu; hash=377068f63325422b75679c9c1b3f9a73d5630ea545b289cfe4bc6b969dfd1c20 ;;
  MINGW*|MSYS*|CYGWIN*) exec cmd.exe //d //c "$(cygpath -w "$(dirname "$0")/python.cmd")" "$@" ;;
  *) target=unsupported ;;
esac
root=${PLEXUS_RUNTIME_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/plexus/runtime}
dest=$root/$build-$target
exe=$dest/bin/python3
if [ ! -x "$exe" ] && [ "${PLEXUS_MANAGED_PYTHON:-}" != 1 ]; then
  for candidate in python3 python; do
    command -v "$candidate" >/dev/null 2>&1 || continue
    # Apple's developer-tools stub may open an interactive installer.
    if [ "$(command -v "$candidate")" = /usr/bin/python3 ] && [ "$(uname -s)" = Darwin ]; then continue; fi
    if "$candidate" -I -c 'import ssl, sys, tomllib; sys.exit(sys.version_info < (3,11))' 2>/dev/null; then
      exec "$candidate" "$@"
    fi
  done
fi
if [ "$target" = unsupported ]; then
  echo "Плексус не нашёл Python 3.11+ и готовую сборку для этой платформы." >&2
  exit 1
fi
if [ ! -x "$exe" ]; then
  oldmask=$(umask)
  umask 077
  mkdir -p "$root"
  tmp=$(mktemp -d "$root/.download.XXXXXXXX")
  trap 'rm -rf "$tmp"' EXIT
  url="https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-$build-$target-install_only_stripped.tar.gz"
  if command -v curl >/dev/null; then
    curl -q -fsSL --retry 2 --connect-timeout 10 --max-time 120 "$url" -o "$tmp/python.tar.gz"
  else
    wget -q --timeout=30 --tries=2 -O "$tmp/python.tar.gz" "$url"
  fi
  if command -v sha256sum >/dev/null; then
    actual=$(sha256sum < "$tmp/python.tar.gz")
  else
    actual=$(shasum -a 256 < "$tmp/python.tar.gz")
  fi
  [ "${actual%% *}" = "$hash" ] || { echo "Плексус: SHA-256 архива Python не совпадает." >&2; exit 1; }
  tar -xzf "$tmp/python.tar.gz" -C "$tmp"
  "$tmp/python/bin/python3" -I -c 'import ssl, tomllib'
  # rename() never nests a competing download inside the installed runtime.
  "$tmp/python/bin/python3" -I -c '
import os, sys
try:
    os.rename(sys.argv[1], sys.argv[2])
except OSError:
    if not os.access(sys.argv[2] + "/bin/python3", os.X_OK):
        raise
' "$tmp/python" "$dest"
  rm -rf "$tmp"
  trap - EXIT
  umask "$oldmask"
fi
if [ -z "${SSL_CERT_FILE:-}" ] && [ -f /etc/ssl/cert.pem ]; then export SSL_CERT_FILE=/etc/ssl/cert.pem; fi
exec "$exe" "$@"
