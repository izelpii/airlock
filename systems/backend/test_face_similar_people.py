#!/usr/bin/env python3
"""
Similar people: a second look at faces that could be either of two people.

    python -m pytest test_face_similar_people.py

documentation/specs/similar-people-spec.md, section 10.1. As with AI tags, the
invariants are tested against the database's triggers, not against the code
that is meant to respect them.
"""

import hashlib
import json
import math
import os
import re
import sqlite3
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'workflows'))

import face_ai_tags as fat                    # noqa: E402
import face_similar_people as fsp             # noqa: E402
from test_face_ai_tags import Cat, api, cat   # noqa: F401,E402
from test_photo_dates_batch import app_module, catalog, client  # noqa: F401,E402


def _vec(degrees):
    r = math.radians(degrees)
    return [math.cos(r), math.sin(r), 0.0]


def tagged(c, person_id, degrees, file_id=None):
    """A human-tagged face with an embedding at an angle: cos distance = 1 - cos(delta)."""
    face_id = c.face(person_id=person_id, source='Manual', file_id=file_id)
    fid = c.conn.execute('SELECT file_id FROM face_detections WHERE id = ?', (face_id,)).fetchone()[0]
    c.conn.execute(
        'INSERT INTO face_contents (file_path, file_name, person_id, face_detection_id, '
        'source_file_id, embedding, embedding_model_id) VALUES (?, ?, ?, ?, ?, ?, 2)',
        (f'tmp/faces/{face_id}.jpg', f'{face_id}.jpg', person_id, face_id, fid,
         json.dumps(_vec(degrees))))
    c.conn.commit()
    return face_id


def items(c):
    return {r[0]: r[1:] for r in c.conn.execute(
        'SELECT face_id, kind, person_a, person_b FROM similar_people_items')}


@pytest.fixture
def sp(cat, monkeypatch):
    monkeypatch.setattr(fsp, 'PAUSE', 0)
    return cat


# ── 1: schema ─────────────────────────────────────────────────────────────────

def test_schema_and_triggers_exist(sp):
    names = {r[0] for r in sp.conn.execute("SELECT name FROM sqlite_master")}
    assert {'similar_people_items', 'face_identity_checks', 'trg_sp_fd_person',
            'trg_sp_fd_del', 'trg_sp_people_del'} <= names


def test_a_narrow_schema_gets_tables_but_no_triggers(tmp_path):
    conn = sqlite3.connect(str(tmp_path / 'narrow.db'))
    conn.execute('CREATE TABLE face_detections (id INTEGER PRIMARY KEY, file_id INTEGER)')
    changed = fsp.ensure_similar_people_schema(conn.cursor())
    assert 'similar_people_items created' in changed
    assert not any('trg_sp_fd' in m for m in changed)


# ── 2-4: the rules ────────────────────────────────────────────────────────────

def test_unnamed_faces_inside_the_zone_only(sp):
    listed = sp.face({1: 0.20, 2: 0.25}, winner=1)
    clear = sp.face({1: 0.20, 2: 0.40}, winner=1)            # margin 0.20
    far = sp.face({1: 0.35, 2: 0.36}, winner=1)              # beyond 0.30
    pet = sp.face({1: 0.20, 9: 0.22}, winner=1)              # a pet is never a pair
    disagree = sp.face({1: 0.20, 2: 0.18}, winner=1)         # B even closer: listed
    rejected = sp.face({1: 0.20, 2: 0.25}, winner=1)
    third = sp.face({1: 0.20, 2: 0.25, 3: 0.28}, winner=1)
    sp.conn.execute('INSERT INTO face_ai_rejections (face_id, person_id) VALUES (?, 2)', (rejected,))
    sp.conn.execute('INSERT INTO face_ai_rejections (face_id, person_id) VALUES (?, 2)', (third,))
    sp.conn.commit()
    stats = fsp.build_items(sp.path)
    got = items(sp)
    assert got[listed] == ('unnamed', 1, 2)
    assert got[disagree] == ('unnamed', 1, 2)
    assert got[third] == ('unnamed', 1, 3)            # Ben was rejected: Cy is the look-alike
    for f in (clear, far, pet, rejected):
        assert f not in got
    assert stats['unnamed'] == 3 and stats['pairs'] == 2


