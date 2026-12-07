"""
The reverse image search API (reverseImageSearch-spec.md sections 8 and 14.1),
with backend-clip mocked by image_search_testkit.FakeClip.
"""

import io
import os

import pytest

import image_index
import image_search
import image_search_testkit as kit
from test_photo_dates_batch import app_module, catalog, client  # noqa: F401
from workflows import ai_index_images as wf

RED, PINK, BLUE = (250, 10, 10), (235, 60, 60), (10, 10, 250)


@pytest.fixture()
def clip(monkeypatch):
    fake = kit.FakeClip()
    kit.install(monkeypatch, fake)
    image_search.clear()
    yield fake
    image_search.clear()


def _switch(app_module, catalog, on=True):
    import models
    models.set_catalog_property(os.path.join(catalog.target_directory, 'workflow_results.db'),
                                'image_search_enabled', '1' if on else '0')


@pytest.fixture()
def indexed(app_module, catalog, clip):
    """Three photos and a video, indexed; the feature on."""
    t = catalog.target_directory
    ids = {
        'red': kit.add_file(t, 'red.jpg', RED),
        'pink': kit.add_file(t, 'pink.jpg', PINK),
        'blue': kit.add_file(t, 'blue.jpg', BLUE),
        'video': kit.add_file(t, 'clip.mp4', RED, file_type='.mp4', rungs=('video_poster',)),
    }
    wf.execute(None, t, [], None)
    _switch(app_module, catalog)
    return ids


def _upload(client, catalog, data, **fields):
    form = {'image': (io.BytesIO(data), 'query.jpg'), **fields}
    return client.post(f'/api/catalogs/{catalog.id}/similar', data=form,
                       content_type='multipart/form-data')


def test_upload_happy_path(client, catalog, indexed, clip):
    r = _upload(client, catalog, kit.jpeg(RED, (400, 300)))
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    ids = [x['file_id'] for x in body['results']]
    assert ids[0] in (indexed['red'], indexed['video'])
    assert indexed['blue'] not in ids                       # below min_score
    top = body['results'][0]
    assert top['band'] == 'same' and top['score'] > 0.95
    assert top['thumbnail_url'].startswith(f'/api/catalogs/{catalog.id}/photos/')
    assert {'name', 'taken', 'type'} <= set(top)
    video = next(x for x in body['results'] if x['file_id'] == indexed['video'])
    assert video['type'] == 'Video'
    assert body['query'] == {'kind': 'upload', 'width': 400, 'height': 300}
    assert body['exact'] == []
    assert body['bands']['min_score'] == image_search.BANDS['min_score']
    assert body['coverage'] == {'indexed': 4, 'indexable': 4, 'complete': True}
    assert body['model'] == kit.MODEL
    assert set(body['took_ms']) >= {'embed', 'rank', 'total'}


def test_type_filter(client, catalog, indexed, clip):
    body = _upload(client, catalog, kit.jpeg(RED), type='video').get_json()
    assert [x['file_id'] for x in body['results']] == [indexed['video']]
    body = _upload(client, catalog, kit.jpeg(RED), type='photo').get_json()
    assert indexed['video'] not in [x['file_id'] for x in body['results']]


def test_exact_match_on_byte_identical_file(client, catalog, indexed, clip):
    with open(os.path.join(catalog.target_directory, 'Images', '2026', '10', '02',
                           'pink.jpg'), 'rb') as f:
        same = f.read()
    body = _upload(client, catalog, same).get_json()
    assert [e['file_id'] for e in body['exact']] == [indexed['pink']]
    assert body['exact'][0]['name'] == 'pink.jpg'
    assert body['exact'][0]['thumbnail_url']


def test_the_clients_sha256_is_used_when_sent(client, catalog, indexed, clip):
    conn = kit.db(catalog.target_directory)
    sha = conn.execute('SELECT sha256_hash FROM file_contents WHERE id = ?',
                       (indexed['blue'],)).fetchone()[0]
    conn.close()
    # A shrunk re-encode: different bytes, the original's hash alongside.
    body = _upload(client, catalog, kit.jpeg(BLUE, (32, 24)), sha256=sha).get_json()
    assert [e['file_id'] for e in body['exact']] == [indexed['blue']]


