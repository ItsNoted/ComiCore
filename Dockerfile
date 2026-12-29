FROM node:22-alpine AS frontend
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM caddy:2-alpine AS proxy

FROM python:3.12-alpine
LABEL org.opencontainers.image.source="https://github.com/ItsNoted/ComiCore"
RUN apk upgrade --no-cache && apk add --no-cache libarchive-tools libarchive 7zip poppler-utils && pip install --no-cache-dir Pillow
WORKDIR /app
RUN mkdir -p /app/data /comics /etc/caddy
COPY backend/ ./
COPY docker/7z-comic-wrapper.sh /usr/local/bin/7z
COPY docker/start.py /usr/local/bin/comicore-start.py
COPY docker/Caddyfile /etc/caddy/Caddyfile
COPY --from=proxy /usr/bin/caddy /usr/local/bin/caddy
RUN chmod 755 /usr/local/bin/7z
COPY --from=frontend /app/dist ./dist
ENV PYTHONDONTWRITEBYTECODE=1 COMICS_ROOT=/comics COMICS_HOST=0.0.0.0 COMICS_PORT=18872 COMICS_ONBOARDING=1 COMICS_MANUAL_ONLY=1
EXPOSE 8080 18872
CMD ["python3","/usr/local/bin/comicore-start.py"]
