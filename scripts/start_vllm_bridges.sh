#!/usr/bin/env bash
# Sobe os bridges on-demand da DGX Spark:
#   :8011 -> qwen3.8-27b-nvfp4 (Apply/visao), hibernacao apos 2h
#   :8012 -> qwen3-8b-nvfp4    (classificacao), hibernacao apos 1h
# Os vLLM reais ficam em :8111/:8112 e so existem durante o uso.
set -euo pipefail

BASE=/home/addam/ia-job-agent
LOGDIR=/home/addam/migramovil/logs
mkdir -p "$LOGDIR"

for session in primary_bridge runner_bridge vllm_qwen3_8b_awq vllm_qwen3_8b_nvfp4; do
  tmux kill-session -t "$session" 2>/dev/null || true
done
for port in 8011 8012 8013 8111 8112; do
  pkill -f "vllm.entrypoints.openai.api_server.*--port $port" 2>/dev/null || true
done
sleep 5

tmux new-session -d -s primary_bridge "env \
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

for port in 8011 8012; do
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
    echo "ERROR: bridge :$port nao subiu" >&2
    if [ "$port" = "8011" ]; then
      tail -n 60 "$LOGDIR/primary_bridge.log" >&2 || true
    else
      tail -n 60 "$LOGDIR/runner_bridge.log" >&2 || true
    fi
    exit 1
  fi
done
