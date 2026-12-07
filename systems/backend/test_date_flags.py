"""
"This date is wrong" (date_flags.py): the mark, how it is set and cleared,
and everywhere it has to show - search, the photo, saved searches, albums.

    python -m pytest test_date_flags.py
"""

import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import date_flags  # noqa: E402
from test_photo_dates_batch import NY, _add_file, _db, app_module, catalog, client  # noqa: F401,E402


def _flag(catalog, fid):  # noqa: F811
    conn = _db(catalog)
    row = conn.execute('SELECT date_invalid FROM file_contents WHERE id = ?', (fid,)).fetchone()
    conn.close()
    return row[0]


def _mark(client, ids, invalid=True):  # noqa: F811
    return client.put('/api/catalogs/1/photos/date-invalid', json={'file_ids': ids, 'invalid': invalid})


def _pair(catalog):  # noqa: F811
    conn = _db(catalog)
    group = conn.execute("INSERT INTO image_groups (primary_file_id) VALUES (0)").lastrowid
    conn.commit()
    conn.close()
    jpg = _add_file(catalog, 'IMG_1.jpg', image_group_id=group)
    raw = _add_file(catalog, 'IMG_1.cr3', sha='000000000c', image_group_id=group, with_alt=False)
    conn = _db(catalog)
    conn.execute('UPDATE image_groups SET primary_file_id = ? WHERE id = ?', (jpg, group))
    conn.commit()
    conn.close()
    return jpg, raw


# ── The column ────────────────────────────────────────────────────────────────

def test_an_existing_catalog_gets_the_column_unmarked(tmp_path):
    db = tmp_path / 'old.db'
    conn = sqlite3.connect(str(db))
    conn.execute('CREATE TABLE file_contents (id INTEGER PRIMARY KEY, file_name TEXT)')
    conn.execute("INSERT INTO file_contents (file_name) VALUES ('a.jpg')")
    conn.commit()
    date_flags.ensure_schema(conn)
    date_flags.ensure_schema(conn)                      # idempotent
    assert conn.execute('SELECT date_invalid FROM file_contents').fetchone()[0] == 0
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'idx_fc_date_invalid'").fetchone()


def test_a_new_catalog_has_it(catalog):  # noqa: F811
    conn = _db(catalog)
    assert 'date_invalid' in {r[1] for r in conn.execute('PRAGMA table_info(file_contents)')}


# ── Setting and clearing it ───────────────────────────────────────────────────

def test_marking_and_clearing(client, catalog):  # noqa: F811
    a = _add_file(catalog, 'a.jpg')
    b = _add_file(catalog, 'b.jpg', sha='bbbbbbbbbb')
    r = _mark(client, [a])
    assert r.status_code == 200
    assert r.get_json() == {'changed': 1, 'file_ids': [a], 'invalid': True}
    assert (_flag(catalog, a), _flag(catalog, b)) == (1, 0)
    assert _mark(client, [a, b]).get_json()['changed'] == 1          # a already was
    assert _mark(client, [a, b], False).get_json()['changed'] == 2
    assert (_flag(catalog, a), _flag(catalog, b)) == (0, 0)


def test_a_group_is_marked_as_a_whole(client, catalog):  # noqa: F811
    jpg, raw = _pair(catalog)
    body = _mark(client, [jpg]).get_json()
    assert sorted(body['file_ids']) == sorted([jpg, raw])
    assert (_flag(catalog, jpg), _flag(catalog, raw)) == (1, 1)
    _mark(client, [raw], False)                         # either half clears both
    assert (_flag(catalog, jpg), _flag(catalog, raw)) == (0, 0)


def test_bad_requests_are_refused(client, catalog):  # noqa: F811
    a = _add_file(catalog, 'a.jpg')
    url = '/api/catalogs/1/photos/date-invalid'
    assert client.put(url, json={'file_ids': [a]}).status_code == 400              # no invalid
    assert client.put(url, json={'file_ids': [a], 'invalid': 'yes'}).status_code == 400
    assert client.put(url, json={'file_ids': [], 'invalid': True}).status_code == 400
    assert client.put(url, json={'file_ids': ['1'], 'invalid': True}).status_code == 400
    assert client.put(url, json={'file_ids': [True], 'invalid': True}).status_code == 400
    too_many = list(range(1, 10002))
    assert client.put(url, json={'file_ids': too_many, 'invalid': True}).status_code == 400
    r = client.put(url, json={'file_ids': [a, 99999], 'invalid': True})
    assert r.status_code == 404 and r.get_json()['missing'] == [99999]
    assert _flag(catalog, a) == 0                       # nothing half-done
    assert client.put('/api/catalogs/2/photos/date-invalid',
                      json={'file_ids': [a], 'invalid': True}).status_code == 404