def test_tagged_faces_that_look_like_someone_else(sp):
    ana = [tagged(sp, 1, 0), tagged(sp, 1, 3)]
    ben = [tagged(sp, 2, 90), tagged(sp, 2, 93)]
    mistag = tagged(sp, 1, 80)                         # tagged Ana, looks like Ben
    only_cy = tagged(sp, 3, 40)                        # Cy's only face; Ana is 0.20 away
    fsp.build_items(sp.path)
    got = items(sp)
    assert got[mistag] == ('tagged', 1, 2)
    assert got[only_cy] == ('tagged', 3, 1)
    row = sp.conn.execute('SELECT distance_a FROM similar_people_items WHERE face_id = ?',
                          (only_cy,)).fetchone()
    assert row[0] is None                              # "the only face of Cy"
    for f in ana:
        assert f not in got                            # clearly Ana
    # Ben's faces are about as close to the mis-tagged face as to each other:
    # they are listed too, as Ben faces that look like (that) Ana.
    assert all(got[f] == ('tagged', 2, 1) for f in ben)


def test_the_faces_own_photo_is_not_its_evidence(sp):
    photo = sp.photo()
    tagged(sp, 1, 0)
    tagged(sp, 2, 90)
    a = tagged(sp, 1, 1, file_id=photo)
    b = tagged(sp, 2, 1, file_id=photo)                # same photo, same look: ignored
    fsp.build_items(sp.path)
    got = items(sp)
    assert a not in got
    assert got.get(b) == ('tagged', 2, 1)              # looks like Ana's other face


def test_an_uncalibrated_model_lists_nothing(sp, monkeypatch):
    f = sp.face({1: 0.20, 2: 0.25}, winner=1)
    fsp.build_items(sp.path)
    assert f in items(sp)
    monkeypatch.setattr(fat, '_active_model_id', lambda _p: 1)
    stats = fsp.build_items(sp.path)
    assert items(sp) == {} and stats['calibrated'] is False


# ── 6-8: building ─────────────────────────────────────────────────────────────

def test_a_second_build_with_nothing_changed_writes_nothing(sp, monkeypatch):
    sp.face({1: 0.20, 2: 0.25}, winner=1)
    tagged(sp, 1, 0)
    tagged(sp, 2, 20)
    fsp.build_items(sp.path)
    writes = []
    real = sqlite3.connect

    def tracing(*a, **k):
        conn = real(*a, **k)
        conn.set_trace_callback(lambda sql: writes.append(sql) if sql.lstrip().upper().startswith(
            ('INSERT', 'UPDATE', 'DELETE')) else None)
        return conn
    monkeypatch.setattr(fsp.sqlite3, 'connect', tracing)
    stats = fsp.build_items(sp.path)
    assert writes == [] and stats['added'] == 0 and stats['removed'] == 0


def test_building_never_names_a_face(sp):
    sp.face({1: 0.20, 2: 0.25}, winner=1)
    tagged(sp, 1, 80)
    tagged(sp, 2, 90)

    def checksum(table):
        rows = sp.conn.execute(f'SELECT * FROM {table} ORDER BY 1').fetchall()
        return hashlib.sha256(repr(rows).encode()).hexdigest()
    before = {t: checksum(t) for t in ('face_detections', 'face_contents', 'face_similarity_scores')}
    fsp.build_items(sp.path)
    assert len(items(sp)) == 3
    assert {t: checksum(t) for t in before} == before


