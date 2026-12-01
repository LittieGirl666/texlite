#!/usr/bin/env bash
# TeXLite server installer (run as root from the unpacked texlite-server-<ver> directory).
#   ./install.sh [--tex=full|medium|none] [--port=7700] [--sandbox=strict|relaxed] [--allow-read=DIR ...] [--skip-packages]
# Re-running upgrades the code and restarts the service; token and data are kept.
set -euo pipefail

TEX=full; PORT=7700; SANDBOX=strict; SKIP_PKG=0; ALLOW=""; APTOPTS=""
for arg in "$@"; do
  case "$arg" in
    --tex=*) TEX="${arg#*=}" ;;
    --port=*) PORT="${arg#*=}" ;;
    --sandbox=*) SANDBOX="${arg#*=}" ;;
    --allow-read=*) ALLOW="$ALLOW --allow-read ${arg#*=}" ;;
    --skip-packages) SKIP_PKG=1 ;;
    -h|--help) sed -n '2,5p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done
[ "$(id -u)" = 0 ] || { echo "please run as root (sudo ./install.sh)" >&2; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
say() { printf '\n\033[35m✿ %s\033[0m\n' "$*"; }
STATE=/etc/texlite
install -d -m 755 "$STATE"
# Record packages that this run newly installs (incl. pulled-in dependencies) so uninstall.sh
# can remove exactly those later — never anything that was on the system before.
pkg_list() { if command -v dpkg-query >/dev/null; then dpkg-query -W -f='${Package}\n' 2>/dev/null; else rpm -qa --qf '%{NAME}\n' 2>/dev/null; fi | sort -u; }
record_new_pkgs() {  # $1 = file with the package list taken before installing
  pkg_list | comm -13 "$1" - > "$1.new" || true
  { cat "$1.new"; cat "$STATE/installed-packages" 2>/dev/null || true; } | sed '/^$/d' | sort -u > "$STATE/installed-packages.tmp"
  mv "$STATE/installed-packages.tmp" "$STATE/installed-packages"
  echo "  recorded $(wc -l < "$1.new" | tr -d ' ') newly installed packages in $STATE/installed-packages"
  rm -f "$1" "$1.new"
}

# ---- 1. packages -----------------------------------------------------------------------
if [ "$SKIP_PKG" = 0 ]; then
  say "installing packages (TeX: $TEX)"
  if command -v apt-get >/dev/null; then
    case "$TEX" in
      full)   TEXPKGS="texlive-full" ;;
      # medium = what papers typically need, without docs or the large font collections:
      #   LaTeX core + common/extra packages, journal & conference classes (IEEEtran, acmart, elsarticle …),
      #   TikZ/pgfplots, science (siunitx, algorithms …), BibTeX/natbib + biblatex/biber,
      #   XeLaTeX/LuaLaTeX (fontspec), Chinese via ctex/xeCJK with the bundled Fandol fonts,
      #   standard fonts (Times/Helvetica/Palatino clones, Latin Modern, cm-super).
      medium) TEXPKGS="texlive-latex-base texlive-latex-recommended texlive-latex-extra texlive-publishers
                       texlive-pictures texlive-science texlive-bibtex-extra biber
                       texlive-xetex texlive-luatex texlive-lang-chinese texlive-lang-cjk
                       texlive-fonts-recommended lmodern cm-super-minimal"
              APTOPTS="--no-install-recommends" ;;
      none)   TEXPKGS="" ;;
      *) echo "--tex must be full|medium|none" >&2; exit 2 ;;
    esac
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -q
    BEFORE=$(mktemp); pkg_list > "$BEFORE"
    # shellcheck disable=SC2086
    apt-get install -y -q $APTOPTS python3 latexmk poppler-utils $TEXPKGS
    record_new_pkgs "$BEFORE"
  elif command -v dnf >/dev/null; then
    case "$TEX" in
      full)   TEXPKGS="texlive-scheme-full" ;;
      medium) TEXPKGS="texlive-scheme-medium texlive-ctex texlive-biblatex biber texlive-xetex texlive-luatex" ;;
      none)   TEXPKGS="" ;;
    esac
    BEFORE=$(mktemp); pkg_list > "$BEFORE"
    # shellcheck disable=SC2086
    dnf install -y python3 latexmk poppler-utils texlive-synctex $TEXPKGS
    record_new_pkgs "$BEFORE"
  else
    echo "No apt-get/dnf found. Install python3 (>=3.8), TeX Live (latexmk, synctex) and poppler-utils," >&2
    echo "then rerun with --skip-packages." >&2
    exit 1
  fi
