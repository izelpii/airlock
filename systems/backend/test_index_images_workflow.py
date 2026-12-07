"""
ai_index_images.py, "Index Photos for Image Search", with backend-clip mocked
(reverseImageSearch-spec.md section 14.1).
"""

import os
import sqlite3

import numpy as np
import pytest

import image_index
import image_search_testkit as kit
from workflows import ai_index_images as wf


@pytest.fixture()
def target(tmp_path):
    return kit.make_catalog(tmp_path / 'cat')


@pytest.fixture()
def clip(monkeypatch):
    fake = kit.FakeClip()
    kit.install(monkeypatch, fake)
    return fake


def run(target, **kw):
    progress = []
    result = wf.execute(None, target, [], lambda p, t=None: progress.append((p, t)), **kw)
    return result, progress


def vectors(target):
    c = image_index.connect(target)
    try:
        return {r['file_id']: (r['source'], r['edit_version'])
                for r in c.execute('SELECT file_id, source, edit_version FROM image_vectors')}
    finally:
        c.close()


def failures(target):
    c = image_index.connect(target)
    try:
        return {r['file_id']: r['reason'] for r in c.execute('SELECT * FROM index_failures')}
    finally:
        c.close()


def test_primaries_only_one_row_per_group(target, clip):
    raw = kit.add_file(target, 'a.cr3', file_type='.cr3', rungs=())
    jpg = kit.add_file(target, 'a.jpg')
    kit.group(target, jpg, raw)
    still = kit.add_file(target, 'b.heic', file_type='.heic')
    motion = kit.add_file(target, 'b.mov', file_type='.mov', rungs=('video_poster',))
    kit.group(target, still, motion, kind='live_photo')
    result, progress = run(target)
    assert set(vectors(target)) == {jpg, still}
    assert result['embedded'] == 2
    assert progress[0] == (0, 2) and progress[-1] == (2, 2)


def test_removed_files_are_skipped(target, clip):
    keep = kit.add_file(target, 'keep.jpg')
    kit.add_file(target, 'gone.jpg', removed=True)
    run(target)
    assert set(vectors(target)) == {keep}


def test_the_1200_rung_wins_over_the_2048(target, clip):
    fid = kit.add_file(target, 'p.jpg', colour=(10, 200, 10), rungs=('2048', '1200'))
    run(target)
    assert vectors(target)[fid][0] == '1200'
    c = image_index.connect(target)
    blob = c.execute('SELECT vector FROM image_vectors').fetchone()[0]
    c.close()
    v = image_index.unpack(blob).astype(np.float32)
    assert float(v @ kit.vector_of_colour((10, 200, 10))) > 0.99    # the 1200's colour


def test_falls_back_to_the_original_jpeg(target, clip):
    fid = kit.add_file(target, 'plain.jpg', rungs=())
    run(target)
    assert vectors(target)[fid][0] == 'original'


def test_raw_without_derivative_fails_once_and_is_not_retried(target, clip):
    fid = kit.add_file(target, 'lone.cr3', file_type='.cr3', rungs=())
    run(target)
    assert failures(target) == {fid: 'no_display_copy'}
    result, _ = run(target)
    assert result['selected'] == 0


def test_videos_by_their_poster_and_without_one_skipped(target, clip):
    with_poster = kit.add_file(target, 'v1.mp4', file_type='.mp4', rungs=('video_poster',))
    without = kit.add_file(target, 'v2.mp4', file_type='.mp4', rungs=())
    result, _ = run(target)
    assert vectors(target) == {with_poster: ('video_poster', 0)}
    assert without not in failures(target)
    assert result['waiting'] == 1


def test_an_edited_photo_is_measured_again(target, clip):
    fid = kit.add_file(target, 'e.jpg')
    run(target)
    assert vectors(target)[fid] == ('1200', 0)
    kit.record_edit(target, fid)
    result, _ = run(target)
    assert result['pruned'] == 1
    assert vectors(target)[fid] == ('1200', 1)


