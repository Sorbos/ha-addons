FROM ghcr.io/home-assistant/base:3.24

RUN apk add --no-cache python3 py3-aiohttp

COPY run.py /app/run.py

LABEL \
  io.hass.type="app" \
  io.hass.arch="amd64"

CMD [ "/command/with-contenv", "python3", "-u", "/app/run.py" ]
