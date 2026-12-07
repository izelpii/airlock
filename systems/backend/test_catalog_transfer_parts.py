"""
The pieces a catalog transfer is built from, each on its own
(documentation/specs/catalog-transfer-spec.md section 14.1):

  - purge clears every table that still points at a file (section 8.3);
  - the import hard-links from a catalog-transfer folder, and only from one (D1);
  - both importers skip a file a catalog transfer moved away (section 8.5);
  - transfer and compare routes need OWNER, on both catalogs (section 9);
  - staged folder names never date a photo (section 6.3).

    python -m pytest test_catalog_transfer_parts.py
"""

import os
import shutil
import sqlite3
import sys

import pytest
from flask import Flask

from test_photo_dates_batch import app_module, catalog, client  # noqa: F401
from test_import_v2 import _jpeg, _run, V1, V2

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'workflows'))


def _db(target):
    conn = sqlite3.connect(os.path.join(str(target), 'workflow_results.db'))
    conn.row_factory = sqlite3.Row
    return conn


# ── purge (section 8.3) ──────────────────────────────────────────────────────

def _insert(conn, table, **values):
    """A row with these values, and a zero in every other NOT NULL column."""
    for _cid, name, _type, notnull, default, pk in conn.execute(f'PRAGMA table_info({table})'):
        if notnull and not pk and default is None and name not in values:
            values[name] = 0
    cols = ', '.join(values)
    return conn.execute(f'INSERT INTO {table} ({cols}) VALUES ({", ".join("?" * len(values))})',
                        list(values.values())).lastrowid


def test_purge_clears_the_tables_it_used_to_leave_behind(app_module, catalog):
    import catalog_cleanup
    conn = _db(catalog.target_directory)
    fid = conn.execute("INSERT INTO file_contents (file_path, file_name, sha256_hash) "
                       "VALUES ('Images/a.jpg', 'a.jpg', 'abc')").lastrowid
    face = conn.execute('INSERT INTO face_detections (file_id, x, y, w, h) VALUES (?, 1, 2, 3, 4)',
                        (fid,)).lastrowid
    conn.execute('INSERT INTO face_best_match (metric, face_id, person_id, d, score_id) '
                 "VALUES ('cosine', ?, 1, 0.1, 1)", (face,))
    exif = _insert(conn, 'exif_data', file_id=fid)
    conn.execute("INSERT INTO exif_raw (exif_id, raw_exif_json) VALUES (?, '{}')", (exif,))
    conn.execute("INSERT INTO photo_edits (file_id, orientation, version, render_status, "
                 "updated_at) VALUES (?, 6, 1, 'ready', 'now')", (fid,))
    conn.execute("INSERT INTO photo_edit_history (file_id, before_orientation, after_orientation, "
                 "created_at) VALUES (?, 1, 6, 'now')", (fid,))
    pet = _insert(conn, 'pet_detections', file_id=fid, x=1, y=2, w=3, h=4)
    _insert(conn, 'ai_pet_contents', pet_detection_id=pet, source_file_id=fid,
            file_name='crop.jpg', file_path='cache/pets/crop.jpg')
    conn.commit()

    crops = catalog_cleanup.purge_rows(conn.cursor(), [fid])
    conn.commit()
    for table, where in (('file_contents', 'id'), ('face_detections', 'file_id'),
                         ('exif_data', 'file_id'), ('photo_edits', 'file_id'),
                         ('photo_edit_history', 'file_id'), ('pet_detections', 'file_id'),
                         ('ai_pet_contents', 'source_file_id')):
        assert conn.execute(f'SELECT COUNT(*) FROM {table} WHERE {where} = ?',
                            (fid,)).fetchone()[0] == 0, table
    assert conn.execute('SELECT COUNT(*) FROM face_best_match').fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM exif_raw').fetchone()[0] == 0
    assert 'cache/pets/crop.jpg' in crops
    conn.close()


