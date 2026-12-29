FROM node:22-alpine AS frontend
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY index.html vite.config.ts ./
COPY src ./src
RUN npm run build

FROM python:3.12-alpine
LABEL org.opencontainers.image.source="https://github.com/ItsNoted/comics"
RUN apk add --no-cache libarchive-tools libarchive 7zip poppler-utils && pip install --no-cache-dir Pillow
WORKDIR /app
RUN mkdir -p /app/data /comics
COPY *.py ./
COPY 7z-comic-wrapper.sh /usr/local/bin/7z
RUN chmod 755 /usr/local/bin/7z
COPY --from=frontend /app/dist ./dist
ENV PYTHONDONTWRITEBYTECODE=1 COMICS_ROOT=/comics COMICS_HOST=0.0.0.0 COMICS_PORT=18872 COMICS_LAN=172.31.86.0/24 COMICS_ONBOARDING=1 COMICS_MANUAL_ONLY=1
EXPOSE 18872
CMD ["python3","server.py"]
