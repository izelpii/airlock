"""
A catalog transfer, end to end, with two real catalogs and the real streaming
import (documentation/specs/catalog-transfer-spec.md sections 6-8, 14.1).

    python -m pytest test_catalog_transfer_flow.py

The target's "Import transfers" is run inline when the runner queues it, and the
runner itself is driven on the test's thread, so every phase is observable.
"""

import json
import os
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from test_photo_dates_batch import app_module, client  # noqa: F401
from test_import_v2 import _jpeg

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'workflows'))


@pytest.fixture(autouse=True)
def roomy(monkeypatch):
    import storage_alerts
    monkeypatch.setattr(storage_alerts, 'disk_state',
                        lambda p: {'free': 500 * 1024 ** 3, 'severity': None})
    monkeypatch.setenv('AIRLOCK_IMPORT_DISK_GUARD', '0')
    monkeypatch.setenv('AIRLOCK_CATALOG_TRANSFER_POLL', '0.01')


def run_import(target_dir, src_dir, transfers=False):
    """The real v2 import; as Import transfers when `transfers` (copy, then consume)."""
    from models import CatalogDatabase, ExecutionModel
    from catalog import Catalog
    import io_picture_import_v2_workflow as v2
    import io_picture_import_workflow as v1
    db = CatalogDatabase(target_dir)
    eid = ExecutionModel(db).create(1, 'Import')
    cat = Catalog(name='t', target_directory=target_dir)
    if transfers:
        cat.ingest_mode = 'copy'
        cat.import_skip_dirs = (os.path.join(src_dir, 'consumed'),)
    v2.execute(source_dir=src_dir, target_dir=target_dir, files=None, progress_callback=None,
               catalog=cat, execution_id=eid, phases=None)
    conn = sqlite3.connect(db.db_path)
    conn.execute("UPDATE workflow_executions SET status='completed' WHERE id=?", (eid,))
    conn.commit()
    conn.close()
    if transfers:
        v1._consume_transfer_albums(src_dir, db.db_path, eid)
    return eid


def db(catalog):
    conn = sqlite3.connect(os.path.join(catalog.target_directory, 'workflow_results.db'))
    conn.row_factory = sqlite3.Row
    return conn


@pytest.fixture
def tree(tmp_path):
    src = tmp_path / 'camera'
    _jpeg(str(src / 'a.jpg'), (200, 10, 10), exif_date='2020:06:14 10:20:30')
    _jpeg(str(src / 'b.jpg'), (10, 200, 10), exif_date='2020:06:15 11:00:00')
    _jpeg(str(src / 'p.jpg'), (10, 10, 200), size=(2400, 1600), exif_date='2021:03:01 08:00:00')
    return src


@pytest.fixture
def two(app_module, tmp_path, monkeypatch, tree):
    import catalog_transfers
    import catalog_transfer_runner
    s, t = tmp_path / 'family', tmp_path / 'band'
    s.mkdir()
    t.mkdir()
    src = SimpleNamespace(id=1, name='family', target_directory=str(s), ingest_mode='copy',
                          source_root=None)
    tgt = SimpleNamespace(id=2, name='band', target_directory=str(t), ingest_mode='copy',
                          source_root=None)
    cats = {1: src, 2: tgt}
    monkeypatch.setattr(app_module.Catalog, 'get_by_id',
                        classmethod(lambda cls, cid: cats.get(cid)))
    monkeypatch.setattr(app_module.Catalog, 'get_all', classmethod(lambda cls: list(cats.values())))
    app_module.CatalogDatabase(str(s))
    app_module.CatalogDatabase(str(t))
    monkeypatch.setattr(app_module, '_queue_catalog_transfer_import',
                        lambda cat, tid: run_import(cat.target_directory,
                                                    os.path.join(cat.target_directory,
                                                                 'transfers'),
                                                    transfers=True))
    # Driven on this thread (Runner.run), not a background one.
    monkeypatch.setattr(catalog_transfer_runner, 'start', lambda tid: None)
    conn = catalog_transfers.connect(app_module.db.db_path)
    conn.execute('DELETE FROM catalog_transfers')
    conn.execute('DELETE FROM catalog_transfer_files')
    conn.commit()
    conn.close()

    run_import(str(s), str(tree))
    c = db(src)
    ids = {r['file_name'].split('-')[-1]: r['id'] for r in c.execute('SELECT id, file_name FROM file_contents')}
    # People entered things: a manual date, a description, a turn.
    c.execute("UPDATE file_contents SET master_datetime='2019-03-04T05:06:07', "
              "master_datetime_source='manual' WHERE id=?", (ids['b.jpg'],))
    c.execute("UPDATE file_contents SET description='Grandma at the lake' WHERE id=?",
              (ids['a.jpg'],))
    c.execute("INSERT INTO photo_edits (file_id, orientation, version, render_status, updated_at) "
              "VALUES (?, 6, 2, 'ready', '2026-11-29')", (ids['p.jpg'],))
    album = c.execute("INSERT INTO albums (name, description, mode) VALUES ('Lima 2016', 'trip', "
                      "'tools')").lastrowid
    d1 = c.execute("INSERT INTO album_sections (album_id, name, position) VALUES (?, 'Day 1', 0)",
                   (album,)).lastrowid
    d2 = c.execute("INSERT INTO album_sections (album_id, name, position) VALUES (?, 'Day 2', 1)",
                   (album,)).lastrowid
    c.executemany('INSERT INTO section_photos (section_id, file_id, position) VALUES (?, ?, ?)',
                  [(d1, ids['b.jpg'], 0), (d1, ids['a.jpg'], 1), (d2, ids['p.jpg'], 0)])
    c.execute('UPDATE album_sections SET cover_file_id=? WHERE id=?', (ids['a.jpg'], d1))
    c.commit()
    c.close()
    return SimpleNamespace(src=src, tgt=tgt, ids=ids, album=album, tree=tree)


