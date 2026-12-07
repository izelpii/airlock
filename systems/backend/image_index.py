"""
image_index.py - the one module that owns <catalog>/embeddings.db.

documentation/specs/reverseImageSearch-spec.md section 5.

Used by the workflow (ai_index_images.py, which writes it) and by the backend
(image_search.py, which reads it), so the schema and the vector format are
defined once.

A separate file next to workflow_results.db, not tables inside it:
  * about 1 KB per photo would bloat the file every page load reads;
  * a different model, a corrupt index or the space wanted back is `rm`, and
    the workflow rebuilds it - nothing in workflow_results.db points here;
  * the workflow's thousands of inserts never take workflow_results.db's
    write lock, so the scheduler can run it beside anything.

ONE MODEL PER FILE. meta.model records what made the vectors, and a vector from
a different model is refused (ModelMismatch). embedding_models.py exists
because face vectors from two models once shared a column and every distance
between them was quietly meaningless; one model per file makes that impossible.
"""

import os
import sqlite3
from datetime import datetime, timedelta, timezone

import numpy as np

FILE_NAME = 'embeddings.db'
SCHEMA_VERSION = '1'
DTYPE = np.dtype('<f2')            # float16, little-endian

# A failure other than 'service' is retried after this long, at most this often.
# The lesson of test_perceptual_hash_backfill.py: 69,090 files Pillow cannot
# read were retried on every run.
RETRY_AFTER = timedelta(days=7)
MAX_ATTEMPTS = 3


class ModelMismatch(Exception):
    """embeddings.db was built with a different model than the one offered."""

    def __init__(self, index_model, other_model):
        self.index_model = index_model
        self.other_model = other_model
        super().__init__(
            f'embeddings.db was built with {index_model} and the service runs '
            f'{other_model}: delete embeddings.db to rebuild')


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def path_for(target_dir):
    return os.path.join(target_dir, FILE_NAME)


