#!/usr/bin/env python3
"""Gateway unico dos LLMs da DGX Spark.

Camada obrigatoria antes de qualquer modelo: resolve o modelo pedido (inclusive
nomes antigos), verifica se o bridge correspondente esta acordado, acorda se
necessario e so entao encaminha a requisicao OpenAI-compatible.

Os apps nao precisam saber porta, nome real do modelo nem regras de hibernate:
apontam para este endpoint e usam um nome logico (`primary` ou `runner`).

Rotas locais (nao acordam modelo):
  GET  /healthz, /health        - liveness do gateway
  GET  /v1/models               - modelos logicos disponiveis
  GET  /__gateway/status        - estado dos bridges e tempo para hibernar
  POST /__gateway/wake          - acordar explicitamente {"model":"runner"}

Demais rotas (/v1/chat/completions etc.) sao proxadas com wake automatico.
"""

from __future__ import annotations

import http.client
import json
import os
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

HOST = os.getenv("GW_HOST", "0.0.0.0")
PORT = int(os.getenv("GW_PORT", "8000"))
TIMEOUT = int(os.getenv("GW_TIMEOUT", "900"))
DEFAULT_TARGET = os.getenv("GW_DEFAULT_TARGET", "runner")

# Fonte única do modelo primary (permite migrar 27B->35B sem caçar refs).
# Prioridade: variáveis de ambiente > arquivo de estado > defaults seguros.
PRIMARY_ENV_FILE = os.getenv(
    "PRIMARY_MODEL_ENV_FILE",
    "/home/addam/migramovil/state/primary_model.env",
)

