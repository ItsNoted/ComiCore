# Installation and configuration

## Docker

Use the Compose example in the [README](../README.md). Docker Compose creates the data and library directories if necessary.

If GitHub Container Registry requires authentication (for example, while the repository or package is private), sign in with an account that has package access:

```sh
docker login ghcr.io
```

Use a GitHub token with read access to the package as the password. Do not put the token in Compose or commit it to GitHub.

## Private network access

The default installation is accessible only from the Docker host. To access it from another device, bind to your server's **private** LAN or Tailscale IP and specify the same host:

```yaml
services:
  comicore:
    image: ghcr.io/itsnoted/comicore:latest
    ports:
      - "192.168.1.10:18872:8080"
    environment:
      COMICORE_HOST: "192.168.1.10"
    volumes:
      - ./data:/app/data
      - ./comics:/comics
    restart: unless-stopped
```

Replace both example IPs with your server's private address. Open `http://YOUR-SERVER-IP:18872`. If using a different external port or origin, set `COMICORE_ORIGIN` to the complete matching URL. Set a strong admin password during initial setup. Do not expose the app directly to the public internet.

## Update

```sh
docker compose pull
docker compose up -d
```

The mounted library and data are retained across updates. Back up both directories independently.

## Build from source

Clone this repository using an account with access, then run:

```sh
docker build -t comicore:local .
```

Replace the image in the Compose file with `comicore:local` and run `docker compose up -d`.

## Optional settings

- `COMICS_MANUAL_ONLY=1` is the default. Set it to `0` only if you want the older background following workflow.
- `COMICS_NTFY_URL` can configure automatic-download notifications.
- Bundle discovery uses local catalog and cached metadata by default; an explicit per-bundle search lookup can use Comic Vine. Set `COMICS_BUNDLE_BACKGROUND_CV=1` only to opt into background Comic Vine bundle enrichment.
- A compressed local [Grand Comics Database](https://www.comics.org/) index is bundled (CC BY-SA 4.0). It is installed once at `./data/gcd-local-index.sqlite3`; a compatible existing index is preserved. See [dataset attribution and snapshot](../metadata/gcd/README.md).
- Comic Vine requests honor provider pauses. Check All spaces lookups by at least 2.5 seconds.

The container's internal backend is restricted to the proxy. Keep `./data` private and never commit it, API keys or downloaded files to version control.
