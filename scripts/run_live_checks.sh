#!/usr/bin/env bash
# conccure-07  live 核验一键脚本：起 Sanic(14200, 独立临时库) →
#   ① correction_race.py      冲正并发双请求·双会话
#   ② reconcile_correction.py 凭证↔原日边跨表对账（HTTP 模式）
#   ③ verify_five_pages.py    五页顺序 + 甲乙路径端到端
#   ④ reconcile_correction.py 服务直连模式（含原生 SQL JOIN 留痕）
# 日志全部落到 scripts/live-logs/；结束自动停服。
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPTS="$ROOT/scripts"
LOGDIR="$SCRIPTS/live-logs"
mkdir -p "$LOGDIR"

PY="/tmp/ccvenv/bin/python"
if [ ! -x "$PY" ]; then PY="$(command -v python3)"; fi
echo "[runner] using python: $PY"
"$PY" -c "import sanic" 2>/dev/null || { echo "[runner] 警告：$PY 未安装 sanic，服务可能无法启动（可先 /tmp/ccvenv 安装 requirements）"; }

export CONCCURE_DATA="${CONCCURE_LIVE_DATA:-/tmp/cc-live-data}"
rm -rf "$CONCCURE_DATA"
mkdir -p "$CONCCURE_DATA"
export CONCCURE_PORT="${CONCCURE_PORT:-14200}"
export LAB_FRONTEND="$ROOT/frontend"
export PYTHONPATH="$ROOT/backend${PYTHONPATH:+:$PYTHONPATH}"
BASE="http://127.0.0.1:${CONCCURE_PORT}"

# 端口占用自检
if command -v ss >/dev/null 2>&1 && ss -ltn 2>/dev/null | grep -q ":${CONCCURE_PORT} "; then
  echo "[runner] 端口 ${CONCCURE_PORT} 已被占用，请先停掉旧服务或用 CONCCURE_PORT=xxxx 覆盖"
  exit 2
fi

echo "[runner] 启动 Sanic: $BASE  data=$CONCCURE_DATA"
( cd "$ROOT/backend" && exec "$PY" -m main ) >"$LOGDIR/server.log" 2>&1 &
SRV_PID=$!
cleanup() { kill "$SRV_PID" 2>/dev/null || true; wait "$SRV_PID" 2>/dev/null || true; }
trap cleanup EXIT

READY=0
for i in $(seq 1 80); do
  if curl -sf -o /dev/null "$BASE/login" 2>/dev/null; then READY=1; break; fi
  if ! kill -0 "$SRV_PID" 2>/dev/null; then
    echo "[runner] 服务进程提前退出，见 $LOGDIR/server.log"; tail -40 "$LOGDIR/server.log"; exit 2
  fi
  sleep 0.5
done
if [ "$READY" != "1" ]; then
  echo "[runner] 服务 40s 内未就绪，见 $LOGDIR/server.log"; tail -40 "$LOGDIR/server.log"; exit 2
fi
echo "[runner] 服务就绪"

RC=0

echo; echo "########## ① 并发双会话冲正脚本 ##########"
"$PY" "$SCRIPTS/correction_race.py" --base-url "$BASE" 2>&1 | tee "$LOGDIR/race.log"
[ "${PIPESTATUS[0]}" -eq 0 ] || { echo "[runner] race 失败"; RC=1; }

echo; echo "########## ② 跨表对账（HTTP 模式）##########"
"$PY" "$SCRIPTS/reconcile_correction.py" --base-url "$BASE" 2>&1 | tee "$LOGDIR/reconcile_http.log"
[ "${PIPESTATUS[0]}" -eq 0 ] || { echo "[runner] reconcile-http 失败"; RC=1; }

echo; echo "########## ③ 五页顺序 + 甲乙端到端 ##########"
"$PY" "$SCRIPTS/verify_five_pages.py" --base-url "$BASE" 2>&1 | tee "$LOGDIR/five_pages.log"
[ "${PIPESTATUS[0]}" -eq 0 ] || { echo "[runner] five-pages 失败"; RC=1; }

echo; echo "########## ④ 跨表对账（服务直连 + 原生 SQL JOIN）##########"
"$PY" "$SCRIPTS/reconcile_correction.py" --data-dir "$CONCCURE_DATA" 2>&1 | tee "$LOGDIR/reconcile_service.log"
[ "${PIPESTATUS[0]}" -eq 0 ] || { echo "[runner] reconcile-service 失败"; RC=1; }

echo;
if [ "$RC" -eq 0 ]; then
  echo "[runner] 全部 live 核验通过 ✅ 日志：$LOGDIR"
else
  echo "[runner] 存在失败项 ❌ 日志：$LOGDIR"
fi
exit "$RC"