def connect(target_dir, create=False, timeout=30):
    """A connection with WAL and a 30 s busy timeout; None for a missing file
    unless create=True."""
    path = path_for(target_dir)
    if not create and not os.path.exists(path):
        return None
    conn = sqlite3.connect(path, timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.execute(f'PRAGMA busy_timeout={int(timeout * 1000)}')
    try:
        conn.execute('PRAGMA journal_mode=WAL')
    except sqlite3.Error:
        pass
    return conn


def _create_tables(conn):
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS image_vectors (
            file_id      INTEGER PRIMARY KEY,
            vector       BLOB NOT NULL,
            source       TEXT NOT NULL,
            edit_version INTEGER NOT NULL DEFAULT 0,
            embedded_at  TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS index_failures (
            file_id    INTEGER PRIMARY KEY,
            reason     TEXT NOT NULL,
            attempts   INTEGER NOT NULL DEFAULT 1,
            last_tried TEXT NOT NULL
        );
    ''')


def get_meta(conn):
    try:
        return {r['key']: r['value'] for r in conn.execute('SELECT key, value FROM meta')}
    except sqlite3.Error:
        return {}


def ensure_schema(conn, model, dims):
    """
    Create the tables and record the model. Raises ModelMismatch when the file
    already belongs to a different model (or a different size of vector).
    """
    _create_tables(conn)
    meta = get_meta(conn)
    if meta.get('model') and meta['model'] != model:
        raise ModelMismatch(meta['model'], model)
    if meta.get('dims') and int(meta['dims']) != int(dims):
        raise ModelMismatch(f"{meta['model']} ({meta['dims']}-d)", f'{model} ({dims}-d)')
    if not meta.get('model'):
        conn.executemany('INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)', [
            ('model', model), ('dims', str(int(dims))), ('dtype', 'float16'),
            ('schema', SCHEMA_VERSION), ('generation', meta.get('generation', '0')),
            ('created_at', _now())])
        conn.commit()


def pack(vec, dims=None):
    """A vector as float16 little-endian bytes. Checks the length when dims is given."""
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    if dims is not None and arr.shape[0] != int(dims):
        raise ValueError(f'vector has {arr.shape[0]} numbers, expected {dims}')
    if arr.shape[0] == 0:
        raise ValueError('empty vector')
    return arr.astype(DTYPE).tobytes()


def unpack(blob, dims=None):
    """float16 bytes back to an array (float16). Checks the length."""
    if blob is None or len(blob) % DTYPE.itemsize:
        raise ValueError('not a float16 vector')
    arr = np.frombuffer(blob, dtype=DTYPE)
    if dims is not None and arr.shape[0] != int(dims):
        raise ValueError(f'vector has {arr.shape[0]} numbers, expected {dims}')
    return arr


def generation(conn):
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'generation'").fetchone()
        return int(row[0]) if row else 0
    except (sqlite3.Error, ValueError):
        return 0


def _bump(conn):
    conn.execute("INSERT INTO meta (key, value) VALUES ('generation', '1') "
                 "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1")


def put_many(conn, rows, dims=None):
    """
    Upsert a batch and commit, bumping `generation` once.

    rows: [(file_id, vector, source, edit_version)]. A stored vector clears any
    recorded failure for the file.
    """
    if not rows:
        return 0
    now = _now()
    data = [(int(fid), pack(vec, dims), source, int(edit_version or 0), now)
            for fid, vec, source, edit_version in rows]
    conn.executemany(
        'INSERT INTO image_vectors (file_id, vector, source, edit_version, embedded_at) '
        'VALUES (?, ?, ?, ?, ?) ON CONFLICT(file_id) DO UPDATE SET '
        'vector = excluded.vector, source = excluded.source, '
        'edit_version = excluded.edit_version, embedded_at = excluded.embedded_at', data)
    conn.executemany('DELETE FROM index_failures WHERE file_id = ?', [(d[0],) for d in data])
    _bump(conn)
    conn.commit()
    return len(data)


def record_failure(conn, file_id, reason, commit=True):
    conn.execute(
        'INSERT INTO index_failures (file_id, reason, attempts, last_tried) VALUES (?, ?, 1, ?) '
        'ON CONFLICT(file_id) DO UPDATE SET reason = excluded.reason, '
        'attempts = attempts + 1, last_tried = excluded.last_tried',
        (int(file_id), str(reason)[:200], _now()))
    if commit:
        conn.commit()


def blocked_failures(conn, now=None):
    """
    The file ids NOT to try on this run: failures that are not yet due again,
    or that have used up their attempts. A 'service' failure is always due.
    """
    now = now or datetime.now(timezone.utc)
    blocked = set()
    for r in conn.execute('SELECT file_id, reason, attempts, last_tried FROM index_failures'):
        if r['reason'] == 'service':
            continue
        if r['attempts'] >= MAX_ATTEMPTS:
            blocked.add(r['file_id'])
            continue
        try:
            last = datetime.fromisoformat(r['last_tried'])
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            last = now
        if now - last < RETRY_AFTER:
            blocked.add(r['file_id'])
    return blocked


def due_failures(conn, now=None):
    """Failed file ids that may be tried again now."""
    blocked = blocked_failures(conn, now)
    return {r[0] for r in conn.execute('SELECT file_id FROM index_failures')} - blocked


def delete(conn, file_ids):
    """Forget the vectors (and failures) of these files - edits and purges."""
    ids = [int(i) for i in file_ids or []]
    if not ids:
        return 0
    n = 0
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        marks = ','.join('?' * len(chunk))
        n += conn.execute(f'DELETE FROM image_vectors WHERE file_id IN ({marks})', chunk).rowcount
        conn.execute(f'DELETE FROM index_failures WHERE file_id IN ({marks})', chunk)
    if n:
        _bump(conn)
    conn.commit()
    return n


def delete_for_catalog(target_dir, file_ids):
    """delete() for a catalog folder; a no-op when there is no embeddings.db. Never raises."""
    try:
        conn = connect(target_dir)
        if conn is None:
            return 0
        try:
            return delete(conn, file_ids)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        print(f'[image-index] could not forget vectors in {target_dir}: {exc}')
        return 0


def stats(conn):
    meta = get_meta(conn)
    try:
        count = conn.execute('SELECT COUNT(*) FROM image_vectors').fetchone()[0]
        failures = conn.execute('SELECT COUNT(*) FROM index_failures').fetchone()[0]
    except sqlite3.Error:
        count = failures = 0
    return {'model': meta.get('model'), 'dims': int(meta['dims']) if meta.get('dims') else None,
            'count': count, 'failures': failures, 'generation': generation(conn)}
