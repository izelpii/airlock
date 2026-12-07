#!/usr/bin/env python3
"""
AI face tags: the model's best guess, never mixed with a human tag.

    python -m pytest test_face_ai_tags.py

documentation/specs/ai-face-tags-spec.md, section 11.1. The invariants are
tested against the database itself (its triggers), not against the code that
is supposed to respect them: a future code path that forgets a rule must still
be stopped.
"""

import glob
import hashlib
import os
import re
import sqlite3
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'workflows'))

import face_ai_tags as fat                    # noqa: E402
from models import CatalogDatabase            # noqa: E402
from test_photo_dates_batch import app_module, catalog, client  # noqa: F401,E402


class Cat:
    """A small catalog with people, photos, faces and Re-rank's score rows."""

    def __init__(self, target):
        os.makedirs(target, exist_ok=True)
        self.db = CatalogDatabase(str(target))
        self.path = self.db.db_path
        self.conn = sqlite3.connect(self.path)
        self.next = 100
        self.conn.executemany('INSERT INTO people (id, name) VALUES (?, ?)',
                              [(1, 'Ana'), (2, 'Ben'), (3, 'Cy')])
        self.conn.execute("INSERT INTO people (id, name, kind) VALUES (9, 'Rex', 'pet')")
        self.conn.commit()

    def photo(self):
        self.next += 1
        fid = self.next
        self.conn.execute("INSERT INTO file_contents (id, file_path, file_name, file_type) "
                          "VALUES (?, ?, ?, '.jpg')", (fid, f'Images/{fid}.jpg', f'{fid}.jpg'))
        return fid

    def face(self, scores=None, winner=None, ctx_p=0.9, file_id=None, w=100,
             conf=0.99, source='Automatic', person_id=None):
        """scores {person: cosine distance}; winner = the C3 winner's person."""
        file_id = file_id or self.photo()
        self.next += 1
        face_id = self.next
        self.conn.execute(
            'INSERT INTO face_detections (id, file_id, x, y, w, h, confidence, source, person_id) '
            'VALUES (?, ?, 0, 0, ?, ?, ?, ?, ?)', (face_id, file_id, w, w, conf, source, person_id))
        for pid, d in (scores or {}).items():
            self.conn.execute(
                'INSERT INTO face_similarity_scores (query_face_detection_id, '
                'reference_face_detection_id, person_id, distance, threshold, '
                'contextual_distance, contextual_assigned) VALUES (?, ?, ?, ?, 0.4, ?, ?)',
                (face_id, 9000 + pid, pid, d, 1.0 - ctx_p, 1 if pid == winner else 0))
        self.conn.commit()
        return face_id

    def tags(self):
        return {r[0]: r[1] for r in self.conn.execute(
            'SELECT face_id, person_id FROM face_ai_tags')}

    def mode(self, mode):
        fat.set_mode(self.path, mode)


@pytest.fixture
def cat(tmp_path, monkeypatch):
    monkeypatch.setattr(fat, '_active_model_id', lambda _p: 2)
    monkeypatch.setattr(fat, 'AI_TAG_PAUSE', 0)
    c = Cat(tmp_path / 'cat')
    c.mode('on')
    yield c
    c.conn.close()


def _insert_tag(conn, face_id, person_id, file_id):
    conn.execute('INSERT INTO face_ai_tags (face_id, file_id, person_id, distance, margin, '
                 "model_id, gates_version) VALUES (?, ?, ?, 0.2, 0.2, 2, '1')",
                 (face_id, file_id, person_id))


def _file_of(conn, face_id):
    return conn.execute('SELECT file_id FROM face_detections WHERE id = ?', (face_id,)).fetchone()[0]


# ── 1-5: invariants in the database ───────────────────────────────────────────

def test_i1_no_ai_tag_on_a_named_manual_or_missing_face(cat):
    named = cat.face(person_id=1, source='Manual')
    manual = cat.face(source='Manual')
    for face_id in (named, manual, 99999):
        with pytest.raises(sqlite3.IntegrityError):
            _insert_tag(cat.conn, face_id, 2, 1)
    cat.conn.rollback()
    ok = cat.face()
    _insert_tag(cat.conn, ok, 2, _file_of(cat.conn, ok))
    cat.conn.commit()
    assert cat.tags() == {ok: 2}


