"""image_index.py: the embeddings.db schema and vector format (spec 14.1)."""

from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

import image_index

MODEL = 'facebook/dinov2-small'


@pytest.fixture()
def conn(tmp_path):
    c = image_index.connect(str(tmp_path), create=True)
    image_index.ensure_schema(c, MODEL, 4)
    yield c
    c.close()


def test_missing_file_connects_to_none(tmp_path):
    assert image_index.connect(str(tmp_path)) is None


def test_schema_and_meta(conn):
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {'meta', 'image_vectors', 'index_failures'} <= tables
    meta = image_index.get_meta(conn)
    assert meta['model'] == MODEL and meta['dims'] == '4' and meta['dtype'] == 'float16'
    assert meta['schema'] == '1' and meta['generation'] == '0'


def test_pack_unpack_round_trip_and_length_check():
    v = np.array([0.5, -0.25, 0.125, 1.0], dtype=np.float32)
    blob = image_index.pack(v, 4)
    assert len(blob) == 8
    assert np.allclose(image_index.unpack(blob, 4).astype(np.float32), v)
    with pytest.raises(ValueError):
        image_index.pack(v, 5)
    with pytest.raises(ValueError):
        image_index.unpack(blob, 3)
    with pytest.raises(ValueError):
        image_index.unpack(b'\x00\x01\x02')


def test_put_many_bumps_generation_once_per_batch(conn):
    assert image_index.generation(conn) == 0
    image_index.put_many(conn, [(1, [1, 0, 0, 0], '1200', 0), (2, [0, 1, 0, 0], '1200', 0)], 4)
    assert image_index.generation(conn) == 1
    image_index.put_many(conn, [(1, [0, 0, 1, 0], '2048', 2)], 4)
    assert image_index.generation(conn) == 2
    row = conn.execute('SELECT source, edit_version FROM image_vectors WHERE file_id = 1').fetchone()
    assert tuple(row) == ('2048', 2)
    assert image_index.stats(conn)['count'] == 2


def test_a_different_model_raises(tmp_path, conn):
    with pytest.raises(image_index.ModelMismatch) as e:
        image_index.ensure_schema(conn, 'ViT-B-16/other', 4)
    assert 'delete embeddings.db' in str(e.value)
    with pytest.raises(image_index.ModelMismatch):
        image_index.ensure_schema(conn, MODEL, 8)
    image_index.ensure_schema(conn, MODEL, 4)          # the same one is fine


def test_a_failure_is_not_due_until_its_time(conn):
    image_index.record_failure(conn, 7, 'decode')
    image_index.record_failure(conn, 8, 'service')
    assert 7 in image_index.blocked_failures(conn)
    assert 8 not in image_index.blocked_failures(conn)       # service: always retried
    later = datetime.now(timezone.utc) + timedelta(days=8)
    assert 7 not in image_index.blocked_failures(conn, now=later)
    assert 7 in image_index.due_failures(conn, now=later)
    image_index.record_failure(conn, 7, 'decode')
    image_index.record_failure(conn, 7, 'decode')            # third attempt
    assert 7 in image_index.blocked_failures(conn, now=later)


def test_a_stored_vector_clears_its_failure(conn):
    image_index.record_failure(conn, 3, 'decode')
    image_index.put_many(conn, [(3, [1, 1, 0, 0], 'original', 0)], 4)
    assert image_index.stats(conn)['failures'] == 0


def test_delete(conn, tmp_path):
    image_index.put_many(conn, [(1, [1, 0, 0, 0], '1200', 0), (2, [0, 1, 0, 0], '1200', 0)], 4)
    gen = image_index.generation(conn)
    assert image_index.delete(conn, [1, 99]) == 1
    assert image_index.generation(conn) == gen + 1
    assert image_index.delete_for_catalog(str(tmp_path), [2]) == 1
    assert image_index.delete_for_catalog(str(tmp_path / 'nowhere'), [2]) == 0
