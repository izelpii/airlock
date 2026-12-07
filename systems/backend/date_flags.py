"""
"This date is wrong": a person's mark on a photo or video whose date is known
to be false, so it can be found, gathered into an album and corrected later.

    file_contents.date_invalid   INTEGER NOT NULL DEFAULT 0   (1 = marked)

Separate from master_datetime_source on purpose. The source says where a date
came FROM; this says whether a person has found it to be WRONG. An EXIF date
can be wrong (a camera clock never set) and a folder date can be right, so
neither column can stand in for the other.

Nothing marks a file automatically. It is set from the Date card, or for many
files at once from a saved search's tool panel, and it is cleared by the same
switch or by giving the file a new date (_apply_photo_date): a corrected photo
leaves the to-fix list by being corrected.

A RAW+JPG pair or a Live Photo is one picture shown as its primary, so marking
any member marks the whole group - otherwise a search would find the primary
while the hidden half kept a mark nobody can see.
"""

COLUMN = 'date_invalid'

# Search, the Date card and album publishing all read this column, and some of
# them open the catalog directly rather than through CatalogDatabase, so each
# calls ensure_schema(). The check is one PRAGMA; the DDL runs once per catalog.
_ENSURED = set()


def ensure_schema(conn):
    """Add the column (and its index) to file_contents if missing. Idempotent."""
    key = _db_key(conn)
    if key is not None and key in _ENSURED:
        return
    cols = {r[1] for r in conn.execute('PRAGMA table_info(file_contents)')}
    if not cols:
        return                      # no file_contents table here at all
    if COLUMN not in cols:
        try:
            conn.execute(f'ALTER TABLE file_contents ADD COLUMN {COLUMN} '
                         'INTEGER NOT NULL DEFAULT 0')
        except Exception as exc:    # another process added it first
            if 'duplicate column' not in str(exc).lower():
                raise
    # Partial: only marked files are in it, so it stays tiny and a search for
    # them never scans the catalog.
    conn.execute(f'CREATE INDEX IF NOT EXISTS idx_fc_date_invalid '
                 f'ON file_contents(id) WHERE {COLUMN} = 1')
    conn.commit()
    if key is not None:
        _ENSURED.add(key)


def _db_key(conn):
    try:
        row = conn.execute('PRAGMA database_list').fetchone()
        return row[2] or None       # '' for :memory:, never cached
    except Exception:
        return None


def with_group_members(conn, file_ids):
    """file_ids plus every other member of any image group they belong to."""
    ids = sorted({int(i) for i in file_ids})
    if not ids:
        return []
    has_groups = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                              "AND name='image_groups'").fetchone()
    cols = {r[1] for r in conn.execute('PRAGMA table_info(file_contents)')}
    if not has_groups or 'image_group_id' not in cols:
        return ids
    out = set(ids)
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        marks = ','.join('?' * len(chunk))
        out.update(r[0] for r in conn.execute(
            f'SELECT m.id FROM file_contents f JOIN file_contents m '
            f'ON m.image_group_id = f.image_group_id '
            f'WHERE f.id IN ({marks}) AND f.image_group_id IS NOT NULL', chunk))
    return sorted(out)


def set_invalid(conn, file_ids, invalid, commit=True):
    """
    Mark (invalid=True) or clear the files and their group members. Returns
    (changed, ids): how many files actually changed state, and every id the
    mark now covers. Commits.
    """
    ensure_schema(conn)
    ids = with_group_members(conn, file_ids)
    want = 1 if invalid else 0
    changed = 0
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        marks = ','.join('?' * len(chunk))
        cur = conn.execute(
            f'UPDATE file_contents SET {COLUMN} = ? WHERE id IN ({marks}) AND {COLUMN} <> ?',
            [want, *chunk, want])
        changed += cur.rowcount
    if commit:
        conn.commit()
    return changed, ids


def is_invalid(conn, file_id):
    ensure_schema(conn)
    row = conn.execute(f'SELECT {COLUMN} FROM file_contents WHERE id = ?', (file_id,)).fetchone()
    return bool(row and row[0])
