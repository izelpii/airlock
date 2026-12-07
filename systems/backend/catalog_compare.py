"""
Compare a catalog with another one, and put the results in albums
(documentation/specs/catalog-transfer-spec.md section 12).

Exact matches come from a SHA-256 join between the two databases, the other one
ATTACHed read-only and its idx_fc_sha256 index doing the work. Files are judged
one by one and then gathered by image group, because the other catalog may have
the JPG and not the RAW:

  duplicates  every file of the image is live in the other catalog
  partly      some of its files are
  removed     its files exist there only as removed rows (the other owner
              removed them on purpose - for review, never to move blindly)
  only_here   none of its files is there at all

Near-duplicates (resized or re-saved copies) are optional and need image search
on in both catalogs with the same model: each remaining photo's best cosine in
the other catalog, kept at or above the 'same' band. That album is for review
and is never offered for Move from the dialog.

Albums are created in THIS catalog. Moving its Duplicates album to the other
catalog is deduplication (section 12.4): nothing is copied, metadata is merged
into the other catalog's rows, and the copies here are purged.
"""

import os
import sqlite3
import threading
import traceback
from datetime import date

import catalog_transfers as ct

BUCKETS = ('duplicates', 'partly', 'removed', 'only_here', 'similar')
CHUNK_QUERIES = 4096


def _app():
    import app                                    # circular at import time only
    return app


def album_name(bucket, other_name, day=None):
    day = day or date.today().isoformat()
    return {
        'duplicates': f'Duplicates in {other_name} ({day})',
        'partly': f'Partly in {other_name} ({day})',
        'removed': f'Removed in {other_name} ({day})',
        'only_here': f'Only in this catalog, not in {other_name} ({day})',
        'similar': f'Similar in {other_name} ({day})',
    }[bucket]


