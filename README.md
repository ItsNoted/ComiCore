# Comicore

A self-hosted comic library browser, reader and download manager. Discover recent single issues, organize your own library by publisher and series, and read your comics in the browser.

## Quick start

```sh
docker compose up -d --build
```

Open [http://localhost:18872](http://localhost:18872). The first-run setup lets you set an admin password and optionally add a Comic Vine key. The default Compose binds to localhost; for private LAN or Tailscale access, set `COMICORE_BIND`, `COMICORE_HOST` and `COMICORE_ORIGIN` to your chosen private address and matching URL. Do not expose the service directly to the Internet.

Mount your library in `./comics` (or change the Compose mount). Comicore stores its database, settings and credentials in `./data`. Completed issues are filed as `Publisher/Series/Issue` without overwriting existing files.

## Features

- Discover recent single issues, with twice-daily feed checks and optional Comic Vine metadata.
- Add a series or download an issue independently of a Comic Vine key; partial source-backed catalogs remain explicitly partial.
- Live transfer progress, pause/resume where supported by the source, cancel and clear queue, completion tracking, and a browser reader for CBZ, CBR and PDF.
- Recently added first on Home; added series hidden by default in Discover.
- Optional password protection and local-time retry timestamps.

Check All lookups wait at least 2.5 seconds between checks and honor provider Retry-After pauses. Only use sources and files you are authorized to access.

## Configuration

The app can also run natively with Python 3.10+, Pillow, SQLite with FTS5, libarchive, 7-Zip, Poppler utilities and Node.js 20+.

```sh
npm ci
npm run build
python3 -m pip install Pillow
COMICS_ROOT=/path/to/Comics python3 server.py
```

Native defaults to `127.0.0.1:18872`. Configure `COMICS_HOST`, `COMICS_PORT`, and `COMICS_LAN` for your private network. Docker enables manual-only mode by default; set `COMICS_MANUAL_ONLY=0` to enable the background following workflow, and configure optional `COMICS_NTFY_URL` for automatic-download notifications.

Get a [Comic Vine API key](https://comicvine.gamespot.com/api/) from the provider. Optional keys and other credentials are stored locally in `data/`, never in source. A compatible local GCD metadata index, if supplied, lives at `data/gcd-local-index.sqlite3`. GCD metadata is CC BY-SA 4.0. See [Grand Comics Database](https://www.comics.org/).

No comic files, personal configuration, cached provider artwork, private library databases, API keys, or download history are included in this repository.