def send(client, two, mode, **extra):
    r = client.post(f'/api/catalogs/1/albums/{two.album}/send-to-catalog',
                    json={'target_catalog_id': 2, 'mode': mode, **extra})
    return r


def drive(app_module, tid):
    import catalog_transfer_runner
    catalog_transfer_runner.Runner(tid).run()
    import catalog_transfers
    return catalog_transfers.get(app_module.db.db_path, tid)


def originals(catalog):
    c = db(catalog)
    try:
        return {r['file_name'].split('-')[-1]: os.path.join(catalog.target_directory, r['file_path'])
                for r in c.execute('SELECT file_name, file_path FROM file_contents '
                                   'WHERE removed_at IS NULL')}
    finally:
        c.close()


# ── copy ─────────────────────────────────────────────────────────────────────

def test_copy_carries_the_photos_the_album_and_what_people_entered(client, app_module, two):
    pre = client.get(f'/api/catalogs/1/albums/{two.album}/send-to-catalog/preview'
                     f'?target_catalog_id=2&mode=copy').get_json()
    assert pre['total_files'] == 3 and pre['new'] == 3 and pre['already_in_target'] == 0
    r = send(client, two, 'copy')
    assert r.status_code == 202, r.get_json()
    t = drive(app_module, r.get_json()['id'])
    assert t['status'] == 'done', t
    assert t['verified_files'] == 3 and t['linked_files'] == 3

    src_files, tgt_files = originals(two.src), originals(two.tgt)
    assert set(tgt_files) == {'a.jpg', 'b.jpg', 'p.jpg'}
    # D1: linked, not copied - the same file on disk in both catalogs.
    for name in tgt_files:
        assert os.stat(src_files[name]).st_ino == os.stat(tgt_files[name]).st_ino
    # The source is untouched.
    assert set(src_files) == {'a.jpg', 'b.jpg', 'p.jpg'}

    c = db(two.tgt)
    rows = {r['file_name'].split('-')[-1]: dict(r) for r in c.execute(
        'SELECT id, file_name, master_datetime, master_datetime_source, description '
        'FROM file_contents')}
    assert rows['b.jpg']['master_datetime'] == '2019-03-04T05:06:07'
    assert rows['b.jpg']['master_datetime_source'] == 'manual'
    assert rows['a.jpg']['description'] == 'Grandma at the lake'
    edit = c.execute('SELECT orientation FROM photo_edits WHERE file_id=?',
                     (rows['p.jpg']['id'],)).fetchone()
    assert edit and edit[0] == 6
    album = c.execute("SELECT id, name, description FROM albums WHERE id=?",
                      (t['target_album_id'],)).fetchone()
    assert album['name'] == 'Lima 2016' and album['description'] == 'trip'
    sections = c.execute('SELECT id, name, cover_file_id FROM album_sections WHERE album_id=? '
                         'ORDER BY position', (album['id'],)).fetchall()
    assert [s['name'] for s in sections] == ['Day 1', 'Day 2']
    assert sections[0]['cover_file_id'] == rows['a.jpg']['id']
    day1 = [r[0] for r in c.execute('SELECT file_id FROM section_photos WHERE section_id=? '
                                    'ORDER BY position', (sections[0]['id'],))]
    assert day1 == [rows['b.jpg']['id'], rows['a.jpg']['id']]
    c.close()
    # The staged folder is gone from consumed/ once verified.
    consumed = os.path.join(two.tgt.target_directory, 'transfers', 'consumed')
    assert not os.path.exists(consumed) or not os.listdir(consumed)
    # And the manifest copy is kept for face names later.
    assert os.path.isfile(t['manifest_path'] if 'manifest_path' in t else
                          os.path.join(two.tgt.target_directory, 'cache', 'CatalogTransfers',
                                       'catalog-transfer-%03d.manifest.json' % t['id']))