def test_reference_scores_are_left_for_one_sweep(app_module, catalog):
    """A move purges group by group without the reference-side scan; the sweep
    afterwards removes those rows and keeps everyone else's."""
    import catalog_cleanup
    conn = _db(catalog.target_directory)
    fids = [conn.execute("INSERT INTO file_contents (file_path, file_name, sha256_hash) "
                         f"VALUES ('Images/{n}.jpg', '{n}.jpg', '{n}')").lastrowid
            for n in ('gone', 'kept')]
    gone, kept = [conn.execute('INSERT INTO face_detections (file_id, x, y, w, h) '
                               'VALUES (?, 1, 2, 3, 4)', (f,)).lastrowid for f in fids]
    score = lambda q, r: _insert(conn, 'face_similarity_scores', query_face_detection_id=q,
                                 reference_face_detection_id=r)
    as_query, as_reference, unrelated = score(gone, kept), score(kept, gone), score(kept, kept)
    conn.commit()

    catalog_cleanup.purge_rows(conn.cursor(), [fids[0]], reference_scores=False)
    conn.commit()
    left = {r[0] for r in conn.execute('SELECT id FROM face_similarity_scores')}
    assert left == {as_reference, unrelated}

    seen = []
    assert catalog_cleanup.sweep_orphan_reference_scores(
        conn, step=1, progress=lambda d, last: seen.append((d, last))) == 1
    assert {r[0] for r in conn.execute('SELECT id FROM face_similarity_scores')} == {unrelated}
    assert seen and seen[-1][0] == seen[-1][1]
    assert catalog_cleanup.sweep_orphan_reference_scores(conn) == 0
    conn.close()


def test_delete_files_reports_an_unreadable_drive(tmp_path, monkeypatch):
    """Only "not found" counts as already gone. An I/O error (the drive dropped
    off) is a failure, so the path is kept for Retry."""
    import errno
    import catalog_cleanup
    (tmp_path / 'here.jpg').write_bytes(b'x')
    assert catalog_cleanup.delete_files(['here.jpg', 'never.jpg'], str(tmp_path)) == (1, [])
    assert not (tmp_path / 'here.jpg').exists()

    def eio(path):
        raise OSError(errno.EIO, 'Input/output error', path)
    monkeypatch.setattr(catalog_cleanup.os, 'remove', eio)
    deleted, failed = catalog_cleanup.delete_files(['gone.jpg'], str(tmp_path))
    assert deleted == 0 and len(failed) == 1 and failed[0].startswith('gone.jpg: ')


def test_cleaning_progress_is_reported_every_few_seconds(monkeypatch):
    """The progress bar's counter moves while a batch of 200 groups is cleaned,
    at most once per PROGRESS_SECONDS."""
    import catalog_transfer_runner as r
    calls = []
    monkeypatch.setattr(r.ct, 'recount', lambda db, tid: calls.append('recount'))
    monkeypatch.setattr(r, '_emit', lambda tid, **k: calls.append('emit'))
    clock = [100.0]
    monkeypatch.setattr(r.time, 'monotonic', lambda: clock[0])
    runner = r.Runner.__new__(r.Runner)
    runner.id, runner.db, runner._progress_at = 7, 'x.db', 0.0
    runner._progress_now()
    runner._progress_now()                      # too soon: nothing
    clock[0] += r.PROGRESS_SECONDS
    runner._progress_now()
    assert calls == ['recount', 'emit', 'recount', 'emit']


# ── hard links (D1, section 6.4.1) ───────────────────────────────────────────

def _transfers_tree(tmp_path, folder):
    transfers = tmp_path / 'band' / 'transfers'
    _jpeg(str(transfers / folder / 'Album' / 'x.jpg'), (120, 30, 30),
          exif_date='2020:01:02 03:04:05')
    return transfers


def _catalog_file(target):
    conn = _db(target)
    try:
        rel = conn.execute('SELECT file_path FROM file_contents').fetchone()[0]
    finally:
        conn.close()
    return os.path.join(str(target), rel)


