"""
The upload routes (documentation/specs/upload-spec.md section 12).

    python -m pytest test_upload_routes.py
"""

import json
import os
import sqlite3

import pytest

from test_photo_dates_batch import app_module, catalog, client  # noqa: F401


@pytest.fixture(autouse=True)
def roomy_disk(monkeypatch):
    import storage_alerts
    monkeypatch.setattr(storage_alerts, 'disk_state',
                        lambda p: {'free': 500 * 1024 ** 3, 'severity': None})


@pytest.fixture
def sync_finish(app_module, monkeypatch):
    """Run the finishing thread inline, so a test can look at its result."""
    import upload_store
    monkeypatch.setattr(upload_store, 'start_finish',
                        lambda *a, **k: upload_store.finish(*a, **k))


def _create(client, files, label=None):
    return client.post('/api/catalogs/1/uploads', json={'files': files, 'label': label})


def _chunk(client, uid, fid, offset, data):
    return client.put(f'/api/catalogs/1/uploads/{uid}/files/{fid}/chunk?offset={offset}',
                      data=data, content_type='application/octet-stream')


def test_config_serves_the_lists(client, catalog):
    body = client.get('/api/catalogs/1/uploads/config').get_json()
    assert '.jpg' in body['extensions']['image'] and '.pef' in body['extensions']['raw']
    assert body['extensions']['archive'] == ['.zip']
    assert '.ds_store' in body['ignored']['names']
    assert body['chunk_size'] == 8 * 1024 * 1024 and body['parallel'] == 2


def test_create_send_complete_and_queue(client, catalog, app_module, sync_finish):
    r = _create(client, [{'path': 'Trip/a.jpg', 'size': 6, 'last_modified': 1600000000000},
                         {'path': 'notes.pdf', 'size': 3}], label='Trip')
    assert r.status_code == 201, r.get_json()
    body = r.get_json()
    assert body['folder'] == 'upload-001'
    assert [f['rel_path'] for f in body['files']] == ['Trip/a.jpg']
    assert body['refused'][0]['path'] == 'notes.pdf'
    uid, fid = body['upload_id'], body['files'][0]['id']

    assert client.post(f'/api/catalogs/1/uploads/{uid}/complete').status_code == 409  # waiting
    assert _chunk(client, uid, fid, 0, b'abc').get_json() == {'received_bytes': 3,
                                                              'status': 'uploading'}
    bad = _chunk(client, uid, fid, 0, b'abc')
    assert bad.status_code == 409 and bad.get_json()['received_bytes'] == 3
    assert _chunk(client, uid, fid, 3, b'def').get_json()['status'] == 'received'

    assert client.post(f'/api/catalogs/1/uploads/{uid}/complete').status_code == 202
    up = client.get(f'/api/catalogs/1/uploads/{uid}').get_json()
    assert up['status'] == 'queued' and up['is_active']
    assert os.path.isfile(os.path.join(catalog.target_directory, 'transfers', 'upload-001',
                                       'Trip', 'a.jpg'))
    conn = sqlite3.connect(os.path.join(catalog.target_directory, 'workflow_results.db'))
    rows = conn.execute('SELECT trigger_source, trigger_detail FROM workflow_queue').fetchall()
    conn.close()
    assert [(r[0], json.loads(r[1])) for r in rows] == [('upload_completed', {'upload_id': uid})]

    listed = client.get('/api/catalogs/1/uploads').get_json()
    assert [u['id'] for u in listed['uploads']] == [uid] and listed['total'] == 1
    files = client.get(f'/api/catalogs/1/uploads/{uid}/files').get_json()
    assert files['files'][0]['status'] == 'received'


def test_refusals(client, catalog):
    assert _create(client, []).status_code == 400
    r = _create(client, [{'path': 'a.pdf', 'size': 1}])
    assert r.status_code == 400 and r.get_json()['refused']
    import storage_alerts
    storage_alerts.disk_state = lambda p: {'free': 10, 'severity': None}
    r = _create(client, [{'path': 'a.jpg', 'size': 100}])
    assert r.status_code == 507 and r.get_json()['code'] == 'no_space'


def test_the_active_limit(client, catalog, app_module, monkeypatch):
    import upload_store
    monkeypatch.setattr(upload_store, 'MAX_ACTIVE', 1)
    assert _create(client, [{'path': 'a.jpg', 'size': 1}]).status_code == 201
    r = _create(client, [{'path': 'b.jpg', 'size': 1}])
    assert r.status_code == 409 and r.get_json()['code'] == 'too_many_active'


def test_fail_one_file_then_complete_the_rest(client, catalog, sync_finish):
    body = _create(client, [{'path': 'a.jpg', 'size': 1}, {'path': 'b.jpg', 'size': 1}]).get_json()
    uid, (a, b) = body['upload_id'], [f['id'] for f in body['files']]
    _chunk(client, uid, a, 0, b'a')
    assert client.post(f'/api/catalogs/1/uploads/{uid}/files/{b}/fail',
                       json={'error': 'unreadable'}).status_code == 200
    assert client.post(f'/api/catalogs/1/uploads/{uid}/complete').status_code == 202
    up = client.get(f'/api/catalogs/1/uploads/{uid}').get_json()
    assert up['failed_files'] == 1 and up['status'] == 'queued'


def test_cancel_before_but_not_after_publishing(client, catalog, sync_finish):
    body = _create(client, [{'path': 'a.jpg', 'size': 1}]).get_json()
    uid = body['upload_id']
    assert client.post(f'/api/catalogs/1/uploads/{uid}/cancel').status_code == 200
    assert client.get(f'/api/catalogs/1/uploads/{uid}').get_json()['status'] == 'cancelled'
    assert not os.path.exists(os.path.join(catalog.target_directory, 'cache', 'Uploads',
                                           'upload-001'))
    assert _chunk(client, uid, body['files'][0]['id'], 0, b'a').status_code == 409

    body = _create(client, [{'path': 'b.jpg', 'size': 1}]).get_json()
    uid2 = body['upload_id']
    _chunk(client, uid2, body['files'][0]['id'], 0, b'b')
    client.post(f'/api/catalogs/1/uploads/{uid2}/complete')
    r = client.post(f'/api/catalogs/1/uploads/{uid2}/cancel')
    assert r.status_code == 409 and 'import' in r.get_json()['error']


def test_unknown_ids(client, catalog):
    assert client.get('/api/catalogs/1/uploads/99').status_code == 404
    assert client.get('/api/catalogs/2/uploads').status_code == 404
    uid = _create(client, [{'path': 'a.jpg', 'size': 1}]).get_json()['upload_id']
    assert _chunk(client, uid, 999, 0, b'a').status_code == 404


def test_a_viewer_can_look_but_not_upload(app_module):
    import auth
    app = app_module.app
    for method, path, role in (
            ('GET', '/api/catalogs/1/uploads', 'viewer'),
            ('GET', '/api/catalogs/1/uploads/1/files', 'viewer'),
            ('POST', '/api/catalogs/1/uploads', 'editor'),
            ('PUT', '/api/catalogs/1/uploads/1/files/2/chunk', 'editor'),
            ('POST', '/api/catalogs/1/uploads/1/complete', 'editor')):
        with app.test_request_context(path, method=method):
            assert auth._minimum_role_for_request() == role, (method, path)
