#!/usr/bin/env bash
# Build release artifacts into dist/:
#   texlite-server-<ver>.tar.gz   server code + install.sh + systemd unit + INSTALL.md + self-check
#   texlite-<ver>-py3-none-any.whl client (and server) package for pip install
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
VER=$($PY -c "import texlite; print(texlite.__version__)")
rm -rf dist && mkdir -p dist/staging
S="dist/staging/texlite-server-$VER"
mkdir -p "$S/texlite/server"
cp texlite/__init__.py texlite/common.py "$S/texlite/"
cp texlite/server/*.py "$S/texlite/server/"
cp deploy/install.sh deploy/uninstall.sh deploy/texlite-server.service deploy/INSTALL.md deploy/selfcheck.py "$S/"
cp -R deploy/selfcheck "$S/selfcheck"
chmod +x "$S/install.sh" "$S/uninstall.sh" "$S/selfcheck.py"
find "$S" -name __pycache__ -prune -exec rm -rf {} +
COPYFILE_DISABLE=1 tar -C dist/staging -czf "dist/texlite-server-$VER.tar.gz" "texlite-server-$VER"

$PY scripts/make_wheel.py dist >/dev/null
rm -rf dist/staging build texlite.egg-info
ls -la dist
