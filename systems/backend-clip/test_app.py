"""
backend-clip tests (reverseImageSearch-spec.md section 14.2).

A fake onnxruntime session stands in for DINOv2 - a fixed projection of the mean
colour of each channel - so the tests need no 88 MB file. It records every
call, which is how "one session call for N pictures" is checked.
"""

import io
import json
import os
import sys
import threading

os.environ['CLIP_TESTING'] = '1'
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PIL import Image  # noqa: E402

import app as clip  # noqa: E402


class FakeInput:
    name = 'pixel_values'


class FakeSession:
    def __init__(self, dims=384):
        self.calls = []
        rng = np.random.default_rng(7)
        self.proj = rng.standard_normal((3, dims)).astype(np.float32)

    def get_inputs(self):
        return [FakeInput()]

    def run(self, _outputs, feeds):
        batch = feeds['pixel_values']
        self.calls.append(batch.shape)
        means = batch.mean(axis=(2, 3))            # N x 3
        return [means @ self.proj * 3.0 + 0.1]


def _jpeg(w, h, colour=(200, 30, 30)):
    buf = io.BytesIO()
    Image.new('RGB', (w, h), colour).save(buf, 'JPEG', quality=95)
    return buf.getvalue()


@pytest.fixture()
def weights(tmp_path, monkeypatch):
    monkeypatch.setattr(clip, '_weights_dir', str(tmp_path))
    clip._meta_cache.clear()
    clip._sessions.clear()
    (tmp_path / clip.IMAGE_MODEL).write_bytes(b'fake onnx')
    fake = FakeSession()
    clip._sessions[clip.IMAGE_MODEL] = fake
    yield tmp_path, fake
    clip._sessions.clear()
    clip._meta_cache.clear()


@pytest.fixture()
def client():
    clip.app.config['TESTING'] = True
    return clip.app.test_client()


def test_preprocess_keeps_aspect_and_centre_crops(weights):
    # 448 x 224: left half red, right half blue. Squashed, the 224 crop would be
    # half red and half blue too - so make the picture 3:1 instead, where a
    # squash keeps a third of each colour band and a centre crop keeps only the
    # middle band.
    img = Image.new('RGB', (672, 224), (255, 0, 0))
    img.paste((0, 255, 0), (224, 0, 448, 224))
    img.paste((0, 0, 255), (448, 0, 672, 224))
    buf = io.BytesIO()
    img.save(buf, 'PNG')
    blob = clip.preprocess(buf.getvalue())
    assert blob.shape == (3, 224, 224)
    m = clip.meta()
    rgb = blob * np.asarray(m['std'])[:, None, None] + np.asarray(m['mean'])[:, None, None]
    # Nearly all green: the centre band. A squash would be a third green.
    assert rgb[1].mean() > 0.95
    assert rgb[0].mean() < 0.05 and rgb[2].mean() < 0.05


def test_preprocess_half_and_half(weights):
    # The spec's own case: 448 x 224 red | blue -> a 224 crop that is half each.
    img = Image.new('RGB', (448, 224), (255, 0, 0))
    img.paste((0, 0, 255), (224, 0, 448, 224))
    buf = io.BytesIO()
    img.save(buf, 'PNG')
    blob = clip.preprocess(buf.getvalue())
    m = clip.meta()
    rgb = blob * np.asarray(m['std'])[:, None, None] + np.asarray(m['mean'])[:, None, None]
    left, right = rgb[:, :, :100], rgb[:, :, 124:]
    assert left[0].mean() > 0.95 and left[2].mean() < 0.05
    assert right[2].mean() > 0.95 and right[0].mean() < 0.05


def test_short_side_goes_to_256_before_the_224_crop(weights):
    # A 512 x 512 picture with a 32 px red frame: at 256 the frame is 16 px, and
    # the 224 centre crop cuts exactly that much off each side - no red left.
    # Straight to 224 (CLIP's way) would keep a 14 px frame.
    img = Image.new('RGB', (512, 512), (255, 0, 0))
    img.paste((0, 0, 255), (32, 32, 480, 480))
    buf = io.BytesIO()
    img.save(buf, 'PNG')
    blob = clip.preprocess(buf.getvalue())
    m = clip.meta()
    rgb = blob * np.asarray(m['std'])[:, None, None] + np.asarray(m['mean'])[:, None, None]
    assert blob.shape == (3, 224, 224)
    assert rgb[0, :, :3].mean() < 0.1 and rgb[0, :3, :].mean() < 0.1


