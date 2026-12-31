# Grand Comics Database metadata

The compressed SQLite index in this directory is a derivative of the Grand Comics Database (GCD) December 15, 2026 public data snapshot, available from [Grand Comics Database](https://www.comics.org/). Copyright belongs to the GCD and its contributors. This metadata dataset and the derivative index are distributed under [Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0)](https://creativecommons.org/licenses/by-sa/4.0/), not any other license that may cover the application code.

This compact subset contains 108,546 series and 660,558 numbered issue metadata records (IDs, titles, publisher, issue numbers, volume, and publication dates). It filters and reorganizes public series and issue records into an indexed SQLite catalog and adds normalized lookup fields and a snapshot manifest. It contains no comic files, cover scans, account data, personal collection records, credentials or download URLs. The source IDs and issue/series titles and numbers were verified against the original snapshot.

The fifteen numbered parts concatenate in lexicographic order to form a single XZ-compressed SQLite database. They are stored separately to facilitate binary data transfer; they are not separate databases. To reconstruct it:

    cat parts/index-*.part > gcd-local-index.sqlite3.xz
    xz -d gcd-local-index.sqlite3.xz

Compressed SHA-256: f59af72b371782d352022758436fe276d12a0535ba1a608cb4b14b3589aba7e4
Uncompressed SHA-256: 268f659bc00789026f25290493f469e17a0c46f86ba2c659afe2e1308247c6d5

The container verifies both hashes and the SQLite manifest before installing the index. It preserves an existing user-provided index.
