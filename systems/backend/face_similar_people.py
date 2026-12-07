"""
Similar people: a second look at faces that could belong to two people.

documentation/specs/similar-people-spec.md.

Two kinds of face land here, both inside the zone where the AI refuses to
choose (face_ai_tags.AI_TAG_GATES: distance <= max_distance, margin below
min_margin):

  tagged   a face a person tagged as A whose closest reference of someone
           else, B, is about as close as A's own references - or closer.
           A possible mis-tag; the model learns from it.
  unnamed  an unnamed face whose C3 winner A and runner-up B are about as
           close as each other. The AI will not tag it; a person decides.

`similar_people_items` is the derived list, rebuilt by Re-rank's Phase 5 as a
diff. `face_identity_checks` holds people's answers and is never rebuilt. A
check lasts only while the face is as the answer left it (trigger S2), so a
face whose tag changes is asked about again.

Nothing in this module writes face_detections. Answers that change a tag go
through app._assign_face_to_person, like every other tag (spec 4.3).
"""

import json
import sqlite3
import time

import face_ai_tags

WRITE_BATCH = 2000
PAUSE = 0.05
READ_CHUNK = 900
BLOCK = 512                    # rows of the tagged-face distance matrix per step
VERDICTS = ('person', 'neither', 'unsure')


# ── Schema ───────────────────────────────────────────────────────────────────

_NEEDS = {'face_detections': {'id', 'person_id'},
          'people': {'id'}}


def ensure_similar_people_schema(cur):
    """Create the tables, index and triggers S1-S3. Returns a list of changes."""
    changed = []
    for name, ddl in (
        ('similar_people_items', '''
            CREATE TABLE similar_people_items (
                face_id       INTEGER PRIMARY KEY,
                file_id       INTEGER NOT NULL,
                kind          TEXT    NOT NULL CHECK (kind IN ('tagged', 'unnamed')),
                person_a      INTEGER NOT NULL,
                person_b      INTEGER NOT NULL,
                pair_lo       INTEGER NOT NULL,
                pair_hi       INTEGER NOT NULL,
                distance_a    REAL,
                distance_b    REAL    NOT NULL,
                model_id      INTEGER NOT NULL,
                execution_id  INTEGER,
                created_at    TEXT    NOT NULL DEFAULT (datetime('now')),
                CHECK (pair_lo < pair_hi)
            )'''),
        ('face_identity_checks', '''
            CREATE TABLE face_identity_checks (
                face_id           INTEGER NOT NULL,
                pair_lo           INTEGER NOT NULL,
                pair_hi           INTEGER NOT NULL,
                verdict           TEXT    NOT NULL
                                  CHECK (verdict IN ('person', 'neither', 'unsure')),
                chosen_person_id  INTEGER,
                face_was          INTEGER,
                checked_by        INTEGER,
                checked_at        TEXT    NOT NULL DEFAULT (datetime('now')),
                PRIMARY KEY (face_id, pair_lo, pair_hi),
                CHECK ((verdict = 'person') = (chosen_person_id IS NOT NULL))
            ) WITHOUT ROWID'''),
    ):
        if not face_ai_tags._table_exists(cur, name):
            cur.execute(ddl)
            changed.append(f'{name} created')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_spi_pair '
                'ON similar_people_items (pair_lo, pair_hi, kind)')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_fic_pair '
                'ON face_identity_checks (pair_lo, pair_hi)')

    triggers = {
        'face_detections': [
            # S1 + S2: a person changed the face's tag.
            ('trg_sp_fd_person', 'AFTER UPDATE OF person_id',
             'WHEN OLD.person_id IS NOT NEW.person_id',
             'DELETE FROM similar_people_items WHERE face_id = NEW.id; '
             'DELETE FROM face_identity_checks WHERE face_id = NEW.id '
             "AND NOT (verdict = 'person' AND chosen_person_id IS NEW.person_id);"),
            # S3
            ('trg_sp_fd_del', 'AFTER DELETE', '',
             'DELETE FROM similar_people_items WHERE face_id = OLD.id; '
             'DELETE FROM face_identity_checks WHERE face_id = OLD.id;'),
        ],
        'people': [
            ('trg_sp_people_del', 'AFTER DELETE', '',
             'DELETE FROM similar_people_items WHERE person_a = OLD.id OR person_b = OLD.id; '
             'DELETE FROM face_identity_checks WHERE pair_lo = OLD.id OR pair_hi = OLD.id '
             'OR chosen_person_id = OLD.id;'),
        ],
    }
    for table, defs in triggers.items():
        if not face_ai_tags._table_exists(cur, table) \
                or not _NEEDS[table] <= face_ai_tags._columns(cur, table):
            continue
        for name, event, when, body in defs:
            if cur.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name=?",
                           (name,)).fetchone():
                continue
            cur.execute(f'CREATE TRIGGER {name} {event} ON {table} {when} BEGIN {body} END')
            changed.append(f'trigger {name} created')
    return changed