def test_short_transactions(sp, monkeypatch):
    monkeypatch.setattr(fsp, 'WRITE_BATCH', 4)
    for _ in range(20):
        sp.face({1: 0.20, 2: 0.25}, winner=1)
    commits = []
    real = sqlite3.connect

    def counting(*a, **k):
        conn = real(*a, **k)
        conn.set_trace_callback(lambda sql: commits.append(sql)
                                if sql.strip().upper().startswith('COMMIT') else None)
        return conn
    monkeypatch.setattr(fsp.sqlite3, 'connect', counting)
    fsp.build_items(sp.path)
    assert len(items(sp)) == 20 and len(commits) >= 5


# ── 7: invariants S1-S3 ───────────────────────────────────────────────────────

def test_s1_s2_a_changed_tag_leaves_the_list_and_reopens_answers(sp):
    f = tagged(sp, 1, 80)
    tagged(sp, 2, 90)
    fsp.build_items(sp.path)
    assert f in items(sp)
    fsp.record_check(sp.conn, f, 1, 2, 'person', chosen=1, face_was=1)
    sp.conn.commit()
    fsp.build_items(sp.path)                                     # survives a rebuild
    assert sp.conn.execute('SELECT COUNT(*) FROM face_identity_checks').fetchone()[0] == 1
    sp.conn.execute('UPDATE face_detections SET person_id = 2 WHERE id = ?', (f,))
    sp.conn.commit()
    assert f not in items(sp)                                    # S1
    assert sp.conn.execute('SELECT COUNT(*) FROM face_identity_checks').fetchone()[0] == 0  # S2

    # A "person" check for the face's new tag stays; neither / unsure go on any change.
    fsp.record_check(sp.conn, f, 1, 2, 'person', chosen=2, face_was=1)
    g = sp.face()
    fsp.record_check(sp.conn, g, 1, 2, 'neither')
    sp.conn.commit()
    sp.conn.execute("UPDATE face_detections SET source = 'Manual' WHERE id = ?", (f,))
    sp.conn.execute('UPDATE face_detections SET person_id = 3 WHERE id = ?', (g,))
    sp.conn.commit()
    left = sp.conn.execute('SELECT face_id, verdict FROM face_identity_checks').fetchall()
    assert left == [(f, 'person')]


def test_s3_deleting_a_face_or_person_cleans_up(sp):
    a = sp.face({1: 0.20, 2: 0.25}, winner=1)
    b = sp.face({1: 0.20, 3: 0.25}, winner=1)
    fsp.build_items(sp.path)
    fsp.record_check(sp.conn, a, 1, 2, 'unsure')
    fsp.record_check(sp.conn, b, 1, 3, 'unsure')
    sp.conn.commit()
    sp.conn.execute('DELETE FROM face_detections WHERE id = ?', (a,))
    sp.conn.execute('DELETE FROM people WHERE id = 3')
    sp.conn.commit()
    assert items(sp) == {}
    assert sp.conn.execute('SELECT COUNT(*) FROM face_identity_checks').fetchone()[0] == 0


def test_a_check_is_one_answer_per_face_and_pair(sp):
    f = sp.face()
    with pytest.raises(sqlite3.IntegrityError):
        sp.conn.execute("INSERT INTO face_identity_checks (face_id, pair_lo, pair_hi, verdict) "
                        "VALUES (?, 1, 2, 'person')", (f,))      # person without a chosen id
    fsp.record_check(sp.conn, f, 2, 1, 'unsure')
    fsp.record_check(sp.conn, f, 1, 2, 'neither')                # same pair, either order
    sp.conn.commit()
    assert sp.conn.execute('SELECT pair_lo, pair_hi, verdict FROM face_identity_checks').fetchall() \
        == [(1, 2, 'neither')]


# ── 9-10: the API ─────────────────────────────────────────────────────────────

@pytest.fixture
def spapi(api, monkeypatch):
    monkeypatch.setattr(fsp, 'PAUSE', 0)
    yield api
    for t in ('similar_people_items', 'face_identity_checks', 'face_ai_rejections'):
        api.conn.execute(f'DELETE FROM {t}')
    api.conn.commit()