def _load_env_file(path: str) -> dict[str, str]:
    data: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                data[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return data

_primary_cfg = _load_env_file(PRIMARY_ENV_FILE)
_primary_model = os.getenv(
    "GW_PRIMARY_MODEL",
    _primary_cfg.get("PRIMARY_SERVED_NAME")
    or _primary_cfg.get("PRIMARY_MODEL_ID")
    or "qwen4-35b-a3b-nvfp4",
)
_primary_port = int(os.getenv(
    "GW_PRIMARY_PORT",
    _primary_cfg.get("PRIMARY_BRIDGE_PORT", "8011"),
))
_primary_aliases = {
    a.strip().lower()
    for a in os.getenv(
        "GW_PRIMARY_ALIASES",
        _primary_cfg.get("PRIMARY_ALIASES", ""),
    ).split(",")
    if a.strip()
}
# Aliases mínimos de compatibilidade (sempre presentes).
_primary_aliases.update({
    "primary", "apply", "27b", "vision", "challenge", "answers", "dgx",
    _primary_model.lower(),
})

TARGETS = {
    "primary": {
        "port": _primary_port,
        "model": _primary_model,
        "aliases": _primary_aliases,
    },
    "runner": {
        "port": int(os.getenv("GW_RUNNER_PORT", "8012")),
        "model": os.getenv("GW_RUNNER_MODEL", "qwen3-8b-nvfp4"),
        "aliases": {
            "runner", "classification", "classify", "8b", "extract",
            "eligibility", "suppression", "dgx_runner", "qwen3-8b-nvfp4",
        },
    },
}

ALIASES: dict[str, str] = {}
for _name, _target in TARGETS.items():
    for _alias in _target["aliases"]:
        ALIASES[_alias.lower()] = _name

HOP_HEADERS = {
    "connection", "keep-alive", "host", "content-length",
    "transfer-encoding", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "upgrade",
}


def _log(message: str) -> None:
    print(f"[gateway] {time.strftime('%Y-%m-%d %H:%M:%S')} {message}", flush=True)


def _resolve(model: object) -> str | None:
    if not isinstance(model, str):
        return None
    return ALIASES.get(model.strip().lower())


def _get_json(port: int, path: str, timeout: int = 10) -> dict:
    with urllib.request.urlopen(
        f"http://127.0.0.1:{port}{path}", timeout=timeout
    ) as response:
        return json.loads(response.read().decode("utf-8"))


def _target_status(name: str) -> dict:
    port = TARGETS[name]["port"]
    try:
        data = _get_json(port, "/__bridge/status")
        return {
            "target": name,
            "bridge_port": port,
            "model": data.get("model"),
            "running": bool(data.get("running")),
            "hibernate_in": data.get("hibernate_in"),
            "last_error": data.get("last_error", ""),
            "healthy": bool(data.get("running")),
        }
    except Exception as exc:  # noqa: BLE001 - status nunca derruba o gateway
        return {
            "target": name,
            "bridge_port": port,
            "running": False,
            "healthy": False,
            "error": f"{type(exc).__name__}: {exc}",
        }


def _wake(name: str) -> bool:
    """Verifica o estado e acorda o bridge se necessario."""
    port = TARGETS[name]["port"]
    status = _target_status(name)
    if status.get("running") and not status.get("last_error"):
        return True

    _log(f"wake necessario: {name} (:{port})")
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/__bridge/start",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            result = json.loads(response.read().decode("utf-8"))
        if not result.get("ok"):
            _log(f"wake falhou: {name} -> {result}")
            return False
    except Exception as exc:  # noqa: BLE001
        _log(f"wake falhou: {name} -> {type(exc).__name__}: {exc}")
        return False

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        status = _target_status(name)
        if status.get("running"):
            _log(f"acordado: {name}")
            return True
        time.sleep(1)
    _log(f"timeout aguardando {name} ficar pronto")
    return False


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

    def do_GET(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def do_PUT(self) -> None:
        self._dispatch()

    def do_DELETE(self) -> None:
        self._dispatch()

    def _read_body(self) -> bytes | None:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else None

    def _dispatch(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path

        if path in ("/healthz", "/health"):
            return self._send_json({"status": "ok", "gateway": "models"})
        if path == "/v1/models":
            data = []
            for name, target in TARGETS.items():
                data.append({
                    "id": name, "object": "model", "created": 0, "owned_by": "dgx",
                })
                data.append({
                    "id": target["model"], "object": "model",
                    "created": 0, "owned_by": "dgx",
                })
            return self._send_json({"object": "list", "data": data})
        if path == "/__gateway/status":
            return self._send_json({
                "status": "ok",
                "targets": {name: _target_status(name) for name in TARGETS},
            })
        if path == "/__gateway/wake":
            body = self._read_body() or b"{}"
            try:
                payload = json.loads(body.decode("utf-8"))
            except Exception:  # noqa: BLE001
                payload = {}
            name = _resolve(payload.get("model")) or DEFAULT_TARGET
            ok = _wake(name)
            return self._send_json(
                {"ok": ok, "target": name, "status": _target_status(name)},
                status=200 if ok else 503,
            )

        body = self._read_body()
        requested: object = None
        if body:
            try:
                requested = json.loads(body.decode("utf-8")).get("model")
            except Exception:  # noqa: BLE001 - deixa o upstream responder
                requested = None
        if requested is None:
            requested = parse_qs(parsed.query).get("model", [None])[0]
        name = _resolve(requested)
        if name is None and requested is not None:
            return self._send_json(
                {
                    "error": "modelo desconhecido",
                    "model": requested,
                    "valid": sorted(TARGETS),
                },
                status=400,
            )
        name = name or DEFAULT_TARGET

        # O bridge/vLLM so conhece o nome real do modelo; o app fala em alias.
        if body:
            try:
                payload = json.loads(body.decode("utf-8"))
                if isinstance(payload, dict) and "model" in payload:
                    payload["model"] = TARGETS[name]["model"]
                    body = json.dumps(payload).encode("utf-8")
            except Exception:  # noqa: BLE001 - upstream decide como tratar
                pass

        if not _wake(name):
            return self._send_json(
                {"error": "modelo indisponivel", "target": name,
                 "detail": _target_status(name)},
                status=503,
            )

        last_error = b""
        for attempt in (1, 2):
            ok, code, last_error = self._proxy(name, body)
            if ok:
                return
            if attempt == 1 and code in (400, 502, 503, 504):
                _log(f"retry {name} apos resposta {code}")
                _wake(name)
                continue
            break
        detail = last_error.decode("utf-8", errors="replace")[:1000]
        return self._send_json(
            {"error": "upstream indisponivel", "target": name,
             "status": code, "detail": detail},
            status=code,
        )

    def _proxy(self, name: str, body: bytes | None) -> tuple[bool, int, bytes]:
        port = TARGETS[name]["port"]
        headers = {
            key: value
            for key, value in self.headers.items()
            if key.lower() not in HOP_HEADERS
        }
        if body is not None:
            headers["Content-Length"] = str(len(body))

        upstream = http.client.HTTPConnection(
            "127.0.0.1", port, timeout=TIMEOUT
        )
        response = None
        try:
            upstream.request(self.command, self.path, body=body, headers=headers)
            response = upstream.getresponse()
            code = response.status
            if code >= 400:
                # nao escreve nada ao cliente: uma nova tentativa pode virar sucesso
                return False, code, response.read()[:4096]

            self.send_response(code, response.reason)
            for key, value in response.getheaders():
                if key.lower() not in HOP_HEADERS:
                    self.send_header(key, value)
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("X-Model-Target", name)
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
            return True, code, b""
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return True, 200, b""
        except Exception as exc:  # noqa: BLE001
            _log(f"proxy falhou: {name} -> {type(exc).__name__}: {exc}")
            return False, 502, str(exc).encode("utf-8")
        finally:
            if response is not None:
                response.close()
            upstream.close()


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    _log(f"ouvindo {HOST}:{PORT} -> bridges {TARGETS}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