@pytest.mark.parametrize('module', [V1, V2])
def test_a_catalog_transfer_file_is_linked_into_the_catalog(tmp_path, monkeypatch, module):
    transfers = _transfers_tree(tmp_path, 'catalog-transfer-007')
    target = tmp_path / 'band'
    _run(module, transfers, target, monkeypatch)
    staged = transfers / 'catalog-transfer-007' / 'Album' / 'x.jpg'
    assert os.stat(_catalog_file(target)).st_ino == os.stat(staged).st_ino


@pytest.mark.parametrize('folder,env', [('upload-007', '1'), ('catalog-transfer-007', '0')])
def test_uploads_and_a_switched_off_link_are_copied(tmp_path, monkeypatch, folder, env):
    transfers = _transfers_tree(tmp_path, folder)
    target = tmp_path / 'band'
    _run(V2, transfers, target, monkeypatch, AIRLOCK_CATALOG_TRANSFER_LINK=env)
    staged = transfers / folder / 'Album' / 'x.jpg'
    assert os.stat(_catalog_file(target)).st_ino != os.stat(staged).st_ino


def test_link_rule():
    from lib.ingest_io import link_from_catalog_transfer as rule
    assert rule('/c/transfers', '/c/transfers/catalog-transfer-001/a/b.jpg')
    assert not rule('/c/transfers', '/c/transfers/upload-001/b.jpg')
    assert not rule('/c/inbox', '/c/inbox/catalog-transfer-001/b.jpg')
    assert not rule('/c/transfers', '/elsewhere/catalog-transfer-001/b.jpg')


# ── the re-import block (section 8.5) ────────────────────────────────────────

@pytest.mark.parametrize('module', [V1, V2])
def test_both_importers_skip_a_moved_file(tmp_path, monkeypatch, module):
    import hashlib
    import moved_assets
    src = tmp_path / 'src'
    _jpeg(str(src / 'moved.jpg'), (10, 10, 10), exif_date='2020:01:01 00:00:00')
    _jpeg(str(src / 'kept.jpg'), (99, 99, 99), exif_date='2020:01:01 00:00:01')
    target = tmp_path / 'cat'
    from models import CatalogDatabase
    conn = sqlite3.connect(CatalogDatabase(str(target)).db_path)
    moved_assets.record(conn, [{
        'sha256_hash': hashlib.sha256((src / 'moved.jpg').read_bytes()).hexdigest(),
        'file_name': 'moved.jpg', 'former_file_id': 5, 'target_catalog_id': 2,
        'target_catalog_name': 'band', 'transfer_id': 1, 'moved_at': '2026-11-29 10:00:00'}])
    conn.commit()
    conn.close()
    _run(module, src, target, monkeypatch)
    conn = _db(target)
    names = [r[0] for r in conn.execute('SELECT file_name FROM file_contents')]
    skipped = conn.execute("SELECT details FROM file_operations WHERE status='skipped'"
                           ).fetchall()
    conn.close()
    assert len(names) == 1 and names[0].endswith('kept.jpg')
    assert len(skipped) == 1 and skipped[0][0].startswith('Moved to band on 2026-11-29')


# ── folder names (section 6.3) ───────────────────────────────────────────────

def test_staged_folder_names_never_date_a_photo():
    import catalog_transfer_runner as r
    album, sections = r.folder_names('May 7, 2016', ['2016', 'Day 1', '2016-05-07'])
    for sec in sections:
        assert not r._dates_a_photo(album, sec), (album, sec)
    assert sections[1] == 'Day 1'
    assert r._safe('../.hidden/name', 'x') == '-.hidden-name'
    assert r._safe('.dotted', 'x') == 'dotted'
    assert r.staged_file_name('20160507142103-abcdef1234-IMG_0001.JPG') == 'IMG_0001.JPG'
    assert r.staged_file_name('IMG_0002.JPG') == 'IMG_0002.JPG'


