#!/usr/bin/env python3
"""
Operations > Make an album: a saved search becomes a regular album and leaves
the saved searches (saved_searches.to_album, POST .../saved-searches/<id>/album).

    python -m pytest test_saved_search_album.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import saved_searches  # noqa: E402
from test_photo_dates_batch import app_module, catalog, client  # noqa: F401,E402
from test_search import _db, library  # noqa: F401,E402


def _save(client, name, ids, note=None):
    r = client.post('/api/catalogs/1/saved-searches',
                    json={'name': name, 'note': note, 'file_ids': ids})
    assert r.status_code == 201, r.get_json()
    return r.get_json()['id']


def _album_files(catalog, album_id):  # noqa: F811
    conn = _db(catalog)
    try:
        return [r[0] for r in conn.execute(
            'SELECT sp.file_id FROM section_photos sp JOIN album_sections s ON s.id = sp.section_id '
            'WHERE s.album_id = ? ORDER BY sp.position', (album_id,))]
    finally:
        conn.close()


def test_a_saved_search_becomes_an_album_and_leaves_the_list(library, catalog, monkeypatch, app_module):  # noqa: F811
    built = []
    monkeypatch.setattr(app_module, '_deploy_album', lambda c, db, aid: built.append(aid))
    sid = _save(library, 'Holidays', [3, 1, 2], note='Summer and winter')

    r = library.post(f'/api/catalogs/1/saved-searches/{sid}/album', json={})
    assert r.status_code == 201, r.get_json()
    body = r.get_json()
    album = body['album']
    assert album['name'] == 'Holidays' and album['description'] == 'Summer and winter'
    assert album['mode'] == 'tools'
    assert body['summary'] == {'photos': 3, 'left_catalog': 0}
    assert built == [album['id']]                      # its folder is built after the commit

    # In the order they were taken, not the order they were chosen.
    assert _album_files(catalog, album['id']) == [1, 2, 3]
    # One of the regular albums now; the saved search is gone, list and all.
    names = [a['name'] for a in library.get('/api/catalogs/1/albums').get_json()]
    assert 'Holidays' in names
    assert library.get(f'/api/catalogs/1/saved-searches/{sid}').status_code == 404
    conn = _db(catalog)
    assert conn.execute('SELECT COUNT(*) FROM saved_search_files WHERE saved_search_id = ?',
                        (sid,)).fetchone()[0] == 0
    # The photos themselves are untouched.
    assert conn.execute('SELECT COUNT(*) FROM file_contents WHERE id IN (1, 2, 3)').fetchone()[0] == 3
    conn.close()


def test_the_name_and_description_can_be_chosen(library, catalog, monkeypatch, app_module):  # noqa: F811
    monkeypatch.setattr(app_module, '_deploy_album', lambda *a: None)
    sid = _save(library, 'Ana search', [1, 2])
    r = library.post(f'/api/catalogs/1/saved-searches/{sid}/album',
                     json={'name': '  Ana  ', 'description': 'Every photo of Ana'})
    assert r.status_code == 201, r.get_json()
    assert r.get_json()['album']['name'] == 'Ana'
    assert r.get_json()['album']['description'] == 'Every photo of Ana'
    assert library.post(f'/api/catalogs/1/saved-searches/{_save(library, "x", [1])}/album',
                        json={'name': '   '}).status_code == 400


def test_files_that_left_the_catalog_are_skipped(library, catalog, monkeypatch, app_module):  # noqa: F811
    monkeypatch.setattr(app_module, '_deploy_album', lambda *a: None)
    sid = _save(library, 'Mixed', [1, 2])
    conn = _db(catalog)
    conn.execute("UPDATE file_contents SET removed_at = '2026-11-01' WHERE id = 2")
    conn.commit()
    conn.close()
    r = library.post(f'/api/catalogs/1/saved-searches/{sid}/album', json={})
    assert r.status_code == 201
    assert r.get_json()['summary'] == {'photos': 1, 'left_catalog': 1}
    assert _album_files(catalog, r.get_json()['album']['id']) == [1]


def test_nothing_left_means_no_album_and_the_saved_search_stays(library, catalog):  # noqa: F811
    sid = _save(library, 'Gone', [1])
    conn = _db(catalog)
    conn.execute("UPDATE file_contents SET removed_at = '2026-11-01' WHERE id = 1")
    conn.commit()
    albums_before = conn.execute('SELECT COUNT(*) FROM albums').fetchone()[0]
    conn.close()

    r = library.post(f'/api/catalogs/1/saved-searches/{sid}/album', json={})
    assert r.status_code == 422
    conn = _db(catalog)
    assert conn.execute('SELECT COUNT(*) FROM albums').fetchone()[0] == albums_before
    assert conn.execute('SELECT COUNT(*) FROM saved_searches WHERE id = ?', (sid,)).fetchone()[0] == 1
    conn.close()


def test_a_raw_jpeg_pair_is_one_entry_its_primary(library, catalog, monkeypatch, app_module):  # noqa: F811
    monkeypatch.setattr(app_module, '_deploy_album', lambda *a: None)
    conn = _db(catalog)
    conn.execute("INSERT INTO file_contents (id, file_path, file_name, file_type, master_datetime) "
                 "VALUES (10, 'Images/p.cr3', 'p.cr3', '.cr3', '2019-07-04T12:00:00')")
    conn.execute('INSERT INTO image_groups (id, primary_file_id) VALUES (50, 1)')
    conn.execute('UPDATE file_contents SET image_group_id = 50 WHERE id IN (1, 10)')
    conn.commit()
    conn.close()
    sid = _save(library, 'Pair', [10, 1])
    r = library.post(f'/api/catalogs/1/saved-searches/{sid}/album', json={})
    assert r.status_code == 201, r.get_json()
    assert _album_files(catalog, r.get_json()['album']['id']) == [1]


def test_an_unknown_saved_search_is_404(library):
    assert library.post('/api/catalogs/1/saved-searches/999/album', json={}).status_code == 404


def test_a_failure_leaves_both_as_they_were(library, catalog, monkeypatch):  # noqa: F811
    """One transaction: an album half made, or a saved search deleted without
    its album, cannot happen."""
    sid = _save(library, 'Atomic', [1, 2])
    conn = _db(catalog)
    before = conn.execute('SELECT COUNT(*) FROM albums').fetchone()[0]

    import album_templates

    def boom(c, fid):
        raise RuntimeError('disk on fire')
    monkeypatch.setattr(album_templates, 'primary_file_id', boom)
    try:
        saved_searches.to_album(conn, sid)
    except RuntimeError:
        pass
    assert conn.execute('SELECT COUNT(*) FROM albums').fetchone()[0] == before
    assert conn.execute('SELECT COUNT(*) FROM saved_searches WHERE id = ?', (sid,)).fetchone()[0] == 1
    conn.close()
