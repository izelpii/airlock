#!/usr/bin/env python3
"""
Index Photos for Image Search: measure what each photo looks like.

documentation/specs/reverseImageSearch-spec.md section 6.

For every live primary file, a picture (normally the 1200 display copy) goes to
backend-clip, and the 384 numbers that come back are stored in
<catalog>/embeddings.db. Reverse image search compares an uploaded picture with
those numbers. Reads workflow_results.db, writes ONLY embeddings.db.

Three phases, each resumable:

  prune   forget vectors whose file is gone, removed, no longer a primary, or
          edited since it was measured (edit_version behind), so phase 2 picks
          the edited ones up again;
  select  live primaries with no vector and no failure that is not yet due,
          newest first, so recent imports become searchable first during a
          long backfill;
  embed   in batches of IMAGE_INDEX_BATCH: prepare each picture, one POST to
          /embed-batch, one committed write. A batch is the unit of stopping.

Which picture: the 1200 rung (pinned, as the perceptual-hash backfill does -
NOT pe_identify_pets._display_path, which takes the widest), else the 2048,
else the original when Pillow can read it. A RAW with no derivative is a
'no_display_copy' failure. A video is measured by its poster; a video with no
poster yet is skipped without a failure and picked up on a later run.

The service down, or no model, fails the run with a message that says which,
and records no per-file failures: nothing is wrong with the files.
"""

import io
import json
import os
import sqlite3
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))

import requests  # noqa: E402
from PIL import Image, ImageOps  # noqa: E402

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:                       # pragma: no cover - the backend image has it
    pass

import image_index  # noqa: E402
import media_types  # noqa: E402
from lib.stopping import stop_requested, record_stopped, stop_message  # noqa: E402

CLIP_URL = os.environ.get('CLIP_URL', 'http://clip.airlock.lan')
BATCH = int(os.environ.get('IMAGE_INDEX_BATCH', '32'))
SHORT_SIDE = 256
JPEG_QUALITY = 90
HTTP_TIMEOUT = float(os.environ.get('IMAGE_INDEX_TIMEOUT', '180'))
PRUNE_CHUNK = 10000

VIDEO_TYPES = tuple(sorted(media_types.VIDEO_EXTENSIONS))
IMAGE_TYPES = tuple(sorted(media_types.IMAGE_EXTENSIONS))
RAW_TYPES = frozenset(media_types.RAW_EXTENSIONS)


class ServiceUnavailable(Exception):
    """backend-clip is unreachable, or has no image model."""


# ── Progress plumbing (test_subprocess_progress.py checks these names) ───────

def _wal_pragmas(conn, timeout_ms: int = 30000):
    try:
        conn.execute('PRAGMA busy_timeout=%d' % timeout_ms)
    except sqlite3.Error:
        pass


def _db_update_progress(catalog_db_path: str, execution_id: int,
                        processed: int, total: int):
    """Never raises: progress reporting is not worth a job."""
    try:
        conn = sqlite3.connect(catalog_db_path, timeout=30)
        try:
            _wal_pragmas(conn, 30000)
            conn.execute('UPDATE workflow_executions SET processed_files=?, '
                         ' total_files=? WHERE id=?',
                         (processed, total, execution_id))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        print(f'[progress] could not record {processed}/{total}: {exc}', file=sys.stderr)


def _db_complete(catalog_db_path: str, execution_id: int, status: str,
                 error_message: str = None, skipped_files: int = 0):
    """Never raises: usually called from an exception handler."""
    try:
        conn = sqlite3.connect(catalog_db_path, timeout=30)
        try:
            _wal_pragmas(conn, 30000)
            conn.execute('''UPDATE workflow_executions
                               SET status=?, completed_at=CURRENT_TIMESTAMP,
                                   error_message=?, skipped_files=?
                             WHERE id=?''',
                         (status, error_message, skipped_files, execution_id))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        print(f'[complete] could not mark execution {execution_id} as {status}: {exc}',
              file=sys.stderr)


# ── The service ──────────────────────────────────────────────────────────────