# ── The zone ─────────────────────────────────────────────────────────────────

def gates_for(model_id):
    """(max_distance, margin) of the active model, or None when uncalibrated."""
    g = face_ai_tags.AI_TAG_GATES.get(model_id)
    return (g['max_distance'], g['min_margin']) if g else None


def pair_of(a, b):
    a, b = int(a), int(b)
    return (a, b) if a < b else (b, a)


def _people_kinds(conn):
    return {r[0]: (r[1] or 'person') for r in conn.execute('SELECT id, kind FROM people')}


# ── Tagged faces: embeddings (shared with documentation/tests) ────────────────

def load_tagged_embeddings(conn, model_id):
    """
    Human-tagged faces with an embedding under model_id, sorted by person:
    (ids, people, files, events, X) - numpy arrays, X unit-length rows.
    A face with no event counts its photo as its event. None when there are none.
    """
    import numpy as np
    rows = conn.execute('''
        SELECT fd.id, fd.person_id, fd.file_id, fc.embedding, ef.event_id
          FROM face_detections fd
          JOIN face_contents fc ON fc.face_detection_id = fd.id
          LEFT JOIN event_files ef ON ef.file_id = fd.file_id
         WHERE fd.source = 'Manual' AND fd.person_id IS NOT NULL
           AND fc.embedding IS NOT NULL AND COALESCE(fc.embedding_model_id, 1) = ?
         ORDER BY fd.person_id, fd.id''', (model_id,)).fetchall() \
        if _has_event_files(conn) else conn.execute('''
        SELECT fd.id, fd.person_id, fd.file_id, fc.embedding, NULL
          FROM face_detections fd
          JOIN face_contents fc ON fc.face_detection_id = fd.id
         WHERE fd.source = 'Manual' AND fd.person_id IS NOT NULL
           AND fc.embedding IS NOT NULL AND COALESCE(fc.embedding_model_id, 1) = ?
         ORDER BY fd.person_id, fd.id''', (model_id,)).fetchall()
    seen, ids, people, files, events, vecs = set(), [], [], [], [], []
    for fid, pid, fileid, emb, ev in rows:
        if fid in seen:
            continue
        try:
            v = json.loads(emb)
        except (TypeError, ValueError):
            continue
        if not v:
            continue
        seen.add(fid)
        ids.append(fid)
        people.append(pid)
        files.append(fileid)
        events.append(ev if ev is not None else -fileid)
        vecs.append(v)
    if not ids:
        return None
    X = np.asarray(vecs, dtype=np.float32)
    X /= np.maximum(np.linalg.norm(X, axis=1, keepdims=True), 1e-12)
    return (np.asarray(ids), np.asarray(people), np.asarray(files),
            np.asarray(events), X)


def _has_event_files(conn):
    return face_ai_tags._table_exists(conn.cursor(), 'event_files')


def per_person_minima(X, P, F, E=None, exclude_event=False, block=BLOCK):
    """
    (people, D): D is faces x people, each face's distance to each person's
    closest reference, excluding the face's own photo (and own event when
    asked). Rows of X must be sorted by person, so a person is one column range.
    """
    import numpy as np
    upeople, starts = np.unique(P, return_index=True)
    out = np.empty((len(P), len(upeople)), dtype=np.float32)
    for a in range(0, len(P), block):
        b = min(a + block, len(P))
        d = 1.0 - X[a:b] @ X.T
        bad = F[None, :] == F[a:b, None]
        if exclude_event and E is not None:
            bad |= E[None, :] == E[a:b, None]
        d[bad] = np.inf
        out[a:b] = np.minimum.reduceat(d, starts, axis=1)
    return upeople, out


