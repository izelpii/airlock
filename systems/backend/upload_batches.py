"""
Uploads from the browser: the records (documentation/specs/upload-spec.md §5).

An upload is a BATCH of files, sent in chunks into <catalog>/cache/Uploads/
upload-NNN/, then published by one rename into <catalog>/transfers/upload-NNN/,
where the catalog's "Import transfers" workflow takes it. This module owns the
two tables and every status change; upload_store.py owns the files on disk.

The folder name comes from the batch's AUTOINCREMENT id and is never reused.
That is not tidiness: the import skips a file whose source path and size it has
already imported (io_picture_import_workflow.py, the resume shortcut), so a
reused upload-007 holding different files of the same names and sizes would be
silently skipped - and its folder never consumed. The user's label is stored
here and never put in the folder name, because the import dates undated photos
from a date at the end of a folder name (spec §5.1).
"""

import os
import sqlite3
from datetime import datetime, timedelta, timezone

# The authority; the frontend copies it as UPLOAD_ACTIVE_STATUSES.
ACTIVE_STATUSES = ('uploading', 'paused', 'unpacking', 'queued')
# Sending, or able to send again. 'queued' belongs to the import.
OPEN_STATUSES = ('uploading', 'paused')
FINAL_STATUSES = ('imported', 'import_incomplete', 'failed', 'cancelled', 'abandoned')

FILE_STATUSES = ('pending', 'uploading', 'received', 'failed', 'cancelled',
                 'unpacking', 'unpacked', 'kept')

# No chunk for this long and an 'uploading' batch is 'paused' (spec §6.4).
PAUSE_AFTER = timedelta(minutes=int(os.environ.get('AIRLOCK_UPLOAD_PAUSE_MINUTES', '10')))
# 'paused' for this long and it is 'abandoned', its staging deleted.
ABANDON_AFTER = timedelta(hours=int(os.environ.get('AIRLOCK_UPLOAD_ABANDON_HOURS', '48')))

PER_PAGE = 20
MAX_LABEL = 60


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def to_text(dt):
    return dt.strftime('%Y-%m-%d %H:%M:%S')