# ── move ─────────────────────────────────────────────────────────────────────

def test_move_purges_the_source_and_records_where_each_photo_went(client, app_module, two):
    before = originals(two.src)
    c = db(two.src)
    derivatives = [os.path.join(two.src.target_directory, r[0]) for r in
                   c.execute('SELECT alternative_file_path FROM alternative_versions')]
    c.close()
    assert derivatives and all(os.path.exists(p) for p in derivatives)

    r = send(client, two, 'move')
    assert r.status_code == 202, r.get_json()
    t = drive(app_module, r.get_json()['id'])
    assert t['status'] == 'done', t
    assert t['cleaned_files'] == 3 and t['source_album_deleted'] == 1

    c = db(two.src)
    assert c.execute('SELECT COUNT(*) FROM file_contents').fetchone()[0] == 0
    assert c.execute('SELECT COUNT(*) FROM alternative_versions').fetchone()[0] == 0
    assert c.execute('SELECT COUNT(*) FROM exif_data').fetchone()[0] == 0
    assert c.execute('SELECT COUNT(*) FROM photo_edits').fetchone()[0] == 0
    assert c.execute('SELECT COUNT(*) FROM albums WHERE id=?', (two.album,)).fetchone()[0] == 0
    moved = [dict(r) for r in c.execute('SELECT * FROM moved_assets ORDER BY id')]
    assert len(moved) == 3 and {m['target_catalog_name'] for m in moved} == {'band'}
    assert all(m['target_file_id'] for m in moved)
    ops = c.execute("SELECT COUNT(*) FROM file_operations WHERE operation_type='moved_to_catalog'"
                    ).fetchone()[0]
    assert ops == 3
    c.close()
    assert not any(os.path.exists(p) for p in before.values())
    assert not any(os.path.exists(p) for p in derivatives)

    after = originals(two.tgt)
    assert set(after) == {'a.jpg', 'b.jpg', 'p.jpg'}
    # Only the target's name is left on the file.
    assert all(os.stat(p).st_nlink == 1 for p in after.values())


def test_a_moved_photo_is_not_imported_back(client, app_module, two, tmp_path):
    import shutil
    t = drive(app_module, send(client, two, 'move').get_json()['id'])
    assert t['status'] == 'done'
    # The same photos again from another folder (a re-import from the same
    # paths is already skipped by the import's resume shortcut).
    again = tmp_path / 'camera-again'
    shutil.copytree(two.tree, again)
    run_import(two.src.target_directory, str(again))
    c = db(two.src)
    assert c.execute('SELECT COUNT(*) FROM file_contents').fetchone()[0] == 0
    details = [r[0] for r in c.execute("SELECT details FROM file_operations "
                                       "WHERE status='skipped'")]
    assert len(details) == 3 and all(d.startswith('Moved to band') for d in details)
    # Deleting the record lets the photo come back, on purpose.
    row = c.execute('SELECT id FROM moved_assets LIMIT 1').fetchone()[0]
    c.close()
    assert client.delete(f'/api/catalogs/1/moved-assets/{row}').status_code == 200
    third = tmp_path / 'camera-third'
    shutil.copytree(two.tree, third)
    run_import(two.src.target_directory, str(third))
    c = db(two.src)
    assert c.execute('SELECT COUNT(*) FROM file_contents').fetchone()[0] == 1
    c.close()