def _connect(catalog, other):
    """This catalog's database, with the other one attached READ-ONLY as `other`."""
    from urllib.parse import quote
    here = os.path.join(catalog.target_directory, 'workflow_results.db')
    there = os.path.join(other.target_directory, 'workflow_results.db')
    conn = sqlite3.connect(f'file:{quote(here)}', uri=True, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute('ATTACH DATABASE ? AS other', (f'file:{quote(there)}?mode=ro',))
    return conn


def exact_buckets(catalog, other):
    """
    {bucket: [(primary file id, master_datetime)]} for the four exact buckets,
    plus {'files': n, 'images': n}.
    """
    conn = _connect(catalog, other)
    try:
        rows = conn.execute('''
            SELECT fc.id, fc.image_group_id, fc.master_datetime,
                   EXISTS (SELECT 1 FROM other.file_contents o
                            WHERE o.sha256_hash = fc.sha256_hash AND o.removed_at IS NULL) AS live,
                   EXISTS (SELECT 1 FROM other.file_contents o
                            WHERE o.sha256_hash = fc.sha256_hash
                              AND o.removed_at IS NOT NULL) AS removed
              FROM file_contents fc
             WHERE fc.removed_at IS NULL AND fc.sha256_hash IS NOT NULL''').fetchall()
        primaries = {}
        try:
            for r in conn.execute('SELECT id, primary_file_id FROM image_groups'):
                primaries[r[0]] = r[1]
        except sqlite3.OperationalError:
            pass
    finally:
        conn.close()
    groups = {}
    for r in rows:
        key = ('g', r['image_group_id']) if r['image_group_id'] is not None else ('f', r['id'])
        groups.setdefault(key, []).append(r)
    out = {b: [] for b in BUCKETS}
    for key, members in groups.items():
        ids = {m['id'] for m in members}
        primary = primaries.get(key[1]) if key[0] == 'g' else None
        if primary not in ids:
            primary = min(ids)
        when = next((m['master_datetime'] for m in members if m['id'] == primary), None)
        live = [m['live'] for m in members]
        if all(live):
            bucket = 'duplicates'
        elif any(live):
            bucket = 'partly'
        elif any(m['removed'] for m in members):
            bucket = 'removed'
        else:
            bucket = 'only_here'
        out[bucket].append((primary, when or ''))
    for b in out:
        out[b].sort(key=lambda x: (x[1], x[0]))
    return out, {'files': len(rows), 'images': len(groups)}


def near_duplicates(catalog, other, candidate_ids, progress=None):
    """
    [(file id, score)] for candidates whose best match in the other catalog is
    at or above the 'same' band. None when the two indexes cannot be compared.
    """
    import numpy as np
    import image_search
    here = image_search.load(catalog.target_directory)
    there = image_search.load(other.target_directory)
    if not here or not there or here.model != there.model or here.dims != there.dims \
            or not len(there.ids):
        return None
    same = image_search.BANDS['same']
    wanted = [f for f in candidate_ids if here.vector_of(f) is not None]
    m = there.matrix.astype(np.float32)
    out = []
    for i in range(0, len(wanted), CHUNK_QUERIES):
        chunk = wanted[i:i + CHUNK_QUERIES]
        q = np.stack([here.vector_of(f) for f in chunk]).astype(np.float32)
        best = (q @ m.T).max(axis=1)
        out += [(f, float(s)) for f, s in zip(chunk, best) if s >= same]
        if progress:
            progress(min(i + CHUNK_QUERIES, len(wanted)), len(wanted))
    return out


def near_duplicates_possible(catalog, other):
    """(possible, reason) for the dialog's near-duplicates tick."""
    import image_index
    metas = []
    for c in (catalog, other):
        conn = image_index.connect(c.target_directory)
        if conn is None:
            return False, f'{c.name} has no image search index.'
        try:
            metas.append(image_index.get_meta(conn))
        finally:
            conn.close()
    if not metas[0].get('model') or not metas[1].get('model'):
        return False, 'Both catalogs need image search turned on and indexed.'
    if metas[0].get('model') != metas[1].get('model') or \
            str(metas[0].get('dims')) != str(metas[1].get('dims')):
        return False, 'The two catalogs were indexed with different models.'
    return True, None


def create_album(catalog, name, file_ids):
    """One album with one section holding these files, in order. Returns its id."""
    conn = sqlite3.connect(os.path.join(catalog.target_directory, 'workflow_results.db'),
                           timeout=60)
    try:
        base, n = name, 1
        while conn.execute('SELECT 1 FROM albums WHERE name = ?', (name,)).fetchone():
            n += 1
            name = f'{base} ({n})'
        album_id = conn.execute("INSERT INTO albums (name, description, mode) VALUES (?, ?, 'tools')",
                                (name, 'Made by Compare with another catalog.')).lastrowid
        section_id = conn.execute('INSERT INTO album_sections (album_id, name, position) '
                                  'VALUES (?, ?, 0)', (album_id, name)).lastrowid
        conn.executemany('INSERT OR IGNORE INTO section_photos (section_id, file_id, position) '
                         'VALUES (?, ?, ?)',
                         [(section_id, fid, pos) for pos, fid in enumerate(file_ids)])
        conn.commit()
        return album_id
    finally:
        conn.close()


def preview(catalog, other):
    buckets, totals = exact_buckets(catalog, other)
    possible, reason = near_duplicates_possible(catalog, other)
    return {'counts': {b: len(buckets[b]) for b in BUCKETS if b != 'similar'},
            'totals': totals, 'near_duplicates_possible': possible,
            'near_duplicates_reason': reason}


# ── the job ──────────────────────────────────────────────────────────────────

def start(compare_id):
    th = threading.Thread(target=_run, args=(compare_id,), daemon=True,
                          name=f'catalog-compare-{compare_id}')
    th.start()
    return th


def _emit(compare_id, **data):
    app = _app()
    try:
        app.socketio.emit('catalog_compare_progress', {'compare_id': compare_id, **data})
    except Exception:
        pass


def _run(compare_id):
    app = _app()
    db = app.db.db_path
    job = ct.get_compare(db, compare_id)
    try:
        catalog = app.Catalog.get_by_id(job['catalog_id'])
        other = app.Catalog.get_by_id(job['other_catalog_id'])
        if not catalog or not other:
            raise RuntimeError('One of the two catalogs no longer exists.')
        ct.update_compare(db, compare_id, phase_detail='Matching every file by its SHA-256')
        _emit(compare_id, status='running', phase_detail='Matching')
        buckets, totals = exact_buckets(catalog, other)
        counts = {b: len(buckets[b]) for b in BUCKETS if b != 'similar'}
        if job['near_duplicates']:
            candidates = [fid for fid, _ in buckets['only_here'] + buckets['removed']]

            def progress(done, total):
                ct.update_compare(db, compare_id,
                                  phase_detail=f'Looking for near-duplicates: {done:,} of {total:,}')
                _emit(compare_id, status='running', done=done, total=total)
            found = near_duplicates(catalog, other, candidates, progress)
            if found is not None:
                found_ids = {f for f, _ in found}
                buckets['similar'] = [x for x in buckets['only_here'] + buckets['removed']
                                      if x[0] in found_ids]
                counts['similar'] = len(buckets['similar'])
        # Roles may have changed while it ran (spec 12.5): checked again before
        # anything is written.
        if not (app._user_owns_catalog(job['user_id'], catalog.id)
                and app._user_owns_catalog(job['user_id'], other.id)):
            raise RuntimeError('Owner access was withdrawn.')
        wanted = job['requested_albums'] or ['duplicates', 'partly', 'removed', 'only_here',
                                             'similar']
        albums = {}
        for b in BUCKETS:
            if b in wanted and buckets[b]:
                albums[b] = create_album(catalog, album_name(b, other.name),
                                         [fid for fid, _ in buckets[b]])
        ct.update_compare(db, compare_id, status='done', counts_json={**counts, **totals},
                          albums_json=albums, phase_detail=None, finished_at=ct.now_text())
        _emit(compare_id, status='done', counts=counts, albums=albums)
    except Exception as exc:
        traceback.print_exc()
        ct.update_compare(db, compare_id, status='failed', error=str(exc),
                          phase_detail=None, finished_at=ct.now_text())
        _emit(compare_id, status='failed', error=str(exc))
