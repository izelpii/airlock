"""
What a catalog transfer moved OUT of this catalog
(documentation/specs/catalog-transfer-spec.md section 5.3).

A move purges the photo from the source completely, so without this table the
source would forget the photo ever existed - and a catalog whose import still
reads a folder holding it would bring it straight back on its next run. One row
per moved file, never pruned automatically:

  - history: the "Moved to other catalogs" list;
  - the re-import block (section 8.5): both importers skip a file whose
    SHA-256 is here, recorded as "Moved to <catalog> on <date>";
  - deleting a row lets that photo be imported again, on purpose;
  - a catalog transfer INTO this catalog is that purpose: it forgets the rows
    of the files it brings back (forget) before its import runs.

Lives in the catalog's own workflow_results.db. Imported by the import
workflows too, so it needs nothing but sqlite3.
"""

import sqlite3


def ensure_schema(conn):
    conn.execute('''
        CREATE TABLE IF NOT EXISTS moved_assets (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            sha256_hash         TEXT    NOT NULL,
            file_name           TEXT    NOT NULL,
            file_size           INTEGER,
            original_rel_path   TEXT,
            former_file_id      INTEGER NOT NULL,
            master_datetime     TEXT,
            target_catalog_id   INTEGER NOT NULL,
            target_catalog_name TEXT    NOT NULL,
            target_file_id      INTEGER,
            transfer_id         INTEGER NOT NULL,
            album_name          TEXT,
            moved_by            INTEGER,
            moved_at            TEXT    NOT NULL
        )''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_moved_assets_sha ON moved_assets(sha256_hash)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_moved_assets_at ON moved_assets(moved_at)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_moved_assets_transfer '
                 'ON moved_assets(transfer_id)')


COLUMNS = ('sha256_hash', 'file_name', 'file_size', 'original_rel_path', 'former_file_id',
           'master_datetime', 'target_catalog_id', 'target_catalog_name', 'target_file_id',
           'transfer_id', 'album_name', 'moved_by', 'moved_at')


def record(conn, rows):
    """Insert rows (dicts with COLUMNS). Inside the caller's transaction."""
    ensure_schema(conn)
    conn.executemany(
        f'INSERT INTO moved_assets ({", ".join(COLUMNS)}) '
        f'VALUES ({", ".join("?" * len(COLUMNS))})',
        [tuple(r.get(c) for c in COLUMNS) for r in rows])


def lookup(conn, sha):
    """
    {target_catalog_name, moved_at} for a moved file with this content, or None.
    A catalog that has never moved anything has no table: that is None too.
    """
    if not sha:
        return None
    try:
        row = conn.execute('SELECT target_catalog_name, moved_at FROM moved_assets '
                           'WHERE sha256_hash = ? ORDER BY id DESC LIMIT 1', (sha,)).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row:
        return None
    return {'target_catalog_name': row[0], 'moved_at': row[1]}


def skip_reason(found):
    """The words an import records for a file it skipped because it was moved."""
    when = (found.get('moved_at') or '')[:10]
    return f"Moved to {found['target_catalog_name']}" + (f' on {when}' if when else '')


def list_rows(conn, q=None, limit=50, offset=0):
    """Newest first, optionally filtered by file name. Returns (rows, total)."""
    try:
        where, params = '', []
        if q:
            where = "WHERE file_name LIKE ? ESCAPE '\\'"
            params.append('%' + q.replace('\\', '\\\\').replace('%', '\\%')
                          .replace('_', '\\_') + '%')
        total = conn.execute(f'SELECT COUNT(*) FROM moved_assets {where}', params).fetchone()[0]
        rows = conn.execute(
            f'SELECT * FROM moved_assets {where} ORDER BY id DESC LIMIT ? OFFSET ?',
            (*params, int(limit), int(offset))).fetchall()
    except sqlite3.OperationalError:
        return [], 0
    out = []
    for r in rows:
        out.append({k: r[k] for k in r.keys()} if hasattr(r, 'keys') else dict(r))
    return out, total


def forget(conn, shas):
    """
    Forget every moved file with one of these contents, so the import that
    follows takes them: they are coming back by a catalog transfer, on purpose.
    Inside the caller's transaction. Returns how many rows went.
    """
    shas = sorted({s for s in shas if s})
    if not shas:
        return 0
    gone = 0
    try:
        for i in range(0, len(shas), 500):
            chunk = shas[i:i + 500]
            cur = conn.execute(f'DELETE FROM moved_assets WHERE sha256_hash IN '
                               f'({", ".join("?" * len(chunk))})', chunk)
            gone += cur.rowcount
    except sqlite3.OperationalError:
        return 0                                    # never moved anything: no table
    return gone


def delete(conn, row_id):
    """Forget one moved file, so the next import may take it again. True if it existed."""
    try:
        cur = conn.execute('DELETE FROM moved_assets WHERE id = ?', (row_id,))
    except sqlite3.OperationalError:
        return False
    return cur.rowcount > 0
