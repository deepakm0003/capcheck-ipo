#!/bin/sh
# Runs every evaluation again. Usage: sh scripts/evaluate.sh FOLDER_OF_PDFS [RESULTS_FOLDER]
# A prospectus is matched to its answer key by its SHA-256, so file names do not matter and a
# PDF without a key is left out. The PDFs and the results stay outside the repository.
set -eu
DOCS=${1:?give the folder that holds the prospectuses}
OUT=${2:-../../results}
PY=python
for p in .venv/Scripts/python.exe .venv/bin/python; do [ -x "$p" ] && PY=$p; done
export PYTHONUTF8=1
mkdir -p "$OUT"
echo "1. Accuracy against the answer keys"
"$PY" -m capcheck.evaluation.benchmark --docs "$DOCS" --out "$OUT/accuracy"
echo "2. Anchor investor backtest"
"$PY" -m capcheck.evaluation.backtest --out "$OUT/backtest"
echo "3. Reading speed, first PDF in the folder, one worker"
for f in "$DOCS"/*.pdf; do "$PY" -m capcheck.evaluation.speed --doc "$f" --workers 1 --out "$OUT/speed"; break; done
echo "Results are in $OUT"