# ── Deciding the list (spec 5.2) ─────────────────────────────────────────────

def wanted_tagged(conn, model_id, max_d, margin, kinds):
    """{face_id: row} for human-tagged faces that look as much like someone else."""
    import numpy as np
    loaded = load_tagged_embeddings(conn, model_id)
    if loaded is None:
        return {}
    ids, P, F, _E, X = loaded
    upeople, D = per_person_minima(X, P, F)
    col = {int(p): i for i, p in enumerate(upeople)}
    pets = [i for p, i in col.items() if kinds.get(p, 'person') != 'person' or p not in kinds]
    if pets:
        D[:, pets] = np.inf
    rows = np.arange(len(P))
    own = np.array([col[int(p)] for p in P])
    d_own = D[rows, own].copy()
    D[rows, own] = np.inf
    other = D.argmin(axis=1)
    d_other = D[rows, other]
    out = {}
    for i in np.nonzero(d_other <= max_d + 1e-9)[0]:
        a = int(P[i])
        if kinds.get(a, 'person') != 'person' or a not in kinds:
            continue
        own_d = float(d_own[i])
        if np.isfinite(own_d) and float(d_other[i]) - own_d >= margin - 1e-9:
            continue
        b = int(upeople[other[i]])
        lo, hi = pair_of(a, b)
        out[int(ids[i])] = {
            'face_id': int(ids[i]), 'file_id': int(F[i]), 'kind': 'tagged',
            'person_a': a, 'person_b': b, 'pair_lo': lo, 'pair_hi': hi,
            'distance_a': round(own_d, 4) if np.isfinite(own_d) else None,
            'distance_b': round(float(d_other[i]), 4),
        }
    return out


def wanted_unnamed(conn, max_d, margin, kinds):
    """{face_id: row} for unnamed faces about as close to two people."""
    winners = {}
    for face_id, file_id, person_id in conn.execute(
            "SELECT s.query_face_detection_id, fd.file_id, s.person_id "
            "  FROM face_similarity_scores s "
            "  JOIN face_detections fd ON fd.id = s.query_face_detection_id "
            " WHERE s.contextual_assigned = 1 AND s.distance IS NOT NULL "
            "   AND s.distance <= ? AND fd.person_id IS NULL "
            "   AND fd.source = 'Automatic'", (max_d + 1e-9,)):
        winners[face_id] = (file_id, person_id)
    if not winners:
        return {}
    rejected = {}
    for f, p in conn.execute('SELECT face_id, person_id FROM face_ai_rejections'):
        rejected.setdefault(f, set()).add(p)
    out = {}
    ids = list(winners)
    for i in range(0, len(ids), READ_CHUNK):
        chunk = ids[i:i + READ_CHUNK]
        best = {}
        for q, p, d in conn.execute(
                f'SELECT query_face_detection_id, person_id, distance '
                f'  FROM face_similarity_scores WHERE distance IS NOT NULL '
                f'   AND query_face_detection_id IN ({",".join("?" * len(chunk))})', chunk):
            per = best.setdefault(q, {})
            if d < per.get(p, 9.0):
                per[p] = d
        for face_id in chunk:
            file_id, a = winners[face_id]
            no = rejected.get(face_id, set())
            if a in no or kinds.get(a) != 'person':
                continue
            per = {p: d for p, d in best.get(face_id, {}).items()
                   if p not in no and kinds.get(p) == 'person'}
            if a not in per:
                continue
            d_a = per.pop(a)
            if d_a > max_d + 1e-9 or not per:
                continue
            b, d_b = min(per.items(), key=lambda kv: (kv[1], kv[0]))
            if d_b - d_a >= margin - 1e-9:
                continue
            lo, hi = pair_of(a, b)
            out[face_id] = {
                'face_id': face_id, 'file_id': file_id, 'kind': 'unnamed',
                'person_a': a, 'person_b': b, 'pair_lo': lo, 'pair_hi': hi,
                'distance_a': round(d_a, 4), 'distance_b': round(d_b, 4),
            }
    return out


