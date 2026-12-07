"""
Compare a catalog with another (documentation/specs/catalog-transfer-spec.md §12).

    python -m pytest test_catalog_compare.py
"""

import os
import sqlite3
from types import SimpleNamespace

import pytest

from test_photo_dates_batch import app_module, client  # noqa: F401
import image_search_testkit as kit


def _db(c):
    conn = sqlite3.connect(os.path.join(c.target_directory, 'workflow_results.db'))
    conn.row_factory = sqlite3.Row
    return conn


def _file(conn, name, sha, removed=False, group=None, when='2020-01-01T00:00:00'):
    return conn.execute(
        'INSERT INTO file_contents (file_path, file_name, sha256_hash, removed_at, '
        'image_group_id, master_datetime) VALUES (?, ?, ?, ?, ?, ?)',
        (f'Images/{name}', name, sha, '2026-01-01' if removed else None, group, when)).lastrowid


@pytest.fixture
def pair(app_module, tmp_path, monkeypatch):
    import catalog_compare
    import catalog_transfers
    here = SimpleNamespace(id=1, name='family', target_directory=str(tmp_path / 'family'),
                           ingest_mode='copy', source_root=None)
    other = SimpleNamespace(id=2, name='band', target_directory=str(tmp_path / 'band'),
                            ingest_mode='copy', source_root=None)
    cats = {1: here, 2: other}
    monkeypatch.setattr(app_module.Catalog, 'get_by_id', classmethod(lambda c, i: cats.get(i)))
    app_module.CatalogDatabase(here.target_directory)
    app_module.CatalogDatabase(other.target_directory)
    monkeypatch.setattr(catalog_compare, 'start', lambda cid: catalog_compare._run(cid))
    conn = catalog_transfers.connect(app_module.db.db_path)
    conn.execute('DELETE FROM catalog_compares')
    conn.commit()
    conn.close()

    h, o = _db(here), _db(other)
    ids = {}
    ids['dup'] = _file(h, 'dup.jpg', 'A', when='2020-01-02')
    _file(o, 'dup.jpg', 'A')
    # A RAW+JPG image where the other catalog has only the JPG.
    g = h.execute("INSERT INTO image_groups (primary_file_id) VALUES (0)").lastrowid
    ids['jpg'] = _file(h, 'p.jpg', 'J', group=g, when='2020-01-03')
    ids['raw'] = _file(h, 'p.cr3', 'R', group=g, when='2020-01-03')
    h.execute('UPDATE image_groups SET primary_file_id=? WHERE id=?', (ids['jpg'], g))
    _file(o, 'p.jpg', 'J')
    ids['gone'] = _file(h, 'gone.jpg', 'C', when='2020-01-04')
    _file(o, 'gone.jpg', 'C', removed=True)
    ids['mine'] = _file(h, 'mine.jpg', 'D', when='2020-01-01')
    _file(h, 'removed-here.jpg', 'E', removed=True)        # never compared
    h.commit()
    o.commit()
    h.close()
    o.close()
    return SimpleNamespace(here=here, other=other, ids=ids)


def _album_files(c, album_id):
    conn = _db(c)
    try:
        return [r[0] for r in conn.execute(
            'SELECT sp.file_id FROM section_photos sp JOIN album_sections s '
            'ON s.id = sp.section_id WHERE s.album_id = ? ORDER BY sp.position', (album_id,))]
    finally:
        conn.close()


def test_preview_counts_images_not_files(client, pair):
    body = client.get('/api/catalogs/1/compare/preview?other_catalog_id=2').get_json()
    assert body['counts'] == {'duplicates': 1, 'partly': 1, 'removed': 1, 'only_here': 1}
    assert body['totals'] == {'files': 5, 'images': 4}
    assert body['near_duplicates_possible'] is False


def test_it_makes_the_albums(client, pair):
    r = client.post('/api/catalogs/1/compare', json={'other_catalog_id': 2})
    assert r.status_code == 202, r.get_json()
    job = client.get(f"/api/catalogs/1/compare/{r.get_json()['id']}").get_json()
    assert job['status'] == 'done', job
    albums = job['albums']
    assert set(albums) == {'duplicates', 'partly', 'removed', 'only_here'}
    assert _album_files(pair.here, albums['duplicates']) == [pair.ids['dup']]
    # The group is listed by its primary, as albums list it.
    assert _album_files(pair.here, albums['partly']) == [pair.ids['jpg']]
    assert _album_files(pair.here, albums['removed']) == [pair.ids['gone']]
    assert _album_files(pair.here, albums['only_here']) == [pair.ids['mine']]
    conn = _db(pair.here)
    name = conn.execute('SELECT name FROM albums WHERE id=?', (albums['duplicates'],)).fetchone()[0]
    conn.close()
    assert name.startswith('Duplicates in band (')


def test_only_the_albums_asked_for_and_none_empty(client, pair):
    conn = _db(pair.here)
    conn.execute("UPDATE file_contents SET removed_at='x' WHERE id=?", (pair.ids['gone'],))
    conn.commit()
    conn.close()
    r = client.post('/api/catalogs/1/compare',
                    json={'other_catalog_id': 2, 'albums': ['duplicates', 'removed']})
    job = client.get(f"/api/catalogs/1/compare/{r.get_json()['id']}").get_json()
    assert set(job['albums']) == {'duplicates'}
    assert client.post('/api/catalogs/1/compare',
                       json={'other_catalog_id': 2, 'albums': ['bogus']}).status_code == 400


def test_near_duplicates_need_both_indexes_with_one_model(client, pair):
    r = client.post('/api/catalogs/1/compare',
                    json={'other_catalog_id': 2, 'near_duplicates': True})
    assert r.status_code == 409 and r.get_json()['code'] == 'no_index'


def test_near_duplicates_find_a_resaved_copy(client, pair):
    import image_index
    red = kit.vector_of_colour((200, 20, 20))
    blue = kit.vector_of_colour((20, 20, 200))
    for c, rows in ((pair.here, [(pair.ids['mine'], red), (pair.ids['gone'], blue)]),
                    (pair.other, [(77, red)])):
        conn = image_index.connect(c.target_directory, create=True)
        image_index.ensure_schema(conn, kit.MODEL, kit.DIMS)
        image_index.put_many(conn, [(fid, v, '1200', 0) for fid, v in rows], kit.DIMS)
        conn.close()
    r = client.post('/api/catalogs/1/compare',
                    json={'other_catalog_id': 2, 'near_duplicates': True})
    assert r.status_code == 202, r.get_json()
    job = client.get(f"/api/catalogs/1/compare/{r.get_json()['id']}").get_json()
    assert job['status'] == 'done', job
    assert _album_files(pair.here, job['albums']['similar']) == [pair.ids['mine']]


def test_owner_of_both(client, app_module, pair, monkeypatch):
    monkeypatch.setattr(app_module, '_user_owns_catalog', lambda uid, cid: cid == 1)
    assert client.post('/api/catalogs/1/compare', json={'other_catalog_id': 2}).status_code == 403
    assert client.get('/api/catalogs/1/compare/preview?other_catalog_id=2').status_code == 403
