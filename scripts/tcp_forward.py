#!/usr/bin/env python3
"""Repassa TCP de um endereco (ex.: IP do Tailscale) para um destino local.

Usado para expor a PWA do agente, que escuta somente em 127.0.0.1:8765, no IP
do Tailscale da DGX — sem tunel SSH e sem depender da rede local.
"""

from __future__ import annotations

import os
import select
import socket
import socketserver
import time

LISTEN_HOST = os.getenv("FWD_LISTEN_HOST", "127.0.0.1")
LISTEN_PORT = int(os.getenv("FWD_LISTEN_PORT", "8765"))
TARGET_HOST = os.getenv("FWD_TARGET_HOST", "127.0.0.1")
TARGET_PORT = int(os.getenv("FWD_TARGET_PORT", "8765"))


def _log(message: str) -> None:
    print(f"[forward] {time.strftime('%Y-%m-%d %H:%M:%S')} {message}", flush=True)


class Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        try:
            with socket.create_connection(
                (TARGET_HOST, TARGET_PORT), timeout=10
            ) as remote:
                self.request.settimeout(None)
                remote.settimeout(None)
                pair = (self.request, remote)
                while True:
                    readable, _, _ = select.select(pair, [], [])
                    for source in readable:
                        data = source.recv(65536)
                        if not data:
                            return
                        destination = remote if source is self.request else self.request
                        destination.sendall(data)
        except (OSError, ConnectionError) as exc:
            _log(f"conexao encerrada: {type(exc).__name__}: {exc}")


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    server = Server((LISTEN_HOST, LISTEN_PORT), Handler)
    _log(f"ouvindo {LISTEN_HOST}:{LISTEN_PORT} -> {TARGET_HOST}:{TARGET_PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
