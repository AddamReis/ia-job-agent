#!/usr/bin/env python3
"""Bridge de ciclo de vida dos LLMs locais da DGX Spark.

Cada instancia expoe um endpoint OpenAI-compatible sempre disponivel e
acorda o vLLM real somente quando ha requisicao. Apos o tempo de inatividade
configurado, o processo e desligado para liberar memoria unificada.

Instancias previstas (configuradas por start_vllm_bridges.sh / primary_model.env):
  :8011 -> vLLM interno :8111 -> primary (modelo atual definido em primary_model.env)
  :8012 -> vLLM interno :8112 -> qwen3-8b-nvfp4    (runner), 1h idle

Rotas locais (nao acordam o modelo):
  GET  /healthz, /health         — liveness do bridge
  GET  /v1/models                — lista estatica do modelo servido
  GET  /__bridge/status          — estado, pid e tempo para hibernacao
  POST /__bridge/start           — acordar explicitamente
  POST /__bridge/stop            — hibernar explicitamente

Demais rotas (/v1/chat/completions etc.) sao proxadas com wake automatico.
Use X-Bridge-Key quando BRIDGE_CONTROL_KEY estiver definida.
"""

from __future__ import annotations

import fcntl
import http.client
import json
import os
import shlex
import signal
import subprocess
import threading
import time
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

NAME = os.getenv("BRIDGE_NAME", "runner")
HOST = os.getenv("BRIDGE_HOST", "0.0.0.0")
PORT = int(os.getenv("BRIDGE_PORT", "8012"))
UPSTREAM_PORT = int(os.getenv("BRIDGE_UPSTREAM_PORT", "8112"))
MODEL = os.getenv("BRIDGE_MODEL", "/home/addam/models/qwen3-8b-nvfp4")
SERVED = os.getenv("BRIDGE_SERVED", "qwen3-8b-nvfp4")
PYTHON = os.getenv("BRIDGE_PYTHON", "/home/addam/venvs/vllm/bin/python")
LOG = os.getenv(
    "BRIDGE_LOG", f"/home/addam/migramovil/logs/{SERVED}-bridge.log"
)
IDLE_SECONDS = int(os.getenv("BRIDGE_IDLE_SECONDS", "3600"))
START_TIMEOUT = int(os.getenv("BRIDGE_START_TIMEOUT", "600"))
CONTROL_KEY = os.getenv("BRIDGE_CONTROL_KEY", "")
MAX_MODEL_LEN = os.getenv("BRIDGE_MAX_MODEL_LEN", "16384")
MAX_NUM_SEQS = os.getenv("BRIDGE_MAX_NUM_SEQS", "4")
GPU_MEM_UTIL = os.getenv("BRIDGE_GPU_MEM_UTIL", "0.10")
REASONING_PARSER = os.getenv("BRIDGE_REASONING_PARSER", "qwen3")
TOOL_CALL_PARSER = os.getenv("BRIDGE_TOOL_CALL_PARSER", "qwen3_coder")
KV_CACHE_DTYPE = os.getenv("BRIDGE_KV_CACHE_DTYPE", "")  # ex: fp8
EXTRA_ARGS = shlex.split(os.getenv("BRIDGE_EXTRA_ARGS", ""))
WAKE_LOCK = os.getenv("BRIDGE_WAKE_LOCK", "/tmp/dgx_vllm_wake.lock")

HOP_HEADERS = {
    "connection",
    "keep-alive",
    "host",
    "content-length",
    "transfer-encoding",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "upgrade",
}

_lock = threading.RLock()
_process: subprocess.Popen[bytes] | None = None
_last_activity = time.monotonic()
_inflight = 0
_last_error = ""


def _log(message: str) -> None:
    print(f"[{NAME}] {time.strftime('%Y-%m-%d %H:%M:%S')} {message}", flush=True)


@contextmanager
def _wake_lock():
    """Serializa wakes entre bridges para nao carregar dois modelos juntos."""
    with open(WAKE_LOCK, "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _upstream_alive() -> bool:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{UPSTREAM_PORT}/health", timeout=3
        ) as response:
            return response.status < 500
    except Exception:
        return False


def _start_command() -> list[str]:
    # Sem --enforce-eager: em GB10 com memoria unificada isso estourou o
    # contexto CUDA quando o 27B estava ativo (crash de 28/11/2026).
    cmd = [
        PYTHON,
        "-m",
        "vllm.entrypoints.openai.api_server",
        "--model",
        MODEL,
        "--served-model-name",
        SERVED,
        "--host",
        "127.0.0.1",
        "--port",
        str(UPSTREAM_PORT),
        "--max-model-len",
        MAX_MODEL_LEN,
        "--max-num-seqs",
        MAX_NUM_SEQS,
        "--gpu-memory-utilization",
        GPU_MEM_UTIL,
    ]
    if KV_CACHE_DTYPE:
        cmd += ["--kv-cache-dtype", KV_CACHE_DTYPE]
    if REASONING_PARSER:
        cmd += ["--reasoning-parser", REASONING_PARSER]
    cmd += ["--enable-auto-tool-choice"]
    if TOOL_CALL_PARSER:
        cmd += ["--tool-call-parser", TOOL_CALL_PARSER]
    cmd += ["--allowed-local-media-path", "/home/addam", *EXTRA_ARGS]
    return cmd


