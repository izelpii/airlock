"""
Taking files out of a catalog's database: the halves of "remove" and "purge"
that need no Flask, shared by the routes in app.py and by a catalog transfer's
move (documentation/specs/catalog-transfer-spec.md section 8).

  detach_rows  what removing a file clears: its derivatives' rows, its event
               and album memberships, every cover and profile photo it served.
               The caller sets removed_at (remove) or deletes the row (purge).
  purge_rows   everything still pointing at a file, then the file_contents row
               itself, with its image group repaired.

Both only touch the database and return the paths on disk that belong to what
they deleted, so a caller commits first and deletes files after: a failure part
way leaves at worst an orphaned file, never a row pointing at a file that is gone.

PRAGMA foreign_keys is never on in this application, so every ON DELETE CASCADE
in the schema is inert. Each dependent table is cleared here explicitly.
"""

import os
import sqlite3


def sqlite_try(cursor, sql, params=()):
    """Execute, treating a table or column an older catalog lacks as empty."""
    try:
        cursor.execute(sql, params)
        return cursor.fetchall()
    except sqlite3.OperationalError as exc:
        if 'no such table' in str(exc) or 'no such column' in str(exc):
            return []
        raise


def in_clause(ids):
    return ','.join('?' * len(ids))


def image_file_ids(cursor, file_id):
    """The file and, when it is one of an image group, every file of the group."""
    row = cursor.execute(
        'SELECT id, image_group_id FROM file_contents WHERE id = ?', (file_id,)).fetchone()
    if not row:
        return []
    if row[1] is None:
        return [row[0]]
    return [r[0] for r in cursor.execute(
        'SELECT id FROM file_contents WHERE image_group_id = ? ORDER BY id', (row[1],))]


def _col(row, name, index):
    try:
        return row[name]
    except (IndexError, KeyError, TypeError):
        return row[index]


def detach_rows(cursor, ids, recount_events):
    """
    What removing these files clears. Returns
    (derivative_paths, events [{id, name}], albums [{id, name}]).

    `recount_events(cursor, event_ids)` is app._recount_events: an event keeps
    its count and time window right after files leave it.
    """
    marks = in_clause(ids)
    derivative_paths = [_col(r, 'alternative_file_path', 0) for r in cursor.execute(
        f'SELECT alternative_file_path FROM alternative_versions '
        f'WHERE original_file_id IN ({marks})', ids).fetchall()]
    cursor.execute(f'DELETE FROM alternative_versions WHERE original_file_id IN ({marks})', ids)

    events = [{'id': _col(r, 'id', 0), 'name': _col(r, 'name', 1)} for r in cursor.execute(
        f'SELECT DISTINCT e.id, e.name FROM events e '
        f'JOIN event_files ef ON ef.event_id = e.id WHERE ef.file_id IN ({marks})', ids).fetchall()]
    cursor.execute(f'DELETE FROM event_files WHERE file_id IN ({marks})', ids)
    # A cleared cover is re-picked from the remaining files the next time the
    # event is listed (EventModel.resolve_covers).
    cursor.execute(f'UPDATE events SET cover_file_id = NULL WHERE cover_file_id IN ({marks})', ids)
    if recount_events and events:
        recount_events(cursor, [e['id'] for e in events])

    albums = [{'id': _col(r, 'id', 0), 'name': _col(r, 'name', 1)} for r in sqlite_try(
        cursor,
        f'SELECT DISTINCT a.id, a.name FROM section_photos sp '
        f'JOIN album_sections s ON s.id = sp.section_id '
        f'JOIN albums a ON a.id = s.album_id WHERE sp.file_id IN ({marks})', ids)]
    sqlite_try(cursor, f'DELETE FROM section_photos WHERE file_id IN ({marks})', ids)
    sqlite_try(cursor, f'UPDATE album_sections SET cover_file_id = NULL '
                       f'WHERE cover_file_id IN ({marks})', ids)
    # A profile photo is shown from the derivatives that are about to go.
    cursor.execute(f'UPDATE people SET profile_photo_file_id = NULL '
                   f'WHERE profile_photo_file_id IN ({marks})', ids)
    return derivative_paths, events, albums


