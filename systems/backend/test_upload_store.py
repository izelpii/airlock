"""
Uploads, without the app: names, paths, chunks, ZIPs, publishing, the clock,
and what the import did (documentation/specs/upload-spec.md).

    python -m pytest test_upload_store.py
"""

import io
import os
import sqlite3
import stat
import sys
import zipfile
from datetime import timedelta

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import media_types  # noqa: E402
import upload_batches as ub  # noqa: E402
import upload_store as us  # noqa: E402


@pytest.fixture
def cat(tmp_path, monkeypatch):
    """A catalog folder with a database holding the upload tables."""
    target = tmp_path / 'cat'
    target.mkdir()
    db = str(target / 'workflow_results.db')
    conn = sqlite3.connect(db)
    conn.execute('CREATE TABLE file_operations (id INTEGER PRIMARY KEY, execution_id INTEGER, '
                 'operation_type TEXT, source_path TEXT, status TEXT, details TEXT)')
    conn.execute('CREATE TABLE workflow_executions (id INTEGER PRIMARY KEY, status TEXT)')
    conn.commit()
    conn.close()
    import storage_alerts
    monkeypatch.setattr(storage_alerts, 'disk_state',
                        lambda p: {'free': 500 * us.GB, 'severity': None})
    return str(target), db


def _batch(cat, entries, label=None):
    target, db = cat
    files, refused, _ = us.plan(target, entries)
    bid, rows = ub.create_batch(db, label, 1, files)
    batch = ub.get(db, bid)
    os.makedirs(us.staging_dir(target, batch['folder']), exist_ok=True)
    return batch, rows, refused


def _send(cat, batch, row_id, data, chunk=4):
    target, db = cat
    row = ub.get_file(db, batch['id'], row_id)
    for off in range(0, len(data), chunk):
        piece = data[off:off + chunk]
        row = us.write_chunk(target, db, batch, row, off, io.BytesIO(piece), len(piece))
    return row


# ── names ────────────────────────────────────────────────────────────────────

def test_folders_are_numbered_by_id_and_never_reused(cat):
    target, db = cat
    assert ub.folder_for(1) == 'upload-001' and ub.folder_for(1000) == 'upload-1000'
    b1, _, _ = _batch(cat, [{'path': 'a.jpg', 'size': 1}])
    conn = sqlite3.connect(db)
    conn.execute('DELETE FROM upload_batches')
    conn.commit()
    conn.close()
    b2, _, _ = _batch(cat, [{'path': 'a.jpg', 'size': 1}])
    assert (b1['folder'], b2['folder']) == ('upload-001', 'upload-002')


def test_the_label_is_kept_but_not_in_the_folder(cat):
    b, _, _ = _batch(cat, [{'path': 'a.jpg', 'size': 1}], label='Party  May 7, 2016')
    assert b['label'] == 'Party May 7, 2016'
    assert b['folder'] == 'upload-001'


# ── what can be uploaded ─────────────────────────────────────────────────────

def test_kinds():
    assert us.kind_of('a.JPG') == 'image'
    assert us.kind_of('a.pef') == 'raw' and us.kind_of('a.cr3') == 'raw'
    assert us.kind_of('a.mov') == 'video'
    assert us.kind_of('a.zip') == 'zip'
    assert us.kind_of('.DS_Store') == 'ignored' and us.kind_of('._a.jpg') == 'ignored'
    assert us.kind_of('a.xmp') == 'ignored'
    assert us.kind_of('a.pdf') is None


def test_every_raw_format_is_a_media_file():
    for ext in media_types.RAW_EXTENSIONS:
        assert media_types.is_media_file('x' + ext), ext


def test_paths_are_made_safe():
    assert us.sanitise_path('Scans/May 7, 2016/img 1.jpg') == 'Scans/May 7, 2016/img 1.jpg'
    assert us.sanitise_path('a\\b\\c.jpg') == 'a/b/c.jpg'
    assert us.sanitise_path('./a//b.jpg') == 'a/b.jpg'
    assert us.sanitise_path('a/b*?.jpg') == 'a/b__.jpg'
    for bad in ('../x.jpg', 'a/../../x.jpg', '/etc/x.jpg', 'C:/x.jpg', '.hidden/x.jpg',
                'a/.x.jpg', '', 'a/' + 'x' * 300 + '.jpg'):
        with pytest.raises(us.Refused):
            us.sanitise_path(bad)


