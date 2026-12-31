"""Install the bundled public GCD catalog once into the persistent data directory."""
import hashlib
import lzma
import os
from pathlib import Path
import sqlite3
import tempfile

PARTS = Path('/opt/comicore/gcd/parts')
COMPRESSED_SHA256 = 'f59af72b371782d352022758436fe276d12a0535ba1a608cb4b14b3589aba7e4'
DATABASE_SHA256 = '268f659bc00789026f25290493f469e17a0c46f86ba2c659afe2e1308247c6d5'
DATABASE_BYTES = 52211712
MANIFEST = ('2026-12-15', 108546, 660558)

def seed_gcd_index(data_dir=Path('/app/data'), parts_dir=PARTS):
    data_dir = Path(data_dir)
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = data_dir / 'gcd-local-index.sqlite3'
    # Retain any user-supplied index (including a newer snapshot).
    if os.path.lexists(target):
        if not target.is_file(): raise RuntimeError('GCD index path is not a file')
        return False
    parts = sorted(Path(parts_dir).glob('index-*.part'))
    if [p.name for p in parts] != [f'index-{i:03}.part' for i in range(15)]:
        raise RuntimeError('Bundled GCD dataset is incomplete')
    xz_hash, db_hash = hashlib.sha256(), hashlib.sha256()
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=128 * 1024 * 1024)
    fd, temp = tempfile.mkstemp(prefix='.gcd-seed-', dir=data_dir)
    written = 0
    try:
        with os.fdopen(fd, 'wb') as out:
            for part in parts:
                with part.open('rb') as source:
                    while chunk := source.read(64 * 1024):
                        xz_hash.update(chunk)
                        raw = decoder.decompress(chunk)
                        written += len(raw)
                        if written > DATABASE_BYTES:
                            raise RuntimeError('Bundled GCD dataset exceeds expected size')
                        out.write(raw)
                        db_hash.update(raw)
            out.flush()
            os.fsync(out.fileno())
        if (not decoder.eof or decoder.unused_data or written != DATABASE_BYTES
            or xz_hash.hexdigest() != COMPRESSED_SHA256 or db_hash.hexdigest() != DATABASE_SHA256):
            raise RuntimeError('Bundled GCD dataset failed checksum validation')
        with sqlite3.connect(f'file:{temp}?mode=ro&immutable=1', uri=True) as c:
            if c.execute('PRAGMA quick_check').fetchone() != ('ok',) or c.execute('SELECT * FROM manifest').fetchone() != MANIFEST:
                raise RuntimeError('Bundled GCD dataset failed integrity validation')
        try:
            os.link(temp, target)  # publish atomically, never replace an existing index
        except FileExistsError:
            return False
        print(f'Installed bundled GCD snapshot {MANIFEST[0]} ({MANIFEST[1]} series, {MANIFEST[2]} issues)', flush=True)
        return True
    finally:
        Path(temp).unlink(missing_ok=True)