def purge_rows(cursor, ids, reference_scores=True):
    """
    Delete these files' rows and everything that still points at them.
    Returns the crop paths (faces and pets) to delete from disk afterwards.

    reference_scores=False leaves the face_similarity_scores rows where these
    faces are the REFERENCE. That column has no index, so deleting them is a
    scan of the whole table (over a billion rows in a large catalog) every
    call. A caller purging many groups one by one passes False and calls
    sweep_orphan_reference_scores once at the end.
    """
    marks = in_clause(ids)
    crop_paths = []

    # ── Faces ────────────────────────────────────────────────────────────────
    faces = [_col(r, 'id', 0) for r in cursor.execute(
        f'SELECT id FROM face_detections WHERE file_id IN ({marks})', ids).fetchall()]
    if faces:
        fm = in_clause(faces)
        for table in ('face_contents', 'ai_face_contents'):
            crop_paths += [_col(r, 'file_path', 0) for r in sqlite_try(
                cursor, f'SELECT file_path FROM {table} WHERE face_detection_id IN ({fm})', faces)]
            sqlite_try(cursor, f'DELETE FROM {table} WHERE face_detection_id IN ({fm})', faces)
        sqlite_try(cursor, f'DELETE FROM face_cluster_members WHERE face_detection_id IN ({fm})',
                   faces)
        # AI tags, rejections and reviews are keyed by face_id; their own
        # triggers remove them when the face_detections rows go (face_ai_tags I5).
        # Similar people's list and checks likewise (similar-people-spec.md S3).
        for table in ('face_ai_tags', 'face_ai_rejections', 'face_ai_reviews',
                      'similar_people_items', 'face_identity_checks'):
            sqlite_try(cursor, f'DELETE FROM {table} WHERE face_id IN ({fm})', faces)
        if reference_scores:
            sqlite_try(cursor,
                       f'DELETE FROM face_similarity_scores WHERE query_face_detection_id IN ({fm}) '
                       f'OR reference_face_detection_id IN ({fm})', faces + faces)
        else:
            sqlite_try(cursor, f'DELETE FROM face_similarity_scores '
                               f'WHERE query_face_detection_id IN ({fm})', faces)
        sqlite_try(cursor,
                   f'DELETE FROM face_similarity_scores_audit '
                   f'WHERE source_face_detection_id IN ({fm})', faces)
        sqlite_try(cursor,
                   f'UPDATE face_similarity_scores_audit SET reference_face_detection_id = NULL '
                   f'WHERE reference_face_detection_id IN ({fm})', faces)
        # face_best_match is keyed by the detection (face_id). Its triggers mark
        # a deleted face dirty, but the row itself would outlive the face.
        # Name every metric so the delete uses the (metric, face_id) primary
        # key. By face_id alone it scanned the whole table (942,000 rows in
        # Family) once per photo group: 72% of a move's cleaning time.
        from face_best_match import METRICS
        mm = in_clause(list(METRICS))
        sqlite_try(cursor, f'DELETE FROM face_best_match WHERE metric IN ({mm}) '
                           f'AND face_id IN ({fm})', list(METRICS) + faces)
        cursor.execute(f'DELETE FROM face_detections WHERE id IN ({fm})', faces)
    sqlite_try(cursor,
               f'UPDATE face_similarity_scores_audit SET source_file_id = NULL '
               f'WHERE source_file_id IN ({marks})', ids)

    # ── Pets (pet_schema.py) ─────────────────────────────────────────────────
    pets = [_col(r, 'id', 0) for r in sqlite_try(
        cursor, f'SELECT id FROM pet_detections WHERE file_id IN ({marks})', ids)]
    if pets:
        pm = in_clause(pets)
        crop_paths += [_col(r, 'file_path', 0) for r in sqlite_try(
            cursor, f'SELECT file_path FROM ai_pet_contents WHERE pet_detection_id IN ({pm})', pets)]
        for table in ('ai_pet_contents', 'pet_similarity_scores', 'pet_cluster_members'):
            sqlite_try(cursor, f'DELETE FROM {table} WHERE pet_detection_id IN ({pm})', pets)
        sqlite_try(cursor, f'DELETE FROM pet_detections WHERE id IN ({pm})', pets)
    crop_paths += [_col(r, 'file_path', 0) for r in sqlite_try(
        cursor, f'SELECT file_path FROM ai_pet_contents WHERE source_file_id IN ({marks})', ids)]
    sqlite_try(cursor, f'DELETE FROM ai_pet_contents WHERE source_file_id IN ({marks})', ids)

    # ── EXIF: exif_raw hangs off exif_data's id, not the file's ──────────────
    exif_ids = [_col(r, 'id', 0) for r in sqlite_try(
        cursor, f'SELECT id FROM exif_data WHERE file_id IN ({marks})', ids)]
    if exif_ids:
        sqlite_try(cursor, f'DELETE FROM exif_raw WHERE exif_id IN ({in_clause(exif_ids)})',
                   exif_ids)

    # Removal already cleared the first group; repeated in case of a row removed
    # by an older build or edited by hand.
    for sql in (f'DELETE FROM alternative_versions WHERE original_file_id IN ({marks})',
                f'DELETE FROM event_files WHERE file_id IN ({marks})',
                f'DELETE FROM section_photos WHERE file_id IN ({marks})',
                f'UPDATE events SET cover_file_id = NULL WHERE cover_file_id IN ({marks})',
                f'UPDATE album_sections SET cover_file_id = NULL WHERE cover_file_id IN ({marks})',
                f'UPDATE people SET profile_photo_file_id = NULL '
                f'WHERE profile_photo_file_id IN ({marks})',
                f'DELETE FROM exif_data WHERE file_id IN ({marks})',
                f'DELETE FROM photo_edits WHERE file_id IN ({marks})',
                f'DELETE FROM photo_edit_history WHERE file_id IN ({marks})',
                f'UPDATE file_operations SET file_id = NULL WHERE file_id IN ({marks})',
                # A checkpoint row still 'placed' would be rendered again by the
                # next import (phase_render) once the file row is gone.
                f'DELETE FROM import_items WHERE file_id IN ({marks})'):
        sqlite_try(cursor, sql, ids)

    groups = [_col(r, 'image_group_id', 0) for r in cursor.execute(
        f'SELECT DISTINCT image_group_id FROM file_contents '
        f'WHERE id IN ({marks}) AND image_group_id IS NOT NULL', ids).fetchall()]
    cursor.execute(f'DELETE FROM file_contents WHERE id IN ({marks})', ids)
    for gid in groups:
        left = cursor.execute('SELECT id FROM file_contents WHERE image_group_id = ? ORDER BY id',
                              (gid,)).fetchall()
        if len(left) < 2:
            # A group of one is not a group.
            cursor.execute('UPDATE file_contents SET image_group_id = NULL '
                           'WHERE image_group_id = ?', (gid,))
            sqlite_try(cursor, 'DELETE FROM image_groups WHERE id = ?', (gid,))
        else:
            sqlite_try(cursor,
                       'UPDATE image_groups SET primary_file_id = ? WHERE id = ? '
                       'AND primary_file_id NOT IN (SELECT id FROM file_contents)',
                       (_col(left[0], 'id', 0), gid))
    return [p for p in crop_paths if p]