def test_plan_takes_refuses_and_dedupes(cat):
    target, _ = cat
    files, refused, disk = us.plan(target, [
        {'path': 'a/x.jpg', 'size': 5, 'last_modified': 1700000000000},
        {'path': 'a/x?.jpg', 'size': 5},           # sanitises to a/x_.jpg - distinct
        {'path': 'a/X.jpg', 'size': 5},            # same name, other case
        {'path': 'doc.pdf', 'size': 5},
        {'path': '.DS_Store', 'size': 5},
        {'path': 'trip.zip', 'size': 9},
        {'path': 'nosize.jpg'},
    ])
    assert [f['rel_path'] for f in files] == ['a/x.jpg', 'a/x_.jpg', 'a/X (2).jpg', 'trip.zip']
    assert files[3]['unzip'] is True and files[0]['last_modified'] == 1700000000000
    assert {r['path'] for r in refused} == {'doc.pdf', '.DS_Store', 'nosize.jpg'}
    assert disk['need'] == 15 * 2 + 9 * 2 + 9 * 2 + us.MARGIN_BYTES


def test_no_space_refuses_the_whole_upload(cat, monkeypatch):
    target, _ = cat
    import storage_alerts
    monkeypatch.setattr(storage_alerts, 'disk_state', lambda p: {'free': us.GB, 'severity': None})
    with pytest.raises(us.Refused) as e:
        us.plan(target, [{'path': 'big.mov', 'size': us.GB}])
    assert e.value.code == 'no_space'
    monkeypatch.setattr(storage_alerts, 'disk_state',
                        lambda p: {'free': 900 * us.GB, 'severity': 'critical'})
    with pytest.raises(us.Refused):
        us.plan(target, [{'path': 'a.jpg', 'size': 1}])


def test_a_different_disk_for_staging_counts_the_copy(cat, monkeypatch):
    target, _ = cat
    monkeypatch.setattr(us, '_same_device', lambda a, b: False)
    _, _, disk = us.plan(target, [{'path': 'a.jpg', 'size': 10}])
    assert disk['need'] == 30 + us.MARGIN_BYTES


# ── chunks ───────────────────────────────────────────────────────────────────

def test_chunks_arrive_in_order_and_the_last_one_finishes_the_file(cat):
    target, db = cat
    b, rows, _ = _batch(cat, [{'path': 'd/a.jpg', 'size': 10, 'last_modified': 1500000000000}])
    row = _send(cat, b, rows[0]['id'], b'0123456789')
    assert row['status'] == 'received' and row['received_bytes'] == 10
    import time
    for _ in range(100):                     # hashed in a thread of its own
        row = ub.get_file(db, b['id'], row['id'])
        if row['sha256']:
            break
        time.sleep(0.01)
    assert row['sha256'] == __import__('hashlib').sha256(b'0123456789').hexdigest()
    path = os.path.join(us.staging_dir(target, b['folder']), 'd', 'a.jpg')
    assert open(path, 'rb').read() == b'0123456789'
    assert not os.path.exists(path + '.part')
    assert int(os.stat(path).st_mtime) == 1500000000
    b = ub.get(db, b['id'])
    assert (b['received_files'], b['received_bytes']) == (1, 10)


def test_a_wrong_offset_says_where_to_continue(cat):
    target, db = cat
    b, rows, _ = _batch(cat, [{'path': 'a.jpg', 'size': 10}])
    row = ub.get_file(db, b['id'], rows[0]['id'])
    row = us.write_chunk(target, db, b, row, 0, io.BytesIO(b'0123'), 4)
    with pytest.raises(us.OffsetMismatch) as e:
        us.write_chunk(target, db, b, row, 8, io.BytesIO(b'89'), 2)
    assert e.value.received == 4
    with pytest.raises(us.OffsetMismatch):           # a retried chunk already counted
        us.write_chunk(target, db, b, row, 0, io.BytesIO(b'0123'), 4)


def test_too_many_bytes_or_a_short_body_is_refused_and_rolled_back(cat):
    target, db = cat
    b, rows, _ = _batch(cat, [{'path': 'a.jpg', 'size': 6}])
    row = ub.get_file(db, b['id'], rows[0]['id'])
    with pytest.raises(us.Refused):
        us.write_chunk(target, db, b, row, 0, io.BytesIO(b'0123456789'), 10)
    with pytest.raises(us.Refused):
        us.write_chunk(target, db, b, row, 0, io.BytesIO(b'01'), 4)     # body shorter
    part = os.path.join(us.staging_dir(target, b['folder']), 'a.jpg.part')
    assert os.path.getsize(part) == 0
    assert ub.get_file(db, b['id'], row['id'])['received_bytes'] == 0