def _stop_locked(reason: str) -> None:
    global _process
    if _process is not None and _process.poll() is None:
        _log(f"hibernate ({reason}): pid={_process.pid}")
        try:
            os.killpg(os.getpgid(_process.pid), signal.SIGTERM)
            _process.wait(timeout=25)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(os.getpgid(_process.pid), signal.SIGKILL)
                _process.wait(timeout=10)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass
    _process = None


def _ensure_started() -> bool:
    """Acorda o vLLM sob demanda; lock compartilhado evita wakes simultaneos."""
    global _process, _last_activity, _last_error
    with _wake_lock(), _lock:
        if _upstream_alive():
            _last_activity = time.monotonic()
            return True
        if _process is None or _process.poll() is not None:
            _last_error = ""
            os.makedirs(os.path.dirname(LOG), exist_ok=True)
            with open(LOG, "ab") as log_file:
                _process = subprocess.Popen(
                    _start_command(),
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            _log(f"wake: pid={_process.pid}, modelo={SERVED}")
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if _upstream_alive():
                _last_activity = time.monotonic()
                _log("upstream pronto")
                return True
            if _process.poll() is not None:
                _last_error = f"vLLM saiu com codigo {_process.returncode}"
                _log(_last_error)
                return False
            time.sleep(2)
        _last_error = f"timeout de {START_TIMEOUT}s aguardando o vLLM"
        _log(_last_error)
        return False


def _idle_watchdog() -> None:
    while True:
        time.sleep(10)
        with _lock:
            if (
                _process is not None
                and _process.poll() is None
                and _inflight == 0
                and time.monotonic() - _last_activity >= IDLE_SECONDS
            ):
                _stop_locked(f"{IDLE_SECONDS}s sem requisicoes")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        if not CONTROL_KEY or self.headers.get("X-Bridge-Key") == CONTROL_KEY:
            return True
        self._send_json({"error": "unauthorized"}, status=401)
        return False

    def do_GET(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def do_PUT(self) -> None:
        self._dispatch()

    def do_DELETE(self) -> None:
        self._dispatch()

    def _dispatch(self) -> None:
        path = urlsplit(self.path).path
        global _last_activity, _inflight

        if path in ("/healthz", "/health"):
            return self._send_json({"status": "ok", "bridge": NAME, "model": SERVED})
        if path == "/v1/models":
            return self._send_json(
                {
                    "object": "list",
                    "data": [
                        {
                            "id": SERVED,
                            "object": "model",
                            "created": 0,
                            "owned_by": "dgx",
                        }
                    ],
                }
            )
        if path == "/__bridge/status":
            # Nao usa _lock: o wake mantem o lock por minutos e o status
            # precisa continuar respondendo durante esse periodo.
            running = _process is not None and _process.poll() is None
            remaining = max(0.0, IDLE_SECONDS - (time.monotonic() - _last_activity))
            payload = {
                "name": NAME,
                "model": SERVED,
                "running": running or _upstream_alive(),
                "pid": _process.pid if _process is not None else None,
                "inflight": _inflight,
                "idle_seconds": IDLE_SECONDS,
                "hibernate_in": round(remaining, 1),
                "last_error": _last_error,
            }
            return self._send_json(payload)
        if path == "/__bridge/start":
            if not self._authorized():
                return
            return self._send_json({"ok": _ensure_started()})
        if path == "/__bridge/stop":
            if not self._authorized():
                return
            with _lock:
                _stop_locked("parada explicita")
            return self._send_json({"ok": True})

        if not _ensure_started():
            return self._send_json(
                {"error": "modelo indisponivel", "detail": _last_error}, status=503
            )

        with _lock:
            _inflight += 1
            _last_activity = time.monotonic()
        try:
            self._proxy()
        finally:
            with _lock:
                _inflight -= 1
                _last_activity = time.monotonic()

    def _proxy(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {
            key: value
            for key, value in self.headers.items()
            if key.lower() not in HOP_HEADERS
        }
        if body is not None:
            headers["Content-Length"] = str(len(body))

        upstream = http.client.HTTPConnection(
            "127.0.0.1", UPSTREAM_PORT, timeout=START_TIMEOUT
        )
        try:
            upstream.request(self.command, self.path, body=body, headers=headers)
            response = upstream.getresponse()
            self.send_response(response.status, response.reason)
            for key, value in response.getheaders():
                if key.lower() not in HOP_HEADERS:
                    self.send_header(key, value)
            # chunked funciona para JSON e para SSE (stream=True).
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            while True:
                chunk = response.read(8192)
                if not chunk:
                    break
                self.wfile.write(f"{len(chunk):X}\r\n".encode("ascii"))
                self.wfile.write(chunk)
                self.wfile.write(b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:  # noqa: BLE001 - reporta ao cliente
            _log(f"proxy falhou: {type(exc).__name__}: {exc}")
            try:
                self.send_response(502)
                self.send_header("Content-Length", "0")
                self.end_headers()
            except OSError:
                pass
        finally:
            upstream.close()


def main() -> None:
    threading.Thread(target=_idle_watchdog, name="idle-watchdog", daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    _log(
        f"ouvindo {HOST}:{PORT} -> :{UPSTREAM_PORT} "
        f"(idle={IDLE_SECONDS}s, modelo={SERVED})"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        with _lock:
            _stop_locked("shutdown")
        server.server_close()


if __name__ == "__main__":
    main()
