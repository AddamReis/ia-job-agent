#!/usr/bin/env bash
# Sobe os bridges on-demand da DGX Spark:
#   :8011 -> qwen3.8-27b-nvfp4 (Apply/visao), hibernacao apos 2h
#   :8012 -> qwen3-8b-nvfp4    (classificacao), hibernacao apos 1h
# Os vLLM reais ficam em :8111/:8112 e so existem durante o uso.
set -euo pipefail

BASE=/home/addam/ia-job-agent
LOGDIR=/home/addam/migramovil/logs
# Triton recompila cuda_utils.c quando o cache e invalidado; os headers do
# Python 3.12 nao estao em /usr/include (sem sudo), mas foram staged aqui.
PY_INC=/home/addam/pyheaders/usr/include/python3.12:/home/addam/pyheaders/usr/include/aarch64-linux-gnu/python3.12:/home/addam/pyheaders/usr/include
TAIL_IP=$(ip -4 -o addr show 2>/dev/null | awk '$4 ~ /^100\./ {split($4,a,"/"); print a[1]; exit}')
[ -n "$TAIL_IP" ] || TAIL_IP=127.0.0.1
mkdir -p "$LOGDIR"

for session in primary_bridge runner_bridge model_gateway pwa_tailscale vllm_qwen3_8b_nvfp4; do
  tmux kill-session -t "$session" 2>/dev/null || true
done
for port in 8011 8012 8013 8111 8112; do
  pkill -f "vllm.entrypoints.openai.api_server.*--port $port" 2>/dev/null || true
done
sleep 5

tmux new-session -d -s primary_bridge "env \
  CPATH=$PY_INC \
  BRIDGE_NAME=primary \
  BRIDGE_PORT=8011 \
  BRIDGE_UPSTREAM_PORT=8111 \
  BRIDGE_MODEL=/home/addam/models/qwen3.8-27b-nvfp4 \
  BRIDGE_SERVED=qwen3.8-27b-nvfp4 \
  BRIDGE_IDLE_SECONDS=7200 \
  BRIDGE_START_TIMEOUT=900 \
  BRIDGE_MAX_MODEL_LEN=262144 \
  BRIDGE_MAX_NUM_SEQS=4 \
  BRIDGE_GPU_MEM_UTIL=0.55 \
  BRIDGE_LOG=$LOGDIR/qwen3.8-27b-nvfp4-bridge.log \
  python3 $BASE/scripts/vllm_bridge.py > '$LOGDIR/primary_bridge.log' 2>&1"

tmux new-session -d -s runner_bridge "env \
  CPATH=$PY_INC \
  BRIDGE_NAME=runner \
  BRIDGE_PORT=8012 \
  BRIDGE_UPSTREAM_PORT=8112 \
  BRIDGE_MODEL=/home/addam/models/qwen3-8b-nvfp4 \
  BRIDGE_SERVED=qwen3-8b-nvfp4 \
  BRIDGE_IDLE_SECONDS=3600 \
  BRIDGE_START_TIMEOUT=600 \
  BRIDGE_MAX_MODEL_LEN=16384 \
  BRIDGE_MAX_NUM_SEQS=4 \
  BRIDGE_GPU_MEM_UTIL=0.10 \
  BRIDGE_EXTRA_ARGS='--attention-backend TRITON_ATTN' \
  BRIDGE_LOG=$LOGDIR/qwen3-8b-nvfp4.log \
  python3 $BASE/scripts/vllm_bridge.py > '$LOGDIR/runner_bridge.log' 2>&1"

# Gateway unico: wake padronizado + aliases de modelo para qualquer app.
tmux new-session -d -s model_gateway "env \
  GW_HOST=0.0.0.0 \
  GW_PORT=8000 \
  python3 $BASE/scripts/model_gateway.py > '$LOGDIR/model_gateway.log' 2>&1"

# PWA do agente escuta em 127.0.0.1:8765; expoe no IP do Tailscale sem SSH.
tmux new-session -d -s pwa_tailscale "env \
  FWD_LISTEN_HOST=$TAIL_IP \
  FWD_LISTEN_PORT=8765 \
  FWD_TARGET_HOST=127.0.0.1 \
  FWD_TARGET_PORT=8765 \
  python3 $BASE/scripts/tcp_forward.py > '$LOGDIR/pwa_tailscale.log' 2>&1"

for port in 8011 8012 8000; do
  ready=0
  for _ in $(seq 1 30); do
    if curl -sf --max-time 2 "http://127.0.0.1:$port/healthz" >/dev/null 2>&1; then
      echo "bridge :$port ready"
      ready=1
      break
    fi
    sleep 1
  done
  if [ "$ready" -ne 1 ]; then
    echo "ERROR: servico :$port nao subiu" >&2
    case "$port" in
      8011) tail -n 60 "$LOGDIR/primary_bridge.log" >&2 || true ;;
      8012) tail -n 60 "$LOGDIR/runner_bridge.log" >&2 || true ;;
      8000) tail -n 60 "$LOGDIR/model_gateway.log" >&2 || true ;;
    esac
    exit 1
  fi
done

ready=0
for _ in $(seq 1 30); do
  if curl -sf --max-time 2 "http://$TAIL_IP:8765/" >/dev/null 2>&1; then
    echo "PWA $TAIL_IP:8765 ready"
    ready=1
    break
  fi
  sleep 1
done
if [ "$ready" -ne 1 ]; then
  echo "ERROR: PWA em $TAIL_IP:8765 nao subiu" >&2
  tail -n 60 "$LOGDIR/pwa_tailscale.log" >&2 || true
  exit 1
fi