def wanted_items(conn, model_id):
    """Everything the list should hold, or None when the model is uncalibrated."""
    gates = gates_for(model_id)
    if gates is None:
        return None
    max_d, margin = gates
    kinds = _people_kinds(conn)
    out = wanted_unnamed(conn, max_d, margin, kinds)
    out.update(wanted_tagged(conn, model_id, max_d, margin, kinds))
    return out


# ── Building (spec 5.3) ──────────────────────────────────────────────────────

_COLS = ('face_id', 'file_id', 'kind', 'person_a', 'person_b', 'pair_lo', 'pair_hi',
         'distance_a', 'distance_b', 'model_id', 'execution_id')
_UPSERT = (f'INSERT INTO similar_people_items ({", ".join(_COLS)}) '
           f'VALUES ({", ".join("?" * len(_COLS))}) '
           'ON CONFLICT(face_id) DO UPDATE SET '
           + ', '.join(f'{c} = excluded.{c}' for c in _COLS[1:])
           + ", created_at = datetime('now')")
_SAME = ('kind', 'person_a', 'person_b', 'distance_a', 'distance_b', 'model_id')


def build_items(catalog_db_path, execution_id=None, should_stop=None, log=print):
    """
    Rebuild similar_people_items (spec 5). Reads first, then writes only the
    difference in short transactions. Never touches face_detections.
    """
    should_stop = should_stop or (lambda: False)
    conn = sqlite3.connect(catalog_db_path, timeout=30)
    conn.isolation_level = None
    try:
        conn.execute('PRAGMA busy_timeout=30000')
        ensure_similar_people_schema(conn.cursor())
        model_id = face_ai_tags._active_model_id(catalog_db_path)
        wanted = wanted_items(conn, model_id)
        stored = {r[0]: dict(zip(_SAME, r[1:])) for r in conn.execute(
            f'SELECT face_id, {", ".join(_SAME)} FROM similar_people_items')}
        if wanted is None:
            stats = _write(conn, [], list(stored), should_stop)
            msg = (f'no calibrated gates for embedding model {model_id}: '
                   f'no similar people; {stats["deleted"]} removed')
            log(f'  {msg}')
            return {'calibrated': False, 'tagged': 0, 'unnamed': 0, 'pairs': 0,
                    'added': 0, 'removed': stats['deleted'], 'summary': msg}
        for row in wanted.values():
            row.update(model_id=model_id, execution_id=execution_id)
        upserts = [wanted[f] for f in wanted
                   if f not in stored or any(stored[f][c] != wanted[f][c] for c in _SAME)]
        deletes = [f for f in stored if f not in wanted]
        added = sum(1 for r in upserts if r['face_id'] not in stored)
        stats = _write(conn, upserts, deletes, should_stop)
        tagged = sum(1 for r in wanted.values() if r['kind'] == 'tagged')
        pairs = len({(r['pair_lo'], r['pair_hi']) for r in wanted.values()})
        summary = (f'{len(wanted):,} face(s) to look at twice in {pairs:,} pair(s): '
                   f'{tagged:,} tagged, {len(wanted) - tagged:,} unnamed '
                   f'({added - stats["raced"]:,} added, {stats["deleted"]:,} removed)'
                   + (' - stopped, the next run finishes' if stats['stopped'] else ''))
        log(f'  {summary}')
        return {'calibrated': True, 'tagged': tagged, 'unnamed': len(wanted) - tagged,
                'pairs': pairs, 'added': added - stats['raced'],
                'removed': stats['deleted'], 'raced': stats['raced'],
                'stopped': stats['stopped'], 'summary': summary}
    finally:
        conn.close()


