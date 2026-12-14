#!/usr/bin/env bash
# Sobe os bridges on-demand da DGX Spark:
#   :8011 -> primary (modelo definido em state/primary_model.env), hibernacao configuravel
#   :8012 -> qwen3-8b-nvfp4    (classificacao), hibernacao apos 1h
# Os vLLM reais ficam em :8111/:8112 e so existem durante o uso.
# Para trocar o modelo primary (27B -> 35B), edite APENAS:
#   /home/addam/migramovil/state/primary_model.env
# e reinicie este script. Nao e preciso caçar refs nos projetos.
set -euo pipefail

BASE=/home/addam/ia-job-agent
LOGDIR=/home/addam/migramovil/logs
PRIMARY_ENV_FILE="${PRIMARY_MODEL_ENV_FILE:-/home/addam/migramovil/state/primary_model.env}"
# Triton recompila cuda_utils.c quando o cache e invalidado; os headers do
# Python 3.12 nao estao em /usr/include (sem sudo), mas foram staged aqui.
PY_INC=/home/addam/pyheaders/usr/include/python3.12:/home/addam/pyheaders/usr/include/aarch64-linux-gnu/python3.12:/home/addam/pyheaders/usr/include
mkdir -p "$LOGDIR"


# Carrega modelo primary da fonte única (env vars explícitas vencem o arquivo).
if [ -f "$PRIMARY_ENV_FILE" ]; then
  # shellcheck disable=SC1090
  set -a; . "$PRIMARY_ENV_FILE"; set +a
fi
PRIMARY_MODEL_ID="${PRIMARY_MODEL_ID:-qwen4-35b-a3b-nvfp4}"
PRIMARY_MODEL_PATH="${PRIMARY_MODEL_PATH:-/home/addam/models/qwen4-35b-a3b-nvfp4}"
PRIMARY_SERVED_NAME="${PRIMARY_SERVED_NAME:-$PRIMARY_MODEL_ID}"
PRIMARY_BRIDGE_PORT="${PRIMARY_BRIDGE_PORT:-8011}"
PRIMARY_UPSTREAM_PORT="${PRIMARY_UPSTREAM_PORT:-8111}"
PRIMARY_MAX_MODEL_LEN="${PRIMARY_MAX_MODEL_LEN:-262144}"
PRIMARY_MAX_NUM_SEQS="${PRIMARY_MAX_NUM_SEQS:-4}"
PRIMARY_GPU_MEM_UTIL="${PRIMARY_GPU_MEM_UTIL:-0.55}"
PRIMARY_IDLE_SECONDS="${PRIMARY_IDLE_SECONDS:-7200}"
PRIMARY_START_TIMEOUT="${PRIMARY_START_TIMEOUT:-900}"
PRIMARY_KV_CACHE_DTYPE="${PRIMARY_KV_CACHE_DTYPE:-}"
PRIMARY_REASONING_PARSER="${PRIMARY_REASONING_PARSER:-qwen3}"
PRIMARY_TOOL_CALL_PARSER="${PRIMARY_TOOL_CALL_PARSER:-qwen3_coder}"
PRIMARY_EXTRA_ARGS="${PRIMARY_EXTRA_ARGS:-}"

# Atualiza arquivos de estado derivados (não são fonte de verdade).
STATE_DIR="/home/addam/migramovil/state"
mkdir -p "$STATE_DIR"
cat > "$STATE_DIR/vllm_primary.conf" <<STATE
MODEL=$PRIMARY_SERVED_NAME
SERVED=$PRIMARY_SERVED_NAME
MODEL_PATH=$PRIMARY_MODEL_PATH
PORT=$PRIMARY_BRIDGE_PORT
UPSTREAM_PORT=$PRIMARY_UPSTREAM_PORT
MAX_MODEL_LEN=$PRIMARY_MAX_MODEL_LEN
STATE
printf '{
  "model": "%s",
  "model_path": "%s",
  "served_name": "%s",
  "port": %s
}
'   "$PRIMARY_SERVED_NAME" "$PRIMARY_MODEL_PATH" "$PRIMARY_SERVED_NAME" "$PRIMARY_BRIDGE_PORT" > "$STATE_DIR/active_model.json"
printf '{
  "status": "configured",
  "model": "%s",
  "served_name": "%s",
  "model_path": "%s"
}
'   "$PRIMARY_SERVED_NAME" "$PRIMARY_SERVED_NAME" "$PRIMARY_MODEL_PATH" > "$STATE_DIR/boot.json"