def service_health(url=None):
    """(model, dims) from /health, or raise ServiceUnavailable with what to do."""
    base = (url or CLIP_URL).rstrip('/')
    try:
        r = requests.get(base + '/health', timeout=10)
        r.raise_for_status()
        h = r.json()
    except Exception as exc:
        raise ServiceUnavailable(
            f'backend-clip is not running ({exc.__class__.__name__}): start it with '
            f'start-all.sh, which starts it when a catalog has image search on')
    if not (h.get('present') or {}).get('image'):
        raise ServiceUnavailable(
            'backend-clip has no image model: export it with tools/export_image_model.py '
            'into systems/backend-clip/weights/')
    return h.get('model'), int(h.get('dims') or 512)


def embed_batch(pictures, url=None):
    """[jpeg bytes] -> ({index: vector}, {index: error}, model)."""
    base = (url or CLIP_URL).rstrip('/')
    files = [('images', (f'{i}.jpg', data, 'image/jpeg')) for i, data in enumerate(pictures)]
    try:
        r = requests.post(base + '/embed-batch', files=files, timeout=HTTP_TIMEOUT)
    except requests.RequestException as exc:
        raise ServiceUnavailable(f'backend-clip did not answer: {exc}')
    if r.status_code == 503:
        raise ServiceUnavailable(f'backend-clip is busy or has no model: {r.text[:200]}')
    r.raise_for_status()
    body = r.json()
    vectors, errors = {}, {}
    for item in body.get('results', []):
        if 'embedding' in item:
            vectors[item['index']] = item['embedding']
        else:
            errors[item['index']] = item.get('error') or 'unknown'
    return vectors, errors, body.get('model')


# ── Which picture ────────────────────────────────────────────────────────────

def _resolve(rel, root):
    if not rel:
        return None
    return rel if os.path.isabs(rel) else os.path.join(root, rel)


def shrink(img):
    """Short side to SHORT_SIDE, JPEG q90: ~20 KB instead of ~300 KB."""
    if img.mode != 'RGB':
        img = img.convert('RGB')
    w, h = img.size
    scale = SHORT_SIDE / float(min(w, h))
    if scale < 1:
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.BICUBIC)
    buf = io.BytesIO()
    img.save(buf, 'JPEG', quality=JPEG_QUALITY)
    return buf.getvalue()


def load_picture(path, is_original=False, orientation=1):
    """A prepared JPEG for one file. Raises on anything Pillow cannot read."""
    with Image.open(path) as img:
        if img.format == 'JPEG':
            img.draft('RGB', (SHORT_SIDE * 2, SHORT_SIDE * 2))
        img.load()
        if is_original:
            img = ImageOps.exif_transpose(img)
            if orientation and orientation != 1:
                from lib.orientation import apply_user
                img = apply_user(img, orientation)
        return shrink(img)


def edit_versions(conn):
    """{file_id: version}, the photo_edits rule (COUNT of history rows)."""
    try:
        return {r[0]: r[1] for r in conn.execute(
            'SELECT file_id, COUNT(*) FROM photo_edit_history GROUP BY file_id')}
    except sqlite3.Error:
        return {}


def live_primaries(conn):
    """{file_id: file_type} for every live file that is not a group secondary."""
    try:
        rows = conn.execute('''
            SELECT fc.id, LOWER(COALESCE(fc.file_type, '')) FROM file_contents fc
              LEFT JOIN image_groups g ON g.id = fc.image_group_id
             WHERE fc.removed_at IS NULL
               AND (fc.image_group_id IS NULL OR g.id IS NULL OR g.primary_file_id = fc.id)''')
    except sqlite3.OperationalError:          # a catalog before image_groups
        rows = conn.execute("SELECT id, LOWER(COALESCE(file_type, '')) FROM file_contents "
                            "WHERE removed_at IS NULL")
    return {r[0]: r[1] for r in rows}


def _ext(file_type):
    t = file_type or ''
    return t if t.startswith('.') or not t else '.' + t


def indexable(conn, primaries=None):
    """
    The live primaries this workflow would measure: photos, plus videos that
    have a poster. What the page calls coverage.indexable.
    """
    primaries = primaries if primaries is not None else live_primaries(conn)
    posters = {r[0] for r in conn.execute(
        "SELECT DISTINCT original_file_id FROM alternative_versions WHERE rung = 'video_poster'")}
    n = 0
    for fid, ft in primaries.items():
        ext = _ext(ft)
        if ext in media_types.IMAGE_EXTENSIONS:
            n += 1
        elif ext in media_types.VIDEO_EXTENSIONS and fid in posters:
            n += 1
    return n