def _write(conn, upserts, deletes, should_stop):
    stats = {'deleted': 0, 'raced': 0, 'stopped': False}
    work = [('d', f) for f in deletes] + [('u', r) for r in upserts]
    for i in range(0, len(work), WRITE_BATCH):
        if should_stop():
            stats['stopped'] = True
            break
        conn.execute('BEGIN IMMEDIATE')
        try:
            for kind, item in work[i:i + WRITE_BATCH]:
                if kind == 'd':
                    stats['deleted'] += conn.execute(
                        'DELETE FROM similar_people_items WHERE face_id = ?', (item,)).rowcount
                    continue
                try:
                    conn.execute(_UPSERT, tuple(item[c] for c in _COLS))
                except sqlite3.IntegrityError:
                    stats['raced'] += 1
            conn.execute('COMMIT')
        except Exception:
            conn.execute('ROLLBACK')
            raise
        if PAUSE and i + WRITE_BATCH < len(work):
            time.sleep(PAUSE)
    return stats


def built_at(conn):
    """When the list was last written, or None if never."""
    try:
        row = conn.execute('SELECT MAX(created_at) FROM similar_people_items').fetchone()
        return row[0] if row else None
    except sqlite3.Error:
        return None


# ── Answers ──────────────────────────────────────────────────────────────────

def record_check(conn, face_id, a, b, verdict, chosen=None, face_was=None, user_id=None):
    """Write one answer (no commit). The caller has already changed the tag."""
    lo, hi = pair_of(a, b)
    conn.execute(
        'INSERT INTO face_identity_checks (face_id, pair_lo, pair_hi, verdict, '
        'chosen_person_id, face_was, checked_by) VALUES (?, ?, ?, ?, ?, ?, ?) '
        'ON CONFLICT(face_id, pair_lo, pair_hi) DO UPDATE SET verdict = excluded.verdict, '
        'chosen_person_id = excluded.chosen_person_id, face_was = excluded.face_was, '
        "checked_by = excluded.checked_by, checked_at = datetime('now')",
        (face_id, lo, hi, verdict, chosen if verdict == 'person' else None,
         face_was, user_id))


def reject_both(conn, face_id, a, b):
    """'Neither': a lasting no for both people, as the AI tag reject does (no commit)."""
    for p in (a, b):
        conn.execute('INSERT OR IGNORE INTO face_ai_rejections (face_id, person_id) '
                     'VALUES (?, ?)', (face_id, p))
        conn.execute('DELETE FROM face_ai_tags WHERE face_id = ? AND person_id = ?',
                     (face_id, p))
        conn.execute('DELETE FROM face_similarity_scores '
                     'WHERE query_face_detection_id = ? AND person_id = ?', (face_id, p))


# ── Identify people: the check at tagging time (spec 8) ──────────────────────

def lookalikes(conn, faces, model_id):
    """
    faces {face_id: selected person_id} -> {face_id: {person_id, name, distance}}
    for faces whose selected person is inside the zone and another person is
    within the margin. Read-only; empty for an uncalibrated model.
    """
    gates = gates_for(model_id)
    if gates is None or not faces:
        return {}
    max_d, margin = gates
    kinds = _people_kinds(conn)
    names = dict(conn.execute('SELECT id, name FROM people'))
    out = {}
    ids = list(faces)
    for i in range(0, len(ids), READ_CHUNK):
        chunk = ids[i:i + READ_CHUNK]
        best = {}
        for q, p, d in conn.execute(
                f'SELECT query_face_detection_id, person_id, distance '
                f'  FROM face_similarity_scores WHERE distance IS NOT NULL '
                f'   AND query_face_detection_id IN ({",".join("?" * len(chunk))})', chunk):
            per = best.setdefault(q, {})
            if d < per.get(p, 9.0):
                per[p] = d
        for face_id in chunk:
            sel = faces[face_id]
            per = best.get(face_id, {})
            if sel not in per or per[sel] > max_d + 1e-9:
                continue
            others = [(d, p) for p, d in per.items()
                      if p != sel and kinds.get(p) == 'person']
            if not others:
                continue
            d_b, b = min(others)
            if d_b - per[sel] < margin - 1e-9:
                out[face_id] = {'person_id': b, 'name': names.get(b),
                                'distance': round(d_b, 4)}
    return out
