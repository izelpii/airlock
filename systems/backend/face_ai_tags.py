"""
AI face tags: the model's best guess, kept apart from the tags people give.

documentation/specs/ai-face-tags-spec.md.

A HUMAN tag is face_detections.person_id. It is ground truth, written only by a
person (the tagging endpoints), and it is what the recognition workflows learn
from. An AI tag is a row in `face_ai_tags`: a good guess, written only by
build_ai_tags() at the end of Re-rank Matches by Context, never learned from,
and rebuilt by every run. The two never share a column, so nothing that reads
person_id - search, people pages, counts, transfers, the face models - can mix
them up by forgetting a filter. Where an AI tag should also be shown, the
reader asks for it explicitly.

Invariants (spec 4.3), enforced by triggers rather than by convention:

  I1  an AI tag exists only on an Automatic face with no human tag
  I2  a human tag removes the face's AI tag
  I3  ... and that person's AI tags on the other faces of the same photo
  I4  a rejected (face, person) pair never becomes an AI tag
  I5  deleting a face or a person removes its AI tags, rejections and reviews
      (the application never enables PRAGMA foreign_keys - models.py:751)
  I6  an AI tag names a person, never a pet

The only path from an AI tag to a human tag is a person pressing Yes, which goes
through app._assign_face_to_person exactly like tagging by hand.

This module imports nothing from the application: face_recognition_schema calls
ensure_ai_tags_schema(), and the Re-rank subprocess calls build_ai_tags().
"""

import os
import sqlite3
import time

# ── The switch (spec 4.4) ─────────────────────────────────────────────────────

MODES = ('off', 'shadow', 'on')
MODE_PROPERTY = 'ai_tags_mode'
REVIEW_SEED_PROPERTY = 'ai_tags_review_seed'

# ── Gates (spec 5.2) ──────────────────────────────────────────────────────────
# Bump when a gate's meaning changes: every row of another version is replaced
# on the next build (spec 5.6).
AI_TAG_GATES_VERSION = '1'

# Per embedding model, from documentation/tests/eval_ai_tags.py. A model with no
# entry gets NO AI tags: an uncalibrated model is refused, not guessed at (G8).
AI_TAG_GATES = {
    2: {                        # SFace (128-d), measured on family 2026-12-05
        'max_distance': 0.30,   # G1
        'min_margin': 0.10,     # G2
        'min_context_p': 0.50,  # G4 (= ASSIGNMENT_MIN_P, the C3 winner bar)
    },
}
AI_TAG_MIN_FACE_PX = 48         # G7: the box's shorter side, detection-image pixels
AI_TAG_MIN_DETECTION = 0.90     # G7: face_detections.confidence (= MIN_CONFIDENCE)

# Writing: no transaction may hold the catalog's write lock for long (spec 5.5).
AI_TAG_WRITE_BATCH = 2000
AI_TAG_PAUSE = 0.05
READ_CHUNK = 900                # ids per IN (...) - under SQLite's 999 variables

# Confidence shown to people (spec 5.3): per (distance bin, margin bin), the
# Wilson 95% lower bound of the leave-one-out precision. Bins are 0.05 wide; the
# last margin bin is ">= 0.30". Written by eval_ai_tags.py --write-gates.
CONFIDENCE_BIN = 0.05
CONFIDENCE_MARGIN_BINS = 6
CONFIDENCE_CAP = 0.99
AI_TAG_CONFIDENCE = {}


# ── Schema ───────────────────────────────────────────────────────────────────

def _table_exists(cur, name):
    return cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                       (name,)).fetchone() is not None


def _columns(cur, table):
    return {r[1] for r in cur.execute(f'PRAGMA table_info({table})')}


# The columns each trigger's table must have. A catalog (or a test) whose table
# is older or narrower gets the trigger on a later open, once it has them.
_NEEDS = {'face_detections': {'id', 'file_id', 'person_id', 'source'},
          'people': {'id'},
          'face_ai_tags': {'face_id'}}


