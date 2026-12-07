#!/usr/bin/env python3
"""
backend-clip: a picture in, 384 numbers out.

documentation/specs/reverseImageSearch-spec.md section 4.

Meta's DINOv2 ViT-S/14 (facebook/dinov2-small, Apache 2.0), exported once to
ONNX by tools/export_image_model.py and run under onnxruntime - no torch. Two
pictures that look alike get vectors that point the same way; the vectors are
L2-normalised here, so the backend compares them with a dot product.

The service keeps the name `clip` from the first design, which used OpenCLIP
ViT-B/32. DINOv2 replaced it before release: measured on 1,500 family photos it
finds altered copies as well, separates them from unrelated photos far more
cleanly (0.30 of cosine against 0.06), favours "the same scene" over "the same
kind of thing", and carries no "deployed use is out of scope" note. The spec's
status block has the numbers.

This service never opens a catalog, never stores anything and never searches.
The workflow ai_index_images.py fills embeddings.db through /embed-batch, and
the backend embeds an uploaded picture through /embed.

THE WEIGHTS ARE BIND-MOUNTED, NOT BAKED (as backend-pets). The export writes a
JSON beside the ONNX with the model name, the input sizes and the mean/std, and
this service reads it - so the model name it reports and the preprocessing it
applies come from the export, not from constants that could drift. A missing
model answers 503 from /embed and /health says which file is missing; it never
stops the service from starting.

PREPROCESSING IS NOT backend-pets' embed(). That squashes a crop to 224x224,
which is right for a pre-cut animal box. Here the short side goes to `resize`
(256) and the centre `image_size` (224) is cropped, which is how DINOv2 is
evaluated. A squashed photo still gets a vector, just a worse one, with no
error anywhere - test_app.py pins the crop.
"""

import io
import json
import os
import threading

import numpy as np
from flask import Flask, jsonify, request
from flask_cors import CORS
from PIL import Image

app = Flask(__name__)
CORS(app)


# ── Configuration ────────────────────────────────────────────────────────────

_weights_dir = os.environ.get(
    'CLIP_WEIGHTS_DIR', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'weights'))

MODEL_JSON = os.environ.get('CLIP_MODEL_JSON', 'dinov2_vits14.json')
IMAGE_MODEL = os.environ.get('CLIP_IMAGE_MODEL', 'dinov2_vits14.onnx')
# DINOv2 has no text tower: search by words (spec section 13) would need a
# second, image-and-text model. The name is kept so /health can say so.
TEXT_MODEL = os.environ.get('CLIP_TEXT_MODEL', '')

CONCURRENCY = int(os.environ.get('CLIP_CONCURRENCY', '2'))
QUEUE_WAIT_SECONDS = float(os.environ.get('CLIP_QUEUE_WAIT', '20'))
ORT_THREADS = int(os.environ.get('CLIP_ORT_THREADS', '4'))
HTTP_THREADS = int(os.environ.get('CLIP_THREADS_HTTP', '4'))
BATCH_MAX = int(os.environ.get('CLIP_BATCH_MAX', '32'))

# What the export says when there is no JSON beside it: DINOv2 ViT-S/14 as
# exported by tools/export_image_model.py. The JSON wins whenever it is present.
DEFAULT_META = {
    'model': 'facebook/dinov2-small',
    'pretrained': '',
    'dims': 384,
    'resize': 256,
    'image_size': 224,
    'mean': [0.485, 0.456, 0.406],
    'std': [0.229, 0.224, 0.225],
}

# A slot reservation, NOT a lock held across inference - the backend-geoloc
# lesson, as in backend-pets: bound how many run at once, and do the slow work
# outside anything another request waits on.
_slots = threading.BoundedSemaphore(CONCURRENCY)

_sessions = {}
_session_lock = threading.Lock()
_meta_cache = {}


class Busy(Exception):
    """Every slot stayed taken for CLIP_QUEUE_WAIT seconds."""