def test_i2_i3_a_human_tag_wins_on_the_face_and_in_the_photo(cat):
    photo = cat.photo()
    a, b = cat.face(file_id=photo), cat.face(file_id=photo)
    elsewhere = cat.face()
    _insert_tag(cat.conn, a, 1, photo)
    _insert_tag(cat.conn, b, 2, photo)
    _insert_tag(cat.conn, elsewhere, 2, _file_of(cat.conn, elsewhere))
    cat.conn.commit()

    # A person names face a as Ben: a's AI tag goes, and so does Ben's AI tag
    # on b (one person per photo) - but not Ben's AI tag in another photo.
    cat.conn.execute("UPDATE face_detections SET person_id = 2, source = 'Manual' WHERE id = ?", (a,))
    cat.conn.commit()
    assert cat.tags() == {elsewhere: 2}


def test_i4_a_rejected_pair_cannot_be_inserted(cat):
    f = cat.face()
    cat.conn.execute('INSERT INTO face_ai_rejections (face_id, person_id) VALUES (?, 1)', (f,))
    with pytest.raises(sqlite3.IntegrityError):
        _insert_tag(cat.conn, f, 1, _file_of(cat.conn, f))
    _insert_tag(cat.conn, f, 2, _file_of(cat.conn, f))     # someone else is fine
    cat.conn.commit()
    assert cat.tags() == {f: 2}


def test_i5_deleting_a_face_or_a_person_cleans_up_without_foreign_keys(cat):
    assert cat.conn.execute('PRAGMA foreign_keys').fetchone()[0] == 0
    f1, f2 = cat.face(), cat.face()
    _insert_tag(cat.conn, f1, 1, _file_of(cat.conn, f1))
    _insert_tag(cat.conn, f2, 2, _file_of(cat.conn, f2))
    cat.conn.execute('INSERT INTO face_ai_rejections (face_id, person_id) VALUES (?, 3)', (f1,))
    cat.conn.execute("INSERT INTO face_ai_reviews (face_id, person_id, verdict) VALUES (?, 2, 'yes')", (f2,))
    cat.conn.commit()
    cat.conn.execute('DELETE FROM face_detections WHERE id = ?', (f1,))
    cat.conn.execute('DELETE FROM people WHERE id = 2')
    cat.conn.commit()
    assert cat.tags() == {}
    assert cat.conn.execute('SELECT COUNT(*) FROM face_ai_rejections').fetchone()[0] == 0
    assert cat.conn.execute('SELECT COUNT(*) FROM face_ai_reviews').fetchone()[0] == 0


def test_i6_never_a_pet(cat):
    f = cat.face()
    with pytest.raises(sqlite3.IntegrityError):
        _insert_tag(cat.conn, f, 9, _file_of(cat.conn, f))


# ── 6-10: the builder ─────────────────────────────────────────────────────────

def test_gates_tag_exactly_the_faces_inside_them(cat):
    good = cat.face({1: 0.20, 2: 0.40}, winner=1)
    g1 = cat.face({1: 0.35, 2: 0.60}, winner=1)               # too far
    g2 = cat.face({1: 0.20, 2: 0.25}, winner=1)               # margin 0.05
    g3 = cat.face({1: 0.20, 2: 0.18}, winner=1)               # context and appearance disagree
    g4 = cat.face({1: 0.20, 2: 0.40}, winner=1, ctx_p=0.3)    # context too unsure
    g5 = cat.face({1: 0.20, 2: 0.40}, winner=1)
    cat.conn.execute('INSERT INTO face_ai_rejections (face_id, person_id) VALUES (?, 1)', (g5,))
    photo = cat.photo()
    cat.face(file_id=photo, person_id=1, source='Manual')
    g6 = cat.face({1: 0.20, 2: 0.40}, winner=1, file_id=photo)  # Ana is already in the photo
    g7 = cat.face({1: 0.20, 2: 0.40}, winner=1, w=20)           # tiny
    g8 = cat.face({9: 0.10, 2: 0.40}, winner=9)                 # a pet
    lone = cat.face({3: 0.25}, winner=3)                        # no runner-up: margin 1.0
    cat.conn.commit()

    stats = fat.build_ai_tags(cat.path)
    assert cat.tags() == {good: 1, lone: 3}
    for gate in ('G1', 'G2', 'G3', 'G4', 'G5', 'G6', 'G7', 'G8'):
        assert stats['refused'][gate] == 1, gate
    assert stats['added'] == 2
    del g1, g2, g3, g4, g6, g7, g8


