"""
Catalog transfers: the records (documentation/specs/catalog-transfer-spec.md §5).

A transfer sends an album's photos and videos from one catalog to another on
this installation, as a copy or a move. It concerns TWO catalogs, must be found
from either catalog's page and must outlive either catalog being deleted, so its
rows live in the application database (catalogs.db, models.Database) - not in a
catalog's own workflow_results.db the way uploads and wormhole transfers do.

This module owns the tables and every status change. catalog_transfer_runner.py
does the work; app.py owns the routes.

The folder name comes from the AUTOINCREMENT id and is never reused, for the
same reason as uploads (upload-spec.md §5.1): the import skips a file whose
source path and size it has already imported.
"""

import json
import sqlite3
from datetime import datetime, timezone

# Statuses (spec §5.4). The runner owns every move between them.
CANCELLABLE = ('planning', 'staging')
WORKING = ('planning', 'staging', 'published', 'import_incomplete', 'applying',
           'verifying', 'cleaning')
FINAL = ('done', 'done_with_problems', 'cancelled', 'failed')
# Before publishing a move can be dropped with nothing changed; after it, only
# the cleaning can still be stopped (spec §10.3).
STOPPABLE_BEFORE_CLEAN = ('published', 'import_incomplete', 'applying', 'verifying')

# catalog_transfer_files.preflight (spec §6.2)
NEW = 'new'
LIVE_IN_TARGET = 'live_in_target'
RESTORE_IN_TARGET = 'restore_in_target'
PURGE_STALE_IN_TARGET = 'purge_stale_in_target'
# Files that are sent through the import; the others are already in the target.
SENT = (NEW, PURGE_STALE_IN_TARGET)

# catalog_transfer_files.state
FILE_PROBLEMS = ('damaged', 'failed', 'skipped_busy')

FOLDER_PREFIX = 'catalog-transfer-'


def now_text():
    return datetime.now(timezone.utc).replace(microsecond=0).strftime('%Y-%m-%d %H:%M:%S')


def folder_for(transfer_id):
    """catalog-transfer-001 ... catalog-transfer-999, catalog-transfer-1000."""
    return f'{FOLDER_PREFIX}{int(transfer_id):03d}'


# ── schema ───────────────────────────────────────────────────────────────────

