#!/usr/bin/env bash
# One-time download of pinned frontend libraries into texlite/client/web/vendor/.
# Re-run only when bumping versions; the results are committed to the repo.
set -euo pipefail
cd "$(dirname "$0")/.."
V=texlite/client/web/vendor
CM=5.65.16
PDFJS=4.4.168
CDN=https://cdnjs.cloudflare.com/ajax/libs

fetch() { mkdir -p "$(dirname "$2")"; curl -fsSL "$1" -o "$2"; echo "  $2"; }

echo "CodeMirror $CM"
for f in codemirror.min.js codemirror.min.css \
         mode/stex/stex.min.js \
         addon/search/searchcursor.min.js addon/search/search.min.js \
         addon/dialog/dialog.min.js addon/dialog/dialog.min.css \
         addon/selection/active-line.min.js addon/edit/matchbrackets.min.js \
         addon/search/jump-to-line.min.js; do
  fetch "$CDN/codemirror/$CM/$f" "$V/codemirror/$f"
done

echo "PDF.js $PDFJS"
for f in pdf.min.mjs pdf.worker.min.mjs; do
  fetch "$CDN/pdf.js/$PDFJS/$f" "$V/pdfjs/$f"
done

cat > "$V/VERSIONS" <<EOF
codemirror $CM  (MIT)  $CDN/codemirror/$CM/
pdf.js     $PDFJS  (Apache-2.0)  $CDN/pdf.js/$PDFJS/
EOF
echo done