def picture_for(conn, file_id, file_type, file_path, target_dir, original_root):
    """
    (path, source, is_original) for one file; (None, reason, False) when it has
    none: 'no_display_copy' is a failure, 'waiting' (a video with no poster yet)
    and 'not_media' are not.
    """
    ext = _ext(file_type)
    if ext in media_types.VIDEO_EXTENSIONS:
        row = conn.execute("SELECT alternative_file_path FROM alternative_versions "
                           "WHERE original_file_id = ? AND rung = 'video_poster' "
                           "ORDER BY id DESC LIMIT 1", (file_id,)).fetchone()
        if not row or not row[0]:
            return None, 'waiting', False
        return _resolve(row[0], target_dir), 'video_poster', False
    if ext not in media_types.IMAGE_EXTENSIONS:
        return None, 'not_media', False
    row = conn.execute("SELECT alternative_file_path, rung FROM alternative_versions "
                       "WHERE original_file_id = ? AND rung IN ('1200', '2048') "
                       "ORDER BY (rung = '1200') DESC, width ASC, id ASC LIMIT 1",
                       (file_id,)).fetchone()
    if row and row[0]:
        path = _resolve(row[0], target_dir)
        if os.path.isfile(path):
            return path, row[1], False
    if ext in RAW_TYPES:
        return None, 'no_display_copy', False
    path = _resolve(file_path, original_root)
    if not path or not os.path.isfile(path):
        return None, 'no_display_copy', False
    return path, 'original', True


# ── Phases ───────────────────────────────────────────────────────────────────

def phase_prune(conn, idx, primaries, versions):
    """Drop rows for files gone, removed or secondary, and rows behind an edit."""
    stale = []
    stored = idx.execute('SELECT file_id, edit_version FROM image_vectors').fetchall()
    for i in range(0, len(stored), PRUNE_CHUNK):
        for fid, ver in stored[i:i + PRUNE_CHUNK]:
            if fid not in primaries or versions.get(fid, 0) > (ver or 0):
                stale.append(fid)
    return image_index.delete(idx, stale) if stale else 0


def phase_select(conn, idx, primaries):
    """Ids to embed now, newest first."""
    have = {r[0] for r in idx.execute('SELECT file_id FROM image_vectors')}
    blocked = image_index.blocked_failures(idx)
    return sorted((fid for fid in primaries if fid not in have and fid not in blocked),
                  reverse=True)


