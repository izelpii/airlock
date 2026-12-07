"""image_search.py: the in-memory index and the ranking (spec 14.1)."""

import threading
import time

import numpy as np
import pytest

import image_index
import image_search
import image_search_testkit as kit


@pytest.fixture(autouse=True)
def fresh_cache():
    image_search.clear()
    yield
    image_search.clear()


def _index(target, vectors):
    """vectors: {file_id: colour}."""
    c = image_index.connect(target, create=True)
    image_index.ensure_schema(c, kit.MODEL, kit.DIMS)
    image_index.put_many(c, [(fid, kit.vector_of_colour(col), '1200', 0)
                             for fid, col in vectors.items()], kit.DIMS)
    c.close()


@pytest.fixture()
def target(tmp_path):
    return kit.make_catalog(tmp_path / 'cat')


def test_ranking_order_and_bands(target):
    red = kit.add_file(target, 'red.jpg')
    pink = kit.add_file(target, 'pink.jpg')
    blue = kit.add_file(target, 'blue.jpg')
    _index(target, {red: (250, 10, 10), pink: (230, 90, 90), blue: (10, 10, 250)})
    idx = image_search.get_index(target)
    ranked = image_search.top_candidates(idx, kit.vector_of_colour((250, 10, 10)))
    assert [fid for fid, _ in ranked] == [red, pink, blue]
    assert ranked[0][1] > 0.99
    assert image_search.band_for(ranked[0][1]) == 'same'
    b = image_search.BANDS
    assert image_search.band_for(b['very']) == 'very'
    assert image_search.band_for(b['similar']) == 'similar'
    assert image_search.band_for(b['similar'] - 0.01) == 'loose'


def test_min_score_cut_off_type_filter_and_the_query_left_out(target):
    a = kit.add_file(target, 'a.jpg')
    b = kit.add_file(target, 'b.jpg')
    v = kit.add_file(target, 'v.mp4', file_type='.mp4', rungs=('video_poster',))
    far = kit.add_file(target, 'far.jpg')
    _index(target, {a: (250, 10, 10), b: (240, 20, 20), v: (245, 15, 15), far: (10, 250, 10)})
    idx = image_search.get_index(target)
    conn = kit.db(target)
    q = kit.vector_of_colour((250, 10, 10))
    got = image_search.rank(conn, idx, q, 'all', 0.9, 200, exclude={a})
    assert {fid for fid, _ in got} == {b, v}                 # a excluded, far below 0.9
    assert [fid for fid, _ in image_search.rank(conn, idx, q, 'photo', 0.5, 200)] == [a, b]
    assert [fid for fid, _ in image_search.rank(conn, idx, q, 'video', 0.5, 200)] == [v]
    assert len(image_search.rank(conn, idx, q, 'all', 0.5, 1)) == 1
    conn.close()


def test_removed_files_dropped_even_while_in_the_cached_matrix(target):
    a = kit.add_file(target, 'a.jpg')
    b = kit.add_file(target, 'b.jpg')
    _index(target, {a: (250, 10, 10), b: (240, 20, 20)})
    idx = image_search.get_index(target)
    conn = kit.db(target)
    conn.execute("UPDATE file_contents SET removed_at = '2026-11-29' WHERE id = ?", (a,))
    conn.commit()
    got = image_search.rank(conn, idx, kit.vector_of_colour((250, 10, 10)), 'all', 0.5, 200)
    assert [fid for fid, _ in got] == [b]
    assert a in set(idx.ids.tolist())                        # still cached
    conn.close()


def test_refresh_only_after_generation_moves_and_the_floor(target, monkeypatch):
    a = kit.add_file(target, 'a.jpg')
    _index(target, {a: (250, 10, 10)})
    first = image_search.get_index(target)
    b = kit.add_file(target, 'b.jpg')
    _index(target, {b: (10, 250, 10)})                       # generation moves
    assert image_search.get_index(target) is first           # inside the 60 s floor
    later = time.time() + image_search.REFRESH_S + 1
    second = image_search.get_index(target, now=later)
    assert second is not first and second.ids.shape[0] == 2
    # Past the floor again but nothing changed: kept.
    assert image_search.get_index(target, now=later + image_search.REFRESH_S + 1) is second


def test_cache_bound_drops_the_least_recently_used(tmp_path, monkeypatch):
    dirs = []
    for name in ('one', 'two', 'three'):
        t = kit.make_catalog(tmp_path / name)
        fid = kit.add_file(t, 'x.jpg')
        _index(t, {fid: (200, 20, 20)})
        dirs.append(t)
    per = image_search.load(dirs[0]).nbytes
    monkeypatch.setattr(image_search, 'CACHE_MB', (per * 2.5) / (1024 * 1024))
    for t in dirs:
        image_search.get_index(t)
    assert not image_search.is_loaded(dirs[0])
    assert image_search.is_loaded(dirs[1]) and image_search.is_loaded(dirs[2])


def test_loading_happens_outside_the_lock(tmp_path, monkeypatch):
    slow_dir = kit.make_catalog(tmp_path / 'slow')
    fast_dir = kit.make_catalog(tmp_path / 'fast')
    for t in (slow_dir, fast_dir):
        fid = kit.add_file(t, 'x.jpg')
        _index(t, {fid: (200, 20, 20)})
    image_search.get_index(fast_dir)                          # loaded already
    real_load = image_search.load
    started = threading.Event()
    release = threading.Event()

    def slow_load(target_dir):
        if target_dir == slow_dir:
            started.set()
            release.wait(5)
        return real_load(target_dir)
    monkeypatch.setattr(image_search, 'load', slow_load)
    t = threading.Thread(target=image_search.get_index, args=(slow_dir,))
    t.start()
    assert started.wait(5)
    t0 = time.time()
    got = image_search.get_index(fast_dir)
    assert got is not None and time.time() - t0 < 1.0       # not blocked by the slow load
    release.set()
    t.join(5)
    assert image_search.is_loaded(slow_dir)


def test_vector_of_and_forget(target):
    a = kit.add_file(target, 'a.jpg')
    _index(target, {a: (250, 10, 10)})
    idx = image_search.get_index(target)
    assert idx.vector_of(a) is not None and idx.vector_of(999) is None
    image_search.forget(target)
    assert not image_search.is_loaded(target)


def test_no_file_means_not_indexed(target):
    with pytest.raises(image_search.SearchError) as e:
        image_search.require_index(target)
    assert e.value.status == 409 and e.value.code == 'not_indexed'


def test_parse_options_clamps():
    assert image_search.parse_options('photo', '0.2', '999') == ('photo', 0.3, 200)
    assert image_search.parse_options(None, None, None)[0] == 'all'
    with pytest.raises(image_search.SearchError):
        image_search.parse_options('people', None, None)


def test_float32_accumulation_keeps_the_ordering():
    rng = np.random.default_rng(3)
    m = rng.standard_normal((1000, 512)).astype(np.float32)
    m /= np.linalg.norm(m, axis=1, keepdims=True)
    idx = image_search.LoadedIndex('x', np.arange(1000, dtype=np.int64), m.astype(np.float16),
                                   kit.MODEL, 512, 1)
    q = m[17]
    top = image_search.top_candidates(idx, q, 20)
    exact = np.argsort(-(m @ q))[:20]
    assert top[0][0] == 17
    assert len(set(fid for fid, _ in top) & set(exact.tolist())) >= 19