def model_path(name):
    return os.path.join(_weights_dir, name)


def present(name):
    p = model_path(name)
    return os.path.isfile(p) and os.path.getsize(p) > 0


def meta():
    """The export's JSON merged over the defaults; read once per file change."""
    path = model_path(MODEL_JSON)
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return dict(DEFAULT_META, source='defaults')
    if _meta_cache.get('mtime') != mtime:
        try:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        merged = dict(DEFAULT_META)
        merged.update({k: v for k, v in data.items() if v is not None})
        if data and 'resize' not in data:
            # An export without `resize` meant "short side straight to image_size".
            merged['resize'] = merged['image_size']
        merged['source'] = MODEL_JSON
        _meta_cache.clear()
        _meta_cache.update(mtime=mtime, value=merged)
    return dict(_meta_cache['value'])


def model_name():
    """What embeddings.db records: 'facebook/dinov2-small', or 'model/tag' if the export has a tag."""
    m = meta()
    return f"{m['model']}/{m['pretrained']}" if m.get('pretrained') else str(m['model'])


def session(name=None):
    """The onnxruntime session, built once. The lock is only around construction."""
    name = name or IMAGE_MODEL
    with _session_lock:
        if name in _sessions:
            return _sessions[name]
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        opts.intra_op_num_threads = ORT_THREADS
        s = ort.InferenceSession(model_path(name), opts, providers=['CPUExecutionProvider'])
        _sessions[name] = s
        return s


# ── Preprocessing ────────────────────────────────────────────────────────────

def preprocess(data):
    """
    Bytes of a picture -> CHW float32, ready for the model.

    RGB -> short side to `resize` (bicubic) -> centre crop of `image_size` ->
    /255 -> (x - mean) / std. Raises on a picture Pillow cannot read.
    """
    m = meta()
    side = int(m['image_size'])
    short = max(side, int(m.get('resize') or side))
    img = Image.open(io.BytesIO(data))
    img.load()
    if img.mode != 'RGB':
        img = img.convert('RGB')
    w, h = img.size
    scale = short / min(w, h)
    nw, nh = max(short, int(round(w * scale))), max(short, int(round(h * scale)))
    img = img.resize((nw, nh), Image.BICUBIC)
    left, top = (nw - side) // 2, (nh - side) // 2
    img = img.crop((left, top, left + side, top + side))
    arr = np.asarray(img, dtype=np.float32) / 255.0
    img.close()
    mean = np.asarray(m['mean'], dtype=np.float32)
    std = np.asarray(m['std'], dtype=np.float32)
    arr = (arr - mean) / std
    return np.ascontiguousarray(np.transpose(arr, (2, 0, 1)))


def _normalise(vectors):
    vectors = np.asarray(vectors, dtype=np.float32)
    vectors = vectors.reshape(vectors.shape[0], -1)
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return vectors / norms


def embed_blobs(blobs):
    """One ONNX call for N prepared pictures -> N x dims, L2-normalised."""
    s = session()
    batch = np.stack(blobs).astype(np.float32)
    if not _slots.acquire(timeout=QUEUE_WAIT_SECONDS):
        raise Busy('the image model is busy')
    try:
        out = s.run(None, {s.get_inputs()[0].name: batch})[0]
    finally:
        _slots.release()
    return _normalise(out)


def _rounded(vec):
    return [round(float(v), 6) for v in vec]


# ── Endpoints ────────────────────────────────────────────────────────────────

def _missing():
    return jsonify({
        'error': 'image model not available',
        'expected': model_path(IMAGE_MODEL),
        'hint': 'tools/export_image_model.py writes it; copy it into systems/backend-clip/weights/',
    }), 503