def test_giving_a_photo_its_date_clears_the_mark(client, catalog):  # noqa: F811
    jpg, raw = _pair(catalog)
    _mark(client, [jpg])
    r = client.put(f'/api/catalogs/1/photos/{jpg}/date',
                   json={'datetime': '2005-01-01T12:00', 'timezone': NY})
    assert r.status_code == 200, r.get_json()
    assert (_flag(catalog, jpg), _flag(catalog, raw)) == (0, 0)


def test_the_photo_says_so(client, catalog):  # noqa: F811
    a = _add_file(catalog, 'a.jpg')
    detail = client.get(f'/api/catalogs/1/photos/{a}').get_json()
    assert detail['date_invalid'] is False
    assert detail['master_datetime_source'] == 'filesystem'
    _mark(client, [a])
    assert client.get(f'/api/catalogs/1/photos/{a}').get_json()['date_invalid'] is True


def test_the_videos_page_says_so(client, catalog):  # noqa: F811
    v = _add_file(catalog, 'clip.mov', sha='cccccccccc', with_alt=False)
    conn = _db(catalog)
    conn.execute("UPDATE file_contents SET file_type = '.mov' WHERE id = ?", (v,))
    conn.commit()
    conn.close()
    _mark(client, [v])
    videos = client.get('/api/catalogs/1/videos').get_json()
    videos = videos.get('videos', videos) if isinstance(videos, dict) else videos
    assert [x['date_invalid'] for x in videos if x['id'] == v] == [True]


# ── Finding them ──────────────────────────────────────────────────────────────

def _search(client, **params):  # noqa: F811
    r = client.get('/api/catalogs/1/search', query_string=params)
    assert r.status_code == 200, r.get_json()
    return sorted(x['file_id'] for x in r.get_json()['results'])


def test_search_finds_marked_dates(client, catalog):  # noqa: F811
    client.get('/api/catalogs/1/faces/unidentified/summary')       # builds the schema
    a = _add_file(catalog, 'a.jpg')
    b = _add_file(catalog, 'b.jpg', sha='bbbbbbbbbb')
    _mark(client, [a])
    assert _search(client, date_invalid='1') == [a]
    assert _search(client, date_invalid='0') == [b]
    assert _search(client, q='is:date-wrong') == [a]
    assert sorted(_search(client)) == sorted([a, b])
    results = client.get('/api/catalogs/1/search').get_json()['results']
    assert {x['file_id']: x['date_invalid'] for x in results} == {a: True, b: False}


def test_search_by_where_the_date_came_from(client, catalog):  # noqa: F811
    client.get('/api/catalogs/1/faces/unidentified/summary')
    a = _add_file(catalog, 'a.jpg')                     # 'filesystem'
    b = _add_file(catalog, 'b.jpg', sha='bbbbbbbbbb')
    conn = _db(catalog)
    conn.execute("UPDATE file_contents SET master_datetime_source = 'exif' WHERE id = ?", (b,))
    conn.commit()
    conn.close()
    assert _search(client, date_source='filesystem') == [a]
    assert _search(client, date_source='exif') == [b]


def test_a_saved_search_lists_the_mark(client, catalog):  # noqa: F811
    client.get('/api/catalogs/1/faces/unidentified/summary')
    a = _add_file(catalog, 'a.jpg')
    b = _add_file(catalog, 'b.jpg', sha='bbbbbbbbbb')
    sid = client.post('/api/catalogs/1/saved-searches',
                      json={'name': 'To fix', 'query': 'date_invalid=1'}).get_json()['id']
    client.post(f'/api/catalogs/1/saved-searches/{sid}/files', json={'file_ids': [a, b]})
    _mark(client, [a])
    page = client.get(f'/api/catalogs/1/saved-searches/{sid}/files').get_json()['files']
    assert {f['file_id']: f['date_invalid'] for f in page} == {a: True, b: False}
    every = client.get(f'/api/catalogs/1/saved-searches/{sid}/files/ids').get_json()['files']
    assert {f['file_id']: f['date_invalid'] for f in every} == {a: True, b: False}


# ── Albums ────────────────────────────────────────────────────────────────────

def test_a_published_album_treats_a_marked_date_as_unknown(app_module, catalog, client):  # noqa: F811
    from test_deploy_album_video import _album, _published
    a = _add_file(catalog, 'a.jpg')
    b = _add_file(catalog, 'b.jpg', sha='bbbbbbbbbb')
    conn = _db(catalog)
    conn.execute("UPDATE exif_data SET creation_date = '2019:07:04 12:00:00'")
    conn.commit()
    conn.close()
    _mark(client, [a])
    db = app_module.CatalogDatabase(catalog.target_directory)
    _, entries = _published(app_module, catalog, db, _album(catalog, [a, b]))
    marked = next(e for e in entries.values() if e['file_id'] == a)
    other = next(e for e in entries.values() if e['file_id'] == b)
    assert marked['datetime'] is None and marked['date_invalid'] is True
    assert other['datetime'] and 'date_invalid' not in other
