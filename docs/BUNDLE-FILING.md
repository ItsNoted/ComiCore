# Bundle filing

Confirmed invalid source links are blocklisted by exact listing, independently of cleared download history. HTTP 404/410, a direct link returning a web page, or repeated 401/403 failures are excluded from discovery. Temporary network errors and retained filing holds stay retryable.

The Docker image includes the official UnRAR 7.30 extraction utility as a separately licensed fallback for solid RAR archives that other readers cannot decode. Its source archive is pinned by SHA-256 and built in an isolated build stage. UnRAR is freeware under its own license, not the ComiCore project's MIT license; the license is included in the image at /usr/share/licenses/unrar/LICENSE. Source: https://www.rarlab.com/rar_add.htm.
