# Comics

A self-hosted comic library browser, reader, metadata index, and download manager for a trusted private network. Browse by series, publisher and year; follow ongoing series; review availability and download history. The interface uses React and Mantine, with compatibility components for existing reader controls.

## Run locally

Requires Python 3.10+, Pillow, SQLite with FTS5, libarchive, 7-Zip, Poppler utilities, and Node.js 20+. From the repository root:

```sh
npm ci
npm run build
python3 -m pip install Pillow
COMICS_ROOT=/path/to/Comics python3 server.py
```

The default listener is `http://127.0.0.1:18872/`. The library is indexed in `data/` on first startup.

## Configuration

The app reads optional `data/server-config.json`; environment variables override these settings.

| Setting | Environment | Default |
| --- | --- | --- |
| Library directory | `COMICS_ROOT` | `/comics` |
| Listen address | `COMICS_HOST` | `127.0.0.1` |
| HTTP port | `COMICS_PORT` | `18872` |
| Allowed client network | `COMICS_LAN` | `127.0.0.0/8` |
| Optional private Tailscale listener | `COMICS_TAIL_HOST` | disabled |
| Allowed Tailscale network | `COMICS_TAIL_NET` | `100.64.0.0/10` |

For private LAN access set the listen address and allowed subnet explicitly. The application has no user login and can write to the library, so do not expose it to the public Internet.

Optional metadata credentials are stored in the ignored `data/comicvine.key`, `data/comicvine.backup.key` and GCD token file; they are never part of the repository. A compatible local GCD metadata index, if supplied, lives at `data/gcd-local-index.sqlite3`. GCD metadata is CC BY-SA 4.0. See [Grand Comics Database](https://www.comics.org/).

No comic files, private metadata databases, credentials, or download history are included in this repository.