def resolve(path, root):
    """An absolute path as stored, or a relative one under `root`."""
    if not path:
        return path
    return path if os.path.isabs(path) else os.path.join(root, path)


def delete_files(paths, root, keep=None):
    """
    Delete each path (relative to `root` unless absolute). `keep(path_as_stored)`
    returning True skips one - used to never delete a path that is itself an
    original in the catalog. Returns (deleted, [failures as 'path: error']).
    """
    deleted, failed = 0, []
    for rel in paths:
        if not rel or (keep and keep(rel)):
            continue
        p = resolve(rel, root)
        # Remove first and ask afterwards. os.path.lexists answers False for an
        # I/O error as well as for a missing file, so a drive that dropped off
        # mid-clean read as "already gone" and the original stayed on disk with
        # no leftover recorded for Retry. Only "not found" means gone.
        try:
            os.remove(p)
            deleted += 1
        except FileNotFoundError:
            pass
        except OSError as exc:
            failed.append(f'{rel}: {exc}')
    return deleted, failed


def remove_empty_dirs(dirs, stop_at):
    """
    Remove each folder if empty, then its parents while they are empty, never
    climbing to or above `stop_at`. os.rmdir refuses a folder that holds
    anything, so nothing but empty folders can go. Returns how many went.
    """
    stop = os.path.realpath(stop_at)
    removed = 0
    for d in sorted(set(dirs), key=lambda p: p.count(os.sep), reverse=True):
        while d:
            real = os.path.realpath(d)
            if real == stop or not real.startswith(stop + os.sep):
                break
            try:
                os.rmdir(d)
            except OSError:
                break
            removed += 1
            d = os.path.dirname(d)
    return removed


def sweep_orphan_reference_scores(conn, step=2_000_000, progress=None):
    """
    Delete the face_similarity_scores rows whose reference face no longer
    exists: what purge_rows(reference_scores=False) left. One pass over the
    table in id windows, committing after each, so the catalog's write lock is
    held for one window at a time rather than for the whole pass.
    progress(done_up_to, last_id) is called after each window.
    Returns the number of rows deleted.
    """
    try:
        last = conn.execute('SELECT MAX(id) FROM face_similarity_scores').fetchone()[0]
    except sqlite3.OperationalError:
        return 0
    if not last:
        return 0
    deleted = 0
    for low in range(0, last + 1, step):
        cur = conn.execute(
            'DELETE FROM face_similarity_scores WHERE id >= ? AND id < ? AND NOT EXISTS '
            '(SELECT 1 FROM face_detections fd WHERE fd.id = reference_face_detection_id)',
            (low, low + step))
        deleted += max(cur.rowcount, 0)
        conn.commit()
        if progress:
            progress(min(low + step, last), last)
    return deleted
