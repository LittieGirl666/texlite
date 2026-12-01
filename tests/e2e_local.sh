#!/usr/bin/env bash
# End-to-end on one machine: server (simulated remote) + client daemon + MCP probe.
#   tests/e2e_local.sh            # real TeX (needs latexmk on PATH, e.g. BasicTeX/TeX Live)
#   FAKE_TEX=1 tests/e2e_local.sh # fake toolchain from tests/fake_tex (no TeX needed)
set -euo pipefail
cd "$(dirname "$0")/.."
REPO=$(pwd)
PY=${PYTHON:-python3}
WORK=$(mktemp -d "${TMPDIR:-/tmp}/texlite-e2e.XXXXXX")
SPORT=${SPORT:-17700}
DPORT=${DPORT:-18765}
export TEXLITE_HOME="$WORK/home"
export PYTHONPATH="$REPO${PYTHONPATH:+:$PYTHONPATH}"
[ "${FAKE_TEX:-0}" = 1 ] && export PATH="$REPO/tests/fake_tex:$PATH"

cleanup() { kill ${SPID:-} ${DPID:-} 2>/dev/null || true; wait 2>/dev/null || true; [ "${KEEP:-0}" = 1 ] || rm -rf "$WORK"; }
trap cleanup EXIT

step() { printf '\n\033[35m== %s\033[0m\n' "$*"; }

step "start server on 127.0.0.1:$SPORT (data: $WORK/srv)"
$PY -m texlite.server --port "$SPORT" --data "$WORK/srv" --quiet > "$WORK/server.out" 2>&1 &
SPID=$!
for _ in $(seq 50); do curl -fs "http://127.0.0.1:$SPORT/ping" >/dev/null && break; sleep 0.2; done
head -1 "$WORK/server.out"
TOKEN=$(cat "$WORK/srv/token")

step "configure client remote"
$PY -m texlite remote add local --url "http://127.0.0.1:$SPORT" --token "$TOKEN"

step "headless compile of a copy of examples/demo"
cp -R examples/demo "$WORK/demo"
$PY -m texlite compile "$WORK/demo"
test -s "$WORK/demo/.texlite/out/main.pdf"

step "second compile (unchanged → cached)"
$PY -m texlite compile "$WORK/demo" | tail -2

step "start editor daemon on 127.0.0.1:$DPORT"
$PY -m texlite open "$WORK/demo" --port "$DPORT" --no-browser --mode classic > "$WORK/daemon.out" 2>&1 &
DPID=$!
for _ in $(seq 50); do curl -fs -o /dev/null "http://127.0.0.1:$DPORT/" && break; sleep 0.2; done
cat "$WORK/daemon.out"

step "MCP probe (simulated Claude Code client)"
$PY tests/mcp_probe.py --port "$DPORT"

step "browser API smoke: editor page + state + unauthorized"
LTOK=$($PY -c "import json,os;print(json.load(open(os.path.join(os.environ['TEXLITE_HOME'],'config.json')))['local_token'])")
curl -fs "http://127.0.0.1:$DPORT/" | grep -q "<title>" && echo "index.html ok"
code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$DPORT/api/state"); [ "$code" = 401 ] && echo "no cookie → 401 ok"
curl -fs -H "Authorization: Bearer $LTOK" "http://127.0.0.1:$DPORT/api/state" | $PY -c "import json,sys; s=json.load(sys.stdin); print('state ok:', s['workspace']['name'], s['config'])"
echo; echo "E2E OK"