def ensure_schema(conn):
    conn.execute('''
        CREATE TABLE IF NOT EXISTS catalog_transfers (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            source_catalog_id   INTEGER NOT NULL,
            target_catalog_id   INTEGER NOT NULL,
            source_album_id     INTEGER NOT NULL,
            album_name          TEXT    NOT NULL,
            source_catalog_name TEXT,
            target_catalog_name TEXT,
            mode                TEXT    NOT NULL CHECK (mode IN ('copy','move')),
            status              TEXT    NOT NULL,
            phase_detail        TEXT,
            user_id             INTEGER,
            total_files         INTEGER NOT NULL DEFAULT 0,
            total_bytes         INTEGER NOT NULL DEFAULT 0,
            staged_files        INTEGER NOT NULL DEFAULT 0,
            linked_files        INTEGER NOT NULL DEFAULT 0,
            already_in_target   INTEGER NOT NULL DEFAULT 0,
            restored_in_target  INTEGER NOT NULL DEFAULT 0,
            imported_files      INTEGER NOT NULL DEFAULT 0,
            verified_files      INTEGER NOT NULL DEFAULT 0,
            cleaned_files       INTEGER NOT NULL DEFAULT 0,
            damaged_files       INTEGER NOT NULL DEFAULT 0,
            failed_files        INTEGER NOT NULL DEFAULT 0,
            target_album_id     INTEGER,
            folder_name         TEXT,
            manifest_path       TEXT,
            published_at        TEXT,
            import_execution_id INTEGER,
            cancel_requested    INTEGER NOT NULL DEFAULT 0,
            stop_before_clean   INTEGER NOT NULL DEFAULT 0,
            confirm_published   INTEGER NOT NULL DEFAULT 0,
            source_album_deleted INTEGER NOT NULL DEFAULT 0,
            error               TEXT,
            created_at          TEXT    NOT NULL,
            updated_at          TEXT    NOT NULL,
            finished_at         TEXT
        )''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_ct_source '
                 'ON catalog_transfers(source_catalog_id, created_at)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_ct_target '
                 'ON catalog_transfers(target_catalog_id, created_at)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_ct_status ON catalog_transfers(status)')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS catalog_transfer_files (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            transfer_id      INTEGER NOT NULL,
            source_file_id   INTEGER NOT NULL,
            image_group_key  TEXT,
            sha256_hash      TEXT,
            file_name        TEXT    NOT NULL,
            file_size        INTEGER,
            mtime_ns         INTEGER,
            source_path      TEXT,
            rel_path         TEXT,
            preflight        TEXT    NOT NULL,
            target_stale_ids TEXT,
            state            TEXT    NOT NULL,
            staged_by        TEXT,
            target_file_id   INTEGER,
            error            TEXT,
            leftover_paths   TEXT,
            UNIQUE (transfer_id, source_file_id)
        )''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_ctf_state '
                 'ON catalog_transfer_files(transfer_id, state)')
    # The files a group's cleaning is about to delete, written before the
    # source catalog's commit and cleared once they are deleted: a restart
    # between the two finishes the deletion from here (runner _clean_group).
    # Not leftover_paths, which Retry deletes whatever the state.
    if 'pending_paths' not in {r[1] for r in conn.execute(
            'PRAGMA table_info(catalog_transfer_files)')}:
        conn.execute('ALTER TABLE catalog_transfer_files ADD COLUMN pending_paths TEXT')
    # Step 2 (spec §12): one row per compare job.
    conn.execute('''
        CREATE TABLE IF NOT EXISTS catalog_compares (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            catalog_id       INTEGER NOT NULL,
            other_catalog_id INTEGER NOT NULL,
            other_catalog_name TEXT,
            user_id          INTEGER,
            status           TEXT    NOT NULL,
            near_duplicates  INTEGER NOT NULL DEFAULT 0,
            requested_albums TEXT,
            counts_json      TEXT,
            albums_json      TEXT,
            phase_detail     TEXT,
            error            TEXT,
            created_at       TEXT    NOT NULL,
            updated_at       TEXT    NOT NULL,
            finished_at      TEXT
        )''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_cc_catalog ON catalog_compares(catalog_id, id)')


def connect(db_path):
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA busy_timeout=30000')
    except sqlite3.Error:
        pass
    ensure_schema(conn)
    return conn


# ── transfers ────────────────────────────────────────────────────────────────

def create(db_path, *, source, target, album, mode, user_id, confirm_published=False):
    """The transfer row, status 'planning'. Returns its id."""
    now = now_text()
    conn = connect(db_path)
    try:
        cur = conn.execute(
            '''INSERT INTO catalog_transfers
               (source_catalog_id, target_catalog_id, source_album_id, album_name,
                source_catalog_name, target_catalog_name, mode, status, user_id,
                confirm_published, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'planning', ?, ?, ?, ?)''',
            (source.id, target.id, album['id'], album['name'], source.name, target.name,
             mode, user_id, 1 if confirm_published else 0, now, now))
        tid = cur.lastrowid
        conn.execute('UPDATE catalog_transfers SET folder_name = ? WHERE id = ?',
                     (folder_for(tid), tid))
        conn.commit()
        return tid
    finally:
        conn.close()


def get(db_path, transfer_id):
    conn = connect(db_path)
    try:
        row = conn.execute('SELECT * FROM catalog_transfers WHERE id = ?',
                           (transfer_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def update(db_path, transfer_id, **fields):
    if not fields:
        return
    fields['updated_at'] = now_text()
    sets = ', '.join(f'{k} = ?' for k in fields)
    conn = connect(db_path)
    try:
        conn.execute(f'UPDATE catalog_transfers SET {sets} WHERE id = ?',
                     (*fields.values(), transfer_id))
        conn.commit()
    finally:
        conn.close()


def active_for_pair(db_path, source_id, target_id):
    """The working transfer between these two catalogs (either direction), or None."""
    conn = connect(db_path)
    try:
        marks = ','.join('?' * len(WORKING))
        row = conn.execute(
            f'SELECT * FROM catalog_transfers WHERE status IN ({marks}) AND '
            f'((source_catalog_id = ? AND target_catalog_id = ?) OR '
            f' (source_catalog_id = ? AND target_catalog_id = ?)) ORDER BY id LIMIT 1',
            (*WORKING, source_id, target_id, target_id, source_id)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def working(db_path):
    """Every transfer not yet finished, oldest first - what a restart resumes."""
    conn = connect(db_path)
    try:
        marks = ','.join('?' * len(WORKING))
        return [dict(r) for r in conn.execute(
            f'SELECT * FROM catalog_transfers WHERE status IN ({marks}) ORDER BY id',
            WORKING)]
    finally:
        conn.close()


def list_for_catalog(db_path, catalog_id, direction='all', limit=50):
    conn = connect(db_path)
    try:
        if direction == 'out':
            where, params = 'source_catalog_id = ?', [catalog_id]
        elif direction == 'in':
            where, params = 'target_catalog_id = ?', [catalog_id]
        else:
            where, params = '(source_catalog_id = ? OR target_catalog_id = ?)', \
                [catalog_id, catalog_id]
        return [dict(r) for r in conn.execute(
            f'SELECT * FROM catalog_transfers WHERE {where} ORDER BY id DESC LIMIT ?',
            (*params, int(limit)))]
    finally:
        conn.close()


def payload(t, full=True):
    """What the API returns. `full=False` hides names for a one-side owner (spec §11)."""
    out = dict(t)
    out['is_active'] = t['status'] in WORKING
    out['can_cancel'] = t['status'] in CANCELLABLE
    out['can_stop_before_clean'] = (t['mode'] == 'move'
                                    and t['status'] in STOPPABLE_BEFORE_CLEAN
                                    and not t.get('stop_before_clean'))
    for k in ('manifest_path', 'cancel_requested'):
        out.pop(k, None)
    if not full:
        keep = ('id', 'mode', 'status', 'created_at', 'finished_at', 'is_active',
                'source_catalog_id', 'target_catalog_id')
        out = {k: out[k] for k in keep}
        out['restricted'] = True
    return out


# ── files ────────────────────────────────────────────────────────────────────

FILE_COLUMNS = ('source_file_id', 'image_group_key', 'sha256_hash', 'file_name', 'file_size',
                'mtime_ns', 'source_path', 'rel_path', 'preflight', 'target_stale_ids',
                'state', 'error')


def add_files(db_path, transfer_id, files):
    conn = connect(db_path)
    try:
        conn.execute('DELETE FROM catalog_transfer_files WHERE transfer_id = ?', (transfer_id,))
        conn.executemany(
            f'INSERT INTO catalog_transfer_files (transfer_id, {", ".join(FILE_COLUMNS)}) '
            f'VALUES (?, {", ".join("?" * len(FILE_COLUMNS))})',
            [(transfer_id, *[f.get(c) for c in FILE_COLUMNS]) for f in files])
        conn.commit()
    finally:
        conn.close()


def files(db_path, transfer_id, states=None):
    conn = connect(db_path)
    try:
        sql = 'SELECT * FROM catalog_transfer_files WHERE transfer_id = ?'
        params = [transfer_id]
        if states:
            sql += f' AND state IN ({",".join("?" * len(states))})'
            params += list(states)
        return [dict(r) for r in conn.execute(sql + ' ORDER BY id', params)]
    finally:
        conn.close()


def set_files(db_path, updates):
    """updates: [(file_row_id, {field: value})], in one transaction."""
    if not updates:
        return
    conn = connect(db_path)
    try:
        for row_id, fields in updates:
            sets = ', '.join(f'{k} = ?' for k in fields)
            conn.execute(f'UPDATE catalog_transfer_files SET {sets} WHERE id = ?',
                         (*fields.values(), row_id))
        conn.commit()
    finally:
        conn.close()


def problem_files(db_path, transfer_id, limit=200):
    conn = connect(db_path)
    try:
        marks = ','.join('?' * len(FILE_PROBLEMS))
        return [dict(r) for r in conn.execute(
            f'SELECT id, source_file_id, file_name, state, error, leftover_paths '
            f'FROM catalog_transfer_files WHERE transfer_id = ? '
            f'AND (state IN ({marks}) OR leftover_paths IS NOT NULL) ORDER BY id LIMIT ?',
            (transfer_id, *FILE_PROBLEMS, limit))]
    finally:
        conn.close()


def recount(db_path, transfer_id):
    """Recompute the counters from the file rows, so a restart never drifts."""
    conn = connect(db_path)
    try:
        c = {r['state']: r['n'] for r in conn.execute(
            'SELECT state, COUNT(*) AS n FROM catalog_transfer_files WHERE transfer_id = ? '
            'GROUP BY state', (transfer_id,))}
        p = {r['preflight']: r['n'] for r in conn.execute(
            'SELECT preflight, COUNT(*) AS n FROM catalog_transfer_files WHERE transfer_id = ? '
            'GROUP BY preflight', (transfer_id,))}
        linked = conn.execute("SELECT COUNT(*) FROM catalog_transfer_files WHERE transfer_id = ? "
                              "AND staged_by = 'link'", (transfer_id,)).fetchone()[0]
        staged = conn.execute("SELECT COUNT(*) FROM catalog_transfer_files WHERE transfer_id = ? "
                              "AND staged_by IS NOT NULL", (transfer_id,)).fetchone()[0]
        total = conn.execute('SELECT COUNT(*), COALESCE(SUM(file_size), 0) FROM '
                             'catalog_transfer_files WHERE transfer_id = ?',
                             (transfer_id,)).fetchone()
        fields = {
            'total_files': total[0], 'total_bytes': total[1],
            'staged_files': staged, 'linked_files': linked,
            'already_in_target': p.get(LIVE_IN_TARGET, 0),
            'restored_in_target': p.get(RESTORE_IN_TARGET, 0),
            'verified_files': c.get('verified', 0) + c.get('cleaned', 0) + c.get('done', 0),
            'cleaned_files': c.get('cleaned', 0),
            'damaged_files': c.get('damaged', 0),
            'failed_files': c.get('failed', 0) + c.get('skipped_busy', 0),
        }
        fields['updated_at'] = now_text()
        sets = ', '.join(f'{k} = ?' for k in fields)
        conn.execute(f'UPDATE catalog_transfers SET {sets} WHERE id = ?',
                     (*fields.values(), transfer_id))
        conn.commit()
        return fields
    finally:
        conn.close()


# ── compares (spec §12) ──────────────────────────────────────────────────────

def create_compare(db_path, catalog, other, user_id, near_duplicates, albums):
    now = now_text()
    conn = connect(db_path)
    try:
        cur = conn.execute(
            '''INSERT INTO catalog_compares (catalog_id, other_catalog_id, other_catalog_name,
               user_id, status, near_duplicates, requested_albums, created_at, updated_at)
               VALUES (?, ?, ?, ?, 'running', ?, ?, ?, ?)''',
            (catalog.id, other.id, other.name, user_id, 1 if near_duplicates else 0,
             json.dumps(albums), now, now))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def update_compare(db_path, compare_id, **fields):
    fields['updated_at'] = now_text()
    for k in ('counts_json', 'albums_json'):
        if k in fields and not isinstance(fields[k], str):
            fields[k] = json.dumps(fields[k])
    sets = ', '.join(f'{k} = ?' for k in fields)
    conn = connect(db_path)
    try:
        conn.execute(f'UPDATE catalog_compares SET {sets} WHERE id = ?',
                     (*fields.values(), compare_id))
        conn.commit()
    finally:
        conn.close()


def get_compare(db_path, compare_id):
    conn = connect(db_path)
    try:
        row = conn.execute('SELECT * FROM catalog_compares WHERE id = ?',
                           (compare_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    out = dict(row)
    for k in ('counts_json', 'albums_json', 'requested_albums'):
        raw = out.pop(k, None)
        out[k.replace('_json', '')] = json.loads(raw) if raw else None
    return out


def interrupted_compares(db_path):
    """At start-up: a compare still 'running' belonged to the previous process."""
    conn = connect(db_path)
    try:
        conn.execute("UPDATE catalog_compares SET status = 'failed', "
                     "error = 'Interrupted by a restart; run it again.', "
                     "finished_at = ? WHERE status = 'running'", (now_text(),))
        conn.commit()
    finally:
        conn.close()
