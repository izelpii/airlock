"""
image_search.py - reverse image search: the in-memory index and the ranking.

documentation/specs/reverseImageSearch-spec.md section 7. The routes in app.py
are thin; this holds everything that can be tested without Flask.

THE INDEX, per catalog: every vector in embeddings.db as one float16 matrix,
loaded on the first search and kept. A search is one matrix-vector product -
361,000 x 384 is about 140 M multiply-adds, tens of milliseconds - so there is
no vector database (section 5.4).

NOTHING SLOW UNDER A LOCK. The lock guards the dict, only while it is read or
swapped. A load builds a new object outside it and swaps it in; two concurrent
first searches may load twice, which wastes memory once and is harmless. This
is the geocode lesson: a lock held across slow work in an eight-thread server
made the whole backend look down.
"""

import hashlib
import io
import os
import sqlite3
import threading
import time
from collections import OrderedDict

import numpy as np

import image_index
import media_types

# ── Tunables (all overridable from the environment) ──────────────────────────

REFRESH_S = float(os.environ.get('IMAGE_SEARCH_REFRESH_S', '60'))
CACHE_MB = float(os.environ.get('IMAGE_SEARCH_CACHE_MB', '1024'))
CANDIDATES = int(os.environ.get('IMAGE_SEARCH_CANDIDATES', '400'))
MAX_LIMIT = 200
MAX_MB = float(os.environ.get('IMAGE_SEARCH_MAX_MB', '25'))
UPLOAD_SHORT_SIDE = 256

# Bands of cosine similarity for DINOv2 ViT-S/14, measured 2026-11-29 on 1,500
# random family photos (spec status block). Two unrelated photos: median 0.06,
# 99th percentile 0.47. A re-saved or resized copy: 0.99; an edited, cropped,
# mirrored or black-and-white copy: median 0.90-0.97, 5th percentile 0.77-0.91;
# another shot of the same moment: about 0.7-0.87. G7 (the owner marking real
# queries on the indexing host) may still move them. Returned in every response, so the
# page never hard-codes them. `loose` is "Show looser matches".
BANDS = {
    'same': float(os.environ.get('IMAGE_SEARCH_SAME', '0.95')),
    'very': float(os.environ.get('IMAGE_SEARCH_VERY', '0.80')),
    'similar': float(os.environ.get('IMAGE_SEARCH_SIMILAR', '0.60')),
    'min_score': float(os.environ.get('IMAGE_SEARCH_MIN_SCORE', '0.50')),
    'loose': float(os.environ.get('IMAGE_SEARCH_LOOSE', '0.40')),
}
MIN_SCORE_RANGE = (0.3, 0.99)

VIDEO_TYPES = frozenset(media_types.VIDEO_EXTENSIONS)
PHOTO_TYPES = frozenset(media_types.IMAGE_EXTENSIONS)


class SearchError(Exception):
    """A refusal the route turns into a response: status, code, message, extra."""

    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra

    def payload(self):
        return {'error': self.message, 'code': self.code, **self.extra}


def bands(min_score=None):
    out = dict(BANDS)
    if min_score is not None:
        out['min_score'] = min_score
    return out


def band_for(score, b=None):
    b = b or BANDS
    if score >= b['same']:
        return 'same'
    if score >= b['very']:
        return 'very'
    if score >= b['similar']:
        return 'similar'
    return 'loose'


# ── The in-memory index ──────────────────────────────────────────────────────

class LoadedIndex:
    __slots__ = ('target_dir', 'ids', 'matrix', 'model', 'dims', 'generation',
                 'loaded_at', 'checked_at', 'positions')

    def __init__(self, target_dir, ids, matrix, model, dims, generation):
        self.target_dir = target_dir
        self.ids = ids
        self.matrix = matrix
        self.model = model
        self.dims = dims
        self.generation = generation
        self.loaded_at = time.time()
        self.checked_at = self.loaded_at
        self.positions = None

    @property
    def nbytes(self):
        return int(self.matrix.nbytes + self.ids.nbytes)

    def vector_of(self, file_id):
        if self.positions is None:
            self.positions = {int(fid): i for i, fid in enumerate(self.ids)}
        i = self.positions.get(int(file_id))
        return None if i is None else self.matrix[i]


