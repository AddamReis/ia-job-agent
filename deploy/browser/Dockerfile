FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    HOME=/home/browser \
    DISPLAY=:99 \
    TZ=America/Sao_Paulo

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        chromium \
        curl \
        fonts-liberation \
        libnss3 \
        novnc \
        procps \
        socat \
        websockify \
        x11vnc \
        xvfb \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --shell /bin/bash browser \
    && mkdir -p /profile /home/browser/.config \
    && chown -R browser:browser /profile /home/browser

COPY start.sh /usr/local/bin/start.sh
RUN chmod +x /usr/local/bin/start.sh

USER browser
VOLUME ["/profile"]
EXPOSE 9222 5900 6080

# CDP fica apenas na rede Docker; noVNC é publicado em 127.0.0.1:6080 para
# login único por túnel SSH. Nunca expor 9222 no host nem no Tailscale.
CMD ["/usr/local/bin/start.sh"]