def test_an_uncalibrated_model_gets_no_tags(cat, monkeypatch):
    f = cat.face({1: 0.20, 2: 0.40}, winner=1)
    fat.build_ai_tags(cat.path)
    assert cat.tags() == {f: 1}
    monkeypatch.setattr(fat, '_active_model_id', lambda _p: 1)   # VGG-Face: no gates
    stats = fat.build_ai_tags(cat.path)
    assert cat.tags() == {}
    assert 'no calibrated gates' in stats['summary']


def test_off_builds_nothing_and_empties_the_table(cat):
    f = cat.face({1: 0.20, 2: 0.40}, winner=1)
    fat.build_ai_tags(cat.path)
    assert cat.tags() == {f: 1}
    cat.mode('off')
    assert cat.tags() == {}
    assert fat.build_ai_tags(cat.path) == {'enabled': False, 'mode': 'off', 'summary': 'off'}
    assert cat.tags() == {}


def test_a_second_build_with_nothing_changed_writes_nothing(cat, monkeypatch):
    f = cat.face({1: 0.20, 2: 0.40}, winner=1)
    other = cat.face({2: 0.22, 1: 0.45}, winner=2)
    fat.build_ai_tags(cat.path)

    writes = []
    real = sqlite3.connect

    def tracing(*a, **k):
        conn = real(*a, **k)
        conn.set_trace_callback(lambda sql: writes.append(sql) if re.match(
            r'\s*(INSERT|UPDATE|DELETE)\b.*face_ai_tags', sql, re.S | re.I) else None)
        return conn
    monkeypatch.setattr(fat.sqlite3, 'connect', tracing)
    fat.build_ai_tags(cat.path)
    assert writes == []

    # One score moves: one row changes. A face that falls below a gate loses its tag.
    cat.conn.execute('UPDATE face_similarity_scores SET distance = 0.21 '
                     'WHERE query_face_detection_id = ? AND person_id = 1', (f,))
    cat.conn.execute('UPDATE face_similarity_scores SET distance = 0.40 '
                     'WHERE query_face_detection_id = ? AND person_id = 2', (other,))
    cat.conn.commit()
    stats = fat.build_ai_tags(cat.path)
    assert (stats['changed'], stats['removed'], stats['added']) == (1, 1, 0)
    assert cat.tags() == {f: 1}


def test_building_never_touches_human_tags_or_what_the_models_learn_from(cat):
    cat.face(person_id=1, source='Manual')
    for _ in range(5):
        cat.face({1: 0.20, 2: 0.40}, winner=1)

    def checksum(table):
        rows = cat.conn.execute(f'SELECT * FROM {table} ORDER BY 1').fetchall()
        return hashlib.sha256(repr(rows).encode()).hexdigest()
    before = {t: checksum(t) for t in ('face_detections', 'face_contents', 'face_similarity_scores')}
    fat.build_ai_tags(cat.path)
    assert len(cat.tags()) == 5
    assert {t: checksum(t) for t in before} == before

    # The learners read face_detections.person_id: the same with AI tags present.
    import ai_contextual_recognition_workflow as ctx
    rows = cat.conn.execute('SELECT person_id, file_id FROM face_detections '
                            'WHERE person_id IS NOT NULL').fetchall()
    assert rows == [(1, rows[0][1])]
    graph_with = ctx.build_cooccurrence_graph(cat.path)
    cat.conn.execute('DELETE FROM face_ai_tags')
    cat.conn.commit()
    assert ctx.build_cooccurrence_graph(cat.path) == graph_with