def test_prune_removed_purged_and_newly_secondary(target, clip):
    a = kit.add_file(target, 'a.jpg')
    b = kit.add_file(target, 'b.jpg')
    c = kit.add_file(target, 'c.jpg')
    raw = kit.add_file(target, 'c.cr3', file_type='.cr3', rungs=())
    d = kit.add_file(target, 'd.jpg')
    run(target)
    conn = kit.db(target)
    conn.execute("UPDATE file_contents SET removed_at = '2026-11-29' WHERE id = ?", (a,))
    conn.execute('DELETE FROM file_contents WHERE id = ?', (b,))
    conn.commit()
    conn.close()
    kit.group(target, raw, c)                # c is now the secondary
    run(target)
    assert set(vectors(target)) == {d}       # raw has no picture: a failure, not a row


def test_service_down_fails_with_the_message_and_no_failures(target, monkeypatch):
    kit.add_file(target, 'x.jpg')
    kit.install(monkeypatch, kit.FakeClip(up=False))
    with pytest.raises(wf.ServiceUnavailable) as e:
        run(target)
    assert 'start-all.sh' in str(e.value)
    assert image_index.connect(target) is None or failures(target) == {}


def test_no_model_names_the_export_tool(target, monkeypatch):
    kit.add_file(target, 'x.jpg')
    kit.install(monkeypatch, kit.FakeClip(present=False))
    with pytest.raises(wf.ServiceUnavailable) as e:
        run(target)
    assert 'export_image_model.py' in str(e.value)


def test_a_model_mismatch_fails_the_run(target, clip, monkeypatch):
    kit.add_file(target, 'x.jpg')
    run(target)
    kit.install(monkeypatch, kit.FakeClip(model='ViT-B-16/other'))
    kit.add_file(target, 'y.jpg')
    with pytest.raises(image_index.ModelMismatch):
        run(target)


def _execution(target):
    conn = kit.db(target)
    cur = conn.execute("INSERT INTO workflow_executions (workflow_id, workflow_name, status) "
                       "VALUES (1, 'Index Photos for Image Search', 'running')")
    conn.commit()
    eid = cur.lastrowid
    conn.close()
    return eid


def test_a_stop_mid_run_is_stopped_not_failed(target, clip, monkeypatch):
    for i in range(5):
        kit.add_file(target, f's{i}.jpg')
    monkeypatch.setattr(wf, 'BATCH', 2)
    eid = _execution(target)
    calls = {'n': 0}

    def stop_after_first_batch(db_path, execution_id):
        calls['n'] += 1
        return calls['n'] > 1
    monkeypatch.setattr(wf, 'stop_requested', stop_after_first_batch)
    result, _ = run(target, execution_id=eid)
    assert result['stopped'] is True
    assert 'after 2 of 5' in result['message']
    conn = kit.db(target)
    row = conn.execute('SELECT status, processed_files FROM workflow_executions WHERE id = ?',
                       (eid,)).fetchone()
    conn.close()
    assert tuple(row) == ('stopped', 2)
    assert len(vectors(target)) == 2
    # Running again continues from there.
    monkeypatch.setattr(wf, 'stop_requested', lambda *a: False)
    result, _ = run(target, execution_id=eid)
    assert len(vectors(target)) == 5 and result['selected'] == 3


def test_batches_are_one_service_call_each(target, clip, monkeypatch):
    for i in range(7):
        kit.add_file(target, f'b{i}.jpg')
    monkeypatch.setattr(wf, 'BATCH', 3)
    run(target)
    assert clip.batches == [3, 3, 1]


def test_newest_first(target):
    ids = [kit.add_file(target, f'n{i}.jpg') for i in range(4)]
    idx = image_index.connect(target, create=True)
    image_index.ensure_schema(idx, kit.MODEL, kit.DIMS)
    conn = sqlite3.connect(os.path.join(target, 'workflow_results.db'))
    try:
        assert wf.phase_select(conn, idx, wf.live_primaries(conn)) == sorted(ids, reverse=True)
    finally:
        conn.close()
        idx.close()


def test_indexable_counts_photos_and_videos_with_posters(target):
    kit.add_file(target, 'p.jpg')
    kit.add_file(target, 'v.mp4', file_type='.mp4', rungs=('video_poster',))
    kit.add_file(target, 'w.mp4', file_type='.mp4', rungs=())
    kit.add_file(target, 'doc.pdf', file_type='.pdf', rungs=())
    conn = kit.db(target)
    assert wf.indexable(conn) == 2
    conn.close()