# ── permissions (section 9) ──────────────────────────────────────────────────

@pytest.mark.parametrize('rule,method,want', [
    ('/api/catalogs/<int:catalog_id>/albums/<int:album_id>/send-to-catalog', 'POST', 'owner'),
    ('/api/catalogs/<int:catalog_id>/albums/<int:album_id>/send-to-catalog/preview', 'GET', 'owner'),
    ('/api/catalogs/<int:catalog_id>/catalog-transfers', 'GET', 'owner'),
    ('/api/catalogs/<int:catalog_id>/transfer-targets', 'GET', 'owner'),
    ('/api/catalogs/<int:catalog_id>/moved-assets', 'GET', 'owner'),
    ('/api/catalogs/<int:catalog_id>/compare', 'POST', 'owner'),
    ('/api/catalogs/<int:catalog_id>/compare/preview', 'GET', 'owner'),
    # An unrelated route with '/compare' in it keeps its own rule.
    ('/api/catalogs/<int:catalog_id>/faces/<int:face_id>/compare', 'POST', 'editor'),
    ('/api/catalogs/<int:catalog_id>/albums/<int:album_id>', 'GET', 'viewer'),
])
def test_every_transfer_and_compare_route_needs_owner(rule, method, want):
    import auth
    app = Flask(__name__)
    app.add_url_rule(rule, 'x', lambda **kw: 'ok', methods=[method])
    url = rule.replace('<int:catalog_id>', '1').replace('<int:album_id>', '2') \
        .replace('<int:face_id>', '3')
    with app.test_request_context(url, method=method):
        from flask import request
        request.url_rule = app.url_map.bind('localhost').match(url, method=method,
                                                               return_rule=True)[0]
        assert auth._minimum_role_for_request() == want


def test_the_other_catalog_answers_the_same_403_missing_or_not_owned(app_module, client,
                                                                      catalog, monkeypatch):
    import catalog_compare
    monkeypatch.setattr(app_module, '_user_owns_catalog', lambda uid, cid: cid == 1)
    other = type(catalog)(id=2, name='Theirs', target_directory=catalog.target_directory,
                          ingest_mode='copy', source_root=None)
    cats = {1: catalog, 2: other}
    monkeypatch.setattr(app_module.Catalog, 'get_by_id', classmethod(lambda c, i: cats.get(i)))
    monkeypatch.setattr(catalog_compare, 'preview', lambda a, b: {'ok': True})
    theirs = client.get('/api/catalogs/1/compare/preview?other_catalog_id=2')
    missing = client.get('/api/catalogs/1/compare/preview?other_catalog_id=99')
    assert theirs.status_code == missing.status_code == 403
    assert theirs.get_json() == missing.get_json()
    r = client.post('/api/catalogs/1/albums/1/send-to-catalog',
                    json={'target_catalog_id': 2, 'mode': 'copy'})
    assert r.status_code == 403 and r.get_json() == missing.get_json()
    monkeypatch.setattr(app_module, '_user_owns_catalog', lambda uid, cid: True)
    assert client.get('/api/catalogs/1/compare/preview?other_catalog_id=2').get_json() == \
        {'ok': True}


def test_transfer_targets_lists_only_owned_catalogs(app_module, client, catalog, monkeypatch):
    others = [type(catalog)(id=i, name=n, target_directory='/x', ingest_mode='copy',
                            source_root=None) for i, n in ((2, 'Band'), (3, 'Work'))]
    monkeypatch.setattr(app_module.Catalog, 'get_all',
                        classmethod(lambda c: [catalog, *others]))
    monkeypatch.setattr(app_module, '_user_owns_catalog', lambda uid, cid: cid in (1, 2))
    assert client.get('/api/catalogs/1/transfer-targets').get_json() == [{'id': 2, 'name': 'Band'}]