def test_no_workflow_writes_a_human_tag():
    """I7: only a person writes face_detections.person_id."""
    pattern = re.compile(r'UPDATE\s+face_detections\s+SET\s+[^;]*\bperson_id\s*=\s*\?', re.I)
    offenders = [os.path.basename(p) for p in glob.glob(os.path.join(HERE, 'workflows', '*.py'))
                 if pattern.search(open(p).read())]
    assert offenders == []


def test_short_transactions(cat, monkeypatch):
    monkeypatch.setattr(fat, 'AI_TAG_WRITE_BATCH', 4)
    for _ in range(30):
        cat.face({1: 0.20, 2: 0.40}, winner=1)
    commits = []
    real = sqlite3.connect

    def counting(*a, **k):
        conn = real(*a, **k)
        conn.set_trace_callback(lambda sql: commits.append(sql)
                                if sql.strip().upper().startswith('COMMIT') else None)
        return conn
    monkeypatch.setattr(fat.sqlite3, 'connect', counting)
    fat.build_ai_tags(cat.path)
    assert len(cat.tags()) == 30
    assert len(commits) >= 8


def test_a_face_named_between_reading_and_writing_is_skipped(cat, monkeypatch):
    f = cat.face({1: 0.20, 2: 0.40}, winner=1)
    real = fat.wanted_tags

    def then_a_person_names_it(conn, *a, **k):
        out = real(conn, *a, **k)
        side = sqlite3.connect(cat.path)
        side.execute("UPDATE face_detections SET person_id = 3, source = 'Manual' WHERE id = ?", (f,))
        side.commit()
        side.close()
        return out
    monkeypatch.setattr(fat, 'wanted_tags', then_a_person_names_it)
    stats = fat.build_ai_tags(cat.path)
    assert cat.tags() == {}
    assert stats['raced'] == 1


def test_confidence_falls_back_to_less_margin_and_is_capped(monkeypatch):
    monkeypatch.setattr(fat, 'AI_TAG_CONFIDENCE', {2: {(4, 1): 0.97, (4, 0): 0.9, (3, 6): 0.999}})
    assert fat.confidence(2, 0.22, 0.17) == 0.97     # margin bin 3 -> 2 -> 1
    assert fat.confidence(2, 0.17, 0.5) == 0.99      # capped
    assert fat.confidence(2, 0.12, 0.5) is None      # unmeasured
    assert fat.confidence(1, 0.22, 0.17) is None     # unmeasured model


def test_legacy_auto_confirmed_faces_return_to_automatic(tmp_path):
    c = Cat(tmp_path / 'legacy')
    f = c.face(person_id=1, source='Manual')
    c.conn.execute("UPDATE face_detections SET source = 'Auto-Confirmed' WHERE id = ?", (f,))
    c.conn.execute('CREATE TABLE auto_tag_audit (id INTEGER PRIMARY KEY)')
    c.conn.commit()
    changed = fat.ensure_ai_tags_schema(c.conn.cursor())
    c.conn.commit()
    assert c.conn.execute('SELECT person_id, source FROM face_detections WHERE id = ?',
                          (f,)).fetchone() == (None, 'Automatic')
    assert not c.conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'auto_tag_audit'").fetchone()
    assert any('Auto-Confirmed' in m for m in changed)


# ── 11-13: the API ────────────────────────────────────────────────────────────

@pytest.fixture
def api(client, catalog, monkeypatch):
    client.get('/api/catalogs/1/people')            # the first request builds the schema
    monkeypatch.setattr(fat, '_active_model_id', lambda _p: 2)
    monkeypatch.setattr(fat, 'AI_TAG_PAUSE', 0)
    c = Cat.__new__(Cat)
    c.path = os.path.join(catalog.target_directory, 'workflow_results.db')
    c.conn = sqlite3.connect(c.path)
    c.next = 100
    c.conn.executemany('INSERT OR IGNORE INTO people (id, name) VALUES (?, ?)',
                       [(1, 'Ana'), (2, 'Ben'), (3, 'Cy')])
    c.conn.commit()
    fired = []
    import app as app_mod
    monkeypatch.setattr(app_mod, '_fire_face_confirmed', lambda cat, n=1: fired.append(n))
    c.fired = fired
    yield c
    c.conn.execute('DELETE FROM face_ai_tags')
    c.conn.commit()
    c.conn.close()