def ensure_ai_tags_schema(cur):
    """Create the tables and triggers; retire the old auto-confirm. Returns changes."""
    changed = []
    for name, ddl in (
        ('face_ai_tags', '''
            CREATE TABLE face_ai_tags (
                face_id        INTEGER PRIMARY KEY,
                file_id        INTEGER NOT NULL,
                person_id      INTEGER NOT NULL,
                distance       REAL    NOT NULL,
                margin         REAL    NOT NULL,
                runner_up_id   INTEGER,
                context_p      REAL,
                confidence     REAL,
                model_id       INTEGER NOT NULL,
                gates_version  TEXT    NOT NULL,
                execution_id   INTEGER,
                created_at     TEXT    NOT NULL DEFAULT (datetime('now'))
            )'''),
        ('face_ai_rejections', '''
            CREATE TABLE face_ai_rejections (
                face_id     INTEGER NOT NULL,
                person_id   INTEGER NOT NULL,
                created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
                PRIMARY KEY (face_id, person_id)
            ) WITHOUT ROWID'''),
        # The shadow-mode sample's tally (spec 8.3). Holds no identity and is
        # read by nothing but the tally.
        ('face_ai_reviews', '''
            CREATE TABLE face_ai_reviews (
                face_id     INTEGER PRIMARY KEY,
                person_id   INTEGER NOT NULL,
                verdict     TEXT    NOT NULL CHECK (verdict IN ('yes', 'no', 'unsure')),
                created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
            )'''),
    ):
        if not _table_exists(cur, name):
            cur.execute(ddl)
            changed.append(f'{name} created')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_fat_person_file ON face_ai_tags (person_id, file_id)')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_fat_file ON face_ai_tags (file_id)')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_fat_person_conf '
                'ON face_ai_tags (person_id, confidence DESC)')

    named = ("(SELECT person_id IS NOT NULL OR source IS NOT 'Automatic' "
             "FROM face_detections WHERE id = NEW.face_id)")
    guard = (f"SELECT RAISE(ABORT, 'ai tag on a named or missing face') "
             f"WHERE COALESCE({named}, 1); "
             "SELECT RAISE(ABORT, 'ai tag on a rejected pair') WHERE EXISTS "
             "(SELECT 1 FROM face_ai_rejections r WHERE r.face_id = NEW.face_id "
             "AND r.person_id = NEW.person_id); "
             "SELECT RAISE(ABORT, 'ai tag names a pet or nobody') WHERE NOT EXISTS "
             "(SELECT 1 FROM people p WHERE p.id = NEW.person_id "
             "AND COALESCE(p.kind, 'person') = 'person');")
    forget_face = ('DELETE FROM face_ai_tags WHERE face_id = OLD.id; '
                   'DELETE FROM face_ai_rejections WHERE face_id = OLD.id; '
                   'DELETE FROM face_ai_reviews WHERE face_id = OLD.id;')
    triggers = {
        'face_ai_tags': [
            # I1, I4, I6
            ('trg_fat_guard_ins', 'BEFORE INSERT', '', guard),
            ('trg_fat_guard_upd', 'BEFORE UPDATE OF face_id, person_id', '', guard),
        ],
        'face_detections': [
            # I2 + I3: a human tag wins on the face and in the photo.
            ('trg_fat_fd_named', 'AFTER UPDATE OF person_id, source',
             "WHEN NEW.person_id IS NOT NULL OR NEW.source IS NOT 'Automatic'",
             'DELETE FROM face_ai_tags WHERE face_id = NEW.id; '
             'DELETE FROM face_ai_tags WHERE file_id = NEW.file_id '
             'AND person_id = NEW.person_id;'),
            # I5
            ('trg_fat_fd_del', 'AFTER DELETE', '', forget_face),
        ],
        'people': [
            # I5
            ('trg_fat_people_del', 'AFTER DELETE', '',
             'DELETE FROM face_ai_tags WHERE person_id = OLD.id; '
             'DELETE FROM face_ai_rejections WHERE person_id = OLD.id; '
             'DELETE FROM face_ai_reviews WHERE person_id = OLD.id;'),
        ],
    }
    for table, defs in triggers.items():
        if not _table_exists(cur, table) or not _NEEDS[table] <= _columns(cur, table):
            continue        # a catalog not built yet gets it on the next open
        for name, event, when, body in defs:
            if cur.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name=?",
                           (name,)).fetchone():
                continue
            cur.execute(f'CREATE TRIGGER {name} {event} ON {table} {when} BEGIN {body} END')
            changed.append(f'trigger {name} created')

    changed += _retire_auto_confirm(cur)
    return changed