fi
command -v python3 >/dev/null || { echo "python3 not found" >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' || { echo "python3 >= 3.8 required" >&2; exit 1; }
command -v latexmk >/dev/null || echo "WARNING: latexmk not on PATH — compiles will fail until TeX Live is installed" >&2

# ---- 2. user, code, data -------------------------------------------------------------------
say "installing code to /opt/texlite, data in /var/lib/texlite"
id texlite >/dev/null 2>&1 || useradd --system --home-dir /var/lib/texlite --shell /usr/sbin/nologin texlite
install -d -o texlite -g texlite -m 750 /var/lib/texlite /var/lib/texlite/home
install -d -m 755 /opt/texlite
rm -rf /opt/texlite/texlite.new
cp -R "$HERE/texlite" /opt/texlite/texlite.new
rm -rf /opt/texlite/texlite && mv /opt/texlite/texlite.new /opt/texlite/texlite
find /opt/texlite -name __pycache__ -prune -exec rm -rf {} +
install -m 755 "$HERE/uninstall.sh" /opt/texlite/uninstall.sh

# ---- 3. token ----------------------------------------------------------------------------
install -d -m 750 -o root -g texlite /etc/texlite
chmod 750 /etc/texlite && chown root:texlite /etc/texlite
[ -f /etc/texlite/installed-packages ] && chmod 644 /etc/texlite/installed-packages
if [ ! -s /etc/texlite/token ]; then
  python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > /etc/texlite/token
  say "generated new token in /etc/texlite/token"
fi
chown root:texlite /etc/texlite/token && chmod 640 /etc/texlite/token

# ---- 4. systemd ----------------------------------------------------------------------------
say "installing systemd unit (127.0.0.1:$PORT, sandbox=$SANDBOX)"
EXTRA="$ALLOW"; [ "$SANDBOX" = relaxed ] && EXTRA="$EXTRA --sandbox relaxed"
sed -e "s/@PORT@/$PORT/" -e "s|@EXTRA@|$EXTRA|" "$HERE/texlite-server.service" > /etc/systemd/system/texlite-server.service
systemctl daemon-reload
systemctl enable texlite-server >/dev/null
systemctl restart texlite-server

# ---- 5. self-check ----------------------------------------------------------------------------
say "self-check"
for _ in $(seq 50); do
  python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$PORT/ping', timeout=1)" 2>/dev/null && break
  sleep 0.2
done
set +e
python3 "$HERE/selfcheck.py" --port "$PORT" --token-file /etc/texlite/token --dir "$HERE/selfcheck"
RC=$?
set -e

say "done"
echo "  service : systemctl status texlite-server   (logs: journalctl -u texlite-server -f)"
echo "  listen  : 127.0.0.1:$PORT (not exposed; clients connect through an SSH tunnel)"
echo "  remove  : sudo /opt/texlite/uninstall.sh [--purge-packages]"
echo "  token   : $(cat /etc/texlite/token)"
echo "  on your laptop:"
echo "    texlite remote add myhost --ssh <user>@$(hostname -f 2>/dev/null || hostname) --token <token above>"
[ "$RC" = 0 ] || echo "  ! self-check reported problems above (pdflatex is required; xelatex/biber are optional)"
exit "$RC"