def test_two_files_at_once_lose_no_counts(cat):
    import threading
    target, db = cat
    b, rows, _ = _batch(cat, [{'path': f'{i}.jpg', 'size': 400} for i in range(4)])
    threads = [threading.Thread(target=_send, args=(cat, b, r['id'], b'x' * 400, 10))
               for r in rows]
    [t.start() for t in threads]
    [t.join() for t in threads]
    b = ub.get(db, b['id'])
    assert (b['received_files'], b['received_bytes']) == (4, 1600)


def test_a_paused_upload_resumes_on_its_next_chunk(cat):
    target, db = cat
    b, rows, _ = _batch(cat, [{'path': 'a.jpg', 'size': 4}])
    ub.update(db, b['id'], status='paused')
    _send(cat, ub.get(db, b['id']), rows[0]['id'], b'abcd')
    assert ub.get(db, b['id'])['status'] == 'uploading'


# ── the clock ────────────────────────────────────────────────────────────────

def test_idle_uploads_pause_then_are_abandoned(cat):
    target, db = cat
    b, _, _ = _batch(cat, [{'path': 'a.jpg', 'size': 4}])
    stage = us.staging_dir(target, b['folder'])
    later = ub.from_text(b['updated_at']) + ub.PAUSE_AFTER + timedelta(seconds=1)
    ub.sweep(db, lambda f: us.staging_dir(target, f), now=later)
    assert ub.get(db, b['id'])['status'] == 'paused'
    much_later = ub.from_text(b['updated_at']) + ub.ABANDON_AFTER + timedelta(seconds=1)
    assert ub.sweep(db, lambda f: us.staging_dir(target, f), now=much_later) == [b['id']]
    assert ub.get(db, b['id'])['status'] == 'abandoned'
    assert not os.path.exists(stage)


def test_a_restart_pauses_uploads_and_restarts_unpacking(cat):
    target, db = cat
    b1, _, _ = _batch(cat, [{'path': 'a.jpg', 'size': 4}])
    b2, _, _ = _batch(cat, [{'path': 'b.jpg', 'size': 4}])
    ub.update(db, b2['id'], status='unpacking')
    assert ub.after_restart(db) == [b2['id']]
    assert ub.get(db, b1['id'])['status'] == 'paused'


# ── ZIP files ────────────────────────────────────────────────────────────────

def _zip(path, members):
    with zipfile.ZipFile(path, 'w') as zf:
        for name, data in members:
            if isinstance(data, zipfile.ZipInfo):
                zf.writestr(data, b'target')
            else:
                zf.writestr(name, data)
    return str(path)


def test_a_zip_keeps_only_what_an_upload_would(tmp_path):
    link = zipfile.ZipInfo('link.jpg')
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    z = _zip(tmp_path / 'trip.zip', [
        ('May 7, 2016/a.jpg', b'a'), ('b.mov', b'b'), ('notes.txt', b'n'),
        ('__MACOSX/._a.jpg', b'x'), ('._c.jpg', b'x'), ('inner.zip', b'PK'),
        ('../escape.jpg', b'e'), ('/abs.jpg', b'e'), ('link.jpg', link)])
    dest = str(tmp_path / 'out')
    unpacked, left = us.unpack_zip(z, dest)
    found = sorted(os.path.relpath(os.path.join(d, f), dest)
                   for d, _, fs in os.walk(dest) for f in fs)
    assert found == ['May 7, 2016/a.jpg', 'b.mov', 'inner.zip']
    assert (unpacked, left) == (3, 6)
    assert not (tmp_path / 'escape.jpg').exists()


def test_a_zip_that_lies_about_its_size_is_stopped(tmp_path, monkeypatch):
    z = _zip(tmp_path / 'bomb.zip', [('a.jpg', b'0' * 5000)])
    dest = str(tmp_path / 'out')
    with pytest.raises(us.ZipRefused):
        us.unpack_zip(z, dest, max_bytes=1000)
    assert not os.path.exists(dest)
    real = zipfile.ZipFile.infolist

    def lying(self):
        infos = real(self)
        for i in infos:
            i.file_size = 10
        return infos
    monkeypatch.setattr(zipfile.ZipFile, 'infolist', lying)
    with pytest.raises(us.ZipRefused):
        us.unpack_zip(z, dest)
    assert not os.path.exists(dest)