def _retire_auto_confirm(cur):
    """
    The old auto-confirm (spec 10.3) wrote 'Auto-Confirmed' into face_detections
    - the mixing this layer exists to prevent. No catalog ever used it; this
    makes sure. Such a face goes back to Automatic and unnamed, and the next
    build re-derives it as an AI tag if it still clears the gates.
    """
    changed = []
    if _table_exists(cur, 'face_detections') \
            and {'person_id', 'source'} <= _columns(cur, 'face_detections'):
        cur.execute("UPDATE face_detections SET person_id = NULL, source = 'Automatic' "
                    "WHERE source = 'Auto-Confirmed'")
        if cur.rowcount:
            changed.append(f'{cur.rowcount} Auto-Confirmed face(s) returned to Automatic')
    if _table_exists(cur, 'auto_tag_audit') \
            and cur.execute('SELECT 1 FROM auto_tag_audit LIMIT 1').fetchone() is None:
        cur.execute('DROP TABLE auto_tag_audit')
        changed.append('auto_tag_audit dropped (empty)')
    return changed


# ── The switch ───────────────────────────────────────────────────────────────

def _property(conn, key):
    try:
        row = conn.execute('SELECT value FROM catalog_properties WHERE key = ?',
                           (key,)).fetchone()
        return row[0] if row else None
    except sqlite3.Error:
        return None


def mode_of(conn):
    value = _property(conn, MODE_PROPERTY)
    return value if value in MODES else 'off'


def mode_for(target_directory):
    """'off' | 'shadow' | 'on'. Absent, unreadable or unknown means off."""
    if not target_directory:
        return 'off'
    path = os.path.join(target_directory, 'workflow_results.db')
    if not os.path.exists(path):
        return 'off'
    try:
        conn = sqlite3.connect(path, timeout=10)
        try:
            return mode_of(conn)
        finally:
            conn.close()
    except sqlite3.Error:
        return 'off'


def visible(target_directory):
    """Whether AI tags are shown on photos, in search and in counts."""
    return mode_for(target_directory) == 'on'


def set_mode(db_path, mode):
    """
    Write the switch. Off empties face_ai_tags (rejections are kept: a person's
    "no" outlives the switch). Returns the previous mode.
    """
    if mode not in MODES:
        raise ValueError(f'ai_tags_mode must be one of {", ".join(MODES)}')
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        before = mode_of(conn)
        conn.execute('CREATE TABLE IF NOT EXISTS catalog_properties '
                     '(key TEXT PRIMARY KEY, value TEXT)')
        conn.execute('INSERT INTO catalog_properties (key, value) VALUES (?, ?) '
                     'ON CONFLICT(key) DO UPDATE SET value = excluded.value',
                     (MODE_PROPERTY, mode))
        if mode == 'off' and _table_exists(conn.cursor(), 'face_ai_tags'):
            conn.execute('DELETE FROM face_ai_tags')
        conn.commit()
        return before
    finally:
        conn.close()


def review_seed(conn):
    """The catalog's fixed sample seed (spec 8.3), created on first use."""
    seed = _property(conn, REVIEW_SEED_PROPERTY)
    if seed and seed.isdigit():
        return int(seed)
    seed = int.from_bytes(os.urandom(3), 'big')
    conn.execute('CREATE TABLE IF NOT EXISTS catalog_properties '
                 '(key TEXT PRIMARY KEY, value TEXT)')
    conn.execute('INSERT OR IGNORE INTO catalog_properties (key, value) VALUES (?, ?)',
                 (REVIEW_SEED_PROPERTY, str(seed)))
    conn.commit()
    return int(_property(conn, REVIEW_SEED_PROPERTY))


# ── Confidence ───────────────────────────────────────────────────────────────

def confidence(model_id, distance, margin):
    """The measured precision for faces like this one, or None if unmeasured."""
    table = AI_TAG_CONFIDENCE.get(model_id)
    if not table:
        return None
    di = int(distance / CONFIDENCE_BIN + 1e-9)
    mi = min(int(margin / CONFIDENCE_BIN + 1e-9), CONFIDENCE_MARGIN_BINS)
    # A bin with too few faces was left out by the harness: fall back to the
    # nearest measured bin with LESS margin, which is never more optimistic.
    while mi >= 0:
        v = table.get((di, mi))
        if v is not None:
            return min(v, CONFIDENCE_CAP)
        mi -= 1
    return None