def test_413_is_checked_before_reading(client, catalog, indexed, clip, monkeypatch):
    monkeypatch.setattr(image_search, 'MAX_MB', 0.001)       # about 1 KB
    big = kit.jpeg(RED, (800, 800)) + b'\0' * 200000
    r = _upload(client, catalog, big)
    assert r.status_code == 413
    assert r.get_json()['code'] == 'too_large' and r.get_json()['max_mb'] == 0
    assert clip.single == 0


def test_400_for_an_unreadable_image(client, catalog, indexed, clip):
    r = _upload(client, catalog, b'definitely not a picture')
    assert r.status_code == 400 and r.get_json()['code'] == 'unreadable_image'
    assert clip.single == 0


def test_heic_decodes(client, catalog, indexed, clip):
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pytest.skip('pillow-heif is not installed here')
    from PIL import Image
    buf = io.BytesIO()
    try:
        Image.new('RGB', (64, 48), RED).save(buf, 'HEIF')
    except Exception as exc:
        pytest.skip(f'cannot write HEIF here: {exc}')
    r = _upload(client, catalog, buf.getvalue())
    assert r.status_code == 200, r.get_json()
    assert r.get_json()['results']


def test_409_when_off(client, catalog, indexed, clip, app_module):
    _switch(app_module, catalog, on=False)
    r = _upload(client, catalog, kit.jpeg(RED))
    assert r.status_code == 409 and r.get_json()['code'] == 'image_search_off'
    r = client.get(f'/api/catalogs/{catalog.id}/similar?file_id={indexed["red"]}')
    assert r.status_code == 409


def test_409_when_not_indexed(client, catalog, clip, app_module):
    kit.add_file(catalog.target_directory, 'lonely.jpg', RED)
    _switch(app_module, catalog)
    r = _upload(client, catalog, kit.jpeg(RED))
    assert r.status_code == 409
    assert r.get_json()['code'] == 'not_indexed' and r.get_json()['indexed'] == 0


def test_409_on_model_mismatch(client, catalog, indexed, monkeypatch):
    other = kit.FakeClip(model='ViT-B-16/other')
    kit.install(monkeypatch, other)
    r = _upload(client, catalog, kit.jpeg(RED))
    assert r.status_code == 409
    body = r.get_json()
    assert body['code'] == 'model_mismatch'
    assert body['index_model'] == kit.MODEL and body['service_model'] == 'ViT-B-16/other'


def test_503_when_the_service_is_down(client, catalog, indexed, monkeypatch):
    kit.install(monkeypatch, kit.FakeClip(up=False))
    r = _upload(client, catalog, kit.jpeg(RED))
    assert r.status_code == 503 and r.get_json()['code'] == 'service_unavailable'


def test_by_file_uses_the_stored_vector(client, catalog, indexed, clip):
    r = client.get(f'/api/catalogs/{catalog.id}/similar?file_id={indexed["red"]}')
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert clip.single == 0                                  # no model call
    ids = [x['file_id'] for x in body['results']]
    assert indexed['red'] not in ids                         # left out of its own results
    assert ids[:1] == [indexed['video']] and indexed['pink'] in ids
    assert body['query']['kind'] == 'file' and body['query']['file_id'] == indexed['red']
    assert body['query']['name'] == 'red.jpg' and body['query']['thumbnail_url']
    assert body['exact'] == []


def test_by_file_works_with_the_service_down(client, catalog, indexed, monkeypatch):
    kit.install(monkeypatch, kit.FakeClip(up=False))
    r = client.get(f'/api/catalogs/{catalog.id}/similar?file_id={indexed["red"]}')
    assert r.status_code == 200


def test_by_file_with_no_vector_is_embedded_on_the_spot(client, catalog, indexed, clip):
    new = kit.add_file(catalog.target_directory, 'new.jpg', PINK)
    r = client.get(f'/api/catalogs/{catalog.id}/similar?file_id={new}')
    assert r.status_code == 200, r.get_json()
    assert clip.single == 1
    assert indexed['pink'] in [x['file_id'] for x in r.get_json()['results']]