def test_password_protected_and_broken_zips_are_refused(tmp_path, monkeypatch):
    broken = tmp_path / 'broken.zip'
    broken.write_bytes(b'not a zip')
    with pytest.raises(us.ZipRefused):
        us.unpack_zip(str(broken), str(tmp_path / 'o1'))
    z = _zip(tmp_path / 'enc.zip', [('a.jpg', b'a')])
    real = zipfile.ZipFile.infolist

    def encrypted(self):
        infos = real(self)
        for i in infos:
            i.flag_bits |= 0x1
        return infos
    monkeypatch.setattr(zipfile.ZipFile, 'infolist', encrypted)
    with pytest.raises(us.ZipRefused) as e:
        us.unpack_zip(z, str(tmp_path / 'o2'))
    assert 'Password' in str(e.value)


# ── finishing and publishing ─────────────────────────────────────────────────

def test_finish_unpacks_publishes_and_queues(cat, tmp_path):
    target, db = cat
    zbytes = open(_zip(tmp_path / 't.zip', [('x/1.jpg', b'1'), ('2.jpg', b'2')]), 'rb').read()
    b, rows, _ = _batch(cat, [{'path': 'a.jpg', 'size': 3},
                              {'path': 'trip.zip', 'size': len(zbytes)},
                              {'path': 'keep.zip', 'size': len(zbytes), 'unzip': False}])
    _send(cat, b, rows[0]['id'], b'abc')
    _send(cat, b, rows[1]['id'], zbytes, chunk=64)
    _send(cat, b, rows[2]['id'], zbytes, chunk=64)
    events, queued = [], []
    us.finish(target, db, b['id'], emit=lambda e, d: events.append((e, d)), catalog_id=3,
              on_published=queued.append)
    pub = os.path.join(us.transfers_root(target), 'upload-001')
    found = sorted(os.path.relpath(os.path.join(d, f), pub) for d, _, fs in os.walk(pub) for f in fs)
    assert found == ['a.jpg', 'keep.zip', 'trip/2.jpg', 'trip/x/1.jpg']
    assert not os.path.exists(us.staging_dir(target, 'upload-001'))
    assert ub.get(db, b['id'])['status'] == 'queued' and queued == [b['id']]
    statuses = {f['rel_path']: f['status'] for f in ub.all_files(db, b['id'])}
    assert statuses == {'a.jpg': 'received', 'trip.zip': 'unpacked', 'keep.zip': 'kept'}
    assert all(d['catalog_id'] == 3 and d['upload_id'] == b['id'] for _, d in events)


def test_nothing_importable_is_not_published(cat, tmp_path):
    target, db = cat
    zbytes = open(_zip(tmp_path / 't.zip', [('notes.txt', b'n')]), 'rb').read()
    b, rows, _ = _batch(cat, [{'path': 'only.zip', 'size': len(zbytes)}])
    _send(cat, b, rows[0]['id'], zbytes, chunk=64)
    queued = []
    us.finish(target, db, b['id'], on_published=queued.append)
    b = ub.get(db, b['id'])
    assert b['status'] == 'failed' and 'Nothing' in b['error_message'] and not queued
    assert not os.path.exists(os.path.join(us.transfers_root(target), 'upload-001'))


def test_a_failed_zip_does_not_stop_the_rest(cat):
    target, db = cat
    b, rows, _ = _batch(cat, [{'path': 'a.jpg', 'size': 1}, {'path': 'bad.zip', 'size': 3}])
    _send(cat, b, rows[0]['id'], b'a')
    _send(cat, b, rows[1]['id'], b'xyz')
    us.finish(target, db, b['id'])
    assert ub.get(db, b['id'])['status'] == 'queued'
    assert {f['rel_path']: f['status'] for f in ub.all_files(db, b['id'])}['bad.zip'] == 'failed'