for session in primary_bridge runner_bridge model_gateway pwa_tailscale vllm_qwen3_8b_nvfp4; do
  tmux kill-session -t "$session" 2>/dev/null || true
done
for port in "$PRIMARY_BRIDGE_PORT" 8012 8013 "$PRIMARY_UPSTREAM_PORT" 8112; do
  pkill -f "vllm.entrypoints.openai.api_server.*--port $port" 2>/dev/null || true
done
sleep 5

tmux new-session -d -s primary_bridge "env \
  CPATH=$PY_INC \
  BRIDGE_NAME=primary \
  BRIDGE_PORT=$PRIMARY_BRIDGE_PORT \
  BRIDGE_UPSTREAM_PORT=$PRIMARY_UPSTREAM_PORT \
  BRIDGE_MODEL=$PRIMARY_MODEL_PATH \
  BRIDGE_SERVED=$PRIMARY_SERVED_NAME \
  BRIDGE_IDLE_SECONDS=$PRIMARY_IDLE_SECONDS \
  BRIDGE_START_TIMEOUT=$PRIMARY_START_TIMEOUT \
  BRIDGE_MAX_MODEL_LEN=$PRIMARY_MAX_MODEL_LEN \
  BRIDGE_MAX_NUM_SEQS=$PRIMARY_MAX_NUM_SEQS \
  BRIDGE_GPU_MEM_UTIL=$PRIMARY_GPU_MEM_UTIL \
  BRIDGE_KV_CACHE_DTYPE=$PRIMARY_KV_CACHE_DTYPE \
  BRIDGE_REASONING_PARSER=$PRIMARY_REASONING_PARSER \
  BRIDGE_TOOL_CALL_PARSER=$PRIMARY_TOOL_CALL_PARSER \
  BRIDGE_EXTRA_ARGS='$PRIMARY_EXTRA_ARGS' \
  BRIDGE_LOG=$LOGDIR/${PRIMARY_SERVED_NAME}-bridge.log \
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
  GW_PRIMARY_PORT=$PRIMARY_BRIDGE_PORT \
  GW_PRIMARY_MODEL=$PRIMARY_SERVED_NAME \
  GW_PRIMARY_ALIASES=$PRIMARY_ALIASES \
  PRIMARY_MODEL_ENV_FILE=$PRIMARY_ENV_FILE \
  python3 $BASE/scripts/model_gateway.py > '$LOGDIR/model_gateway.log' 2>&1"

# PWA do agente: container ia-job-agent-review (network=host, 127.0.0.1:8765),
# iniciado pelo Docker (restart=unless-stopped) e exposto via tailscale serve
# em https://dgx-spark.tail040a06.ts.net:8443/. Nao subir forwarder aqui: ele
# disputava a porta 8765 e derrubava o container em loop.

for port in "$PRIMARY_BRIDGE_PORT" 8012 8000; do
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
      "$PRIMARY_BRIDGE_PORT") tail -n 60 "$LOGDIR/primary_bridge.log" >&2 || true ;;
      8012) tail -n 60 "$LOGDIR/runner_bridge.log" >&2 || true ;;
      8000) tail -n 60 "$LOGDIR/model_gateway.log" >&2 || true ;;
    esac
    exit 1
  fi
done