def test_photos_moved_away_can_be_moved_back(client, app_module, two):
    # family -> band, then the album band received goes back to family. The
    # re-import block guards against an accidental re-import, not this: the
    # move back forgets family's "moved away" rows and every photo arrives.
    t = drive(app_module, send(client, two, 'move').get_json()['id'])
    assert t['status'] == 'done', t
    c = db(two.src)
    assert c.execute('SELECT COUNT(*) FROM moved_assets').fetchone()[0] == 3
    c.close()

    r = client.post(f"/api/catalogs/2/albums/{t['target_album_id']}/send-to-catalog",
                    json={'target_catalog_id': 1, 'mode': 'move'})
    assert r.status_code == 202, r.get_json()
    back = drive(app_module, r.get_json()['id'])
    assert back['status'] == 'done', back
    assert back['failed_files'] == 0 and back['cleaned_files'] == 3

    assert set(originals(two.src)) == {'a.jpg', 'b.jpg', 'p.jpg'}
    assert originals(two.tgt) == {}
    c = db(two.src)
    assert c.execute('SELECT COUNT(*) FROM moved_assets').fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM file_operations WHERE status='skipped' "
                     "AND details LIKE 'Moved to%'").fetchone()[0] == 0
    c.close()
    # band now remembers them as moved to family.
    c = db(two.tgt)
    assert {r[0] for r in c.execute('SELECT target_catalog_name FROM moved_assets')} == {'family'}
    c.close()


# ── the removed-in-target trap (spec 2.3) ────────────────────────────────────

@pytest.mark.parametrize('original_still_there', [True, False])
def test_a_photo_the_target_removed_ends_up_live_there(client, app_module, two, tmp_path,
                                                       original_still_there):
    one = tmp_path / 'only-b'
    _jpeg(str(one / 'b.jpg'), (10, 200, 10), exif_date='2020:06:15 11:00:00')
    run_import(two.tgt.target_directory, str(one))
    c = db(two.tgt)
    row = c.execute('SELECT id, file_path FROM file_contents').fetchone()
    c.execute("UPDATE file_contents SET removed_at=CURRENT_TIMESTAMP WHERE id=?", (row['id'],))
    c.commit()
    c.close()
    if not original_still_there:
        os.remove(os.path.join(two.tgt.target_directory, row['file_path']))

    pre = client.get(f'/api/catalogs/1/albums/{two.album}/send-to-catalog/preview'
                     f'?target_catalog_id=2&mode=move').get_json()
    if original_still_there:
        assert pre['restore_in_target'] == 1
    else:
        assert pre['send_again'] == 1
    t = drive(app_module, send(client, two, 'move').get_json()['id'])
    assert t['status'] == 'done', t
    c = db(two.tgt)
    live = c.execute("SELECT COUNT(*) FROM file_contents WHERE removed_at IS NULL "
                     "AND file_name LIKE '%b.jpg'").fetchone()[0]
    c.close()
    assert live == 1
    assert set(originals(two.tgt)) == {'a.jpg', 'b.jpg', 'p.jpg'}
    assert originals(two.src) == {}


# ── deduplication: everything already there ──────────────────────────────────

def test_a_restart_after_the_commit_still_deletes_the_files(client, app_module, two,
                                                          monkeypatch):
    """The process dies after a group's rows are committed away but before its
    files are deleted. The resumed cleaning deletes them from pending_paths
    instead of marking the group cleaned with its originals left on disk."""
    import catalog_cleanup
    import catalog_transfers
    before = originals(two.src)

    class Died(BaseException):
        pass

    real = catalog_cleanup.delete_files

    def die(*a, **k):
        raise Died()
    monkeypatch.setattr(catalog_cleanup, 'delete_files', die)
    tid = send(client, two, 'move').get_json()['id']
    with pytest.raises(Died):
        drive(app_module, tid)
    db_path = app_module.db.db_path
    rows = catalog_transfers.files(db_path, tid)
    assert {r['state'] for r in rows} == {'verified'}
    assert any(r['pending_paths'] for r in rows)
    c = db(two.src)
    gone = c.execute('SELECT COUNT(*) FROM moved_assets').fetchone()[0]
    c.close()
    assert gone >= 1                                # that group's rows are committed
    assert all(os.path.exists(p) for p in before.values())

    monkeypatch.setattr(catalog_cleanup, 'delete_files', real)
    t = drive(app_module, tid)
    assert t['status'] == 'done', t
    assert t['cleaned_files'] == 3
    assert not any(os.path.exists(p) for p in before.values())
    assert not any(r['pending_paths'] for r in catalog_transfers.files(db_path, tid))