def execute(source_dir, target_dir, files, progress_callback,
            catalog_id=None, catalog=None, execution_id=None, clip_url=None):
    """Index Photos for Image Search. Returns statistics about the run."""
    catalog_db_path = os.path.join(target_dir, 'workflow_results.db')
    if not os.path.exists(catalog_db_path):
        raise FileNotFoundError(f'no catalog database at {catalog_db_path}')

    original_root = target_dir
    try:
        if catalog is None and catalog_id is not None:
            from catalog import Catalog
            catalog = Catalog.get_by_id(catalog_id)
        if catalog is not None and getattr(catalog, 'ingest_mode', None) == 'reference' \
                and getattr(catalog, 'source_root', None):
            original_root = catalog.source_root
    except Exception as exc:
        print(f'  (could not read the catalog record: {exc}; originals resolve under the catalog)')

    # Before anything else, so a missing service fails fast and records nothing.
    model, dims = service_health(clip_url)
    print(f'backend-clip: {model}, {dims}-d')

    conn = sqlite3.connect(f'file:{catalog_db_path}?mode=ro', uri=True, timeout=60)
    _wal_pragmas(conn, 60000)
    idx = image_index.connect(target_dir, create=True)
    try:
        image_index.ensure_schema(idx, model, dims)     # raises ModelMismatch

        primaries = live_primaries(conn)
        versions = edit_versions(conn)

        print('Phase 1: prune')
        pruned = phase_prune(conn, idx, primaries, versions)
        print(f'  {pruned} stale vector(s) forgotten')

        print('Phase 2: select')
        todo = phase_select(conn, idx, primaries)
        total = len(todo)
        print(f'  {total} file(s) to measure; {len(primaries)} live primary file(s)')
        if progress_callback:
            progress_callback(0, total)

        print('Phase 3: embed')
        paths = {}
        for i in range(0, total, 2000):
            chunk = todo[i:i + 2000]
            marks = ','.join('?' * len(chunk))
            for r in conn.execute(f'SELECT id, file_type, file_path FROM file_contents '
                                  f'WHERE id IN ({marks})', chunk):
                paths[r[0]] = (r[1], r[2])

        processed = embedded = failed = waiting = 0
        started = time.time()
        for b in range(0, total, BATCH):
            if execution_id and stop_requested(catalog_db_path, execution_id):
                msg = stop_message(processed, total)
                record_stopped(catalog_db_path, execution_id, processed_files=processed,
                               skipped_files=failed, message=msg)
                print(msg)
                return {'stopped': True, 'message': msg, 'embedded': embedded,
                        'failed': failed, 'pruned': pruned}
            batch_ids = todo[b:b + BATCH]
            pictures, owners = [], []
            for fid in batch_ids:
                ft, fp = paths.get(fid, (None, None))
                path, source, is_original = picture_for(conn, fid, ft, fp, target_dir,
                                                        original_root)
                if path is None:
                    if source == 'no_display_copy':
                        image_index.record_failure(idx, fid, source, commit=False)
                        failed += 1
                    else:
                        waiting += 1
                    continue
                try:
                    orientation = 1
                    if is_original:
                        from lib.orientation import user_orientation
                        orientation = user_orientation(conn, fid)
                    pictures.append(load_picture(path, is_original, orientation))
                    owners.append((fid, source))
                except Exception as exc:
                    image_index.record_failure(idx, fid, 'decode', commit=False)
                    failed += 1
                    print(f'  {fid}: cannot read {os.path.basename(path)}: {exc}')
            idx.commit()
            if pictures:
                vectors, errors, got_model = embed_batch(pictures, clip_url)
                if got_model and got_model != model:
                    raise image_index.ModelMismatch(model, got_model)
                rows = []
                for k, (fid, source) in enumerate(owners):
                    if k in vectors:
                        rows.append((fid, vectors[k], source, versions.get(fid, 0)))
                    else:
                        image_index.record_failure(idx, fid, 'decode', commit=False)
                        failed += 1
                embedded += image_index.put_many(idx, rows, dims)
                idx.commit()
            processed += len(batch_ids)
            if progress_callback:
                progress_callback(processed, total)
            if processed and processed % (BATCH * 50) == 0:
                rate = (time.time() - started) / processed
                print(f'  {processed}/{total} ({rate * 1000:.0f} ms per file)')

        print(f'  {embedded} measured, {failed} could not be, '
              f'{waiting} waiting (videos without a poster yet, or not pictures)')
        return {'pruned': pruned, 'selected': total, 'embedded': embedded,
                'failed': failed, 'waiting': waiting, 'model': model}
    finally:
        idx.close()
        conn.close()


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='Index Photos for Image Search (subprocess mode)')
    parser.add_argument('--execution-id', type=int, required=True)
    parser.add_argument('--target-dir', type=str, required=True)
    parser.add_argument('--catalog-id', type=int, required=True)
    args = parser.parse_args()

    catalog_db_path = os.path.join(args.target_dir, 'workflow_results.db')

    def subprocess_progress(processed, total=None):
        _db_update_progress(catalog_db_path, args.execution_id, processed,
                            total if total is not None else processed)

    try:
        result = execute(source_dir=None, target_dir=args.target_dir, files=[],
                         progress_callback=subprocess_progress,
                         catalog_id=args.catalog_id,
                         execution_id=args.execution_id)
        if not (isinstance(result, dict) and result.get('stopped')):
            _db_complete(catalog_db_path, args.execution_id, 'completed',
                         skipped_files=int((result or {}).get('failed') or 0))
        print(json.dumps({k: v for k, v in (result or {}).items() if k != 'message'}))
        print(f'Subprocess execution {args.execution_id} completed.')
    except Exception as exc:
        import traceback
        traceback.print_exc()
        _db_complete(catalog_db_path, args.execution_id, 'failed', str(exc))
        sys.exit(1)
