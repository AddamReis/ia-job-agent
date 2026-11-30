#!/usr/bin/env bash
# Chromium persistente do apply-agent: CDP interno + noVNC apenas para login.
set -euo pipefail

rm -f /tmp/.X99-lock /tmp/.X11-unix/X99 2>/dev/null || true
mkdir -p /profile /home/browser/.config
# O volume persiste entre recreações do container; locks do container anterior
# impedem o Chromium de subir. Não há outro browser usando este volume.
rm -f /profile/SingletonLock /profile/SingletonSocket /profile/SingletonCookie

Xvfb :99 -screen 0 1600x1000x24 -nolisten tcp &
sleep 2

chromium \
  --remote-debugging-port=9222 \
  --remote-debugging-address=0.0.0.0 \
  --remote-allow-origins='*' \
  --user-data-dir=/profile \
  --no-sandbox \
  --no-first-run \
  --no-default-browser-check \
  --disable-dev-shm-usage \
  --disable-gpu \
  --window-size=1440,900 \
  about:blank &

# O Chromium publica DevTools apenas em 127.0.0.1; o relay expõe 9223 somente
# na rede Docker para o container apply. Nada disso é publicado no host.
socat TCP-LISTEN:9223,fork,reuseaddr TCP:127.0.0.1:9222 &

x11vnc -display :99 -nopw -forever -shared -rfbport 5900 -quiet &
websockify --web=/usr/share/novnc 6080 127.0.0.1:5900 &

trap 'kill "$(jobs -p)" 2>/dev/null || true' EXIT
wait
