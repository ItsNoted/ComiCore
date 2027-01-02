FROM node:22-alpine AS frontend
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-alpine AS rar_decoder
RUN apk add --no-cache build-base curl ca-certificates
WORKDIR /build
RUN curl --fail --silent --show-error --location https://www.rarlab.com/rar/unrarsrc-7.3.3.tar.gz -o unrar.tar.gz \
    && echo 'd4221a218c58be33154e0aba4249b6f5eb022e9f72fa7ba3d61906f63be8c970  unrar.tar.gz' | sha256sum -c - \
    && tar -xzf unrar.tar.gz \
    && cd unrar && make -j2 LDFLAGS='-pthread -static' unrar
FROM caddy:2-alpine AS proxy

FROM python:3.12-alpine
LABEL org.opencontainers.image.source="https://github.com/ItsNoted/ComiCore"
RUN apk upgrade --no-cache && apk add --no-cache libarchive-tools libarchive 7zip poppler-utils && pip install --no-cache-dir Pillow
WORKDIR /app
RUN mkdir -p /app/data /comics /etc/caddy
COPY backend/ ./
COPY docker/7z-comic-wrapper.sh /usr/local/bin/7z
COPY docker/start.py /usr/local/bin/comicore-start.py
COPY docker/gcd_seed.py /usr/local/bin/comicore_gcd_seed.py
COPY metadata/gcd/parts/ /opt/comicore/gcd/parts/
COPY metadata/gcd/README.md /usr/share/licenses/comicore/GCD.md
COPY docker/Caddyfile /etc/caddy/Caddyfile
COPY --from=proxy /usr/bin/caddy /usr/local/bin/caddy
COPY --from=rar_decoder /build/unrar/unrar /usr/local/bin/unrar
COPY --from=rar_decoder /build/unrar/license.txt /usr/share/licenses/unrar/LICENSE
RUN chmod 755 /usr/local/bin/7z
COPY --from=frontend /app/dist ./dist
ENV PYTHONDONTWRITEBYTECODE=1 COMICS_ROOT=/comics COMICS_HOST=0.0.0.0 COMICS_PORT=18872 COMICS_ONBOARDING=1 COMICS_MANUAL_ONLY=1
EXPOSE 8080 18872
CMD ["python3","/usr/local/bin/comicore-start.py"]
