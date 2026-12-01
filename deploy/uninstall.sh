#!/usr/bin/env bash
# TeXLite server uninstaller (run as root). Installed copy: /opt/texlite/uninstall.sh
#
#   uninstall.sh [--purge-packages] [--keep-data] [--dry-run] [-y]
#
#   (default)          stop + remove the service, code (/opt/texlite), data (/var/lib/texlite),
#                      token (/etc/texlite) and the 'texlite' system user
#   --purge-packages   also remove the packages install.sh added (TeX Live, latexmk, biber, poppler …,
#                      including pulled-in dependencies), only where no other installed software still
#                      needs them, and clear the package-manager download cache
#   --keep-data        keep /var/lib/texlite and /etc/texlite (token, package record) for a reinstall
#   --dry-run          print the plan and the commands, change nothing
#   -y                 do not ask for confirmation
set -euo pipefail

main() {
  local PURGE=0 KEEP=0 DRY=0 YES=0
  for arg in "$@"; do
    case "$arg" in
      --purge-packages) PURGE=1 ;;
      --keep-data) KEEP=1 ;;
      --dry-run) DRY=1 ;;
      -y|--yes) YES=1 ;;
      -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
      *) echo "unknown option: $arg" >&2; exit 2 ;;
    esac
  done
  [ "$(id -u)" = 0 ] || [ "$DRY" = 1 ] || { echo "please run as root: sudo $0 $*" >&2; exit 1; }

  local STATE=${TEXLITE_STATE_DIR:-/etc/texlite}   # override only for testing
  local REC=$STATE/installed-packages UNIT=/etc/systemd/system/texlite-server.service
  local PM=none
  if command -v dpkg-query >/dev/null && command -v apt-get >/dev/null; then PM=apt
  elif command -v rpm >/dev/null && command -v dnf >/dev/null; then PM=dnf; fi

  run() { if [ "$DRY" = 1 ]; then printf '  + %s\n' "$*"; else "$@"; fi; }
  size_of() { [ -e "$1" ] && du -sh "$1" 2>/dev/null | cut -f1 || echo "-"; }
  is_installed() {
    if [ "$PM" = apt ]; then dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q "install ok installed"
    else rpm -q "$1" >/dev/null 2>&1; fi
  }

  # ---- packages that install.sh recorded and that are still installed ----------------------
  local -a PKGS=()
  if [ "$PURGE" = 1 ] && [ -s "$REC" ] && [ "$PM" != none ]; then
    while IFS= read -r p; do
      [ -n "$p" ] && is_installed "$p" && PKGS+=("$p")
    done < "$REC"
  fi
  local PKG_MB=0
  if [ "${#PKGS[@]}" -gt 0 ]; then
    if [ "$PM" = apt ]; then
      PKG_MB=$(dpkg-query -W -f='${Installed-Size}\n' "${PKGS[@]}" 2>/dev/null | awk '{s+=$1} END {printf "%d", s/1024}')
    else
      PKG_MB=$(rpm -q --qf '%{SIZE}\n' "${PKGS[@]}" 2>/dev/null | awk '{s+=$1} END {printf "%d", s/1048576}')
    fi
  fi

  # ---- plan --------------------------------------------------------------------------------
  echo "TeXLite uninstall plan:"
  echo "  - service texlite-server        stop, disable, remove unit"
  echo "  - /opt/texlite (code)           $(size_of /opt/texlite)"
  if [ "$KEEP" = 0 ]; then
    echo "  - /var/lib/texlite (data/cache) $(size_of /var/lib/texlite)"
    echo "  - /etc/texlite (token, record)"
    echo "  - system user 'texlite'"
  else
    echo "  (keeping /var/lib/texlite, /etc/texlite and user 'texlite')"
  fi
  if [ "$PURGE" = 1 ]; then
    if [ "$PM" = none ]; then
      echo "  ! no apt/dnf found — remove TeX Live packages manually"
    elif [ ! -s "$REC" ]; then
      echo "  ! no package record ($REC) — this server was installed by an older install.sh or with"
      echo "    --skip-packages. Not removing packages automatically; to do it by hand on Debian/Ubuntu:"
      echo "      sudo apt-get purge 'texlive*' latexmk biber && sudo apt-get autoremove --purge && sudo apt-get clean"
    else
      echo "  - packages added by install.sh: ${#PKGS[@]} still installed, ~${PKG_MB} MB"
      echo "    (any that other installed software depends on are kept)"
      echo "  - package download cache        $( [ "$PM" = apt ] && size_of /var/cache/apt/archives || size_of /var/cache/dnf )"
    fi
  else
    echo "  (TeX Live and other packages are kept; add --purge-packages to remove them)"
  fi

  if [ "$DRY" = 0 ] && [ "$YES" = 0 ]; then
    read -r -p "Proceed? [y/N] " ans
    case "$ans" in y|Y|yes|YES) ;; *) echo "aborted"; exit 1 ;; esac
  fi
  [ "$DRY" = 1 ] && echo && echo "dry run — commands that would be executed:"
  local FREE_BEFORE
  FREE_BEFORE=$(df -Pk / | awk 'NR==2 {print $4}')

  # ---- service, code, data, user ------------------------------------------------------------
  if command -v systemctl >/dev/null; then
    run systemctl disable --now texlite-server 2>/dev/null || true
  fi
  run rm -f "$UNIT"
  command -v systemctl >/dev/null && { run systemctl daemon-reload || true; }
  run rm -rf /opt/texlite

  # ---- packages (before deleting the record) --------------------------------------------------
  if [ "${#PKGS[@]}" -gt 0 ]; then
    export DEBIAN_FRONTEND=noninteractive
    if [ "$PM" = apt ]; then
      # Mark our packages as automatically installed, then purge only those apt now sees as
      # unneeded and that we installed — other software keeps whatever it depends on.
      run apt-mark auto "${PKGS[@]}"
      local -a DROP=()
      if [ "$DRY" = 0 ]; then
        local mine
        mine=$(printf '%s\n' "${PKGS[@]}")
        while IFS= read -r p; do
          [ -n "$p" ] && printf '%s\n' "$mine" | grep -Fxq -- "$p" && DROP+=("$p")
        done < <(apt-get -s autoremove --purge 2>/dev/null | awk '/^(Purg|Remv) /{print $2}' | sed 's/:.*//')
        if [ "${#DROP[@]}" -lt "${#PKGS[@]}" ]; then
          echo "  keeping $(( ${#PKGS[@]} - ${#DROP[@]} )) package(s) that other installed software still needs"
        fi
      fi
      if [ "$DRY" = 1 ]; then
        run apt-get purge -y "<packages from $REC that no other package needs>"
      elif [ "${#DROP[@]}" -gt 0 ]; then
        run apt-get purge -y "${DROP[@]}"
      fi
      run apt-get clean
    else
      if dnf mark --help 2>&1 | grep -q dependency; then run dnf mark dependency "${PKGS[@]}"
      else run dnf mark remove "${PKGS[@]}"; fi
      run dnf autoremove -y
      run dnf clean packages
    fi
  fi

  if [ "$KEEP" = 0 ]; then
    run rm -rf /var/lib/texlite "$STATE"
    if id texlite >/dev/null 2>&1; then run userdel texlite || true; fi
  fi

  if [ "$DRY" = 0 ]; then
    local FREE_AFTER
    FREE_AFTER=$(df -Pk / | awk 'NR==2 {print $4}')
    echo "TeXLite removed. Freed about $(( (FREE_AFTER - FREE_BEFORE) / 1024 )) MB on /."
  fi
}

main "$@"