_lock = threading.Lock()
_cache = OrderedDict()          # target_dir -> LoadedIndex, least recently used first


def load(target_dir):
    """Read embeddings.db into a LoadedIndex. None when there is no file or no rows."""
    conn = image_index.connect(target_dir)
    if conn is None:
        return None
    try:
        meta = image_index.get_meta(conn)
        if not meta.get('model'):
            return None
        dims = int(meta.get('dims') or 512)
        gen = image_index.generation(conn)
        n = conn.execute('SELECT COUNT(*) FROM image_vectors').fetchone()[0]
        ids = np.empty(n, dtype=np.int64)
        matrix = np.empty((n, dims), dtype=np.float16)
        i = 0
        for fid, blob in conn.execute('SELECT file_id, vector FROM image_vectors'):
            if i >= n:
                break               # a row arrived during the read; the next refresh has it
            if len(blob) != dims * 2:
                continue
            ids[i] = fid
            matrix[i] = np.frombuffer(blob, dtype='<f2')
            i += 1
        return LoadedIndex(target_dir, ids[:i].copy(), matrix[:i].copy(),
                           meta['model'], dims, gen)
    finally:
        conn.close()


def _current_generation(target_dir):
    conn = image_index.connect(target_dir)
    if conn is None:
        return None
    try:
        return image_index.generation(conn)
    finally:
        conn.close()


def _evict_locked(keep):
    budget = CACHE_MB * 1024 * 1024
    total = sum(x.nbytes for x in _cache.values())
    while total > budget and len(_cache) > 1:
        key, old = next(iter(_cache.items()))
        if key == keep:
            _cache.move_to_end(key)
            key, old = next(iter(_cache.items()))
            if key == keep:
                break
        del _cache[key]
        total -= old.nbytes


def get_index(target_dir, now=None):
    """
    The catalog's LoadedIndex, loading or refreshing it OUTSIDE the lock.

    Refreshed when meta.generation has moved AND the copy is older than
    REFRESH_S: during a backfill the generation moves with every batch, and
    without the floor every search would reload the whole file.
    """
    now = now or time.time()
    with _lock:
        current = _cache.get(target_dir)
        if current is not None:
            _cache.move_to_end(target_dir)
    if current is not None and now - current.loaded_at < REFRESH_S:
        return current
    if current is not None:
        gen = _current_generation(target_dir)
        if gen is None:
            with _lock:
                _cache.pop(target_dir, None)
            return None
        if gen == current.generation:
            current.loaded_at = now          # unchanged: no need to look again for a while
            return current
    fresh = load(target_dir)
    with _lock:
        if fresh is None:
            _cache.pop(target_dir, None)
        else:
            _cache[target_dir] = fresh
            _cache.move_to_end(target_dir)
            _evict_locked(target_dir)
    return fresh


def is_loaded(target_dir):
    with _lock:
        return target_dir in _cache


def forget(target_dir):
    """Drop a catalog's cached index (its embeddings.db was deleted)."""
    with _lock:
        _cache.pop(target_dir, None)


def clear():
    with _lock:
        _cache.clear()


# ── Ranking ──────────────────────────────────────────────────────────────────