def test_accept_makes_a_human_tag_through_the_tagging_path(client, api):
    api.mode('on')
    f = api.face({1: 0.20, 2: 0.40}, winner=1)
    fat.build_ai_tags(api.path)
    r = client.post(f'/api/catalogs/1/faces/{f}/ai-tag/accept', json={'person_id': 2})
    assert r.status_code == 409                       # not the name the page showed
    r = client.post(f'/api/catalogs/1/faces/{f}/ai-tag/accept', json={'person_id': 1})
    assert r.status_code == 200, r.get_json()
    row = api.conn.execute('SELECT person_id, source FROM face_detections WHERE id = ?', (f,)).fetchone()
    assert row == (1, 'Manual')
    assert api.tags() == {}
    assert api.conn.execute('SELECT COUNT(*) FROM face_similarity_scores '
                            'WHERE query_face_detection_id = ?', (f,)).fetchone()[0] == 0
    assert api.fired == [1]
    assert client.post(f'/api/catalogs/1/faces/{f}/ai-tag/accept',
                       json={'person_id': 1}).status_code == 409


def test_accept_bulk_skips_changed_faces_and_fires_once(client, api):
    api.mode('on')
    a = api.face({1: 0.20, 2: 0.40}, winner=1)
    b = api.face({1: 0.21, 2: 0.40}, winner=1)
    c = api.face({2: 0.20, 1: 0.40}, winner=2)
    fat.build_ai_tags(api.path)
    r = client.post('/api/catalogs/1/faces/ai-tag/accept-bulk',
                    json={'person_id': 1, 'face_ids': [a, b, c]}).get_json()
    assert sorted(r['accepted']) == sorted([a, b])
    assert [s['face_id'] for s in r['skipped']] == [c]
    assert api.fired == [2]


def test_reject_lasts_through_a_rebuild(client, api):
    api.mode('on')
    f = api.face({1: 0.20, 2: 0.40}, winner=1)
    fat.build_ai_tags(api.path)
    for _ in range(2):                                # idempotent
        assert client.post(f'/api/catalogs/1/faces/{f}/ai-tag/reject',
                           json={'person_id': 1}).status_code == 200
    assert api.tags() == {}
    api.conn.execute('INSERT INTO face_similarity_scores (query_face_detection_id, '
                     'reference_face_detection_id, person_id, distance, threshold, '
                     'contextual_distance, contextual_assigned) VALUES (?, 9001, 1, 0.2, 0.4, 0.1, 1)',
                     (f,))                            # the next Match Faces run writes it back
    api.conn.commit()
    fat.build_ai_tags(api.path)
    assert api.tags() == {}


def test_modes_decide_what_is_shown(client, api):
    f = api.face({1: 0.20, 2: 0.40}, winner=1)
    file_id = _file_of(api.conn, f)

    def shown():
        faces = client.get(f'/api/catalogs/1/images/{file_id}/faces').get_json()['faces']
        people = {p['name']: p['ai_face_count'] for p in client.get('/api/catalogs/1/people').get_json()}
        found = client.get('/api/catalogs/1/search?q=person:Ana').get_json()
        return faces[0]['ai_tag'], people['Ana'], [r['file_id'] for r in found['results']]

    api.mode('shadow')
    fat.build_ai_tags(api.path)
    assert api.tags() == {f: 1}                       # built...
    assert shown() == (None, 0, [])                   # ...but not shown
    listed = client.get('/api/catalogs/1/ai-tags?order=random').get_json()
    assert [t['face_id'] for t in listed['tags']] == [f]   # the sample sees it

    api.mode('on')
    tag, n, files = shown()
    assert (tag['person_name'], n, files) == ('Ana', 1, [file_id])
    human_only = client.get('/api/catalogs/1/search?q=person:Ana tags:human').get_json()
    assert human_only['results'] == []

    assert client.put('/api/catalogs/1', json={'ai_tags_mode': 'nope'}).status_code == 400
    api.mode('off')
    assert api.tags() == {}