def test_mean_and_std_come_from_the_export_json(weights):
    tmp, _ = weights
    (tmp / clip.MODEL_JSON).write_text(json.dumps({
        'model': 'Test-Model', 'pretrained': 'demo', 'dims': 512, 'image_size': 32,
        'mean': [0.5, 0.5, 0.5], 'std': [0.25, 0.25, 0.25]}))
    clip._meta_cache.clear()
    blob = clip.preprocess(_jpeg(64, 64, (255, 255, 255)))
    assert blob.shape == (3, 32, 32)
    assert abs(float(blob.mean()) - 2.0) < 0.05          # (1 - 0.5) / 0.25
    assert clip.model_name() == 'Test-Model/demo'
    assert clip.meta()['resize'] == 32          # no `resize` in the JSON: none


def test_missing_model_is_503_and_health_says_so(tmp_path, monkeypatch, client):
    monkeypatch.setattr(clip, '_weights_dir', str(tmp_path))
    clip._sessions.clear()
    clip._meta_cache.clear()
    r = client.post('/embed', data={'image': (io.BytesIO(_jpeg(50, 50)), 'a.jpg')})
    assert r.status_code == 503
    h = client.get('/health').get_json()
    assert h['present'] == {'image': False, 'text': False}
    assert h['model'] == 'facebook/dinov2-small'
    assert h['dims'] == 384
    assert (h['resize'], h['image_size']) == (256, 224)


def test_embed_is_normalised_and_names_the_model(weights, client):
    r = client.post('/embed', data={'image': (io.BytesIO(_jpeg(300, 200)), 'a.jpg')})
    assert r.status_code == 200
    body = r.get_json()
    v = np.asarray(body['embedding'])
    assert body['dims'] == 384 and v.shape == (384,)
    assert abs(float(np.linalg.norm(v)) - 1.0) < 1e-4
    assert body['model'] == 'facebook/dinov2-small'


def test_embed_unreadable_is_400(weights, client):
    r = client.post('/embed', data={'image': (io.BytesIO(b'not a picture'), 'a.jpg')})
    assert r.status_code == 400
    assert r.get_json()['code'] == 'unreadable_image'


def test_batch_is_one_session_call_and_a_broken_picture_is_left_out(weights, client):
    _, fake = weights
    files = [(io.BytesIO(_jpeg(100, 80, (10 * i, 50, 90))), f'{i}.jpg') for i in range(5)]
    files.insert(2, (io.BytesIO(b'garbage'), 'bad.jpg'))
    r = client.post('/embed-batch', data={'images': files}, content_type='multipart/form-data')
    assert r.status_code == 200
    results = r.get_json()['results']
    assert [x['index'] for x in results] == [0, 1, 2, 3, 4, 5]
    assert 'error' in results[2]
    assert all('embedding' in x for i, x in enumerate(results) if i != 2)
    assert fake.calls == [(5, 3, 224, 224)]
    for x in results:
        if 'embedding' in x:
            assert abs(float(np.linalg.norm(x['embedding'])) - 1.0) < 1e-4


def test_batch_over_the_limit_is_refused(weights, client, monkeypatch):
    monkeypatch.setattr(clip, 'BATCH_MAX', 2)
    files = [(io.BytesIO(_jpeg(40, 40)), f'{i}.jpg') for i in range(3)]
    r = client.post('/embed-batch', data={'images': files}, content_type='multipart/form-data')
    assert r.status_code == 400


def test_semaphore_times_out_to_503(weights, client, monkeypatch):
    monkeypatch.setattr(clip, 'QUEUE_WAIT_SECONDS', 0.05)
    sem = threading.BoundedSemaphore(1)
    sem.acquire()
    monkeypatch.setattr(clip, '_slots', sem)
    r = client.post('/embed', data={'image': (io.BytesIO(_jpeg(60, 60)), 'a.jpg')})
    assert r.status_code == 503
    assert r.get_json()['code'] == 'busy'


def test_embed_text_is_501(client):
    assert client.post('/embed-text', json={'text': 'a dog'}).status_code == 501