def test_publishing_across_disks_never_shows_a_half_copy(cat, monkeypatch):
    target, db = cat
    stage = us.staging_dir(target, 'upload-009')
    os.makedirs(stage)
    open(os.path.join(stage, 'a.jpg'), 'wb').write(b'a')
    real_rename, seen = os.rename, []

    def rename(src, dst):
        if src == stage:
            raise OSError(18, 'Invalid cross-device link')
        seen.append(os.path.basename(src))
        return real_rename(src, dst)
    monkeypatch.setattr(os, 'rename', rename)
    dest = us.publish(target, 'upload-009')
    assert seen == ['.upload-009.incoming']
    assert os.listdir(dest) == ['a.jpg'] and not os.path.exists(stage)
    assert media_types.is_ignored_directory('.upload-009.incoming')


# ── what the import did ──────────────────────────────────────────────────────

def _ops(db, rows):
    conn = sqlite3.connect(db)
    conn.executemany('INSERT INTO file_operations (execution_id, operation_type, source_path, '
                     'status, details) VALUES (?, ?, ?, ?, ?)', rows)
    conn.execute("INSERT OR REPLACE INTO workflow_executions (id, status) VALUES (5, 'completed')")
    conn.commit()
    conn.close()


def test_an_imported_upload_reports_its_counts(cat):
    target, db = cat
    b, _, _ = _batch(cat, [{'path': 'a.jpg', 'size': 1}])
    root = us.transfers_root(target)
    ub.update(db, b['id'], status='queued', published_at=ub.now_text())
    os.makedirs(os.path.join(root, 'upload-001'))
    assert ub.refresh_after_import(db, root) == []                   # nothing recorded yet
    src = os.path.join(root, 'upload-001')
    _ops(db, [(5, 'copy', src + '/a.jpg', 'success', None),
              (5, 'copy', src + '/b.jpg', 'success', None),
              (5, 'skip', src + '/c.jpg', 'skipped', 'Duplicate hash: x'),
              (5, 'copy', os.path.join(root, 'upload-0010/z.jpg'), 'success', None)])
    assert ub.refresh_after_import(db, root) == []                   # not consumed yet
    os.makedirs(os.path.join(root, 'consumed'))
    os.rename(src, os.path.join(root, 'consumed', 'upload-001'))
    (changed,) = ub.refresh_after_import(db, root)
    assert changed['status'] == 'imported' and changed['consumed_as'] == 'upload-001'
    assert (changed['imported_files'], changed['duplicate_files'],
            changed['import_failed_files'], changed['execution_id']) == (2, 1, 0, 5)


def test_a_failed_file_leaves_the_upload_partly_imported(cat):
    target, db = cat
    b, _, _ = _batch(cat, [{'path': 'a.jpg', 'size': 1}])
    root = us.transfers_root(target)
    ub.update(db, b['id'], status='queued', published_at=ub.now_text())
    src = os.path.join(root, 'upload-001')
    os.makedirs(src)
    _ops(db, [(5, 'copy', src + '/a.jpg', 'success', None),
              (5, 'copy', src + '/b.jpg', 'failed', 'bad')])
    (changed,) = ub.refresh_after_import(db, root)
    assert changed['status'] == 'import_incomplete'
    assert (changed['imported_files'], changed['import_failed_files']) == (1, 1)


def test_a_consumed_name_clash_is_found(cat):
    target, db = cat
    b, _, _ = _batch(cat, [{'path': 'a.jpg', 'size': 1}])
    root = us.transfers_root(target)
    ub.update(db, b['id'], status='queued', published_at=ub.now_text())
    os.makedirs(os.path.join(root, 'consumed', 'upload-001 (2)'))
    _ops(db, [(5, 'copy', os.path.join(root, 'upload-001', 'a.jpg'), 'success', None)])
    (changed,) = ub.refresh_after_import(db, root)
    assert changed['consumed_as'] == 'upload-001 (2)'


def test_the_real_consume_step_moves_an_upload(cat):
    """The import's own _consume_transfer_albums takes an upload folder like an album."""
    sys.path.insert(0, os.path.join(HERE, 'workflows'))
    import io_picture_import_workflow as v1
    target, db = cat
    root = us.transfers_root(target)
    src = os.path.join(root, 'upload-001')
    os.makedirs(os.path.join(src, 'May 7, 2016'))
    open(os.path.join(src, 'May 7, 2016', 'a.jpg'), 'wb').write(b'a')
    _ops(db, [(5, 'copy', os.path.join(src, 'May 7, 2016', 'a.jpg'), 'success', None)])
    assert v1._consume_transfer_albums(root, db, 5) == 1
    assert os.listdir(os.path.join(root, 'consumed')) == ['upload-001']