def _person(conn, face_id):
    return conn.execute('SELECT person_id FROM face_detections WHERE id = ?', (face_id,)).fetchone()[0]


def test_pairs_and_list(client, spapi):
    a = spapi.face({1: 0.20, 2: 0.25}, winner=1)
    b = spapi.face({1: 0.20, 2: 0.21}, winner=1)
    spapi.face({1: 0.20, 3: 0.22}, winner=1)
    fsp.build_items(spapi.path)
    r = client.get('/api/catalogs/1/similar-people/pairs').get_json()
    assert r['calibrated'] is True and r['built_at']
    assert [(p['a']['id'], p['b']['id'], p['unnamed']) for p in r['pairs']] == [(1, 2, 2), (1, 3, 1)]
    r = client.get('/api/catalogs/1/similar-people?a=2&b=1&kind=unnamed').get_json()
    assert r['total'] == 2
    assert [i['face_id'] for i in r['items']] == [b, a]          # the closest call first
    assert r['items'][0]['current_person_id'] is None
    assert client.get('/api/catalogs/1/similar-people?a=1&b=1').status_code == 400
    assert client.get('/api/catalogs/1/similar-people?a=1&b=2&kind=x').status_code == 400


def test_answers(client, spapi):
    keep = spapi.face({1: 0.20, 2: 0.25}, winner=1)
    unsure = spapi.face({1: 0.20, 2: 0.25}, winner=1)
    neither = spapi.face({1: 0.20, 2: 0.25}, winner=1)
    fsp.build_items(spapi.path)
    post = lambda body: client.post('/api/catalogs/1/similar-people/answer', json=body)  # noqa: E731

    assert post({'face_id': keep, 'a': 1, 'b': 2, 'verdict': 'person', 'person_id': 3,
                 'face_was': None}).status_code == 400              # not one of the pair
    assert post({'face_id': keep, 'a': 1, 'b': 2, 'verdict': 'person', 'person_id': 2,
                 'face_was': 1}).status_code == 409                 # the page was stale
    r = post({'face_id': keep, 'a': 1, 'b': 2, 'verdict': 'person', 'person_id': 2,
              'face_was': None})
    assert r.status_code == 200, r.get_json()
    assert _person(spapi.conn, keep) == 2 and spapi.fired == [1]

    assert post({'face_id': unsure, 'a': 1, 'b': 2, 'verdict': 'unsure',
                 'face_was': None}).status_code == 200
    assert post({'face_id': neither, 'a': 1, 'b': 2, 'verdict': 'neither',
                 'face_was': None}).status_code == 200
    assert _person(spapi.conn, neither) is None and spapi.fired == [1]
    assert set(spapi.conn.execute('SELECT person_id FROM face_ai_rejections WHERE face_id = ?',
                                  (neither,))) == {(1,), (2,)}

    pairs = client.get('/api/catalogs/1/similar-people/pairs').get_json()['pairs']
    assert pairs[0]['unnamed'] == 0 and pairs[0]['checked'] == 2 and pairs[0]['skipped'] == 1
    skipped = client.get('/api/catalogs/1/similar-people?a=1&b=2&kind=unnamed&skipped=1').get_json()
    assert [i['face_id'] for i in skipped['items']] == [unsure]
    assert skipped['items'][0]['check']['verdict'] == 'unsure'
    fsp.build_items(spapi.path)                         # neither: rejected, so it is gone
    assert neither not in items(spapi)