def test_moving_photos_the_target_already_has_is_deduplication(client, app_module, two):
    run_import(two.tgt.target_directory, str(two.tree))
    t = drive(app_module, send(client, two, 'move').get_json()['id'])
    assert t['status'] == 'done', t
    assert t['already_in_target'] == 3 and t['staged_files'] == 0
    assert not os.path.exists(os.path.join(two.tgt.target_directory, 'transfers',
                                           'catalog-transfer-%03d' % t['id']))
    c = db(two.tgt)
    assert c.execute('SELECT COUNT(*) FROM file_contents').fetchone()[0] == 3
    desc = c.execute("SELECT description FROM file_contents WHERE file_name LIKE '%a.jpg'"
                     ).fetchone()[0]
    received = c.execute("SELECT COUNT(*) FROM file_operations "
                         "WHERE operation_type='received_from_catalog'").fetchone()[0]
    c.close()
    assert desc == 'Grandma at the lake' and received == 3
    assert originals(two.src) == {}


# ── whole image groups only ──────────────────────────────────────────────────

def test_a_group_with_a_damaged_file_is_not_cleaned_at_all(client, app_module, two):
    c = db(two.src)
    gid = c.execute("INSERT INTO image_groups (primary_file_id, kind) VALUES (?, 'raw_jpeg')",
                    (two.ids['a.jpg'],)).lastrowid
    c.execute('UPDATE file_contents SET image_group_id=? WHERE id IN (?, ?)',
              (gid, two.ids['a.jpg'], two.ids['b.jpg']))
    c.commit()
    c.close()
    with open(originals(two.src)['b.jpg'], 'ab') as fh:
        fh.write(b'bit rot')                       # no longer matches its SHA-256

    t = drive(app_module, send(client, two, 'move').get_json()['id'])
    assert t['status'] == 'done_with_problems', t
    left = originals(two.src)
    assert set(left) == {'a.jpg', 'b.jpg'}          # the group stays whole
    assert 'p.jpg' in originals(two.tgt) and 'b.jpg' not in originals(two.tgt)
    detail = client.get(f'/api/catalogs/1/catalog-transfers/{t["id"]}').get_json()
    states = {p['file_name'].split('-')[-1]: p['state'] for p in detail['problems']}
    assert states == {'b.jpg': 'damaged', 'a.jpg': 'failed'}


# ── refusals (spec 6.2.1) ────────────────────────────────────────────────────

def test_refusals(client, app_module, two, monkeypatch):
    base = f'/api/catalogs/1/albums/{two.album}/send-to-catalog'
    r = client.post(base, json={'target_catalog_id': 1, 'mode': 'copy'})
    assert r.status_code == 400 and r.get_json()['code'] == 'same_catalog'
    assert client.post(base, json={'target_catalog_id': 2, 'mode': 'teleport'}).status_code == 400
    assert client.post(base, json={'target_catalog_id': 99, 'mode': 'copy'}).status_code == 403

    two.src.ingest_mode = 'reference'
    r = client.post(base, json={'target_catalog_id': 2, 'mode': 'move'})
    assert r.status_code == 409 and r.get_json()['code'] == 'reference_mode'
    two.src.ingest_mode = 'copy'

    monkeypatch.setattr(app_module, '_published_albums_with',
                        lambda conn, ids: [{'id': 999, 'name': 'Public'}])
    r = client.post(base, json={'target_catalog_id': 2, 'mode': 'move'})
    assert r.status_code == 409 and r.get_json()['code'] == 'in_published_albums'
    r = client.get(base + '/preview?target_catalog_id=2&mode=move&confirm_published=1')
    assert r.status_code == 200 and r.get_json()['warnings']

    monkeypatch.setattr(app_module, '_deployments_using_album', lambda db_, aid: ['Family site'])
    r = client.post(base, json={'target_catalog_id': 2, 'mode': 'move'})
    assert r.status_code == 409 and r.get_json()['code'] == 'album_published'
    monkeypatch.undo()


