"""
Catalog transfers: the work (documentation/specs/catalog-transfer-spec.md §3, §6-§8).

One background thread per transfer walks its phases. Each phase's progress is
in the database (catalog_transfers.py), so after a restart resume_all() picks up
where the previous process stopped:

  planning   snapshot the album, expand image groups, look each hash up in the
             target, write the manifest                                   (§6.2)
  staging    link (or copy) each original into the target's
             cache/CatalogTransfers/, re-hash it, then publish by one rename
             into transfers/ and queue the target's Import transfers        (§6.3, 6.4)
  published  wait for the import to consume the folder                      (§6.5)
  applying   dates, descriptions, orientation and the album, by SHA-256     (§7)
  verifying  every file must have a LIVE row with its hash in the target    (§6.6)
  cleaning   move only: purge the source, one image group at a time         (§8)

The source is never touched before `cleaning`, and a group is cleaned only when
every one of its files is verified in the target.

app.py's helpers (_apply_photo_date, _restore_derivatives, _photo_edit_rebuild,
the role checks...) are reached through a lazy `import app`, as
wormhole_transfer.album_files does: circular only at import time.
"""

import importlib.util
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import traceback
from datetime import datetime

import catalog_cleanup
import catalog_transfers as ct
import moved_assets

CHUNK = 8 * 1024 * 1024
MAX_FILES = int(os.environ.get('AIRLOCK_CATALOG_TRANSFER_MAX_FILES', '50000'))
WAIT_POLL_SECONDS = float(os.environ.get('AIRLOCK_CATALOG_TRANSFER_POLL', '15'))
BUSY_POLL_SECONDS = float(os.environ.get('AIRLOCK_CATALOG_TRANSFER_BUSY_POLL', '60'))
BUSY_GIVE_UP_SECONDS = 24 * 3600
CLEAN_BATCH = 200
# How often the counters are recomputed while a phase works through its files.
PROGRESS_SECONDS = 2.0
MARGIN_BYTES = 256 * 1024 * 1024
STAGING_DIRNAME = 'CatalogTransfers'

# The tables a move's cleaning writes in the source (§8.6). A running workflow
# whose write set meets these - or whose write set is unknown - holds it back.
CLEAN_TABLES = frozenset({
    'file_contents', 'alternative_versions', 'event_files', 'events', 'section_photos',
    'album_sections', 'people', 'face_detections', 'face_contents', 'ai_face_contents',
    'face_cluster_members', 'face_ai_tags', 'face_ai_rejections', 'face_ai_reviews',
    'similar_people_items', 'face_identity_checks',
    'face_similarity_scores',
    'face_similarity_scores_audit', 'face_best_match', 'pet_detections', 'ai_pet_contents',
    'pet_similarity_scores', 'pet_cluster_members', 'exif_data', 'exif_raw', 'photo_edits',
    'photo_edit_history', 'file_operations', 'import_items', 'image_groups', 'embeddings.db'})

# The catalog's own file names: <YYYYMMDDhhmmss>-<sha10>-<original name>. The
# prefix is dropped when staging, or the target would add a second one.
_CATALOG_NAME = re.compile(r'^(\d{14})-([0-9a-fA-F]{10})-(.+)$')


def _app():
    import app                                    # circular at import time only
    return app


def link_enabled():
    return os.environ.get('AIRLOCK_CATALOG_TRANSFER_LINK', '1').strip() not in ('0', 'false', 'no')


class Refused(Exception):
    """A transfer that must not start (spec §6.2.1)."""

    def __init__(self, message, status=409, code='refused', details=None):
        super().__init__(message)
        self.message, self.status, self.code, self.details = message, status, code, details


# ── paths ────────────────────────────────────────────────────────────────────

def staging_root(target_dir):
    return os.path.join(target_dir, 'cache', STAGING_DIRNAME)


def staging_dir(target_dir, folder):
    return os.path.join(staging_root(target_dir), folder)


def manifest_path(target_dir, folder):
    return os.path.join(staging_root(target_dir), f'{folder}.manifest.json')


def transfers_root(target_dir):
    return os.path.join(target_dir, 'transfers')


def _db_path(catalog):
    return os.path.join(catalog.target_directory, 'workflow_results.db')


def _connect(catalog):
    conn = sqlite3.connect(_db_path(catalog), timeout=60)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA busy_timeout=60000')
    except sqlite3.Error:
        pass
    return conn


def _chunks(seq, n=500):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _same_device(a, b):
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


# ── folder names that can never date a photo (§6.3) ─────────────────────────

_import_module = None
_import_module_lock = threading.Lock()


