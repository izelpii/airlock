"""
The places outside image search that keep its index right
(reverseImageSearch-spec.md sections 6.4 and 6.6).
"""

import ast
import os

import image_index
import image_search_testkit as kit
import photo_edits
import workflow_scheduler
import workflow_triggers


def _index(target, ids):
    c = image_index.connect(target, create=True)
    image_index.ensure_schema(c, kit.MODEL, kit.DIMS)
    image_index.put_many(c, [(i, kit.vector_of_colour((200, 20, 20)), '1200', 0) for i in ids],
                         kit.DIMS)
    c.close()


def _stored(target):
    c = image_index.connect(target)
    try:
        return {r[0] for r in c.execute('SELECT file_id FROM image_vectors')}
    finally:
        c.close()


def test_an_edit_forgets_the_primarys_vector(tmp_path):
    import models
    t = kit.make_catalog(tmp_path / 'cat')
    jpg = kit.add_file(t, 'a.jpg')
    raw = kit.add_file(t, 'a.cr3', file_type='.cr3', rungs=())
    other = kit.add_file(t, 'b.jpg')
    kit.group(t, jpg, raw)
    _index(t, [jpg, other])
    # Off: the vector still goes, but nothing should be queued.
    assert photo_edits.forget_image_vector(t, raw) is False
    assert _stored(t) == {other}
    models.set_catalog_property(os.path.join(t, 'workflow_results.db'),
                                'image_search_enabled', '1')
    _index(t, [jpg])
    assert photo_edits.forget_image_vector(t, jpg) is True
    assert _stored(t) == {other}


def test_forget_without_an_index_is_harmless(tmp_path):
    t = kit.make_catalog(tmp_path / 'cat')
    fid = kit.add_file(t, 'a.jpg')
    assert photo_edits.forget_image_vector(t, fid) is False
    assert image_index.connect(t) is None


def test_the_rebuild_fires_images_changed():
    """app._photo_edit_rebuild calls forget_image_vector and queues images_changed."""
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'app.py'),
               encoding='utf-8').read()
    body = src[src.index('def _photo_edit_rebuild('):src.index('def _start_photo_edit_rebuild(')]
    assert 'photo_edits.forget_image_vector(' in body and '_queue_images_changed(' in body
    assert "'images_changed'" in src


def test_registration_in_every_map():
    s = 'ai_index_images.py'
    assert workflow_scheduler.write_set(s) == {'embeddings.db'}
    assert workflow_scheduler.stop_mode(s) == 'item'
    assert s in workflow_triggers.TRIGGERS['import_completed']
    assert workflow_triggers.TRIGGERS['images_changed'] == [s]
    assert workflow_triggers.quiet_seconds('images_changed') == 300
    assert workflow_triggers.DEPENDS_ON[s] == set(workflow_triggers.INGEST_SCRIPTS)
    assert 'alternative_versions' in workflow_triggers.dependency_reason(
        s, 'io_picture_import_v2_workflow.py')
    # Runs beside the face pass: no shared table.
    assert not workflow_scheduler.conflicts(s, 'ai_auto_detect_faces_workflow.py')


def test_pets_stop_message_is_called_with_its_arguments():
    """stop_message(processed, total): a bare call raised TypeError after record_stopped."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'workflows',
                        'pe_identify_pets.py')
    tree = ast.parse(open(path, encoding='utf-8').read())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, 'id', None) == 'stop_message']
    assert calls and all(len(c.args) >= 2 for c in calls)
