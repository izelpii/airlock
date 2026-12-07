"""
Helpers shared by the reverse image search tests (not a test module).

A catalog on disk with real JPEGs whose COLOUR is what a fake backend-clip
measures: the vector is the picture's mean RGB, padded to 384 numbers and
normalised. So "looks alike" is "same colour", and a test can say exactly which
photo should come first.
"""

import io
import os
import sqlite3

import numpy as np
from PIL import Image

DIMS = 384
MODEL = 'facebook/dinov2-small'


def jpeg(colour, size=(64, 48)):
    buf = io.BytesIO()
    Image.new('RGB', size, colour).save(buf, 'JPEG', quality=95)
    return buf.getvalue()


def vector_of_colour(colour):
    v = np.zeros(DIMS, dtype=np.float32)
    v[:3] = np.asarray(colour, dtype=np.float32) / 255.0
    v[3] = 0.05                       # never a zero vector
    return v / np.linalg.norm(v)


def vector_of_jpeg(data):
    with Image.open(io.BytesIO(data)) as img:
        arr = np.asarray(img.convert('RGB'), dtype=np.float32).reshape(-1, 3).mean(axis=0)
    return vector_of_colour(arr)


def make_catalog(target_dir):
    """A catalog folder with every table (models.CatalogDatabase creates them)."""
    import models
    os.makedirs(target_dir, exist_ok=True)
    models.CatalogDatabase(str(target_dir))
    return str(target_dir)


def db(target_dir):
    conn = sqlite3.connect(os.path.join(target_dir, 'workflow_results.db'))
    conn.row_factory = sqlite3.Row
    return conn


def add_file(target_dir, name, colour=(200, 30, 30), file_type='.jpg', rungs=('1200',),
             removed=False, write_original=True, sha=None, original_bytes=None):
    """One catalogued file; returns its id. rungs: derivatives to write, each
    in `colour`. A 'video_poster' rung makes a video's poster."""
    rel = os.path.join('Images', '2026', '10', '02', name)
    path = os.path.join(target_dir, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = original_bytes if original_bytes is not None else jpeg(colour)
    if write_original:
        with open(path, 'wb') as f:
            f.write(data)
    import hashlib
    conn = db(target_dir)
    cur = conn.execute(
        'INSERT INTO file_contents (file_path, file_name, file_size, file_type, sha256_hash, '
        'master_datetime, master_datetime_source, removed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        (rel, name, len(data), file_type, sha or hashlib.sha256(data).hexdigest(),
         '2026-10-02T12:00:00', 'exif', '2026-10-03' if removed else None))
    fid = cur.lastrowid
    widths = {'1200': 1200, '2048': 2048, 'video_poster': 320}
    for rung in rungs:
        alt_rel = os.path.join('cache', 'alt', f'{fid}_{rung}.jpg')
        alt_path = os.path.join(target_dir, alt_rel)
        os.makedirs(os.path.dirname(alt_path), exist_ok=True)
        c = colour if rung != '2048' else tuple(255 - x for x in colour)
        with open(alt_path, 'wb') as f:
            f.write(jpeg(c))
        conn.execute(
            'INSERT INTO alternative_versions (original_file_id, alternative_file_path, '
            'alternative_file_name, alternative_file_size, characteristic, width, height, rung) '
            'VALUES (?, ?, ?, 0, ?, ?, ?, ?)',
            (fid, alt_rel, os.path.basename(alt_rel), rung, widths.get(rung, 1200), 900, rung))
    conn.commit()
    conn.close()
    return fid


def group(target_dir, primary, secondary, kind='raw_jpeg'):
    conn = db(target_dir)
    gid = conn.execute('INSERT INTO image_groups (primary_file_id, kind) VALUES (?, ?)',
                       (primary, kind)).lastrowid
    conn.execute('UPDATE file_contents SET image_group_id = ? WHERE id IN (?, ?)',
                 (gid, primary, secondary))
    conn.commit()
    conn.close()


def record_edit(target_dir, file_id):
    """One photo_edit_history row: the photo's edit version goes up by one."""
    import photo_edits
    conn = db(target_dir)
    photo_edits.ensure_schema(conn)
    conn.execute('INSERT INTO photo_edit_history (file_id, before_orientation, '
                 'after_orientation, created_at) VALUES (?, 1, 6, ?)',
                 (file_id, '2026-11-29T00:00:00'))
    conn.commit()
    conn.close()


class FakeClip:
    """Stands in for backend-clip in the workflow and the routes."""

    def __init__(self, model=MODEL, up=True, present=True):
        self.model, self.up, self.present = model, up, present
        self.batches = []
        self.single = 0

    def health(self, url=None):
        from workflows import ai_index_images as wf
        if not self.up:
            raise wf.ServiceUnavailable('backend-clip is not running: start-all.sh')
        if not self.present:
            raise wf.ServiceUnavailable('backend-clip has no image model: tools/export_image_model.py')
        return self.model, DIMS

    def embed_batch(self, pictures, url=None):
        self.batches.append(len(pictures))
        return ({i: vector_of_jpeg(p).tolist() for i, p in enumerate(pictures)}, {}, self.model)

    def embed_picture(self, data, url=None, timeout=30):
        import image_search
        if not self.up:
            raise image_search.SearchError(503, 'service_unavailable', 'down')
        self.single += 1
        return vector_of_jpeg(data), self.model

    def status(self, url=None, now=None, fresh=False):
        return {'reachable': self.up, 'model': self.model if self.up else None,
                'present': self.present, 'dims': DIMS}


def install(monkeypatch, fake):
    """Point the workflow and image_search at `fake`."""
    import image_search
    from workflows import ai_index_images as wf
    monkeypatch.setattr(wf, 'service_health', fake.health)
    monkeypatch.setattr(wf, 'embed_batch', fake.embed_batch)
    monkeypatch.setattr(image_search, 'embed_picture', fake.embed_picture)
    monkeypatch.setattr(image_search, 'service_status', fake.status)