def test_by_file_maps_a_secondary_to_its_primary(client, catalog, indexed, clip):
    raw = kit.add_file(catalog.target_directory, 'red.cr3', RED, file_type='.cr3', rungs=())
    kit.group(catalog.target_directory, indexed['red'], raw)
    body = client.get(f'/api/catalogs/{catalog.id}/similar?file_id={raw}').get_json()
    assert body['query']['file_id'] == indexed['red']
    assert raw not in [x['file_id'] for x in body['results']]


def test_by_file_404_and_400(client, catalog, indexed, clip):
    assert client.get(f'/api/catalogs/{catalog.id}/similar?file_id=99999').status_code == 404
    assert client.get(f'/api/catalogs/{catalog.id}/similar').status_code == 400


def test_coverage_when_partly_indexed(client, catalog, indexed, clip):
    kit.add_file(catalog.target_directory, 'later.jpg', BLUE)
    body = _upload(client, catalog, kit.jpeg(RED)).get_json()
    assert body['coverage'] == {'indexed': 4, 'indexable': 5, 'complete': False}


def test_status_route(client, catalog, indexed, clip):
    r = client.get(f'/api/catalogs/{catalog.id}/similar/status')
    assert r.status_code == 200
    s = r.get_json()
    assert s['enabled'] is True
    assert s['service'] == {'reachable': True, 'model': kit.MODEL, 'present': True,
                            'dims': kit.DIMS}
    assert s['index']['model'] == kit.MODEL
    assert s['index']['indexed'] == 4 and s['index']['indexable'] == 4
    assert s['index']['failures'] == 0
    assert s['workflow']['registered'] is False and s['workflow']['running'] is False
    assert s['bands']['same'] == image_search.BANDS['same']


def test_status_when_off(client, catalog, clip, app_module):
    _switch(app_module, catalog, on=False)
    assert client.get(f'/api/catalogs/{catalog.id}/similar/status').get_json() == \
        {'enabled': False}


def test_delete_the_index(client, catalog, indexed, clip):
    assert os.path.exists(image_index.path_for(catalog.target_directory))
    r = client.delete(f'/api/catalogs/{catalog.id}/similar/index')
    assert r.status_code == 200 and r.get_json() == {'deleted': True}
    assert not os.path.exists(image_index.path_for(catalog.target_directory))
    r = _upload(client, catalog, kit.jpeg(RED))
    assert r.status_code == 409 and r.get_json()['code'] == 'not_indexed'


def test_switch_on_creates_and_queues_off_removes_and_keeps_the_file(
        client, catalog, indexed, app_module, monkeypatch):
    queued = []
    monkeypatch.setattr(app_module, '_queue_image_index',
                        lambda cat, db, trig: queued.append(trig))
    db = app_module.CatalogDatabase(catalog.target_directory)
    _switch(app_module, catalog, on=False)
    created, _ = app_module.apply_image_search_enabled(catalog.target_directory, db, True,
                                                       catalog=catalog)
    assert created == ['Index Photos for Image Search']
    assert queued == ['image_search_enabled']
    assert app_module.image_search_enabled_for(catalog.target_directory) is True
    _, removed = app_module.apply_image_search_enabled(catalog.target_directory, db, False)
    assert removed == ['Index Photos for Image Search']
    assert app_module.image_search_enabled_for(catalog.target_directory) is False
    assert os.path.exists(image_index.path_for(catalog.target_directory))   # kept


def test_default_for_a_new_catalog(app_module, catalog):
    f = app_module.image_search_default_for_new_catalog
    assert f({'image_search_enabled': False}, False, catalog.target_directory) is False
    assert f({}, False, catalog.target_directory) is True
    assert f({}, True, catalog.target_directory) is False      # re-attached, nothing recorded


def test_roles(app_module):
    import auth
    app = app_module.app
    for method, path, role in (
            ('GET', '/api/catalogs/1/similar', 'viewer'),
            ('GET', '/api/catalogs/1/similar/status', 'viewer'),
            ('POST', '/api/catalogs/1/similar', 'viewer'),
            ('DELETE', '/api/catalogs/1/similar/index', 'owner'),
            ('POST', '/api/catalogs/1/saved-searches', 'editor'),
            ('POST', '/api/catalogs/1/uploads', 'editor')):
        with app.test_request_context(path, method=method):
            assert auth._minimum_role_for_request() == role, (method, path)
