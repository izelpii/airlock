#!/usr/bin/env python3
"""
Match Faces by Appearance's last step keeps the closest score per person per
face - in short transactions, not one.

    python -m pytest test_face_score_dedup.py

It was one DELETE over the whole table. On a catalog of 486,000 faces that held
the write lock for many minutes, and a wormhole receive froze behind it.
"""

import os
import random
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'workflows'))

import ai_face_recognition_workflow as fr  # noqa: E402


@pytest.fixture
def scores(tmp_path):
    path = str(tmp_path / 'w.db')
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE face_similarity_scores (id INTEGER PRIMARY KEY, '
                 'query_face_detection_id INTEGER, person_id INTEGER, distance REAL)')
    rnd = random.Random(7)
    rows = []
    for face in range(1, 300, 3):                 # gaps between face ids
        for _ in range(rnd.randint(1, 6)):
            rows.append((face, rnd.randint(1, 4), round(rnd.random(), 3)))
    conn.executemany('INSERT INTO face_similarity_scores (query_face_detection_id, '
                     'person_id, distance) VALUES (?, ?, ?)', rows)
    conn.commit()
    conn.close()
    return path


def _expected(path):
    conn = sqlite3.connect(path)
    keep = set()
    best = {}
    for rid, face, person, dist in conn.execute(
            'SELECT id, query_face_detection_id, person_id, distance '
            'FROM face_similarity_scores'):
        k = (face, person)
        if k not in best or (dist, rid) < best[k]:
            best[k] = (dist, rid)
    keep = {rid for _, rid in best.values()}
    total = conn.execute('SELECT COUNT(*) FROM face_similarity_scores').fetchone()[0]
    conn.close()
    return keep, total - len(keep)


def test_ranges_keep_exactly_the_closest_score(scores, monkeypatch):
    monkeypatch.setattr(fr, 'DEDUP_RANGE', 4)
    monkeypatch.setattr(fr, 'DEDUP_RANGE_MIN', 2)
    monkeypatch.setattr(fr, 'DEDUP_RANGE_MAX', 8)
    monkeypatch.setattr(fr, 'DEDUP_PAUSE', 0)
    commits = []
    real = sqlite3.connect

    def counting(*a, **k):
        conn = real(*a, **k)
        conn.set_trace_callback(lambda sql: commits.append(sql)
                                if sql.strip().upper().startswith('COMMIT') else None)
        return conn
    monkeypatch.setattr(fr.sqlite3, 'connect', counting)

    keep, gone = _expected(scores)
    assert fr.deduplicate_scores_by_person(scores) == gone
    conn = real(scores)
    left = {r[0] for r in conn.execute('SELECT id FROM face_similarity_scores')}
    conn.close()
    assert left == keep
    # Many short transactions, not one.
    assert len(commits) > 30


def test_an_empty_table_is_nothing_to_do(tmp_path):
    path = str(tmp_path / 'e.db')
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE face_similarity_scores (id INTEGER PRIMARY KEY, '
                 'query_face_detection_id INTEGER, person_id INTEGER, distance REAL)')
    conn.commit()
    conn.close()
    assert fr.deduplicate_scores_by_person(path) == 0