def _importer():
    """io_picture_import_workflow, loaded the way app._restore_derivatives loads it."""
    global _import_module
    with _import_module_lock:
        if _import_module is None:
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                'workflows', 'io_picture_import_workflow.py')
            spec = importlib.util.spec_from_file_location('io_picture_import_workflow', path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            _import_module = module
        return _import_module


def _dates_a_photo(*parts):
    """True when the importer would date a photo from this folder path."""
    try:
        found = _importer().extract_date_from_directory_path(
            os.path.join('/x', *parts, 'photo.jpg'), '/x')
    except Exception:
        return False
    return bool(found and found.get('year') and found.get('month'))


def _safe(name, fallback):
    """
    One path component from a user's album, section or file name: no
    separators, no control characters, and no leading dot - the import skips a
    folder or file whose name starts with one. Spaces are kept.
    """
    out = re.sub(r'[\x00-\x1f\x7f/\\]', '-', name or '').strip().lstrip('.').strip()
    return out[:150] or fallback


def folder_names(album_name, section_names):
    """
    The album's folder and each section's, none of which the importer reads as
    a date - not alone, not together. A trailing date is what it reads, so a
    word is appended; if that is not enough, a plain name is used.
    """
    album = _safe(album_name, 'album')
    if _dates_a_photo(album):
        album = f'{album} (album)'
    if _dates_a_photo(album):
        album = 'album'
    out = []
    for i, name in enumerate(section_names):
        sec = _safe(name, f'section {i + 1}')
        if _dates_a_photo(album, sec):
            sec = f'{sec} (section)'
        if _dates_a_photo(album, sec):
            sec = f'section {i + 1}'
        out.append(sec)
    return album, out


def staged_file_name(file_name):
    m = _CATALOG_NAME.match(file_name or '')
    return _safe(m.group(3) if m else file_name, 'file')


def _unique(used, directory, name):
    """`photo.jpg`, then `photo (2).jpg` within one planned folder (case-blind)."""
    stem, ext = os.path.splitext(name)
    candidate, n = name, 2
    while (directory, candidate.lower()) in used:
        candidate = f'{stem} ({n}){ext}'
        n += 1
    used.add((directory, candidate.lower()))
    return candidate


# ── planning: shared by the preview and the runner (§6.2) ────────────────────

def snapshot_album(conn, album_id):
    album = conn.execute('SELECT id, name, description, mode FROM albums WHERE id = ?',
                         (album_id,)).fetchone()
    if not album:
        return None
    album = dict(album)
    sections = []
    for s in conn.execute('SELECT id, name, description, position, cover_file_id '
                          'FROM album_sections WHERE album_id = ? ORDER BY position, id',
                          (album_id,)).fetchall():
        s = dict(s)
        s['file_ids'] = [r[0] for r in conn.execute(
            'SELECT file_id FROM section_photos WHERE section_id = ? ORDER BY position, id',
            (s['id'],)).fetchall()]
        sections.append(s)
    album['sections'] = sections
    return album


def _owner_role_check(user_id, *catalogs):
    app = _app()
    return all(app._user_owns_catalog(user_id, c.id) for c in catalogs)


def plan(source, target, album_id, mode, confirm_published=False, user_id=None,
         check_pair=True, transfer_id=None):
    """
    Everything a transfer will do, without writing anything. Raises Refused.
    Returns {album, files, manifest, counts, warnings, disk}.
    """
    app = _app()
    if source.id == target.id:
        raise Refused('Choose another catalog: this album is already in this one.', 400,
                      'same_catalog')
    if not source.target_directory or not target.target_directory:
        raise Refused('Both catalogs need a directory.', 400, 'no_directory')
    if mode not in ('copy', 'move'):
        raise Refused("mode must be 'copy' or 'move'", 400, 'bad_mode')
    if mode == 'move' and getattr(source, 'ingest_mode', 'copy') == 'reference':
        raise Refused('This catalog references originals it does not own; only Copy is '
                      'possible.', 409, 'reference_mode')
    if check_pair:
        busy = ct.active_for_pair(app.db.db_path, source.id, target.id)
        if busy and busy['id'] != transfer_id:
            raise Refused('Another transfer between these two catalogs is still running. '
                          'Wait for it to finish.', 409, 'pair_busy',
                          {'transfer_id': busy['id']})

    src_root = app._original_root(source)
    tgt_root = app._original_root(target)
    conn = _connect(source)
    try:
        album = snapshot_album(conn, album_id)
        if album is None:
            raise Refused('Album not found', 404, 'not_found')
        if mode == 'move':
            used_by = app._deployments_using_album(app.CatalogDatabase(source.target_directory),
                                                   album_id)
            if used_by:
                raise Refused(f'This album is published by: {", ".join(used_by)}. Remove it '
                              f'from {"those deployments" if len(used_by) > 1 else "that deployment"} '
                              f'before moving it.', 409, 'album_published')

        # ── the files: every listed photo, expanded to its whole image group ─
        cur = conn.cursor()
        listed, section_of = [], {}
        for s in album['sections']:
            for fid in s['file_ids']:
                if fid not in section_of:
                    section_of[fid] = s['id']
                    listed.append(fid)
        order, seen, listed_by = [], set(), {}
        for fid in listed:
            for g in catalog_cleanup.image_file_ids(cur, fid):
                if g not in seen:
                    seen.add(g)
                    order.append(g)
                    listed_by[g] = fid
        rows = {}
        for chunk in _chunks(order):
            for r in conn.execute(
                    f'SELECT id, file_path, file_name, file_size, sha256_hash, image_group_id, '
                    f'master_datetime, master_datetime_source, description, removed_at '
                    f'FROM file_contents WHERE id IN ({catalog_cleanup.in_clause(chunk)})',
                    chunk).fetchall():
                if r['removed_at'] is None:
                    rows[r['id']] = dict(r)
        order = [f for f in order if f in rows]
        if not order:
            raise Refused('This album has no photos or videos to send.', 400, 'empty')
        if len(order) > MAX_FILES:
            raise Refused(f'At most {MAX_FILES:,} files in one transfer; this album has '
                          f'{len(order):,}. Split it into smaller albums.', 413, 'too_many')

        edits, faces = {}, {}
        for chunk in _chunks(order):
            marks = catalog_cleanup.in_clause(chunk)
            for r in catalog_cleanup.sqlite_try(
                    cur, f'SELECT file_id, orientation, version FROM photo_edits '
                         f'WHERE file_id IN ({marks})', chunk):
                edits[r['file_id']] = {'orientation': r['orientation'], 'version': r['version']}
            for r in catalog_cleanup.sqlite_try(
                    cur, f'SELECT fd.file_id, fd.x, fd.y, fd.w, fd.h, fd.image_width, '
                         f'fd.image_height, p.name FROM face_detections fd '
                         f'JOIN people p ON p.id = fd.person_id WHERE fd.file_id IN ({marks})',
                    chunk):
                faces.setdefault(r['file_id'], []).append({
                    'box': [r['x'], r['y'], r['w'], r['h']],
                    'image_size': [r['image_width'], r['image_height']],
                    'person_name': r['name']})

        warnings = []
        if mode == 'move':
            other = [a for a in app._published_albums_with(conn, order) if a['id'] != album_id]
            if other and not confirm_published:
                raise Refused('Some of these photos are also in published albums: '
                              + ', '.join(a['name'] for a in other) + '. Moving them takes '
                              'them out of those albums too.', 409, 'in_published_albums',
                              {'albums': other})
            if other:
                warnings.append({'code': 'in_published_albums', 'albums': other})
            import wormhole_transfer
            sending = []
            for chunk in _chunks(order):
                marks = catalog_cleanup.in_clause(chunk)
                active = wormhole_transfer.ACTIVE_STATUSES
                sending += [dict(r) for r in catalog_cleanup.sqlite_try(
                    cur, f"SELECT DISTINCT wt.id, wt.album_name FROM wormhole_transfer_files wf "
                         f"JOIN wormhole_transfers wt ON wt.id = wf.transfer_id "
                         f"WHERE wt.direction = 'send' AND wt.status IN "
                         f"({','.join('?' * len(active))}) AND wf.file_id IN ({marks})",
                    (*active, *chunk))]
            if sending:
                raise Refused('Some of these photos are being sent by wormhole right now. '
                              'Wait for that transfer to finish, or cancel it.', 409,
                              'wormhole_sending', {'transfers': sending})
    finally:
        conn.close()

    # ── folder layout inside the transfer folder ────────────────────────────
    album_dir, section_dirs = folder_names(album['name'], [s['name'] for s in album['sections']])
    section_dir = {s['id']: d for s, d in zip(album['sections'], section_dirs)}
    used = set()

    # ── look each hash up in the target (§6.2) ──────────────────────────────
    tconn = _connect(target)
    files, counts = [], {'files': 0, 'bytes': 0, ct.NEW: 0, ct.LIVE_IN_TARGET: 0,
                         ct.RESTORE_IN_TARGET: 0, ct.PURGE_STALE_IN_TARGET: 0,
                         'damaged': 0, 'link_bytes': 0, 'copy_bytes': 0}
    stage_root = staging_root(target.target_directory)
    try:
        os.makedirs(stage_root, exist_ok=True)
    except OSError:
        pass
    try:
        for fid in order:
            r = rows[fid]
            src = app._resolve_path(r['file_path'], src_root)
            st = None
            try:
                st = os.stat(src)
            except OSError:
                pass
            sha = r['sha256_hash']
            if not sha and st:
                try:
                    from workflows.lib.ingest_io import hash_file
                    sha = hash_file(src, CHUNK)
                except OSError:
                    sha = None
            entry = {
                'source_file_id': fid,
                'image_group_key': (f"g{r['image_group_id']}" if r['image_group_id'] is not None
                                    else None),
                'sha256_hash': sha, 'file_name': r['file_name'],
                'file_size': (st.st_size if st else r['file_size']) or 0,
                'mtime_ns': st.st_mtime_ns if st else None,
                'source_path': src, 'rel_path': None, 'preflight': ct.NEW,
                'target_stale_ids': None, 'state': 'planned', 'error': None,
            }
            counts['files'] += 1
            counts['bytes'] += entry['file_size']
            if not st or not sha:
                entry['state'] = 'damaged'
                entry['error'] = 'The original is not on disk' if not st else \
                    'The original could not be read'
                counts['damaged'] += 1
            else:
                found = [dict(x) for x in tconn.execute(
                    'SELECT id, file_path, removed_at FROM file_contents WHERE sha256_hash = ? '
                    'ORDER BY id', (sha,)).fetchall()]
                if any(x['removed_at'] is None for x in found):
                    entry['preflight'] = ct.LIVE_IN_TARGET
                elif found:
                    present = [x['id'] for x in found if os.path.exists(
                        app._resolve_path(x['file_path'], tgt_root))]
                    if present:
                        entry['preflight'] = ct.RESTORE_IN_TARGET
                        entry['target_stale_ids'] = json.dumps(present[:1])
                    else:
                        entry['preflight'] = ct.PURGE_STALE_IN_TARGET
                        entry['target_stale_ids'] = json.dumps([x['id'] for x in found])
                counts[entry['preflight']] += 1
                if entry['preflight'] in ct.SENT:
                    sec = section_of.get(listed_by.get(fid))
                    d = os.path.join(album_dir, section_dir[sec]) if sec in section_dir \
                        else album_dir
                    entry['rel_path'] = os.path.join(
                        d, _unique(used, d, staged_file_name(r['file_name'])))
                    if link_enabled() and _same_device(src, stage_root):
                        counts['link_bytes'] += entry['file_size']
                    else:
                        counts['copy_bytes'] += entry['file_size']
            files.append(entry)
    finally:
        tconn.close()

    disk = disk_check(target, counts)

    # ── the manifest (§7.1) ─────────────────────────────────────────────────
    by_id = {f['source_file_id']: f for f in files}
    manifest = {
        'format': 1,
        'transfer_id': transfer_id,
        'mode': mode,
        'source': {'catalog_id': source.id, 'catalog_name': source.name},
        'created_at': ct.now_text(),
        'album': {
            'name': album['name'], 'description': album.get('description'),
            'mode': album.get('mode'),
            'sections': [{
                'name': s['name'], 'description': s.get('description'),
                'position': s['position'],
                'cover_sha256': (by_id.get(s['cover_file_id']) or {}).get('sha256_hash'),
                'photos': [by_id[f]['sha256_hash'] for f in s['file_ids']
                           if f in by_id and by_id[f]['sha256_hash']],
            } for s in album['sections']],
        },
        'files': [{
            'sha256': f['sha256_hash'], 'source_file_id': f['source_file_id'],
            'rel_path': f['rel_path'], 'file_name': staged_file_name(f['file_name']),
            'image_group': f['image_group_key'],
            'master_datetime': rows[f['source_file_id']]['master_datetime'],
            'master_datetime_source': rows[f['source_file_id']]['master_datetime_source'],
            'description': rows[f['source_file_id']]['description'],
            'orientation': (edits.get(f['source_file_id']) or {}).get('orientation', 1),
            'edit_version': (edits.get(f['source_file_id']) or {}).get('version'),
            'faces': faces.get(f['source_file_id'], []),
        } for f in files if f['sha256_hash']],
    }
    return {'album': album, 'files': files, 'manifest': manifest, 'counts': counts,
            'warnings': warnings, 'disk': disk}


def disk_check(target, counts):
    """
    The bytes the target's disk needs (§6.3.2): nothing for a linked file, its
    size for one copied from another disk (the import then links that copy),
    twice that when linking is switched off. Raises Refused 507.
    """
    import storage_alerts
    need = counts['copy_bytes'] * (1 if link_enabled() else 2)
    if not link_enabled():
        need += counts['link_bytes'] * 2
    need += MARGIN_BYTES if need else 0
    state = storage_alerts.disk_state(target.target_directory) or {}
    free = state.get('free')
    out = {'need': need, 'free': free, 'severity': state.get('severity')}
    if need and free is not None and (need > free or state.get('severity') == 'critical'):
        raise Refused(f'This transfer needs about {_gb(need)} on {target.name}\'s disk, which '
                      f'has {_gb(free)} free.', 507, 'no_space', out)
    return out


def _gb(n):
    gb = 1024 ** 3
    return f'{n / gb:.1f} GB' if n >= gb else f'{n / 1024 ** 2:.0f} MB'


def preview(source, target, album_id, mode, confirm_published=False):
    """What the dialog shows (§10.1): counts, space, warnings - or the refusal."""
    p = plan(source, target, album_id, mode, confirm_published=confirm_published)
    c = p['counts']
    return {
        'album': {'id': p['album']['id'], 'name': p['album']['name']},
        'mode': mode,
        'total_files': c['files'], 'total_bytes': c['bytes'],
        'listed_photos': sum(len(s['file_ids']) for s in p['album']['sections']),
        'new': c[ct.NEW], 'already_in_target': c[ct.LIVE_IN_TARGET],
        'restore_in_target': c[ct.RESTORE_IN_TARGET],
        'send_again': c[ct.PURGE_STALE_IN_TARGET], 'damaged': c['damaged'],
        'linked_bytes': c['link_bytes'], 'copied_bytes': c['copy_bytes'],
        'disk': p['disk'], 'warnings': p['warnings'],
    }


# ── threads ──────────────────────────────────────────────────────────────────

_threads = {}
_wake = {}
_lock = threading.Lock()


def start(transfer_id):
    """Run (or resume) a transfer on its own thread. A second call is a no-op."""
    with _lock:
        th = _threads.get(transfer_id)
        if th and th.is_alive():
            _wake.setdefault(transfer_id, threading.Event()).set()
            return th
        _wake[transfer_id] = threading.Event()
        th = threading.Thread(target=_run, args=(transfer_id,), daemon=True,
                              name=f'catalog-transfer-{transfer_id}')
        _threads[transfer_id] = th
        th.start()
        return th


def is_running(transfer_id):
    with _lock:
        th = _threads.get(transfer_id)
        return bool(th and th.is_alive())


def wake_all():
    """An import finished somewhere: every waiting transfer looks again now."""
    with _lock:
        for ev in _wake.values():
            ev.set()


def resume_all():
    """At start-up: every unfinished transfer continues where it stopped."""
    app = _app()
    for t in ct.working(app.db.db_path):
        start(t['id'])


def _run(transfer_id):
    try:
        Runner(transfer_id).run()
    except Exception as exc:
        traceback.print_exc()
        app = _app()
        t = ct.get(app.db.db_path, transfer_id)
        if t and t['status'] not in ct.FINAL:
            if t['status'] in ('planning', 'staging'):
                Runner(transfer_id).fail(f'Stopped by an error: {exc}')
            else:
                # Past publishing the photos are in the target's import; nothing
                # is lost by stopping here, and the source is untouched unless
                # cleaning had begun - in which case each group is all or nothing.
                ct.update(app.db.db_path, transfer_id, status='done_with_problems',
                          error=f'Stopped by an error: {exc}', finished_at=ct.now_text())
                _emit(transfer_id, done=True)


_emit_at = {}


def _emit(transfer_id, done=False, force=False):
    """Counts only, no file names: every client receives it (§11.1)."""
    app = _app()
    now = time.monotonic()
    if not done and not force and now - _emit_at.get(transfer_id, 0) < 0.5:
        return
    _emit_at[transfer_id] = now
    t = ct.get(app.db.db_path, transfer_id)
    if not t:
        return
    keys = ('status', 'phase_detail', 'mode', 'total_files', 'staged_files', 'linked_files',
            'already_in_target', 'restored_in_target', 'imported_files', 'verified_files',
            'cleaned_files', 'damaged_files', 'failed_files', 'source_catalog_id',
            'target_catalog_id')
    data = {'transfer_id': transfer_id, **{k: t[k] for k in keys}}
    try:
        app.socketio.emit('catalog_transfer_done' if done else 'catalog_transfer_progress', data)
    except Exception:
        pass


# ── the runner ───────────────────────────────────────────────────────────────

class Runner:
    def __init__(self, transfer_id):
        self.id = transfer_id
        self._progress_at = 0.0
        self.app = _app()
        self.db = self.app.db.db_path

    # ── state ───────────────────────────────────────────────────────────────

    def t(self):
        return ct.get(self.db, self.id)

    def set(self, **fields):
        ct.update(self.db, self.id, **fields)

    def detail(self, text):
        self.set(phase_detail=text)
        _emit(self.id)

    def catalogs(self):
        t = self.t()
        return (self.app.Catalog.get_by_id(t['source_catalog_id']),
                self.app.Catalog.get_by_id(t['target_catalog_id']))

    def wait(self, seconds):
        ev = _wake.setdefault(self.id, threading.Event())
        ev.wait(seconds)
        ev.clear()

    def fail(self, message):
        """Before publishing: nothing changed anywhere; the staging goes."""
        t = self.t()
        source, target = self.catalogs()
        if target and target.target_directory:
            shutil.rmtree(staging_dir(target.target_directory, t['folder_name']),
                          ignore_errors=True)
        self.set(status='failed', error=message, phase_detail=None, finished_at=ct.now_text())
        _emit(self.id, done=True)

    def finish(self, problem=None):
        t = self.t()
        source, target = self.catalogs()
        if target and target.target_directory:
            self._drop_consumed(target, t['folder_name'])
        counts = ct.recount(self.db, self.id)
        bad = problem or counts['damaged_files'] or counts['failed_files'] or \
            ct.problem_files(self.db, self.id, limit=1)
        self.set(status='done_with_problems' if bad else 'done',
                 phase_detail=problem, finished_at=ct.now_text())
        _emit(self.id, done=True)

    def _drop_consumed(self, target, folder):
        from upload_batches import _find_consumed
        consumed = os.path.join(transfers_root(target.target_directory), 'consumed')
        name = _find_consumed(consumed, folder)
        if name:
            shutil.rmtree(os.path.join(consumed, name), ignore_errors=True)

    def guard(self):
        """
        Both catalogs still exist and the user still owns both (§9.2). Returns
        None, or the reason to stop.
        """
        t = self.t()
        source, target = self.catalogs()
        if not source or not target:
            return 'One of the two catalogs no longer exists.'
        if not _owner_role_check(t['user_id'], source, target):
            return 'Owner access was withdrawn.'
        return None

    # ── main loop ───────────────────────────────────────────────────────────

    def run(self):
        while True:
            t = self.t()
            if not t or t['status'] in ct.FINAL:
                return
            status = t['status']
            reason = self.guard()
            if reason:
                if status in ct.CANCELLABLE:
                    self.fail(reason)
                else:
                    self.finish(reason)
                return
            if status == 'planning':
                self.do_plan()
            elif status == 'staging':
                self.do_stage()
            elif status in ('published', 'import_incomplete'):
                self.do_wait()
            elif status == 'applying':
                self.do_apply()
            elif status == 'verifying':
                self.do_verify()
            elif status == 'cleaning':
                self.do_clean()
            else:
                return

    def cancelled(self):
        t = self.t()
        if t['cancel_requested'] and t['status'] in ct.CANCELLABLE:
            source, target = self.catalogs()
            if target:
                shutil.rmtree(staging_dir(target.target_directory, t['folder_name']),
                              ignore_errors=True)
            self.set(status='cancelled', phase_detail=None, finished_at=ct.now_text())
            _emit(self.id, done=True)
            return True
        return False

    # ── planning ────────────────────────────────────────────────────────────

    def do_plan(self):
        t = self.t()
        source, target = self.catalogs()
        self.detail('Listing the album and looking each photo up in the other catalog')
        try:
            p = plan(source, target, t['source_album_id'], t['mode'],
                     confirm_published=bool(t['confirm_published']), user_id=t['user_id'],
                     transfer_id=self.id)
        except Refused as exc:
            self.fail(exc.message)
            return
        if self.cancelled():
            return
        ct.add_files(self.db, self.id, p['files'])
        path = manifest_path(target.target_directory, t['folder_name'])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + '.part', 'w', encoding='utf-8') as fh:
            json.dump(p['manifest'], fh, indent=1)
        os.replace(path + '.part', path)
        ct.recount(self.db, self.id)
        self.set(status='staging', manifest_path=path, phase_detail=None)
        _emit(self.id, force=True)

    # ── staging and publishing ──────────────────────────────────────────────

    def do_stage(self):
        t = self.t()
        source, target = self.catalogs()
        folder = t['folder_name']
        tdir = target.target_directory
        published = os.path.join(transfers_root(tdir), folder)
        if os.path.isdir(published):
            # The rename happened; the process stopped before recording it.
            self._published(target)
            return
        stage = staging_dir(tdir, folder)
        os.makedirs(stage, exist_ok=True)
        pending = ct.files(self.db, self.id, states=('planned',))
        self.detail('Linking the originals into the other catalog' if link_enabled()
                    else 'Copying the originals into the other catalog')
        updates = []
        for i, f in enumerate(pending):
            if i % 25 == 0 and self.cancelled():
                return
            updates.append((f['id'], self._stage_one(f, stage)))
            if len(updates) >= 50:
                ct.set_files(self.db, updates)
                updates = []
                ct.recount(self.db, self.id)
                _emit(self.id)
        ct.set_files(self.db, updates)
        ct.recount(self.db, self.id)
        if self.cancelled():
            return

        sent = [f for f in ct.files(self.db, self.id, states=('staged',)) if f['staged_by']]
        if not sent:
            # Everything is already in the target (or damaged): nothing for the
            # import to take, so nothing is published (§6.4).
            shutil.rmtree(stage, ignore_errors=True)
            self.set(status='applying', phase_detail=None)
            _emit(self.id, force=True)
            return

        # The manifest travels inside the folder, where the import never looks.
        hidden = os.path.join(stage, '.airlock')
        os.makedirs(hidden, exist_ok=True)
        shutil.copyfile(t['manifest_path'], os.path.join(hidden, 'manifest.json'))

        # Target rows whose original is gone and which would turn the file away
        # as a duplicate: purged now, just before the import sees it (§6.2).
        self._purge_stale(target)
        # Files this catalog once moved away are blocked from coming back
        # (moved_assets, section 8.5) - but this transfer IS bringing them back,
        # on purpose. Forgotten now, or the import skips them as "Moved to ..."
        # and verify reports them "Not in the target after the import".
        self._forget_moved_away(target, sent)

        os.makedirs(transfers_root(tdir), exist_ok=True)
        os.replace(stage, published)
        self._published(target)

    def _stage_one(self, f, stage):
        """Returns the fields to update on this file row."""
        if f['preflight'] not in ct.SENT:
            return {'state': 'staged'}
        src, dest = f['source_path'], os.path.join(stage, f['rel_path'])
        try:
            st = os.stat(src)
        except OSError:
            return {'state': 'damaged', 'error': 'The original is not on disk'}
        from workflows.lib.ingest_io import hash_file, hash_and_copy, link_staged
        try:
            if os.path.exists(dest) and os.path.getsize(dest) == st.st_size:
                sha = hash_file(dest, CHUNK)                    # resumed: check it
                if sha == f['sha256_hash']:
                    by = 'link' if os.path.samefile(src, dest) else 'copy'
                    return {'state': 'staged', 'staged_by': by}
                os.remove(dest)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            by = 'copy'
            if link_enabled() and _same_device(src, stage):
                try:
                    link_staged(src, dest)
                    by = 'link'
                    sha = hash_file(dest, CHUNK)
                except OSError:
                    by = 'copy'
            if by == 'copy':
                sha = hash_and_copy(src, dest, CHUNK)
        except OSError as exc:
            try:
                if os.path.lexists(dest):
                    os.remove(dest)
            except OSError:
                pass
            if not os.path.exists(src):
                return {'state': 'damaged', 'error': 'The original is not on disk'}
            return {'state': 'failed', 'error': f'Could not stage it: {exc}'}
        if sha != f['sha256_hash']:
            try:
                os.remove(dest)
            except OSError:
                pass
            return {'state': 'damaged',
                    'error': 'The original no longer matches its recorded SHA-256 '
                             '(damaged, or changed outside Airlock). Kept here, not sent.'}
        return {'state': 'staged', 'staged_by': by}

    def _purge_stale(self, target):
        stale = []
        for f in ct.files(self.db, self.id, states=('staged',)):
            if f['preflight'] == ct.PURGE_STALE_IN_TARGET and f['target_stale_ids']:
                stale += json.loads(f['target_stale_ids'])
        stale = sorted(set(stale))
        if not stale:
            return
        root = self.app._original_root(target)
        conn = _connect(target)
        try:
            rows = [dict(r) for r in conn.execute(
                f'SELECT id, file_path FROM file_contents WHERE id IN '
                f'({catalog_cleanup.in_clause(stale)}) AND removed_at IS NOT NULL', stale)]
            # Purge's own rule: never while the original is on disk.
            ids = [r['id'] for r in rows
                   if not os.path.exists(self.app._resolve_path(r['file_path'], root))]
            if not ids:
                return
            crops = catalog_cleanup.purge_rows(conn.cursor(), ids)
            conn.commit()
        finally:
            conn.close()
        self.app.image_index.delete_for_catalog(target.target_directory, ids)
        catalog_cleanup.delete_files(crops, target.target_directory)

    def _forget_moved_away(self, target, sent):
        conn = _connect(target)
        try:
            gone = moved_assets.forget(conn, [f['sha256_hash'] for f in sent])
            conn.commit()
        finally:
            conn.close()
        if gone:
            print(f'[catalog-transfer {self.id}] {gone} file(s) {target.name} had moved away '
                  f'are coming back: no longer blocked')

    def _published(self, target):
        self.set(status='published', published_at=self.t()['published_at'] or ct.now_text(),
                 phase_detail=f'Waiting for {target.name} to import the photos')
        _emit(self.id, force=True)
        self.app._queue_catalog_transfer_import(target, self.id)

    # ── waiting for the import (§6.5) ───────────────────────────────────────

    def do_wait(self):
        from upload_batches import _find_consumed, _import_counts
        t = self.t()
        source, target = self.catalogs()
        root = transfers_root(target.target_directory)
        folder = t['folder_name']
        if not os.path.isdir(os.path.join(root, folder)):
            consumed = _find_consumed(os.path.join(root, 'consumed'), folder)
            if consumed:
                fields = {'status': 'applying', 'phase_detail': None}
                # file_operations records the path the import read, under
                # transfers/<folder>/, before the folder was consumed.
                conn = _connect(target)
                try:
                    counts = _import_counts(conn, os.path.join(root, folder) + os.sep,
                                            t['published_at'])
                finally:
                    conn.close()
                if counts:
                    fields.update(imported_files=counts['imported_files'],
                                  import_execution_id=counts['execution_id'])
                self.set(**fields)
                _emit(self.id, force=True)
                return
        conn = _connect(target)
        try:
            counts = _import_counts(conn, os.path.join(root, folder) + os.sep, t['published_at'])
        finally:
            conn.close()
        if counts and counts['import_failed_files'] and counts['execution_finished'] \
                and t['status'] != 'import_incomplete':
            self.set(status='import_incomplete', imported_files=counts['imported_files'],
                     import_execution_id=counts['execution_id'],
                     phase_detail=f"{counts['import_failed_files']} file(s) failed to import "
                                  f"in {target.name}; its next import run tries them again")
            _emit(self.id, force=True)
        self.wait(WAIT_POLL_SECONDS)

    # ── applying the manifest (§7) ──────────────────────────────────────────

    def _manifest(self):
        with open(self.t()['manifest_path'], encoding='utf-8') as fh:
            return json.load(fh)

    @staticmethod
    def _live_id(conn, sha):
        row = conn.execute('SELECT id FROM file_contents WHERE sha256_hash = ? AND '
                           'removed_at IS NULL ORDER BY id LIMIT 1', (sha,)).fetchone()
        return row[0] if row else None

    def do_apply(self):
        t = self.t()
        source, target = self.catalogs()
        app = self.app
        # Re-dating refuses while an import places files beside it (the date
        # editor's rule); our import is done, but another may be running.
        while True:
            conn = _connect(target)
            try:
                busy = app._import_running(conn)
            finally:
                conn.close()
            if not busy:
                break
            self.detail(f'Waiting for an import in {target.name} to finish')
            self.wait(WAIT_POLL_SECONDS)
        self.detail('Restoring files the other catalog had removed')
        self._restore_in_target(target)
        self.detail('Carrying dates, descriptions and edits across')
        manifest = self._manifest()
        self._apply_metadata(target, manifest, t['user_id'])
        if not t['target_album_id']:
            self.detail('Recreating the album')
            album_id = self._recreate_album(target, source, manifest)
            self.set(target_album_id=album_id)
        self.set(status='verifying', phase_detail=None)
        _emit(self.id, force=True)

    def _restore_in_target(self, target):
        todo = [f for f in ct.files(self.db, self.id, states=('staged',))
                if f['preflight'] == ct.RESTORE_IN_TARGET and f['target_stale_ids']]
        if not todo:
            return
        root = self.app._original_root(target)
        restored = []
        conn = _connect(target)
        try:
            cur = conn.cursor()
            for f in todo:
                (rid,) = json.loads(f['target_stale_ids'])
                ids = catalog_cleanup.image_file_ids(cur, rid)
                if not ids:
                    continue
                marks = catalog_cleanup.in_clause(ids)
                rows = [dict(r) for r in conn.execute(
                    f'SELECT id, file_path FROM file_contents WHERE id IN ({marks}) '
                    f'AND removed_at IS NOT NULL', ids)]
                if not rows or not any(os.path.exists(self.app._resolve_path(r['file_path'], root))
                                       for r in rows):
                    continue
                conn.execute(f'UPDATE file_contents SET removed_at = NULL WHERE id IN ({marks})',
                             ids)
                restored.append([r['id'] for r in rows])
            conn.commit()
        finally:
            conn.close()
        for ids in restored:
            try:
                self.app._restore_derivatives(target, ids)
            except Exception as exc:
                print(f'[catalog-transfer {self.id}] could not re-render {ids}: {exc}')

    def _apply_metadata(self, target, manifest, user_id):
        app = self.app
        import photo_edits
        conn = _connect(target)
        redated = []
        try:
            for i, m in enumerate(manifest['files']):
                tid = self._live_id(conn, m['sha256'])
                if not tid:
                    continue
                row = conn.execute('SELECT file_name, master_datetime, master_datetime_source, '
                                   'description FROM file_contents WHERE id = ?',
                                   (tid,)).fetchone()
                # Date: the source's is the one its owner accepted.
                want = m.get('master_datetime')
                if want and (row['master_datetime'] or '')[:19] != want[:19]:
                    try:
                        dt = datetime.fromisoformat(want.replace('Z', '+00:00'))
                        app._apply_photo_date(conn, target, tid, dt)
                        redated.append(tid)
                    except Exception as exc:
                        conn.rollback()
                        print(f'[catalog-transfer {self.id}] date of {tid} not carried: {exc}')
                if want and ((row['master_datetime'] or '') != want
                             or row['master_datetime_source'] != m.get('master_datetime_source')):
                    conn.execute('UPDATE file_contents SET master_datetime = ?, '
                                 'master_datetime_source = ? WHERE id = ?',
                                 (want, m.get('master_datetime_source'), tid))
                # Description: kept, and the source's added when it differs.
                text = (m.get('description') or '').strip()
                have = (row['description'] or '').strip()
                if text and text not in have:
                    conn.execute('UPDATE file_contents SET description = ? WHERE id = ?',
                                 (f'{have}\n\n{text}' if have else text, tid))
                conn.commit()
                # Orientation, through the editor's own save and rebuild.
                o = m.get('orientation') or 1
                if o != 1 and not app.is_video_file(row['file_name']):
                    owner = app._derivative_owner(conn, tid)
                    try:
                        if photo_edits.get(conn, owner)['orientation'] != o:
                            changed, _ = photo_edits.save(conn, owner, o, None, user_id)
                            if changed:
                                conn.close()
                                conn = None
                                app._photo_edit_rebuild(target, owner)
                    except photo_edits.EditError as exc:
                        print(f'[catalog-transfer {self.id}] edit of {owner} not carried: '
                              f'{exc.message}')
                    finally:
                        if conn is None:
                            conn = _connect(target)
                if i % 50 == 0:
                    _emit(self.id)
            if redated:
                # The date editor's step 3 and 4: out of their events, which the
                # nightly rebuild then re-forms (mass-edit-event-photo-dates-spec.md).
                cur = conn.cursor()
                left = set()
                for chunk in _chunks(redated):
                    marks = catalog_cleanup.in_clause(chunk)
                    left.update(r[0] for r in cur.execute(
                        f'SELECT DISTINCT event_id FROM event_files WHERE file_id IN ({marks})',
                        chunk).fetchall())
                    cur.execute(f'DELETE FROM event_files WHERE file_id IN ({marks})', chunk)
                app._recount_events(cur, sorted(left))
                conn.commit()
        finally:
            if conn is not None:
                conn.close()
        if redated:
            try:
                app._schedule_events_rebuild(target, {'catalog_transfer': self.id})
            except Exception as exc:
                print(f'[catalog-transfer {self.id}] events rebuild not scheduled: {exc}')

    def _recreate_album(self, target, source, manifest):
        spec = manifest['album']
        conn = _connect(target)
        try:
            name, n = spec['name'], 1
            while conn.execute('SELECT 1 FROM albums WHERE name = ?', (name,)).fetchone():
                n += 1
                name = (f"{spec['name']} (from {source.name})" if n == 2
                        else f"{spec['name']} (from {source.name}, {n - 1})")
            cur = conn.execute('INSERT INTO albums (name, description, mode) VALUES (?, ?, ?)',
                               (name, spec.get('description') or '', spec.get('mode') or 'tools'))
            album_id = cur.lastrowid
            for pos, s in enumerate(spec['sections']):
                sid = conn.execute(
                    'INSERT INTO album_sections (album_id, name, description, position) '
                    'VALUES (?, ?, ?, ?)',
                    (album_id, s['name'], s.get('description'), pos)).lastrowid
                position = 0
                for sha in s['photos']:
                    fid = self._live_id(conn, sha)
                    if fid:
                        cur = conn.execute('INSERT OR IGNORE INTO section_photos '
                                           '(section_id, file_id, position) VALUES (?, ?, ?)',
                                           (sid, fid, position))
                        position += cur.rowcount
                cover = self._live_id(conn, s['cover_sha256']) if s.get('cover_sha256') else None
                if cover:
                    conn.execute('UPDATE album_sections SET cover_file_id = ? WHERE id = ?',
                                 (cover, sid))
            conn.commit()
            return album_id
        finally:
            conn.close()

    # ── verifying (§6.6) ────────────────────────────────────────────────────

    def do_verify(self):
        t = self.t()
        source, target = self.catalogs()
        self.detail(f'Checking that every photo is in {target.name}')
        rows = ct.files(self.db, self.id, states=('staged', 'imported'))
        updates, audit = [], []
        conn = _connect(target)
        try:
            for f in rows:
                tid = self._live_id(conn, f['sha256_hash'])
                if tid:
                    state = 'verified' if t['mode'] == 'move' else 'done'
                    updates.append((f['id'], {'state': state, 'target_file_id': tid}))
                    if f['preflight'] in (ct.LIVE_IN_TARGET, ct.RESTORE_IN_TARGET):
                        audit.append((None, tid, 'received_from_catalog', f['source_path'], None,
                                      f['file_size'], 'success',
                                      f'Catalog transfer {self.id} from {source.name}: '
                                      + ('already here' if f['preflight'] == ct.LIVE_IN_TARGET
                                         else 'restored')))
                else:
                    updates.append((f['id'], {'state': 'failed',
                                              'error': 'Not in the target after the import'}))
            if audit:
                conn.executemany(
                    'INSERT INTO file_operations (execution_id, file_id, operation_type, '
                    'source_path, target_path, file_size, status, details) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?, ?)', audit)
                conn.commit()
        finally:
            conn.close()
        ct.set_files(self.db, updates)
        ct.recount(self.db, self.id)
        if t['mode'] == 'copy':
            self.finish()
            return
        if self.t()['stop_before_clean']:
            self.finish('Stopped before cleaning: the photos are in both catalogs.')
            return
        self.set(status='cleaning', phase_detail=None)
        _emit(self.id, force=True)

    # ── cleaning the source (§8) ────────────────────────────────────────────

    def _groups(self):
        """{group key: [file rows]} for every file of the transfer."""
        out = {}
        for f in ct.files(self.db, self.id):
            key = f['image_group_key'] or f"f{f['source_file_id']}"
            out.setdefault(key, []).append(f)
        return out

    def do_clean(self):
        t = self.t()
        source, target = self.catalogs()
        if t['stop_before_clean']:
            self.finish('Stopped before cleaning: the photos are in both catalogs.')
            return
        manifest = {m['source_file_id']: m for m in self._manifest()['files']}
        groups = self._groups()
        todo, kept = [], []
        for key, members in groups.items():
            states = {m['state'] for m in members}
            if 'verified' not in states:
                continue
            if states <= {'verified', 'cleaned'}:
                todo.append(members)
            else:
                kept += [(m['id'], {'state': 'failed',
                                    'error': 'Kept in both catalogs: another file of the same '
                                             'image did not arrive'})
                         for m in members if m['state'] == 'verified']
        ct.set_files(self.db, kept)

        original_dirs = set()
        waited_since = None
        for start_at in range(0, len(todo), CLEAN_BATCH):
            # Wait for workflows that write what cleaning writes (§8.6).
            while True:
                if self.t()['stop_before_clean']:
                    self._sweep_scores(source)
                    self.finish('Stopped before cleaning the rest: those photos are in both '
                                'catalogs.')
                    return
                busy = self.app._clean_conflict(source)
                if not busy:
                    waited_since = None
                    break
                waited_since = waited_since or time.monotonic()
                if time.monotonic() - waited_since > BUSY_GIVE_UP_SECONDS:
                    rest = [(m['id'], {'state': 'skipped_busy',
                                       'error': f'{busy} kept running for a day; kept in both '
                                                f'catalogs. Retry to clean it.'})
                            for members in todo[start_at:] for m in members
                            if m['state'] == 'verified']
                    ct.set_files(self.db, rest)
                    self._after_clean(source, t, original_dirs)
                    return
                self.detail(f'Waiting for {busy} to finish in {source.name}')
                self.wait(BUSY_POLL_SECONDS)
            self.detail(f'Removing the moved photos from {source.name}')
            for members in todo[start_at:start_at + CLEAN_BATCH]:
                updates, dirs = self._clean_group(source, target, t, members, manifest)
                ct.set_files(self.db, updates)
                original_dirs |= dirs
                # The counters the progress bar reads, every few seconds rather
                # than once per batch: a batch of 200 groups is minutes of work.
                self._progress_now()
            ct.recount(self.db, self.id)
            _emit(self.id)
        self._after_clean(source, t, original_dirs)

    def _clean_group(self, source, target, t, members, manifest):
        """One image group out of the source. Returns (file row updates, original dirs)."""
        app = self.app
        ids = [m['source_file_id'] for m in members]
        src_root = app._original_root(source)
        problem = None
        conn = _connect(source)
        try:
            marks = catalog_cleanup.in_clause(ids)
            rows = {r['id']: dict(r) for r in conn.execute(
                f'SELECT id, file_path, file_name, file_size, sha256_hash, master_datetime, '
                f'removed_at FROM file_contents WHERE id IN ({marks})', ids)}
            # ── 1. re-check ─────────────────────────────────────────────────
            if not rows:
                # Cleaned by a previous process that stopped after the commit
                # but before recording it - perhaps before deleting the files.
                done = catalog_cleanup.sqlite_try(
                    conn.cursor(), f'SELECT former_file_id, original_rel_path FROM moved_assets '
                                   f'WHERE transfer_id = ? AND former_file_id IN ({marks})',
                    (self.id, *ids))
                if len(done) == len(ids):
                    return self._finish_deletes(conn, source, members, done, src_root)
            for m in members:
                r = rows.get(m['source_file_id'])
                if not r or r['removed_at'] is not None:
                    problem = 'Removed or changed in this catalog during the transfer; kept'
                    break
                path = app._resolve_path(r['file_path'], src_root)
                try:
                    st = os.stat(path)
                except OSError:
                    problem = 'The original vanished during the transfer; kept'
                    break
                if st.st_size != m['file_size'] or st.st_mtime_ns != m['mtime_ns']:
                    from workflows.lib.ingest_io import hash_file
                    if hash_file(path, CHUNK) != m['sha256_hash']:
                        problem = 'The original changed during the transfer; kept'
                        break
            if not problem:
                tconn = _connect(target)
                try:
                    for m in members:
                        if not self._live_id(tconn, m['sha256_hash']):
                            problem = f'The copy in {target.name} is gone; kept here'
                            break
                finally:
                    tconn.close()
            if problem:
                return [(m['id'], {'state': 'failed', 'error': problem}) for m in members], set()
            self._carry_late_edit(conn, target, members, manifest, t['user_id'])

            # ── 2. the database, in one transaction ─────────────────────────
            cur = conn.cursor()
            originals = [rows[i]['file_path'] for i in ids]
            derivatives, _events, _albums = catalog_cleanup.detach_rows(
                cur, ids, app._recount_events)
            # The reference-side scores go in one sweep at the end (_sweep_scores).
            crops = catalog_cleanup.purge_rows(cur, ids, reference_scores=False)
            now = ct.now_text()
            by_source = {m['source_file_id']: m for m in members}
            moved_assets.record(conn, [{
                'sha256_hash': rows[i]['sha256_hash'], 'file_name': rows[i]['file_name'],
                'file_size': rows[i]['file_size'], 'original_rel_path': rows[i]['file_path'],
                'former_file_id': i, 'master_datetime': rows[i]['master_datetime'],
                'target_catalog_id': target.id, 'target_catalog_name': target.name,
                'target_file_id': by_source[i]['target_file_id'], 'transfer_id': self.id,
                'album_name': t['album_name'], 'moved_by': t['user_id'], 'moved_at': now,
            } for i in ids])
            conn.executemany(
                'INSERT INTO file_operations (execution_id, file_id, operation_type, source_path, '
                'target_path, file_size, status, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                [(None, None, 'moved_to_catalog', rows[i]['file_path'], None,
                  rows[i]['file_size'], 'success',
                  json.dumps({'transfer_id': self.id, 'target_catalog_id': target.id,
                              'target_catalog_name': target.name,
                              'target_file_id': by_source[i]['target_file_id'],
                              'sha256': rows[i]['sha256_hash']}))
                 for i in ids])
            # What step 3 will delete, recorded before the commit so that a
            # restart between the commit and the deletes can finish them.
            pending = {'originals': originals, 'catalog': derivatives + crops}
            ct.set_files(self.db, [(members[0]['id'],
                                    {'pending_paths': json.dumps(pending)})])
            conn.commit()

            # ── 3. disk, after the commit ───────────────────────────────────
            def is_original(rel):
                return conn.execute('SELECT 1 FROM file_contents WHERE file_path = ?',
                                    (rel,)).fetchone() is not None

            _, failed_d = catalog_cleanup.delete_files(derivatives, source.target_directory,
                                                       keep=is_original)
            _, failed_c = catalog_cleanup.delete_files(crops, source.target_directory)
            _, failed_o = catalog_cleanup.delete_files(originals, src_root)
        finally:
            conn.close()
        app.image_index.delete_for_catalog(source.target_directory, ids)
        leftovers = failed_d + failed_c + failed_o
        if leftovers:
            print(f'[catalog-transfer {self.id}] could not delete: {leftovers}')
        dirs = {os.path.dirname(app._resolve_path(p, src_root)) for p in originals}
        # The group's leftover files are recorded once, on its first file, for
        # the retry endpoint: originals against the original root, the rest
        # against the catalog directory.
        return self._cleaned(members, failed_o, failed_d + failed_c), dirs

    @staticmethod
    def _cleaned(members, failed_originals, failed_catalog):
        """The group's file row updates: cleaned, pending cleared, and any
        leftover files recorded once, on its first file, for Retry: originals
        against the original root, the rest against the catalog directory."""
        updates = [(m['id'], {'state': 'cleaned', 'pending_paths': None}) for m in members]
        if failed_originals or failed_catalog:
            updates[0][1]['leftover_paths'] = json.dumps({
                'originals': [x.split(': ', 1)[0] for x in failed_originals],
                'catalog': [x.split(': ', 1)[0] for x in failed_catalog]})
        return updates

    def _finish_deletes(self, conn, source, members, moved, src_root):
        """
        A group whose rows a previous process committed away: delete what it
        had recorded as pending. A group cleaned before pending_paths existed
        falls back to the originals named in moved_assets (its derivatives are
        not known any more; they are cache).
        """
        app = self.app
        pending = next((json.loads(m['pending_paths']) for m in members
                        if m.get('pending_paths')), None)
        if pending is None:
            pending = {'originals': [r[1] for r in moved if r[1]], 'catalog': []}

        def is_original(rel):
            return conn.execute('SELECT 1 FROM file_contents WHERE file_path = ?',
                                (rel,)).fetchone() is not None

        # Never a path that is a live original again (a later import).
        _, failed_c = catalog_cleanup.delete_files(pending['catalog'], source.target_directory,
                                                   keep=is_original)
        _, failed_o = catalog_cleanup.delete_files(pending['originals'], src_root,
                                                   keep=is_original)
        app.image_index.delete_for_catalog(source.target_directory,
                                           [m['source_file_id'] for m in members])
        if failed_o or failed_c:
            print(f'[catalog-transfer {self.id}] could not delete: {failed_o + failed_c}')
        dirs = {os.path.dirname(app._resolve_path(p, src_root)) for p in pending['originals']}
        return self._cleaned(members, failed_o, failed_c), dirs

    def _carry_late_edit(self, conn, target, members, manifest, user_id):
        """An orientation saved in the source after planning reaches the target first."""
        import photo_edits
        for m in members:
            planned = (manifest.get(m['source_file_id']) or {}).get('orientation', 1)
            now = catalog_cleanup.sqlite_try(
                conn.cursor(), 'SELECT orientation FROM photo_edits WHERE file_id = ?',
                (m['source_file_id'],))
            current = now[0][0] if now else 1
            if current == planned or not m['target_file_id']:
                continue
            tconn = _connect(target)
            try:
                owner = self.app._derivative_owner(tconn, m['target_file_id'])
                changed, _ = photo_edits.save(tconn, owner, current, None, user_id)
            except photo_edits.EditError:
                changed = False
            finally:
                tconn.close()
            if changed:
                self.app._photo_edit_rebuild(target, owner)

    def _progress_now(self):
        """recount + emit, at most once per PROGRESS_SECONDS."""
        now = time.monotonic()
        if now - self._progress_at < PROGRESS_SECONDS:
            return
        self._progress_at = now
        ct.recount(self.db, self.id)
        _emit(self.id)

    def _sweep_scores(self, source):
        """
        One pass over the source's face_similarity_scores for the rows whose
        reference face was cleaned. Done once, not per photo: that column has
        no index, and a per-photo delete scanned the whole table each time.
        Safe to repeat, so a restart part-way simply runs it again.
        """
        conn = _connect(source)
        try:
            def progress(done, last):
                self.detail(f'Tidying face matches in {source.name}: '
                            f'{100 * done // max(last, 1)}%')
            self.detail(f'Tidying face matches in {source.name}')
            catalog_cleanup.sweep_orphan_reference_scores(conn, progress=progress)
        finally:
            conn.close()

    def _after_clean(self, source, t, original_dirs):
        app = self.app
        self._sweep_scores(source)
        catalog_cleanup.remove_empty_dirs(original_dirs, app._original_root(source))
        # D3: the source album goes once the move has emptied it.
        conn = _connect(source)
        try:
            exists = conn.execute('SELECT 1 FROM albums WHERE id = ?',
                                  (t['source_album_id'],)).fetchone()
            left = conn.execute(
                'SELECT COUNT(*) FROM section_photos sp JOIN album_sections s '
                'ON s.id = sp.section_id WHERE s.album_id = ?',
                (t['source_album_id'],)).fetchone()[0] if exists else 0
        finally:
            conn.close()
        catalog_db = app.CatalogDatabase(source.target_directory)
        if exists and not left and not app._deployments_using_album(catalog_db,
                                                                   t['source_album_id']):
            app._delete_album_everywhere(source, catalog_db, t['source_album_id'])
            self.set(source_album_deleted=1)
        self.finish()