# ── Building (spec 5) ────────────────────────────────────────────────────────

def _chunks(seq, n=READ_CHUNK):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _active_model_id(db_path):
    try:
        import embedding_models
        return embedding_models.model_id(embedding_models.active_model(db_path))
    except Exception:
        return None


def wanted_tags(conn, model_id, gates, refused):
    """
    {face_id: row} for every face that clears gates G1-G8. Read-only; the
    caller writes the difference. `refused` counts, per gate, the C3 winners
    that failed it - the run log says why few faces were tagged.
    """
    max_d, min_m = gates['max_distance'], gates['min_margin']
    min_p = gates['min_context_p']

    # G1 + G3 (half) + G4, in one pass: C3 winners close enough to matter.
    # The winner must also be the cosine-best person - checked below with
    # the runner-up, which needs all of the face's rows.
    winners = {}
    total = 0
    for score_id, face_id, person_id, d, ctx in conn.execute(
            'SELECT id, query_face_detection_id, person_id, distance, contextual_distance '
            'FROM face_similarity_scores WHERE contextual_assigned = 1'):
        total += 1
        if d is None or d > max_d:
            refused['G1'] += 1
            continue
        if ctx is None or 1.0 - ctx < min_p - 1e-9:
            refused['G4'] += 1
            continue
        winners[face_id] = (person_id, d, 1.0 - ctx)
    refused['candidates'] = total

    if not winners:
        return {}

    people = {r[0] for r in conn.execute(
        "SELECT id FROM people WHERE COALESCE(kind, 'person') = 'person'")}
    rejected = set(conn.execute('SELECT face_id, person_id FROM face_ai_rejections'))
    named_in_file = {}
    for file_id, pid in conn.execute(
            'SELECT file_id, person_id FROM face_detections WHERE person_id IS NOT NULL'):
        named_in_file.setdefault(file_id, set()).add(pid)

    out = {}
    for ids in _chunks(winners):
        marks = ','.join('?' * len(ids))
        faces = {r[0]: r[1:] for r in conn.execute(
            f'SELECT id, file_id, person_id, source, w, h, confidence '
            f'FROM face_detections WHERE id IN ({marks})', ids)}
        rows = {}
        for face_id, pid, d in conn.execute(
                f'SELECT query_face_detection_id, person_id, distance '
                f'FROM face_similarity_scores WHERE query_face_detection_id IN ({marks}) '
                f'AND distance IS NOT NULL', ids):
            rows.setdefault(face_id, []).append((d, pid))
        for face_id in ids:
            person_id, d, ctx_p = winners[face_id]
            face = faces.get(face_id)
            # G8: still an unnamed Automatic face, naming a person (not a pet).
            if face is None or face[1] is not None or face[2] != 'Automatic' \
                    or person_id not in people:
                refused['G8'] += 1
                continue
            file_id, _, _, w, h, det_conf = face
            # G3: appearance agrees with context - the C3 winner is cosine-best.
            ranked = sorted(rows.get(face_id, ()))
            best = {}
            for dist, pid in ranked:
                best.setdefault(pid, dist)
            order = sorted(best.items(), key=lambda kv: kv[1])
            if not order or order[0][0] != person_id:
                refused['G3'] += 1
                continue
            # G2: clear of the runner-up.
            if len(order) > 1:
                runner_up, d2 = order[1]
                margin = d2 - d
            else:
                runner_up, margin = None, 1.0
            if margin < min_m - 1e-9:
                refused['G2'] += 1
                continue
            # G5: a person said no.
            if (face_id, person_id) in rejected:
                refused['G5'] += 1
                continue
            # G6: the person already has a human tag in this photo.
            if person_id in named_in_file.get(file_id, ()):
                refused['G6'] += 1
                continue
            # G7: big and clear enough.
            if min(w or 0, h or 0) < AI_TAG_MIN_FACE_PX \
                    or (det_conf is not None and det_conf < AI_TAG_MIN_DETECTION):
                refused['G7'] += 1
                continue
            margin = min(margin, 1.0)
            out[face_id] = {
                'face_id': face_id, 'file_id': file_id, 'person_id': person_id,
                'distance': round(d, 6), 'margin': round(margin, 6),
                'runner_up_id': runner_up, 'context_p': round(ctx_p, 6),
                'confidence': confidence(model_id, d, margin),
            }
    return out