def test_switching_on_queues_re_rank_once(api, catalog, monkeypatch):
    import app as app_mod
    fired = []
    monkeypatch.setattr(app_mod.workflow_triggers, 'fire',
                        lambda cat, name, **k: fired.append(name))
    monkeypatch.setattr(app_mod, '_emit_queue', lambda cat: None)
    api.mode('off')
    assert app_mod.apply_ai_tags_mode(catalog, 'shadow') == 'off'
    assert app_mod.apply_ai_tags_mode(catalog, 'on') == 'shadow'     # already building
    assert fired == ['ai_tags_enabled']
    assert fat.mode_for(catalog.target_directory) == 'on'


def test_review_tally(client, api):
    api.mode('shadow')
    faces = [api.face({1: 0.20, 2: 0.40}, winner=1) for _ in range(3)]
    fat.build_ai_tags(api.path)
    client.post(f'/api/catalogs/1/faces/{faces[0]}/ai-tag/accept', json={'person_id': 1, 'review': True})
    client.post(f'/api/catalogs/1/faces/{faces[1]}/ai-tag/reject', json={'person_id': 1, 'review': True})
    client.post(f'/api/catalogs/1/faces/{faces[2]}/ai-tag/unsure')
    stats = client.get('/api/catalogs/1/ai-tags/review-stats').get_json()
    assert (stats['checked'], stats['yes'], stats['no'], stats['unsure']) == (3, 1, 1, 1)
    assert stats['precision'] == 0.5
    left = client.get('/api/catalogs/1/ai-tags?order=random&unreviewed=1').get_json()
    assert left['tags'] == []


# ── Search (spec 7) and Identify people (spec 8.1) ────────────────────────────

def test_search_people_by_both_or_by_human_tags_only(client, api):
    api.mode('on')
    photo = api.photo()
    api.face(file_id=photo, person_id=1, source='Manual')       # Ana, by a person
    ben = api.face({2: 0.20, 3: 0.40}, winner=2, file_id=photo)  # Ben, by the AI
    only_ai = api.face({2: 0.21, 3: 0.40}, winner=2)             # Ben alone, by the AI
    fat.build_ai_tags(api.path)
    assert api.tags() == {ben: 2, only_ai: 2}

    def found(q):
        r = client.get('/api/catalogs/1/search', query_string={'q': q}).get_json()
        return sorted(x['file_id'] for x in r['results']), r

    both, r = found('person:Ana person:Ben')                  # "all of them": human + AI
    assert both == [photo]
    row = r['results'][0]
    assert (row['people'], row['ai_people']) == (['Ana'], ['Ben'])
    assert found('person:Ben')[0] == sorted([photo, _file_of(api.conn, only_ai)])
    assert found('Ben')[0] == sorted([photo, _file_of(api.conn, only_ai)])   # a word naming him
    assert found('person:Ben tags:human')[0] == []
    r = client.get('/api/catalogs/1/search',
                   query_string={'person': '2', 'tags': 'human'}).get_json()
    assert r['results'] == [] and r['ai_tags'] is False
    # An AI tag does not name a face: it is still "unnamed".
    unnamed = client.get('/api/catalogs/1/search', query_string={'unnamed_faces': '1'}).get_json()
    assert _file_of(api.conn, only_ai) in [x['file_id'] for x in unnamed['results']]


def test_an_ai_tagged_face_still_waits_in_identify_people(api):
    import face_best_match as fbm
    api.mode('on')
    f = api.face({1: 0.20, 2: 0.40}, winner=1)
    fat.build_ai_tags(api.path)
    assert api.tags() == {f: 1}
    conn = sqlite3.connect(api.path)
    fbm.ensure_best_match_schema(conn.cursor())
    fbm.drain(conn)
    waiting = {r[0] for r in conn.execute('SELECT face_id FROM face_best_match')}
    conn.close()
    assert f in waiting