@app.route('/health', methods=['GET'])
def health():
    m = meta()
    return jsonify({
        'status': 'healthy',
        'model': model_name(),
        'pretrained': m['pretrained'],
        'dims': int(m['dims']),
        'resize': int(m.get('resize') or m['image_size']),
        'image_size': int(m['image_size']),
        'meta_source': m['source'],
        'weights_dir': _weights_dir,
        'files': {'image': IMAGE_MODEL, 'text': TEXT_MODEL, 'meta': MODEL_JSON},
        'present': {'image': present(IMAGE_MODEL),
                    'text': bool(TEXT_MODEL) and present(TEXT_MODEL)},
        'loaded': sorted(_sessions),
        'concurrency': CONCURRENCY,
        'threads': ORT_THREADS,
        'batch_max': BATCH_MAX,
    })


@app.route('/embed', methods=['POST'])
def embed_endpoint():
    """One picture (multipart `image`) -> {embedding, dims, model}."""
    if not present(IMAGE_MODEL):
        return _missing()
    f = request.files.get('image')
    if f is None:
        return jsonify({'error': 'image file is required'}), 400
    try:
        blob = preprocess(f.read())
    except Exception as e:
        return jsonify({'error': f'unreadable image: {e}', 'code': 'unreadable_image'}), 400
    try:
        vec = embed_blobs([blob])[0]
    except Busy as e:
        return jsonify({'error': str(e), 'code': 'busy'}), 503
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    return jsonify({'embedding': _rounded(vec), 'dims': int(vec.shape[0]), 'model': model_name()})


@app.route('/embed-batch', methods=['POST'])
def embed_batch_endpoint():
    """
    Up to CLIP_BATCH_MAX pictures (multipart `images`) in ONE model call.

    backend-pets' /embed-batch loops, one call per crop; this one stacks the
    batch, which is what makes it faster per picture on a CPU. A picture that
    fails to decode becomes {index, error} and is left out; the rest still run.
    """
    if not present(IMAGE_MODEL):
        return _missing()
    files = request.files.getlist('images')
    if not files:
        return jsonify({'error': 'images files are required'}), 400
    if len(files) > BATCH_MAX:
        return jsonify({'error': f'at most {BATCH_MAX} images per batch'}), 400
    results, blobs, indexes = [], [], []
    for i, f in enumerate(files):
        try:
            blobs.append(preprocess(f.read()))
            indexes.append(i)
        except Exception as e:
            results.append({'index': i, 'error': f'unreadable image: {e}'})
    if blobs:
        try:
            vectors = embed_blobs(blobs)
        except Busy as e:
            return jsonify({'error': str(e), 'code': 'busy'}), 503
        except Exception as e:
            return jsonify({'error': str(e)}), 500
        results.extend({'index': i, 'embedding': _rounded(v)} for i, v in zip(indexes, vectors))
    results.sort(key=lambda r: r['index'])
    return jsonify({'results': results, 'dims': int(meta()['dims']), 'model': model_name()})


@app.route('/embed-text', methods=['POST'])
def embed_text_endpoint():
    """Reserved for search by words (spec section 13)."""
    return jsonify({'error': 'search by words is not built yet', 'code': 'not_implemented'}), 501


def warm():
    """Load the model and run one synthetic picture, so the first request is not slow."""
    if not present(IMAGE_MODEL):
        return False
    try:
        side = int(meta()['image_size'])
        embed_blobs([np.zeros((3, side, side), dtype=np.float32)])
        return True
    except Exception as e:     # a broken model must not stop the service starting
        print(f'backend-clip: warm-up failed: {e}', flush=True)
        return False


if os.environ.get('CLIP_WARM', '1') == '1' and __name__ != '__main__' \
        and os.environ.get('CLIP_TESTING') != '1':
    threading.Thread(target=warm, daemon=True).start()


if __name__ == '__main__':
    print(f'backend-clip weights dir: {_weights_dir}')
    print(f'  model {model_name()}  image {"present" if present(IMAGE_MODEL) else "MISSING"}')
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', '5007')), debug=False)