_COLS = ('face_id', 'file_id', 'person_id', 'distance', 'margin', 'runner_up_id',
         'context_p', 'confidence', 'model_id', 'gates_version', 'execution_id')
_UPSERT = (f'INSERT INTO face_ai_tags ({", ".join(_COLS)}) '
           f'VALUES ({", ".join("?" * len(_COLS))}) '
           'ON CONFLICT(face_id) DO UPDATE SET '
           + ', '.join(f'{c} = excluded.{c}' for c in _COLS[1:])
           + ", created_at = datetime('now')")
# What makes a stored row stale. execution_id is not one: a row unchanged
# since the last run is left alone, so a quiet catalog's build writes nothing.
_SAME = ('person_id', 'distance', 'margin', 'runner_up_id', 'context_p',
         'confidence', 'model_id', 'gates_version')


def build_ai_tags(catalog_db_path, execution_id=None, should_stop=None, log=print):
    """
    Rebuild face_ai_tags from this run's scores (spec 5). Never touches
    face_detections, face_contents or face_similarity_scores, and fires no
    trigger, so it cannot start a chain.

    Reads and decides everything first, then writes only the difference in
    short transactions. Returns statistics; {'enabled': False} when the
    catalog's switch is off.
    """
    should_stop = should_stop or (lambda: False)
    conn = sqlite3.connect(catalog_db_path, timeout=30)
    conn.isolation_level = None          # explicit BEGIN IMMEDIATE below
    try:
        conn.execute('PRAGMA busy_timeout=30000')
        mode = mode_of(conn)
        if mode == 'off':
            return {'enabled': False, 'mode': mode, 'summary': 'off'}
        ensure_ai_tags_schema(conn.cursor())

        model_id = _active_model_id(catalog_db_path)
        gates = AI_TAG_GATES.get(model_id)
        if gates is None:
            n = conn.execute('SELECT COUNT(*) FROM face_ai_tags').fetchone()[0]
            removed = _write(conn, [], list(
                r[0] for r in conn.execute('SELECT face_id FROM face_ai_tags')), should_stop)
            msg = (f'no calibrated gates for embedding model {model_id}: no AI tags '
                   f'(run documentation/tests/eval_ai_tags.py); {removed} of {n} removed')
            log(f'  {msg}')
            return {'enabled': True, 'mode': mode, 'tagged': 0, 'added': 0,
                    'removed': removed, 'changed': 0, 'refused': {}, 'summary': msg}

        refused = dict.fromkeys(('candidates', 'G1', 'G2', 'G3', 'G4', 'G5', 'G6',
                                 'G7', 'G8'), 0)
        wanted = wanted_tags(conn, model_id, gates, refused)
        for row in wanted.values():
            row.update(model_id=model_id, gates_version=AI_TAG_GATES_VERSION,
                       execution_id=execution_id)

        stored = {r[0]: dict(zip(_SAME, r[1:])) for r in conn.execute(
            f'SELECT face_id, {", ".join(_SAME)} FROM face_ai_tags')}
        upserts = [wanted[f] for f in wanted
                   if f not in stored or any(stored[f][c] != wanted[f][c] for c in _SAME)]
        deletes = [f for f in stored if f not in wanted]
        added = sum(1 for r in upserts if r['face_id'] not in stored)
        stats = _write(conn, upserts, deletes, should_stop, counts=True)
        changed = len(upserts) - added
        tagged = conn.execute('SELECT COUNT(*) FROM face_ai_tags').fetchone()[0]
        summary = (f'{tagged:,} face(s) AI-tagged ({mode}): {added - stats["raced"]:,} added, '
                   f'{changed:,} changed, {stats["deleted"]:,} removed'
                   + (f', {stats["raced"]} skipped (named meanwhile)' if stats['raced'] else '')
                   + (' - stopped, the next run finishes' if stats['stopped'] else ''))
        log(f'  {summary}')
        log('  refused by gate: ' + ', '.join(f'{k} {v:,}' for k, v in refused.items()))
        return {'enabled': True, 'mode': mode, 'tagged': tagged,
                'added': added - stats['raced'], 'removed': stats['deleted'],
                'changed': changed, 'raced': stats['raced'], 'stopped': stats['stopped'],
                'refused': refused, 'summary': summary}
    finally:
        conn.close()