def top_candidates(index, query, k=None):
    """[(file_id, score)] best first, at most k."""
    n = index.ids.shape[0]
    if n == 0:
        return []
    k = min(n, k or CANDIDATES)
    q = np.asarray(query, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(q))
    if norm > 0:
        q = q / norm
    # float32 accumulate in chunks: float16 sums over 512 terms lose the third
    # decimal, which is where the band edges are.
    scores = np.empty(n, dtype=np.float32)
    step = 65536
    for i in range(0, n, step):
        scores[i:i + step] = index.matrix[i:i + step].astype(np.float32) @ q
    if k < n:
        top = np.argpartition(-scores, k - 1)[:k]
    else:
        top = np.arange(n)
    top = top[np.argsort(-scores[top], kind='stable')]
    return [(int(index.ids[i]), float(scores[i])) for i in top]


def _in(values):
    return ','.join('?' * len(values))


def live_types(conn, file_ids):
    """{file_id: lower file_type} for the live files among these ids."""
    out = {}
    ids = list(file_ids)
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        for fid, ft in conn.execute(
                f"SELECT id, LOWER(COALESCE(file_type, '')) FROM file_contents "
                f"WHERE removed_at IS NULL AND id IN ({_in(chunk)})", chunk):
            out[fid] = ft if ft.startswith('.') or not ft else '.' + ft
    return out


def filter_ranked(conn, ranked, kind='all', exclude=None, min_score=None, limit=MAX_LIMIT):
    """
    Drop removed or missing files (checked against workflow_results.db AS IT IS
    NOW - the cached matrix may be a minute old), the query photo, anything
    outside the type filter and below min_score; keep the first `limit`.
    """
    min_score = BANDS['min_score'] if min_score is None else min_score
    exclude = set(exclude or ())
    types = live_types(conn, [fid for fid, _ in ranked])
    out = []
    for fid, score in ranked:
        if fid in exclude or fid not in types or score < min_score:
            continue
        ext = types[fid]
        if kind == 'photo' and ext in VIDEO_TYPES:
            continue
        if kind == 'video' and ext not in VIDEO_TYPES:
            continue
        out.append((fid, score))
        if len(out) >= limit:
            break
    return out


# ── The query picture ────────────────────────────────────────────────────────

def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def prepare_upload(data):
    """
    Decode an uploaded picture and shrink it for the service: (jpeg, width,
    height). Raises SearchError 400 'unreadable_image' for anything Pillow
    cannot open, RAW included.
    """
    from PIL import Image, ImageOps
    try:
        from pillow_heif import register_heif_opener
        register_heif_opener()
    except ImportError:
        pass
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            img = ImageOps.exif_transpose(img)
            if img.mode != 'RGB':
                img = img.convert('RGB')
            w, h = img.size
            scale = UPLOAD_SHORT_SIDE / float(min(w, h))
            if scale < 1:
                img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))),
                                 Image.BICUBIC)
            buf = io.BytesIO()
            img.save(buf, 'JPEG', quality=90)
            return buf.getvalue(), w, h
    except Exception:
        raise SearchError(400, 'unreadable_image',
                          'This picture could not be read. Upload a JPEG, PNG, HEIC or WebP - '
                          'for a RAW file, upload its JPEG.')


def exact_matches(conn, sha256):
    """Live files whose bytes are exactly the upload's."""
    if not sha256:
        return []
    return [r[0] for r in conn.execute(
        'SELECT id FROM file_contents WHERE sha256_hash = ? AND removed_at IS NULL '
        'ORDER BY id LIMIT 20', (sha256.lower(),))]


# ── The service ──────────────────────────────────────────────────────────────

CLIP_URL = os.environ.get('CLIP_URL', 'http://clip.airlock.lan')
SERVICE_CACHE_S = 30.0
_service_cache = {'at': 0.0, 'value': None}
_service_lock = threading.Lock()