def from_text(text):
    return datetime.strptime(text, '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc)


def now_text():
    return to_text(utc_now())


def folder_for(batch_id):
    """upload-001 ... upload-999, upload-1000."""
    return f'upload-{int(batch_id):03d}'


def clean_label(label):
    label = ' '.join(str(label or '').split())
    return label[:MAX_LABEL] or None


# ── schema ───────────────────────────────────────────────────────────────────

def ensure_schema(conn):
    conn.execute('''
        CREATE TABLE IF NOT EXISTS upload_batches (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            folder          TEXT UNIQUE,
            label           TEXT,
            status          TEXT NOT NULL DEFAULT 'uploading',
            created_by      INTEGER,
            total_files     INTEGER NOT NULL DEFAULT 0,
            total_bytes     INTEGER NOT NULL DEFAULT 0,
            received_files  INTEGER NOT NULL DEFAULT 0,
            received_bytes  INTEGER NOT NULL DEFAULT 0,
            failed_files    INTEGER NOT NULL DEFAULT 0,
            unpacked_files  INTEGER NOT NULL DEFAULT 0,
            left_out_files  INTEGER NOT NULL DEFAULT 0,
            imported_files  INTEGER,
            duplicate_files INTEGER,
            import_failed_files INTEGER,
            execution_id    INTEGER,
            consumed_as     TEXT,
            error_message   TEXT,
            created_at      TEXT NOT NULL,
            updated_at      TEXT NOT NULL,
            published_at    TEXT,
            completed_at    TEXT
        )''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_upload_batches_status '
                 'ON upload_batches(status)')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS upload_files (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id        INTEGER NOT NULL,
            rel_path        TEXT NOT NULL,
            original_path   TEXT NOT NULL,
            size_bytes      INTEGER NOT NULL,
            received_bytes  INTEGER NOT NULL DEFAULT 0,
            last_modified   INTEGER,
            kind            TEXT NOT NULL,
            unzip           INTEGER NOT NULL DEFAULT 0,
            status          TEXT NOT NULL DEFAULT 'pending',
            sha256          TEXT,
            error           TEXT,
            unpacked_files  INTEGER,
            left_out_files  INTEGER,
            parent_id       INTEGER,
            UNIQUE (batch_id, rel_path)
        )''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_upload_files_batch '
                 'ON upload_files(batch_id, status)')


def connect(db_path):
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA busy_timeout=30000')
    except sqlite3.Error:
        pass
    ensure_schema(conn)
    return conn


# ── rows ─────────────────────────────────────────────────────────────────────

def create_batch(db_path, label, user_id, files):
    """
    The batch and its file rows, in one transaction. `files` are already
    checked and sanitised (upload_store.plan): dicts with rel_path,
    original_path, size, last_modified, kind, unzip.
    """
    now = now_text()
    conn = connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute(
            'INSERT INTO upload_batches (label, created_by, total_files, total_bytes, '
            'created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)',
            (clean_label(label), user_id, len(files), sum(f['size'] for f in files),
             now, now))
        batch_id = cur.lastrowid
        cur.execute('UPDATE upload_batches SET folder = ? WHERE id = ?',
                    (folder_for(batch_id), batch_id))
        out = []
        for f in files:
            cur.execute(
                'INSERT INTO upload_files (batch_id, rel_path, original_path, size_bytes, '
                'last_modified, kind, unzip) VALUES (?, ?, ?, ?, ?, ?, ?)',
                (batch_id, f['rel_path'], f['original_path'], f['size'],
                 f.get('last_modified'), f['kind'], 1 if f.get('unzip') else 0))
            out.append({'id': cur.lastrowid, 'path': f['original_path'],
                        'rel_path': f['rel_path']})
        conn.commit()
        return batch_id, out
    finally:
        conn.close()


def get(db_path, batch_id):
    conn = connect(db_path)
    try:
        row = conn.execute('SELECT * FROM upload_batches WHERE id = ?',
                           (batch_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_file(db_path, batch_id, file_id):
    conn = connect(db_path)
    try:
        row = conn.execute('SELECT * FROM upload_files WHERE id = ? AND batch_id = ?',
                           (file_id, batch_id)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def all_files(db_path, batch_id):
    conn = connect(db_path)
    try:
        return [dict(r) for r in conn.execute(
            'SELECT * FROM upload_files WHERE batch_id = ? ORDER BY id', (batch_id,))]
    finally:
        conn.close()


def payload(row):
    if not row:
        return None
    out = dict(row)
    out['is_active'] = row['status'] in ACTIVE_STATUSES
    return out


def list_batches(db_path, page=1, per_page=PER_PAGE):
    page = max(1, int(page or 1))
    conn = connect(db_path)
    try:
        total = conn.execute('SELECT COUNT(*) FROM upload_batches').fetchone()[0]
        rows = conn.execute('SELECT * FROM upload_batches ORDER BY id DESC LIMIT ? OFFSET ?',
                            (per_page, (page - 1) * per_page)).fetchall()
        return {'uploads': [payload(dict(r)) for r in rows], 'total': total,
                'page': page, 'per_page': per_page}
    finally:
        conn.close()


def list_files(db_path, batch_id, page=1, per_page=50):
    try:
        page = max(1, int(page))
        per_page = max(1, min(int(per_page), 500))
    except (TypeError, ValueError):
        page, per_page = 1, 50
    conn = connect(db_path)
    try:
        total = conn.execute('SELECT COUNT(*) FROM upload_files WHERE batch_id = ?',
                             (batch_id,)).fetchone()[0]
        rows = conn.execute(
            'SELECT id, rel_path, original_path, size_bytes, received_bytes, kind, unzip, '
            'status, error, unpacked_files, left_out_files FROM upload_files '
            'WHERE batch_id = ? ORDER BY id LIMIT ? OFFSET ?',
            (batch_id, per_page, (page - 1) * per_page)).fetchall()
        return {'files': [dict(r) for r in rows], 'total': total,
                'page': page, 'per_page': per_page}
    finally:
        conn.close()


def active_count(db_path):
    """Batches still being SENT; 'paused' ones do not count against the limit."""
    conn = connect(db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM upload_batches WHERE status IN "
                            "('uploading', 'unpacking')").fetchone()[0]
    finally:
        conn.close()


def update(db_path, batch_id, **fields):
    fields['updated_at'] = now_text()
    sets = ', '.join(f'{k} = ?' for k in fields)
    conn = connect(db_path)
    try:
        conn.execute(f'UPDATE upload_batches SET {sets} WHERE id = ?',
                     (*fields.values(), batch_id))
        conn.commit()
    finally:
        conn.close()


def update_file(db_path, file_id, **fields):
    sets = ', '.join(f'{k} = ?' for k in fields)
    conn = connect(db_path)
    try:
        conn.execute(f'UPDATE upload_files SET {sets} WHERE id = ?', (*fields.values(), file_id))
        conn.commit()
    finally:
        conn.close()


def add_received(db_path, batch_id, file_id, n, finished):
    """
    Count `n` more bytes for a file and its batch, as increments: two chunks
    of different files land at once (spec §6.5), and a read-modify-write would
    lose one of them. `finished` also counts the file as received.
    """
    now = now_text()
    conn = connect(db_path)
    try:
        conn.execute(
            "UPDATE upload_files SET received_bytes = received_bytes + ?, "
            "status = CASE WHEN ? THEN status ELSE 'uploading' END WHERE id = ?",
            (n, 1 if finished else 0, file_id))
        conn.execute(
            "UPDATE upload_batches SET received_bytes = received_bytes + ?, "
            "received_files = received_files + ?, updated_at = ?, "
            "status = CASE WHEN status = 'paused' THEN 'uploading' ELSE status END "
            "WHERE id = ?", (n, 1 if finished else 0, now, batch_id))
        conn.commit()
    finally:
        conn.close()


def fail_file(db_path, batch_id, file_id, error):
    conn = connect(db_path)
    try:
        cur = conn.execute(
            "UPDATE upload_files SET status = 'failed', error = ? WHERE id = ? AND batch_id = ? "
            "AND status IN ('pending', 'uploading')", (str(error)[:500], file_id, batch_id))
        if cur.rowcount:
            conn.execute('UPDATE upload_batches SET failed_files = failed_files + 1, '
                         'updated_at = ? WHERE id = ?', (now_text(), batch_id))
        conn.commit()
        return bool(cur.rowcount)
    finally:
        conn.close()


def waiting_files(db_path, batch_id):
    conn = connect(db_path)
    try:
        return [r[0] for r in conn.execute(
            "SELECT id FROM upload_files WHERE batch_id = ? AND status IN "
            "('pending', 'uploading') ORDER BY id", (batch_id,))]
    finally:
        conn.close()


# ── the clock: paused, abandoned, and a restart ──────────────────────────────

def sweep(db_path, staging_dir_for, now=None):
    """
    An 'uploading' batch with no chunk for PAUSE_AFTER becomes 'paused'; a
    'paused' one older than ABANDON_AFTER becomes 'abandoned' and its staging
    is deleted (`staging_dir_for(folder)` -> path). Returns the ids abandoned.
    Run on the list route and at start-up.
    """
    import shutil
    now = now or utc_now()
    conn = connect(db_path)
    abandoned = []
    try:
        for row in conn.execute("SELECT id, folder, status, updated_at FROM upload_batches "
                                "WHERE status IN ('uploading', 'paused')").fetchall():
            idle = now - from_text(row['updated_at'])
            if row['status'] == 'uploading' and idle >= PAUSE_AFTER:
                conn.execute("UPDATE upload_batches SET status = 'paused' WHERE id = ?",
                             (row['id'],))
            elif row['status'] == 'paused' and idle >= ABANDON_AFTER:
                conn.execute("UPDATE upload_batches SET status = 'abandoned', completed_at = ?, "
                             "updated_at = ? WHERE id = ?",
                             (to_text(now), to_text(now), row['id']))
                conn.execute("UPDATE upload_files SET status = 'cancelled' WHERE batch_id = ? "
                             "AND status IN ('pending', 'uploading')", (row['id'],))
                abandoned.append(row['id'])
                shutil.rmtree(staging_dir_for(row['folder']), ignore_errors=True)
        conn.commit()
    finally:
        conn.close()
    return abandoned


def after_restart(db_path):
    """
    At start-up. Unlike a wormhole receive, an HTTP upload can resume after a
    restart (spec §6.4, D4): 'uploading' becomes 'paused', and the ids of
    batches that were 'unpacking' are returned for their thread to start again.
    """
    conn = connect(db_path)
    try:
        conn.execute("UPDATE upload_batches SET status = 'paused' WHERE status = 'uploading'")
        conn.execute("UPDATE upload_files SET status = 'pending' WHERE status = 'uploading' "
                     "AND received_bytes = 0")
        unpacking = [r[0] for r in conn.execute(
            "SELECT id FROM upload_batches WHERE status = 'unpacking'")]
        conn.commit()
        return unpacking
    finally:
        conn.close()


# ── after the import (spec §9) ───────────────────────────────────────────────

def refresh_after_import(db_path, transfers_root):
    """
    What the import did with each 'queued' batch, found by its FOLDER: nothing
    else links the two, because queue coalescing overwrites trigger_detail with
    the latest trigger's (spec §8.2).

      folder gone from transfers/ and present in consumed/  -> 'imported'
      a run after publishing finished, folder still there,
        and some of its files failed                        -> 'import_incomplete'
      otherwise                                             -> still 'queued'

    Returns the batches that changed, as payloads.
    """
    conn = connect(db_path)
    changed = []
    try:
        queued = conn.execute("SELECT * FROM upload_batches WHERE status = 'queued'").fetchall()
        for b in queued:
            folder = b['folder']
            prefix = os.path.join(transfers_root, folder) + os.sep
            consumed = os.path.join(transfers_root, 'consumed')
            counts = _import_counts(conn, prefix, b['published_at'])
            if counts is None:
                continue
            fields = dict(counts)
            still_there = os.path.isdir(os.path.join(transfers_root, folder))
            if not still_there:
                consumed_as = _find_consumed(consumed, folder)
                if not consumed_as:
                    continue
                fields.update(status='imported', consumed_as=consumed_as)
            elif counts['import_failed_files'] and counts['execution_finished']:
                fields['status'] = 'import_incomplete'
            else:
                continue
            fields.pop('execution_finished', None)
            fields['completed_at'] = now_text()
            fields['updated_at'] = fields['completed_at']
            sets = ', '.join(f'{k} = ?' for k in fields)
            conn.execute(f'UPDATE upload_batches SET {sets} WHERE id = ?',
                         (*fields.values(), b['id']))
            row = conn.execute('SELECT * FROM upload_batches WHERE id = ?', (b['id'],)).fetchone()
            changed.append(payload(dict(row)))
        conn.commit()
    finally:
        conn.close()
    return changed


def _import_counts(conn, prefix, published_at):
    """
    The import's records for files under `prefix`, from runs since publishing.
    None when nothing has been recorded yet. file_operations.source_path is the
    absolute path the import read (test_transfers_import.py), so a prefix
    match finds the upload's files.
    """
    try:
        rows = conn.execute(
            "SELECT fo.status, fo.operation_type, fo.details, fo.execution_id "
            "FROM file_operations fo WHERE fo.source_path LIKE ? ESCAPE '\\'",
            (_like_prefix(prefix) + '%',)).fetchall()
    except sqlite3.Error:
        return None
    if not rows:
        return None
    imported = duplicates = failed = 0
    last_exec = None
    for r in rows:
        status, op, details = r[0], r[1], r[2] or ''
        last_exec = max(last_exec or 0, r[3] or 0)
        if status == 'failed':
            failed += 1
        elif status == 'skipped' and (op == 'skip' or 'Duplicate' in details):
            duplicates += 1
        elif status == 'success':
            imported += 1
    finished = False
    try:
        st = conn.execute('SELECT status FROM workflow_executions WHERE id = ?',
                          (last_exec,)).fetchone()
        finished = bool(st and st[0] in ('completed', 'failed', 'stopped'))
    except sqlite3.Error:
        pass
    return {'imported_files': imported, 'duplicate_files': duplicates,
            'import_failed_files': failed, 'execution_id': last_exec,
            'execution_finished': finished}


def _like_prefix(text):
    return text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def _find_consumed(consumed_dir, folder):
    """'upload-042', or the ' (2)' name _consume_transfer_albums gave it."""
    if os.path.isdir(os.path.join(consumed_dir, folder)):
        return folder
    try:
        names = os.listdir(consumed_dir)
    except OSError:
        return None
    clashes = sorted(n for n in names if n.startswith(folder + ' ('))
    return clashes[-1] if clashes else None