def _write(conn, upserts, deletes, should_stop, counts=False):
    """
    Apply the difference, AI_TAG_WRITE_BATCH rows per BEGIN IMMEDIATE. A row
    the guard trigger refuses - its face was named, or rejected, between the
    read and the write - is skipped, not fatal: a person always wins.
    """
    stats = {'deleted': 0, 'raced': 0, 'stopped': False}
    work = [('d', f) for f in deletes] + [('u', r) for r in upserts]
    for i in range(0, len(work), AI_TAG_WRITE_BATCH):
        if should_stop():
            stats['stopped'] = True
            break
        conn.execute('BEGIN IMMEDIATE')
        try:
            for kind, item in work[i:i + AI_TAG_WRITE_BATCH]:
                if kind == 'd':
                    stats['deleted'] += conn.execute(
                        'DELETE FROM face_ai_tags WHERE face_id = ?', (item,)).rowcount
                    continue
                try:
                    conn.execute(_UPSERT, tuple(item[c] for c in _COLS))
                except sqlite3.IntegrityError:
                    stats['raced'] += 1
            conn.execute('COMMIT')
        except Exception:
            conn.execute('ROLLBACK')
            raise
        if AI_TAG_PAUSE and i + AI_TAG_WRITE_BATCH < len(work):
            time.sleep(AI_TAG_PAUSE)
    return stats if counts else stats['deleted']


# ── Measured confidence tables (eval_ai_tags.py --write-gates) ────────────────
# family, 2026-12-05: 9,556 faces left out one at a time. The two nearest
# distance bins read low because of near-identical faces tagged as different
# people (the P0 report) - the AI is marked wrong for matching a mis-tag.

# BEGIN AI_TAG_CONFIDENCE model 2
AI_TAG_CONFIDENCE[2] = {
    (0, 0): 0.918,
    (0, 1): 0.918,
    (0, 2): 0.918,
    (0, 3): 0.918,
    (0, 4): 0.9162,
    (0, 5): 0.9143,
    (0, 6): 0.8928,
    (1, 0): 0.9619,
    (1, 1): 0.9619,
    (1, 2): 0.9619,
    (1, 3): 0.9619,
    (1, 4): 0.9603,
    (1, 5): 0.9458,
    (1, 6): 0.9143,
    (2, 0): 0.9903,
    (2, 1): 0.9903,
    (2, 2): 0.9903,
    (2, 3): 0.99,
    (2, 4): 0.9876,
    (2, 5): 0.977,
    (2, 6): 0.9531,
    (3, 0): 0.9902,
    (3, 1): 0.9935,
    (3, 2): 0.9932,
    (3, 3): 0.9929,
    (3, 4): 0.9942,
    (3, 5): 0.9887,
    (3, 6): 0.9653,
    (4, 0): 0.9857,
    (4, 1): 0.9949,
    (4, 2): 0.9961,
    (4, 3): 0.9964,
    (4, 4): 0.9928,
    (4, 5): 0.9852,
    (4, 6): 0.9493,
    (5, 0): 0.9443,
    (5, 1): 0.9846,
    (5, 2): 0.9886,
    (5, 3): 0.9877,
    (5, 4): 0.9805,
    (5, 5): 0.9531,
    (5, 6): 0.9892,
    (6, 0): 0.8593,
    (6, 1): 0.9474,
    (6, 2): 0.978,
    (6, 3): 0.9815,
    (6, 4): 0.9634,
    (6, 5): 0.996,
    (6, 6): 0.9894,
    (7, 0): 0.7586,
    (7, 1): 0.9075,
    (7, 2): 0.957,
    (7, 3): 0.9272,
    (7, 4): 0.998,
    (7, 5): 0.9961,
    (7, 6): 0.9894,
    (8, 0): 0.5727,
    (8, 1): 0.8162,
    (8, 2): 0.9154,
    (8, 3): 0.9964,
    (8, 4): 0.998,
    (8, 5): 0.9961,
    (8, 6): 0.9894,
    (9, 0): 0.3791,
    (9, 1): 0.5976,
    (9, 2): 0.9946,
    (9, 3): 0.9964,
    (9, 4): 0.998,
    (9, 5): 0.9961,
    (9, 6): 0.9894,
}
# END AI_TAG_CONFIDENCE model 2
