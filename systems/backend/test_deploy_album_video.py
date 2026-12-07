"""
What a published album says about its videos (_deploy_album).

    python -m pytest test_deploy_album_video.py

documentation/specs/player-api-spec.md section 9:
  P1  a video that already plays as-is is published WITH a video_path - its
      original linked into cache/Videos - instead of null, which left a gallery
      (web or TV) showing only its poster;
  P2  every video entry carries duration_seconds; images do not.

app.py is imported with every database pointed at a temporary folder, as in
test_photo_dates_batch.py: the real backend/database/ is a live mount.
"""

import importlib
import json
import os
import sqlite3
import sys
from datetime import datetime
from types import SimpleNamespace

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'workflows'))

from test_accelerated_services import _clip, needs_ffmpeg  # noqa: E402


@pytest.fixture(scope='module')
def app_module(tmp_path_factory):
    tmp = tmp_path_factory.mktemp('appdb')
    os.environ['DISABLE_WORKFLOW_SCHEDULER'] = '1'
    os.environ['AIRLOCK_AUTH_REQUIRED'] = '0'

    import catalog as catalog_module
    import models
    catalog_module.Catalog.DB_PATH = str(tmp / 'catalogs.db')
    original_init = models.Database.__init__

    def _init(self, db_path=None):
        original_init(self, db_path or str(tmp / 'catalogs.db'))
    models.Database.__init__ = _init

    import auth
    original_install = auth.install

    def _install(app, db, enabled=True):
        app.secret_key = 'test'
        try:
            return original_install(app, db, enabled=enabled)
        except Exception:
            return None
    auth.install = _install

    return importlib.import_module('app')


@pytest.fixture
def catalog(app_module, tmp_path):
    target = tmp_path / 'catalog'
    target.mkdir()
    cat = SimpleNamespace(id=1, name='Test', target_directory=str(target),
                          ingest_mode='copy', source_root=None)
    db = app_module.CatalogDatabase(str(target))        # creates every table
    return cat, db


def _conn(cat):
    conn = sqlite3.connect(os.path.join(cat.target_directory, 'workflow_results.db'))
    conn.row_factory = sqlite3.Row
    return conn


def _write(path, data=b'x'):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(data)


def _add_file(cat, rel, duration=None, width=None, height=None):
    conn = _conn(cat)
    fid = conn.execute(
        'INSERT INTO file_contents (file_path, file_name, file_size, file_type, sha256_hash, '
        'master_datetime, duration_seconds) VALUES (?, ?, 1, ?, ?, ?, ?)',
        (rel, os.path.basename(rel), os.path.splitext(rel)[1], rel.ljust(64, '0')[:64],
         '2025-01-02T10:00:00', duration)).lastrowid
    conn.execute('INSERT INTO exif_data (file_id, file_name, width, height) VALUES (?, ?, ?, ?)',
                 (fid, os.path.basename(rel), width, height))
    conn.commit()
    conn.close()
    return fid


def _add_alt(cat, fid, rel, characteristic, rung, width, height):
    _write(os.path.join(cat.target_directory, rel))
    conn = _conn(cat)
    conn.execute(
        'INSERT INTO alternative_versions (original_file_id, alternative_file_path, '
        'alternative_file_name, alternative_file_size, characteristic, width, height, rung) '
        'VALUES (?, ?, ?, 1, ?, ?, ?, ?)',
        (fid, rel, os.path.basename(rel), characteristic, width, height, rung))
    conn.commit()
    conn.close()


def _album(cat, file_ids):
    conn = _conn(cat)
    aid = conn.execute("INSERT INTO albums (name, mode) VALUES ('Trip', 'tools')").lastrowid
    sid = conn.execute("INSERT INTO album_sections (album_id, name, position) "
                       "VALUES (?, 'Day one', 1)", (aid,)).lastrowid
    for pos, fid in enumerate(file_ids):
        conn.execute('INSERT INTO section_photos (section_id, file_id, position) '
                     'VALUES (?, ?, ?)', (sid, fid, pos))
    conn.commit()
    conn.close()
    return aid


