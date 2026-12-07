"""
migrate_add_video_proxies.py: which videos it processes, and what it does to them.

    python -m pytest test_migrate_video_proxies.py

Run on a real library on 2026-11-11, its dry run listed 33,702 videos. About
1,200 were the case it exists for - a video that already played as-is, with a
poster and no proxy (player-api-spec.md section 9, P1). The other ~32,000 were
the secondary halves of image groups (a Live Photo's .MOV beside its HEIC, a
camera's clip grouped with its stills), which the import deliberately gives no
derivatives: the group shows as its primary. These tests hold both halves.
"""

import os
from datetime import datetime  # noqa: F401
from types import SimpleNamespace

import pytest

from test_accelerated_services import _clip, _hlg_clip, _stream, needs_ffmpeg
from test_deploy_album_video import _add_alt, _add_file, _conn, app_module, catalog  # noqa: F401


@pytest.fixture
def migrate(monkeypatch):
    from lib import utilities as u
    monkeypatch.setenv('TRANSCODE_URL', 'http://127.0.0.1:9')       # no service: all here
    monkeypatch.setattr(u, '_CATALOGS_MOUNT', '/no/such/mount')
    import migrate_add_video_proxies as m
    return m


def _group(cat, primary, secondary, kind='live_photo'):
    conn = _conn(cat)
    gid = conn.execute('INSERT INTO image_groups (primary_file_id, kind) VALUES (?, ?)',
                       (primary, kind)).lastrowid
    conn.execute('UPDATE file_contents SET image_group_id = ? WHERE id IN (?, ?)',
                 (gid, primary, secondary))
    conn.commit()
    conn.close()


def _alts(cat, fid):
    conn = _conn(cat)
    rows = conn.execute('SELECT rung, alternative_file_path FROM alternative_versions '
                        'WHERE original_file_id = ?', (fid,)).fetchall()
    conn.close()
    return {r['rung']: r['alternative_file_path'] for r in rows}


@needs_ffmpeg
def test_a_live_photo_clip_is_left_alone(catalog, migrate):  # noqa: F811
    cat, _ = catalog
    still = _add_file(cat, 'Images/2025/01/02/IMG_1.HEIC')
    clip_rel = 'Videos/2025/01/02/IMG_1.MOV'
    _clip(os.path.join(cat.target_directory, clip_rel))
    clip = _add_file(cat, clip_rel, duration=2.0)
    _group(cat, still, clip)

    summary = migrate.migrate_catalog(SimpleNamespace(name='t', target_directory=cat.target_directory))
    assert summary['secondary'] == 1
    assert summary['proxied'] == summary['passthrough'] == summary['posters'] == 0
    assert _alts(cat, clip) == {}                       # nothing made, nothing recorded


@needs_ffmpeg
def test_a_passthrough_video_with_a_poster_gets_its_link(catalog, migrate):  # noqa: F811
    cat, _ = catalog
    rel = 'Videos/2025/01/02/phone.mp4'
    src = _clip(os.path.join(cat.target_directory, rel))
    fid = _add_file(cat, rel, duration=2.0)
    _add_alt(cat, fid, 'cache/Videos/2025/01/02/phone_poster.jpg',
             'TYPE THUMBNAIL 320', 'video_poster', 320, 320)

    summary = migrate.migrate_catalog(SimpleNamespace(name='t', target_directory=cat.target_directory))
    assert (summary['passthrough'], summary['proxied'], summary['posters']) == (1, 0, 0)
    proxy = _alts(cat, fid).get('video_proxy')
    assert proxy and os.path.samefile(os.path.join(cat.target_directory, proxy), src)

    again = migrate.migrate_catalog(SimpleNamespace(name='t', target_directory=cat.target_directory))
    assert again['skipped'] == 1 and again['passthrough'] == 0     # a re-run does nothing


@needs_ffmpeg
def test_a_grouped_video_that_is_the_primary_is_still_processed(catalog, migrate):  # noqa: F811
    """Only the SECONDARY half is skipped: a group whose primary is the video keeps it."""
    cat, _ = catalog
    rel = 'Videos/2025/01/02/main.mp4'
    _clip(os.path.join(cat.target_directory, rel))
    video = _add_file(cat, rel, duration=2.0)
    other = _add_file(cat, 'Images/2025/01/02/main.jpg')
    _group(cat, video, other, kind='raw_jpeg')

    summary = migrate.migrate_catalog(SimpleNamespace(name='t', target_directory=cat.target_directory))
    assert summary['secondary'] == 0
    assert set(_alts(cat, video)) == {'video_proxy', 'video_poster'}


@needs_ffmpeg
def test_refresh_rebuilds_a_proxy_still_labelled_hdr(catalog, migrate):  # noqa: F811
    """A proxy made before HDR became SDR: full size, so only its labels give
    it away. --refresh-proxies rebuilds it under the same name; an SDR proxy
    at full size is left alone."""
    cat, _ = catalog
    rel = 'Videos/2025/01/02/IMG_1.MOV'
    _hlg_clip(os.path.join(cat.target_directory, rel))
    fid = _add_file(cat, rel, duration=2.0)
    proxy_rel = 'cache/Videos/2025/01/02/IMG_1_proxy.mp4'
    _add_alt(cat, fid, proxy_rel, 'VIDEO PROXY MP4 720P', 'video_proxy', 640, 360)
    _add_alt(cat, fid, 'cache/Videos/2025/01/02/IMG_1_poster.jpg',
             'TYPE THUMBNAIL 320', 'video_poster', 320, 320)
    proxy = os.path.join(cat.target_directory, proxy_rel)
    _hlg_clip(proxy, pix_fmt='yuv420p')               # 8-bit, HLG labels: the old bug
    ns = SimpleNamespace(name='t', target_directory=cat.target_directory)

    dry = migrate.migrate_catalog(ns, dry_run=True, refresh=True)
    assert dry['refreshed'] == 1 and _stream(proxy)['color_transfer'] == 'arib-std-b67'

    summary = migrate.migrate_catalog(ns, refresh=True)
    assert summary['refreshed'] == 1 and summary['failed'] == 0
    assert _alts(cat, fid)['video_proxy'] == proxy_rel  # same name: albums keep it
    s = _stream(proxy)
    assert (s['color_primaries'], s['color_transfer'], s['pix_fmt']) == \
        ('bt709', 'bt709', 'yuv420p')

    again = migrate.migrate_catalog(ns, refresh=True)
    assert again['refreshed'] == 0                      # now SDR, and full size