# ── retry (§11) ──────────────────────────────────────────────────────────────

def retry(transfer_id):
    """
    Try leftover deletes again, and send files that were skipped while the
    source was busy back to cleaning. Returns what it did.
    """
    app = _app()
    db = app.db.db_path
    t = ct.get(db, transfer_id)
    source = app.Catalog.get_by_id(t['source_catalog_id'])
    deleted, still, updates = 0, [], []
    for f in ct.files(db, transfer_id):
        if not f['leftover_paths'] or not source:
            continue
        left = json.loads(f['leftover_paths'])
        n1, bad_o = catalog_cleanup.delete_files(left.get('originals', []),
                                                 app._original_root(source))
        n2, bad_c = catalog_cleanup.delete_files(left.get('catalog', []),
                                                 source.target_directory)
        deleted += n1 + n2
        rest = {'originals': [x.split(': ', 1)[0] for x in bad_o],
                'catalog': [x.split(': ', 1)[0] for x in bad_c]}
        still += rest['originals'] + rest['catalog']
        updates.append((f['id'], {'leftover_paths': json.dumps(rest)
                                  if rest['originals'] or rest['catalog'] else None}))
    busy = ct.files(db, transfer_id, states=('skipped_busy',))
    updates += [(f['id'], {'state': 'verified', 'error': None}) for f in busy]
    ct.set_files(db, updates)
    if busy and t['mode'] == 'move':
        ct.update(db, transfer_id, status='cleaning', finished_at=None, phase_detail=None)
        start(transfer_id)
    else:
        ct.recount(db, transfer_id)
        if t['status'] == 'done_with_problems' and not t['phase_detail'] \
                and not ct.problem_files(db, transfer_id, limit=1):
            ct.update(db, transfer_id, status='done', phase_detail=None)
    return {'deleted': deleted, 'still_left': still, 'requeued': len(busy)}
