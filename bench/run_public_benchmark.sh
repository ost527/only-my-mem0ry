#!/bin/bash
# Reproduce docs/benchmark.md: public main vs v2 before the latency work vs the
# candidate, on one synthetic store, strictly one run at a time (interleaved order
# so slow drifts in background load hit every version alike).
#
#   bench/run_public_benchmark.sh [OUT_DIR] [CANDIDATE_REF]
#
# Needs the project venv (.venv) with the runtime deps. Never touches a real store:
# everything lives under OUT_DIR and a free localhost port. ~45 min on an M1 Max
# (most of it the one-time store build). Token counts (tiktoken) are a separate,
# optional step printed at the end.
set -u
cd "$(dirname "$0")/.."
OUT=${1:-/tmp/omm-public-benchmark}
CAND=${2:-HEAD}
PY=${PY:-.venv/bin/python}
mkdir -p "$OUT"
for v in main:b8463e2c27d8 v2pre:a057eab427d7 cand:$CAND; do
  name=${v%%:*}; ref=${v#*:}
  rm -rf "$OUT/src-$name" && mkdir -p "$OUT/src-$name"
  git archive "$ref" server | tar -x -C "$OUT/src-$name"
done
[ -f "$OUT/store/manifest.json" ] || \
  $PY bench/bench_e2e.py build --server-dir "$OUT/src-v2pre/server" --out "$OUT/store"
load() { uptime | sed 's/.*averages: //'; }
i=0
for v in main v2pre cand cand v2pre main; do
  i=$((i+1))
  $PY bench/bench_e2e.py run --server-dir "$OUT/src-$v/server" --store "$OUT/store" --label "$v" \
      --out "$OUT/e2e-$v-$i.json" --texts-out "$OUT/e2e-$v-$i-texts.json" >/dev/null 2>"$OUT/e2e-$v-$i.err"
  echo "e2e $i $v rc=$? load $(load)"
done
i=0
for v in main v2pre cand cand v2pre main; do
  i=$((i+1))
  $PY bench/bench_e2e.py run --server-dir "$OUT/src-$v/server" --store "$OUT/store" --label "$v-offline" \
      --offline --rounds 1 --conc-calls 2 --writes 3 --out "$OUT/off-$v-$i.json" >/dev/null 2>"$OUT/off-$v-$i.err"
  echo "offline $i $v rc=$? load $(load)"
done
for ds in main holdout holdout2; do
  for v in main v2pre cand; do
    modes=search,search_scoped,recall; [ "$v" = main ] && modes=search,search_scoped
    $PY bench/bench_recall.py run --server-dir "$OUT/src-$v/server" --dataset $ds --label "$v" \
        --modes $modes --reps 1 --out "$OUT/q-$ds-$v.json" >"$OUT/q-$ds-$v.log" 2>&1
    echo "quality $ds $v rc=$?"
  done
done
$PY bench/public_report.py --gen-broad "$OUT"
$PY bench/public_report.py "$OUT"
cat <<EOF

Optional measured token counts (tiktoken in a throwaway venv; XLM-R from the project venv):
  python3 -m venv /tmp/tok && /tmp/tok/bin/pip install tiktoken==0.12.0
  /tmp/tok/bin/python bench/public_report.py --count tiktoken "$OUT"
  $PY bench/public_report.py --count xlmr "$OUT"
  $PY bench/public_report.py "$OUT"
EOF
