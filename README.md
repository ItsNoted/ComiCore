# Comicore

![Comicore desktop and mobile discovery](docs/screenshots/readme-hero.webp)

A self-hosted comic library manager with issue discovery, organized collections and a built-in reader.

## Features

- Responsive [Mantine](https://mantine.dev/) interface with collapsible navigation.
- Discover recent single issues, browse by publisher and add series to your library.
- Browse comics by publisher or series, with recently added titles first.
- Built-in reader for CBZ, CBR and PDF files.
- Live transfer progress, pause/resume, queue cancellation and automatic filing into publisher and series folders.
- Collection completion and library health insights.
- Guided onboarding with optional password protection and Comic Vine metadata; [bundled Grand Comics Database metadata](metadata/gcd/README.md) works without a key.

## Quick start

Save this as `compose.yaml`:

```yaml
services:
  comicore:
    image: ghcr.io/itsnoted/comicore:latest
    ports:
      - "18872:8080"
    volumes:
      - ./data:/app/data
      - ./comics:/comics
    restart: unless-stopped
```

Run:

```sh
docker compose up -d
```

Open [http://localhost:18872](http://localhost:18872) and set your admin password during onboarding.

**No Comic Vine API key is required to start discovering comics.** Comicore includes a local [Grand Comics Database (GCD) metadata index](metadata/gcd/README.md) so you can discover single issues and bundles as verified listings become available. Comic Vine is optional for additional metadata, and you can add an [API key](https://comicvine.gamespot.com/api/) later in Settings.

Place your comics in `./comics` or change the left side of the volume mapping to your existing library path. Keep `./data` backed up; it holds settings, credentials and the library index.

The port is published on the host; use a trusted private network and set a password. For LAN host configuration, private registry authentication, updates and source builds, see the [installation guide](docs/INSTALL.md).

## Project structure

- `frontend/`: React and Mantine interface.
- `backend/`: Python server, library index, metadata and transfer management.
- `docker/`: container startup, private HTTP proxy and archive utilities.
- `docs/`: installation instructions and screenshot.
- `tests/`: fresh-install regression tests.

Comicore is intended for private networks and files you are authorized to access. Your personal data, credentials and comic files are not part of the repository.