def test_one_transfer_per_pair_and_an_empty_album(client, app_module, two):
    assert send(client, two, 'copy').status_code == 202
    r = send(client, two, 'copy')
    assert r.status_code == 409 and r.get_json()['code'] == 'pair_busy'
    c = db(two.src)
    empty = c.execute("INSERT INTO albums (name) VALUES ('Nothing')").lastrowid
    c.commit()
    c.close()
    import catalog_transfers
    conn = catalog_transfers.connect(app_module.db.db_path)
    conn.execute("UPDATE catalog_transfers SET status='done'")
    conn.commit()
    conn.close()
    r = client.post(f'/api/catalogs/1/albums/{empty}/send-to-catalog',
                    json={'target_catalog_id': 2, 'mode': 'copy'})
    assert r.status_code == 400 and r.get_json()['code'] == 'empty'


# ── cancelling and stopping ──────────────────────────────────────────────────

def test_cancel_before_publishing_changes_nothing(client, app_module, two):
    tid = send(client, two, 'move').get_json()['id']
    assert client.post(f'/api/catalogs/1/catalog-transfers/{tid}/cancel').get_json()['action'] \
        == 'cancel'
    t = drive(app_module, tid)
    assert t['status'] == 'cancelled'
    assert set(originals(two.src)) == {'a.jpg', 'b.jpg', 'p.jpg'}
    assert originals(two.tgt) == {}


def test_stop_before_cleaning_keeps_both(client, app_module, two, monkeypatch):
    import catalog_transfer_runner
    tid = send(client, two, 'move').get_json()['id']
    real = catalog_transfer_runner.Runner.do_verify

    def stop_then_verify(self):
        client.post(f'/api/catalogs/1/catalog-transfers/{tid}/cancel')
        real(self)
    monkeypatch.setattr(catalog_transfer_runner.Runner, 'do_verify', stop_then_verify)
    t = drive(app_module, tid)
    assert t['status'] == 'done_with_problems' and 'Stopped before cleaning' in t['phase_detail']
    assert set(originals(two.src)) == {'a.jpg', 'b.jpg', 'p.jpg'}
    assert set(originals(two.tgt)) == {'a.jpg', 'b.jpg', 'p.jpg'}


def test_owner_access_withdrawn_stops_before_cleaning(client, app_module, two, monkeypatch):
    import catalog_transfer_runner
    tid = send(client, two, 'move').get_json()['id']
    real = catalog_transfer_runner.Runner.do_verify

    def withdraw_then_verify(self):
        real(self)
        monkeypatch.setattr(app_module, '_user_owns_catalog', lambda uid, cid: cid != 1)
    monkeypatch.setattr(catalog_transfer_runner.Runner, 'do_verify', withdraw_then_verify)
    t = drive(app_module, tid)
    assert t['status'] == 'done_with_problems' and t['phase_detail'] == \
        'Owner access was withdrawn.'
    assert set(originals(two.src)) == {'a.jpg', 'b.jpg', 'p.jpg'}


def test_cleaning_waits_for_a_conflicting_workflow(client, app_module, two, monkeypatch):
    import catalog_transfer_runner
    monkeypatch.setattr(catalog_transfer_runner, 'BUSY_POLL_SECONDS', 0.01)
    seen = []

    def busy_twice(catalog):
        seen.append(catalog.id)
        return 'Auto Detect Faces' if len(seen) <= 2 else None
    monkeypatch.setattr(app_module, '_clean_conflict', busy_twice)
    t = drive(app_module, send(client, two, 'move').get_json()['id'])
    assert t['status'] == 'done' and len(seen) == 3 and set(seen) == {1}


def test_history_lists_it_from_both_catalogs(client, app_module, two):
    tid = send(client, two, 'copy').get_json()['id']
    drive(app_module, tid)
    for cid in (1, 2):
        rows = client.get(f'/api/catalogs/{cid}/catalog-transfers').get_json()['transfers']
        assert [r['id'] for r in rows] == [tid] and rows[0]['status'] == 'done'
    out = client.get('/api/catalogs/1/catalog-transfers?direction=in').get_json()['transfers']
    assert out == []
    assert client.get('/api/catalogs/1/transfer-targets').get_json() == [{'id': 2, 'name': 'band'}]