def service_status(url=None, now=None, fresh=False):
    """{reachable, model, present, dims} from /health, cached for 30 s."""
    import requests
    now = now or time.time()
    with _service_lock:
        cached = _service_cache['value']
        if cached is not None and not fresh and now - _service_cache['at'] < SERVICE_CACHE_S:
            return dict(cached)
    base = (url or CLIP_URL).rstrip('/')
    try:
        r = requests.get(base + '/health', timeout=5)
        r.raise_for_status()
        h = r.json()
        value = {'reachable': True, 'model': h.get('model'),
                 'present': bool((h.get('present') or {}).get('image')),
                 'dims': h.get('dims')}
    except Exception:
        value = {'reachable': False, 'model': None, 'present': False, 'dims': None}
    with _service_lock:
        _service_cache.update(at=now, value=value)
    return dict(value)


def reset_service_cache():
    with _service_lock:
        _service_cache.update(at=0.0, value=None)


def embed_picture(jpeg, url=None, timeout=30):
    """(vector, model) from backend-clip /embed. SearchError 503 when it is down."""
    import requests
    base = (url or CLIP_URL).rstrip('/')
    try:
        r = requests.post(base + '/embed', files={'image': ('query.jpg', jpeg, 'image/jpeg')},
                          timeout=timeout)
    except requests.RequestException:
        raise SearchError(503, 'service_unavailable', "The image search service isn't running.")
    if r.status_code == 400:
        raise SearchError(400, 'unreadable_image', 'This picture could not be read.')
    if r.status_code >= 500:
        raise SearchError(503, 'service_unavailable',
                          "The image search service isn't running or is busy.")
    body = r.json()
    return np.asarray(body['embedding'], dtype=np.float32), body.get('model')


# ── One search, end to end ───────────────────────────────────────────────────

def parse_options(kind=None, min_score=None, limit=None):
    kind = (kind or 'all').lower()
    if kind not in ('all', 'photo', 'video'):
        raise SearchError(400, 'bad_request', 'type must be photo, video or all')
    try:
        ms = BANDS['min_score'] if min_score in (None, '') else float(min_score)
    except (TypeError, ValueError):
        raise SearchError(400, 'bad_request', 'min_score must be a number')
    ms = min(max(ms, MIN_SCORE_RANGE[0]), MIN_SCORE_RANGE[1])
    try:
        lim = MAX_LIMIT if limit in (None, '') else int(limit)
    except (TypeError, ValueError):
        raise SearchError(400, 'bad_request', 'limit must be a number')
    return kind, ms, min(max(lim, 1), MAX_LIMIT)


def require_index(target_dir):
    """The LoadedIndex, or SearchError 409 not_indexed."""
    idx = get_index(target_dir)
    if idx is None or idx.ids.shape[0] == 0:
        raise SearchError(409, 'not_indexed',
                          'This catalog is being indexed. Searches work once the first '
                          'photos are done.', indexed=0)
    return idx


def check_model(idx, service_model):
    if service_model and idx.model and service_model != idx.model:
        raise SearchError(409, 'model_mismatch',
                          'The index was built with a different model. Delete and rebuild '
                          'it from the catalog settings.',
                          index_model=idx.model, service_model=service_model)


def rank(conn, idx, query, kind, min_score, limit, exclude=None):
    ranked = top_candidates(idx, query, max(CANDIDATES, limit * 2))
    return filter_ranked(conn, ranked, kind=kind, exclude=exclude,
                         min_score=min_score, limit=limit)


def coverage(conn, target_dir, idx=None):
    """{indexed, indexable, complete}: how much of the catalog a search covers."""
    import importlib
    try:
        wf = importlib.import_module('workflows.ai_index_images')
    except Exception:                                     # pragma: no cover
        import ai_index_images as wf
    try:
        indexable = wf.indexable(conn)
    except sqlite3.Error:
        indexable = 0
    if idx is not None:
        indexed = int(idx.ids.shape[0])
    else:
        ic = image_index.connect(target_dir)
        indexed = 0
        if ic is not None:
            try:
                indexed = image_index.stats(ic)['count']
            finally:
                ic.close()
    return {'indexed': indexed, 'indexable': indexable,
            'complete': indexable > 0 and indexed >= indexable}