def _published(app_module, cat, db, aid):
    app_module._deploy_album(cat, db, aid)
    album_dir = os.path.join(cat.target_directory, 'cache', 'Albums', f'{aid:05d}')
    index = json.load(open(os.path.join(album_dir, 'album.json')))
    photos = json.load(open(os.path.join(album_dir, index['sections'][0]['photos_file'])))
    return album_dir, {p['file_name']: p for p in photos['photos']}


def test_videos_carry_their_duration_and_images_do_not(app_module, catalog):
    cat, db = catalog
    video = _add_file(cat, 'Videos/2025/01/02/clip.mov', duration=42.5, width=1920, height=1080)
    _add_alt(cat, video, 'cache/Videos/2025/01/02/clip_proxy.mp4',
             'VIDEO PROXY MP4 720P', 'video_proxy', 1280, 720)
    _add_alt(cat, video, 'cache/Videos/2025/01/02/clip_poster.jpg',
             'TYPE THUMBNAIL 320', 'video_poster', 320, 320)
    unread = _add_file(cat, 'Videos/2025/01/02/odd.mov', duration=None)
    _add_alt(cat, unread, 'cache/Videos/2025/01/02/odd_proxy.mp4',
             'VIDEO PROXY MP4 720P', 'video_proxy', 1280, 720)
    _add_alt(cat, unread, 'cache/Videos/2025/01/02/odd_poster.jpg',
             'TYPE THUMBNAIL 320', 'video_poster', 320, 320)
    photo = _add_file(cat, 'Images/2025/01/02/pic.jpg', width=4000, height=3000)
    _add_alt(cat, photo, 'cache/Images/2025/01/02/pic_alt.jpg',
             'TYPE ALTERNATIVE 1200', '1200', 1200, 900)

    _, entries = _published(app_module, cat, db, _album(cat, [video, unread, photo]))

    assert entries['clip.mov']['media_type'] == 'video'
    assert entries['clip.mov']['duration_seconds'] == 42.5
    assert entries['clip.mov']['video_path'] == 'clip_proxy.mp4'
    assert 'duration_seconds' in entries['odd.mov']             # present, unknown
    assert entries['odd.mov']['duration_seconds'] is None
    assert entries['pic.jpg']['media_type'] == 'image'
    assert 'duration_seconds' not in entries['pic.jpg']


@needs_ffmpeg
def test_a_video_that_plays_as_is_is_published_playable(app_module, catalog, monkeypatch):
    """
    The import's path end to end: create_video_proxy on an already-playable MP4,
    recorded the way render_video_task records it, then published.
    """
    from lib import utilities as u
    monkeypatch.setenv('TRANSCODE_URL', 'http://127.0.0.1:9')
    monkeypatch.setattr(u, '_CATALOGS_MOUNT', '/no/such/mount')

    cat, db = catalog
    rel = 'Videos/2025/01/02/phone.mp4'
    src = _clip(os.path.join(cat.target_directory, rel))
    fid = _add_file(cat, rel, duration=2.0, width=640, height=360)
    proxy = u.create_video_proxy(src, cat.target_directory,
                                 creation_date=datetime(2025, 1, 2), name_stem='phone')
    assert proxy['action'] == 'passthrough' and proxy.get('path')
    conn = _conn(cat)
    conn.execute(
        'INSERT INTO alternative_versions (original_file_id, alternative_file_path, '
        'alternative_file_name, alternative_file_size, characteristic, width, height, rung) '
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'video_proxy')",
        (fid, os.path.relpath(proxy['path'], cat.target_directory), proxy['name'],
         proxy['size'], proxy['characteristic'], proxy['width'], proxy['height']))
    conn.commit()
    conn.close()
    _add_alt(cat, fid, 'cache/Videos/2025/01/02/phone_poster.jpg',
             'TYPE THUMBNAIL 320', 'video_poster', 320, 320)

    album_dir, entries = _published(app_module, cat, db, _album(cat, [fid]))

    entry = entries['phone.mp4']
    assert entry['video_path'] == 'phone_proxy.mp4'             # was null
    assert (entry['width'], entry['height']) == (640, 360)
    # What the gallery will serve: inside cache/, and the original's own bytes.
    real = os.path.realpath(os.path.join(album_dir, entry['video_path']))
    cache = os.path.realpath(os.path.join(cat.target_directory, 'cache'))
    assert real.startswith(cache + os.sep)
    assert os.path.samefile(real, src)