def test_confirming_a_tag_changes_nothing_and_a_retag_moves_the_reference(client, spapi):
    mistag = tagged(spapi, 1, 80)
    tagged(spapi, 2, 90)
    other = tagged(spapi, 1, 82)
    fsp.build_items(spapi.path)
    before = spapi.conn.execute('SELECT * FROM face_detections ORDER BY id').fetchall()
    r = client.post('/api/catalogs/1/similar-people/answer', json={
        'face_id': other, 'a': 1, 'b': 2, 'verdict': 'person', 'person_id': 1, 'face_was': 1})
    assert r.status_code == 200
    assert spapi.conn.execute('SELECT * FROM face_detections ORDER BY id').fetchall() == before
    assert spapi.fired == []
    listed = client.get('/api/catalogs/1/similar-people?a=1&b=2&kind=tagged').get_json()
    assert other not in [i['face_id'] for i in listed['items']]

    r = client.post('/api/catalogs/1/similar-people/answer', json={
        'face_id': mistag, 'a': 1, 'b': 2, 'verdict': 'person', 'person_id': 2, 'face_was': 1})
    assert r.status_code == 200
    assert _person(spapi.conn, mistag) == 2 and spapi.fired == [1]
    assert spapi.conn.execute('SELECT person_id FROM face_contents WHERE face_detection_id = ?',
                              (mistag,)).fetchone()[0] == 2
    assert spapi.conn.execute('SELECT verdict, chosen_person_id, face_was FROM face_identity_checks '
                              'WHERE face_id = ?', (mistag,)).fetchone() == ('person', 2, 1)


def test_neither_on_a_tagged_face_removes_the_tag(client, spapi):
    f = tagged(spapi, 1, 80)
    tagged(spapi, 2, 90)
    fsp.build_items(spapi.path)
    r = client.post('/api/catalogs/1/similar-people/answer', json={
        'face_id': f, 'a': 1, 'b': 2, 'verdict': 'neither', 'face_was': 1})
    assert r.status_code == 200
    assert _person(spapi.conn, f) is None
    assert spapi.conn.execute('SELECT verdict FROM face_identity_checks WHERE face_id = ?',
                              (f,)).fetchone() == ('neither',)


def test_bulk(client, spapi):
    a = spapi.face({1: 0.20, 2: 0.25}, winner=1)
    b = spapi.face({1: 0.20, 2: 0.25}, winner=1)
    named = spapi.face({1: 0.20, 2: 0.25}, winner=1)
    fsp.build_items(spapi.path)
    spapi.conn.execute("UPDATE face_detections SET person_id = 3, source = 'Manual' WHERE id = ?",
                       (named,))
    spapi.conn.commit()
    url = '/api/catalogs/1/similar-people/answer-bulk'
    faces = [{'face_id': f, 'face_was': None} for f in (a, b, named)]
    assert client.post(url, json={'a': 1, 'b': 2, 'person_id': 1, 'verdict': 'neither',
                                  'faces': faces}).status_code == 400
    assert client.post(url, json={'a': 1, 'b': 2, 'person_id': 3,
                                  'faces': faces}).status_code == 400
    assert client.post(url, json={'a': 1, 'b': 2, 'person_id': 1,
                                  'faces': faces * 34}).status_code == 400   # > 100
    r = client.post(url, json={'a': 1, 'b': 2, 'person_id': 1, 'faces': faces}).get_json()
    assert sorted(r['answered']) == sorted([a, b])
    assert [s['face_id'] for s in r['skipped']] == [named]
    assert spapi.fired == [2]


def test_unidentified_faces_carry_lookalike(client, spapi):
    close = spapi.face({1: 0.20, 2: 0.25}, winner=1)
    clear = spapi.face({1: 0.20, 2: 0.40}, winner=1)
    faces = client.get('/api/catalogs/1/faces/unidentified?person_id=1&min_similarity=0'
                       ).get_json()['faces']
    got = {f['face_id']: f['lookalike'] for f in faces}
    assert got[close] == {'person_id': 2, 'name': 'Ben', 'distance': 0.25}
    assert got[clear] is None


def test_the_module_never_writes_a_name():
    """S4: nothing in face_similar_people writes face_detections."""
    src = open(os.path.join(HERE, 'face_similar_people.py')).read()
    assert not re.search(r'(UPDATE|INSERT\s+INTO|DELETE\s+FROM)\s+face_detections', src, re.I)
