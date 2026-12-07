#!/usr/bin/env python3
"""
What the player API must and must not serve (player-api.mjs).

    documentation/specs/player-api-spec.md, section 14

Built like test_deployment_routes.py: a catalogs root made of plain files and
symlinks, server.mjs started against it, plain urllib. No backend, no database.

Run directly:  python systems/album-gallery/test_player_api_routes.py
Or under pytest.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

from test_deployment_routes import _HASH, _JPEG, _PASSWORD  # noqa: E402

_SERVER = os.path.join(_HERE, 'server.mjs')
_PORT = int(os.environ.get('PLAYER_API_TEST_PORT', '3189'))
_BASE = f'http://127.0.0.1:{_PORT}'
_API = '/api/v1'


# ── The fixture ───────────────────────────────────────────────────────────────

def _photo(fid, stem, w, h, rungs=(), when=None, thumb=True):
    """A manifest image entry; `rungs` are (rung, width, height) display sources."""
    entry = {'file_id': fid, 'file_name': f'{stem}.jpg', 'position': fid,
             'alt_path': f'{stem}_alt.jpg', 'media_type': 'image', 'video_path': None,
             'poster_path': None, 'width': w, 'height': h, 'datetime': when,
             'tags': [], 'people': ['Ana'] if fid == 1 else [], 'location': None}
    if rungs:
        entry['sources'] = [{'rung': r, 'path': f'{stem}_alt_{r}.jpg', 'width': rw, 'height': rh}
                            for r, rw, rh in rungs]
    if thumb:
        entry['thumbnails'] = [{'rung': 'thumb320', 'path': f'{stem}_thumb_320.jpg', 'size': 320}]
    return entry


def _section10_photos(base_id=0):
    return [
        _photo(base_id + 1, 'land', 1200, 800,
               [('1200', 1200, 800), ('2048', 2048, 1365), ('2560', 2560, 1707)],
               when='2025-01-03T10:00:00'),
        _photo(base_id + 2, 'port', 800, 1200,
               [('1200', 800, 1200), ('2048', 1365, 2048), ('2560', 1707, 2560)],
               when='2025-01-01T09:00:00'),
        _photo(base_id + 3, 'plain', 1200, 900, when=None, thumb=False),
    ]


_SECTION11_PHOTOS = [
    {'file_id': 4, 'file_name': 'clip.mp4', 'position': 1, 'media_type': 'video',
     'alt_path': 'clip_poster.jpg', 'poster_path': 'clip_poster.jpg',
     'video_path': 'clip_proxy.mp4', 'duration_seconds': 42.5, 'width': 1280, 'height': 720,
     'datetime': '2025-01-02T12:00:00', 'tags': [], 'people': [], 'location': 'Lima'},
    {'file_id': 5, 'file_name': 'old.mov', 'position': 2, 'media_type': 'video',
     'alt_path': 'old_poster.jpg', 'poster_path': 'old_poster.jpg', 'video_path': None,
     'duration_seconds': None, 'width': 640, 'height': 360,
     'datetime': '2025-01-02T13:00:00', 'tags': [], 'people': [], 'location': None},
    {'file_id': 6, 'file_name': 'broken.jpg', 'position': 3, 'media_type': 'image',
     'alt_path': None, 'video_path': None, 'poster_path': None, 'width': None, 'height': None,
     'datetime': None, 'tags': [], 'people': [], 'location': None},
]

_FILES = ['land_alt.jpg', 'land_alt_1200.jpg', 'land_alt_2048.jpg', 'land_alt_2560.jpg',
          'land_thumb_320.jpg', 'port_alt.jpg', 'port_alt_1200.jpg', 'port_alt_2048.jpg',
          'port_alt_2560.jpg', 'port_thumb_320.jpg', 'plain_alt.jpg',
          'clip_poster.jpg', 'old_poster.jpg', 'clip_proxy.mp4']


def _write_album(cache, folder, manifest, section_files):
    album = os.path.join(cache, 'Albums', folder)
    images = os.path.join(cache, 'Images')
    os.makedirs(album, exist_ok=True)
    os.makedirs(images, exist_ok=True)
    for name in _FILES:
        real = os.path.join(images, name)
        if not os.path.exists(real):
            with open(real, 'wb') as fh:
                fh.write(b'\x00\x00\x00\x18ftypmp42' if name.endswith('.mp4') else _JPEG)
        link = os.path.join(album, name)
        if not os.path.lexists(link):
            os.symlink(os.path.join('..', '..', 'Images', name), link)
    with open(os.path.join(album, 'album.json'), 'w') as fh:
        json.dump(manifest, fh)
    for name, photos in section_files.items():
        with open(os.path.join(album, name), 'w') as fh:
            json.dump({'section_id': int(re.findall(r'\d+', name)[0]), 'photos': photos}, fh)


def _write_deployment(cache, slug, folders, locked=False, epoch=None, **meta):
    dep = os.path.join(cache, 'Deployments', slug)
    os.makedirs(dep, exist_ok=True)
    for folder in folders:
        os.symlink(os.path.join('..', '..', 'Albums', folder), os.path.join(dep, folder))
    with open(os.path.join(dep, 'albums.json'), 'w') as fh:
        json.dump(folders, fh)
    body = {'slug': slug, 'name': f'{slug} gallery', 'description': 'Holidays',
            'requires_password': locked, 'enabled': True,
            'albums': [{'folder': f, 'title': f'Album {f}', 'photo_count': 6} for f in folders],
            'generated_at': '2026-11-10T16:41:23Z'}
    body.update(meta)
    with open(os.path.join(dep, 'deployment.json'), 'w') as fh:
        json.dump(body, fh)
    if locked:
        _write_auth(dep, epoch)
    return dep


def _write_auth(dep, epoch=None):
    path = os.path.join(dep, '.auth.json')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as fh:
        json.dump({'password_hash': _HASH, **({'epoch': epoch} if epoch is not None else {})}, fh)


_ALBUM_1 = {
    'format': 2, 'id': 1, 'name': 'Trip', 'description': 'A trip',
    'categories': [{'id': 1, 'parent_id': None, 'name': 'Day two', 'position': 1}],
    'sections': [
        # Position 1 but inside a category: the root's own sections come first.
        {'id': 11, 'name': 'Videos', 'description': None, 'position': 1, 'category_id': 1,
         'cover': None, 'photo_count': 3, 'renderable_count': 2, 'tags': [],
         'photos_file': 'section-11.json'},
        {'id': 10, 'name': 'Day one', 'description': None, 'position': 2, 'category_id': None,
         'cover': {'file_id': 1, 'alt_path': 'land_alt.jpg', 'width': 1200, 'height': 800,
                   'thumb_path': 'land_thumb_320.jpg'},
         'photo_count': 3, 'renderable_count': 3, 'tags': [], 'photos_file': 'section-10.json'},
    ],
}

# The same photos as section 10, the way a bundle packed before format 2 has them.
_ALBUM_2_FORMAT_1 = {
    'id': 2, 'name': 'Old', 'description': None,
    'sections': [{'id': 20, 'name': 'Day one', 'position': 1, 'photos': _section10_photos(20)}],
}


def build_fixture(root):
    catalogs = {}
    for catalog in ('family', 'work', 'home'):
        cache = os.path.join(root, f'{catalog}-dir', 'cache')
        _write_album(cache, '00001', _ALBUM_1,
                     {'section-10.json': _section10_photos(), 'section-11.json': _SECTION11_PHOTOS})
        _write_album(cache, '00002', _ALBUM_2_FORMAT_1, {})
        catalogs[catalog] = f'{catalog}-dir'
        with open(os.path.join(root, catalog + '-dir', 'workflow_results.db'), 'w') as fh:
            fh.write('not a gallery asset')

    family = os.path.join(root, 'family-dir', 'cache')
    _write_deployment(family, 'summer-2019', ['00001', '00002'])
    _write_deployment(family, 'small', ['00001'], packed_rungs=['1200', 'thumb320'])
    _write_deployment(family, 'old-trip', ['00001'], enabled=False)
    _write_deployment(os.path.join(root, 'work-dir', 'cache'), 'summer-2019', ['00001'],
                      locked=True)
    home = os.path.join(root, 'home-dir', 'cache')
    _write_deployment(home, 'summer-2019', ['00001'], locked=True)
    _write_deployment(home, 'epoch-test', ['00001'], locked=True, epoch=1)
    _write_deployment(home, 'throttle-me', ['00001'], locked=True)

    with open(os.path.join(root, 'catalogs.json'), 'w') as fh:
        json.dump(catalogs, fh)


# ── HTTP ──────────────────────────────────────────────────────────────────────

def request(path, method='GET', payload=None, headers=None):
    data = json.dumps(payload).encode() if payload is not None else None
    hdrs = dict(headers or {})
    if data:
        hdrs['Content-Type'] = 'application/json'
    req = urllib.request.Request(_BASE + path, data=data, headers=hdrs, method=method)
    try:
        response = urllib.request.urlopen(req, timeout=10)
        return response.status, response.read(), dict(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


def get_json(path, headers=None):
    status, body, hdrs = request(path, headers=headers)
    try:
        return status, json.loads(body), hdrs
    except ValueError:
        return status, None, hdrs


def token_for(dep, password=_PASSWORD):
    status, body, headers = request(f'{dep}{_API}/session', 'POST', {'password': password})
    data = json.loads(body)
    return status, data, headers


def bearer(token):
    return {'Authorization': f'Bearer {token}'}


def playlist(dep, query='', headers=None):
    return get_json(f'{dep}{_API}/playlist{query}', headers)


def by_file(items):
    return {item['id'].split(':')[-1]: item for item in items}


class Gallery:
    def __enter__(self):
        self.root = tempfile.mkdtemp(prefix='player-api-test-')
        build_fixture(self.root)
        self.proc = subprocess.Popen(
            ['node', _SERVER],
            env=dict(os.environ, CATALOGS_ROOT=self.root, PORT=str(_PORT),
                     ALBUM_SESSION_SECRET='fixed-key-so-the-test-is-deterministic',
                     GALLERY_REVISION='c0ffee1', AIRLOCK_SERVER_NAME='Test Mac',
                     ALBUM_STATE_DIR=os.path.join(self.root, 'state')),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                request('/health')
                return self
            except Exception:
                time.sleep(0.05)
        raise RuntimeError('the gallery did not start')

    def __exit__(self, *exc):
        self.proc.terminate()
        self.proc.wait(timeout=10)
        shutil.rmtree(self.root, ignore_errors=True)


_GALLERY = None
FAMILY = '/d/family/summer-2019'
WORK = '/d/work/summer-2019'
HOME = '/d/home/summer-2019'


# ── The checks ────────────────────────────────────────────────────────────────

def check_health_reports_the_api_version(fail):
    _, body, _ = get_json('/health')
    if body.get('player_api') != 1:
        fail(f'/health should report player_api 1, got {body.get("player_api")!r}')


def check_info_on_a_locked_deployment_reveals_only_name_and_lock(fail):
    status, body, _ = get_json(f'{WORK}{_API}/info')
    if status != 200 or body.get('locked') is not True or body.get('requires_password') is not True:
        fail(f'locked info should be 200 and locked, got {status} {body}')
        return
    allowed = {'api', 'version', 'slug', 'name', 'requires_password', 'locked',
               'gallery_revision', 'capabilities'}
    if set(body) - allowed:
        fail(f'locked info must not reveal more than its name: extra {sorted(set(body) - allowed)}')
    if body.get('api') != 'airlock-player' or body.get('version') != 1:
        fail(f'info must name the API: {body}')


def check_info_on_a_public_deployment_is_open(fail):
    status, body, _ = get_json(f'{FAMILY}{_API}/info')
    if status != 200 or body.get('locked') is not False or body.get('description') != 'Holidays':
        fail(f'public info should be open with its description, got {status} {body}')


def check_a_locked_deployment_gates_the_api(fail):
    for route in ('/albums', '/albums/00001', '/playlist'):
        status, body, _ = get_json(f'{WORK}{_API}{route}')
        if status != 401 or (body or {}).get('error') != 'password_required':
            fail(f'{route} must be 401 password_required without a token, got {status} {body}')


def check_the_token_opens_the_api_as_bearer_and_as_cookie(fail):
    status, data, headers = token_for(WORK)
    if status != 200 or not data.get('token') or not data.get('expires_at'):
        fail(f'the right password must give a token, got {status} {data}')
        return
    if data.get('cookie_name') != 'sb_album_work_summer_2019':
        fail(f'cookie_name should be the gallery cookie, got {data.get("cookie_name")!r}')
    if 'sb_album_work_summer_2019=' not in headers.get('Set-Cookie', ''):
        fail('POST /session must also set the gallery cookie')
    token = data['token']
    if len(token.split('|')) != 4:
        fail(f'an epoch-0 deployment issues the 4-part value, got {token!r}')
    cookie = {'Cookie': f'sb_album_work_summer_2019={token}'}
    for route in ('/albums', '/playlist'):
        for label, hdrs in (('bearer', bearer(token)), ('cookie', cookie)):
            status, _, _ = get_json(f'{WORK}{_API}{route}', hdrs)
            if status != 200:
                fail(f'{route} with the token as {label} should be 200, got {status}')


def check_the_token_opens_the_media_route(fail):
    _, data, _ = token_for(WORK)
    token = data['token']
    for label, hdrs in (('bearer', bearer(token)),
                        ('cookie', {'Cookie': f'sb_album_work_summer_2019={token}'})):
        status, body, _ = request(f'{WORK}/albums/00001/land_alt.jpg', headers=hdrs)
        if status != 200 or not body.startswith(b'\xff\xd8'):
            fail(f'media with the token as {label} should be 200, got {status}')
    status, _, _ = request(f'{WORK}/albums/00001/land_alt.jpg')
    if status != 401:
        fail(f'media without a token must stay 401, got {status}')


def check_a_token_does_not_travel(fail):
    _, data, _ = token_for(WORK)
    token = data['token']
    # The same slug in another catalog, and another deployment in no catalog at all.
    for dep in (HOME, '/d/home/epoch-test'):
        status, _, _ = get_json(f'{dep}{_API}/playlist', bearer(token))
        if status != 401:
            fail(f'a token for work/summer-2019 must open nothing on {dep}, got {status}')
    forged = token.replace('work', 'home', 1)
    status, _, _ = get_json(f'{HOME}{_API}/playlist', bearer(forged))
    if status != 401:
        fail(f'a token with its catalog edited must be rejected, got {status}')


def check_a_wrong_password_is_refused(fail):
    status, data, headers = token_for(WORK, 'wrong')
    if status != 401 or data.get('error') != 'wrong_password' or 'Set-Cookie' in headers:
        fail(f'a wrong password must be 401 wrong_password with no cookie, got {status} {data}')


def check_a_public_deployment_gives_a_token_anyway(fail):
    status, data, _ = token_for(FAMILY, '')
    if status != 200 or not data.get('token'):
        fail(f'a public deployment should still answer /session with a token, got {status} {data}')


def check_session_shares_the_login_throttle(fail):
    dep = '/d/home/throttle-me'
    for i in range(10):
        if i % 2:
            request(f'{dep}/login', 'POST', {'password': 'nope'})
        else:
            request(f'{dep}{_API}/session', 'POST', {'password': 'nope'})
    status, data, headers = token_for(dep)
    if status != 429 or data.get('error') != 'too_many_attempts' or 'Retry-After' not in headers:
        fail(f'10 failures across /login and /session must throttle both, got {status} {data}')
    status, _, _ = request(f'{dep}/login', 'POST', {'password': _PASSWORD})
    if status != 429:
        fail(f'/login must be throttled by /session failures too, got {status}')


def check_a_changed_epoch_signs_out_old_sessions(fail):
    dep = '/d/home/epoch-test'
    _, data, _ = token_for(dep)
    token = data['token']
    if len(token.split('|')) != 5 or token.split('|')[3] != '1':
        fail(f'an epoch-1 deployment issues a 5-part value carrying 1, got {token!r}')
    status, _, _ = get_json(f'{dep}{_API}/albums', bearer(token))
    if status != 200:
        fail(f'the fresh token should work, got {status}')
    _write_auth(os.path.join(_GALLERY.root, 'home-dir', 'cache', 'Deployments', 'epoch-test'),
                epoch=2)
    status, _, _ = get_json(f'{dep}{_API}/albums', bearer(token))
    if status != 401:
        fail(f'a password change (epoch 2) must sign out the epoch-1 token, got {status}')
    status, _, _ = request(f'{dep}/albums/00001/land_alt.jpg', headers=bearer(token))
    if status != 401:
        fail(f'... on the media route too, got {status}')
    _, fresh, _ = token_for(dep)
    status, _, _ = get_json(f'{dep}{_API}/albums', bearer(fresh['token']))
    if status != 200:
        fail(f'a session issued after the change should work, got {status}')


def check_albums_lists_covers_and_counts(fail):
    status, body, _ = get_json(f'{FAMILY}{_API}/albums')
    if status != 200 or [a['folder'] for a in body.get('albums', [])] != ['00001', '00002']:
        fail(f'/albums should list both albums in albums.json order, got {status} {body}')
        return
    first = body['albums'][0]
    expect = {'title': 'Album 00001', 'photo_count': 6, 'video_count': 2, 'section_count': 2}
    got = {k: first.get(k) for k in expect}
    if got != expect:
        fail(f'album 00001 summary: expected {expect}, got {got}')
    cover = first.get('cover') or {}
    if cover.get('image') != '../../albums/00001/land_alt.jpg':
        fail(f'the cover should be the first section with one, relative: {cover}')
    elif not _resolves_to_jpeg(f'{FAMILY}{_API}/albums', cover['image']):
        fail('the album cover URL must resolve to the image')
    if not body.get('revision'):
        fail('/albums must carry a revision')


def check_one_album_nests_categories_without_photos(fail):
    status, body, _ = get_json(f'{FAMILY}{_API}/albums/00001')
    if status != 200:
        fail(f'/albums/00001 should be 200, got {status}')
        return
    if [s['id'] for s in body['sections']] != [10]:
        fail(f'the root should hold section 10 only, got {[s["id"] for s in body["sections"]]}')
    cats = body.get('categories') or []
    if len(cats) != 1 or cats[0].get('name') != 'Day two' \
            or [s['id'] for s in cats[0]['sections']] != [11]:
        fail(f'category "Day two" should hold section 11, got {cats}')
    if 'photos' in json.dumps(body).replace('photo_count', ''):
        fail('an album projection must not carry photos')
    sec = cats[0]['sections'][0] if cats else {}
    if (sec.get('video_count'), sec.get('renderable_count')) != (2, 2):
        fail(f'section 11 counts: {sec}')
    cover = body['sections'][0].get('cover') or {}
    if cover.get('image') != '../../../albums/00001/land_alt.jpg':
        fail(f'a cover under /albums/<folder> is one level deeper: {cover}')
    elif not _resolves_to_jpeg(f'{FAMILY}{_API}/albums/00001', cover['image']):
        fail('that cover URL must resolve to the image')
    status, _, _ = get_json(f'{FAMILY}{_API}/albums/00009')
    if status != 404:
        fail(f'an album not in albums.json must be 404, got {status}')


def check_a_format_1_album_reads_like_format_2(fail):
    _, body, _ = get_json(f'{FAMILY}{_API}/albums/00002')
    if [s['id'] for s in body.get('sections', [])] != [20] or body['sections'][0]['photo_count'] != 3:
        fail(f'a format-1 album should become sections with counts: {body}')
    _, two, _ = playlist(FAMILY, '?sections=10')
    _, one, _ = playlist(FAMILY, '?sections=20')

    def shape(items):
        return [(i['media_type'], i['url'].rsplit('/', 1)[-1], i['width'], i['height'])
                for i in items]
    if shape(two['items']) != shape(one['items']):
        fail(f'format 1 and 2 should give the same playlist:\n{shape(one["items"])}\n'
             f'{shape(two["items"])}')


def _resolves_to_jpeg(route, relative):
    url = urllib.parse.urljoin(_BASE + route, relative)
    status, body, _ = request(url[len(_BASE):])
    return status == 200 and body.startswith(b'\xff\xd8')


def check_playlist_urls_resolve_against_the_playlist(fail):
    _, body, _ = playlist(FAMILY)
    for item in body['items']:
        for key in ('url', 'fallback_url', 'poster_url', 'thumb_url'):
            rel = item.get(key)
            if not rel:
                continue
            if rel.startswith('/') or '://' in rel:
                fail(f'{key} must be relative, got {rel}')
                continue
            url = urllib.parse.urljoin(_BASE + f'{FAMILY}{_API}/playlist', rel)
            status, _, _ = request(url[len(_BASE):])
            if status != 200:
                fail(f'{item["id"]} {key} {rel} resolves to {url}, which is {status}')


def check_playlist_album_order_and_skips(fail):
    _, body, _ = playlist(FAMILY, '?albums=00001')
    ids = [i['id'] for i in body['items']]
    expect = ['00001:10:1', '00001:10:2', '00001:10:3', '00001:11:4', '00001:11:5']
    if ids != expect:
        fail(f'album order is root sections, then categories: expected {expect}, got {ids}')
    if (body.get('total'), body.get('skipped')) != (5, 1):
        fail(f'total 5 and 1 skipped (the entry with nothing), got {body.get("total")}, '
             f'{body.get("skipped")}')


def check_videos_carry_url_poster_and_duration(fail):
    _, body, _ = playlist(FAMILY, '?albums=00001')
    items = by_file(body['items'])
    video = items.get('4', {})
    want = {'media_type': 'video', 'url': '../../albums/00001/clip_proxy.mp4',
            'poster_url': '../../albums/00001/clip_poster.jpg', 'duration_seconds': 42.5,
            'width': 1280, 'height': 720}
    got = {k: video.get(k) for k in want}
    if got != want:
        fail(f'a playable video: expected {want}, got {got}')
    if video.get('caption', {}).get('location') != 'Lima':
        fail(f'captions should carry the location: {video.get("caption")}')
    poster_only = items.get('5', {})
    if poster_only.get('media_type') != 'image' or poster_only.get('unplayable_video') is not True:
        fail(f'a video with only a poster becomes a marked image: {poster_only}')


def check_image_choice_follows_the_screen(fail):
    cases = [('', 'land_alt_2048.jpg', 'port_alt_1200.jpg'),
             ('&screen=1920', 'land_alt_2048.jpg', 'port_alt_1200.jpg'),
             ('&screen=3840', 'land_alt_2560.jpg', 'port_alt_2560.jpg'),
             ('&screen=1280', 'land_alt_1200.jpg', 'port_alt_1200.jpg')]
    for query, land, port in cases:
        _, body, _ = playlist(FAMILY, f'?sections=10{query}')
        items = by_file(body['items'])
        got = (items['1']['url'].rsplit('/', 1)[-1], items['2']['url'].rsplit('/', 1)[-1])
        if got != (land, port):
            fail(f'screen {query or "default"}: expected {(land, port)}, got {got}')
    plain = by_file(playlist(FAMILY, '?sections=10')[1]['items'])['3']
    if plain['url'] != '../../albums/00001/plain_alt.jpg' or plain['width'] != 1200:
        fail(f'a photo with no sources uses alt_path: {plain}')
    _, body, _ = playlist('/d/family/small', '?screen=3840')
    land = by_file(body['items'])['1']
    if land['url'].rsplit('/', 1)[-1] != 'land_alt_1200.jpg' or land['width'] != 1200:
        fail(f'only packed rungs may be chosen (packed 1200): {land}')
    if land.get('fallback_url') != '../../albums/00001/land_alt.jpg':
        fail(f'fallback_url is alt_path: {land.get("fallback_url")}')


def check_media_filter(fail):
    _, images, _ = playlist(FAMILY, '?albums=00001&media=images')
    _, videos, _ = playlist(FAMILY, '?albums=00001&media=videos')
    if sorted(by_file(images['items'])) != ['1', '2', '3']:
        fail(f'media=images: {sorted(by_file(images["items"]))}')
    if sorted(by_file(videos['items'])) != ['4', '5']:
        fail(f'media=videos: {sorted(by_file(videos["items"]))}')


def check_date_order_puts_undated_last(fail):
    _, body, _ = playlist(FAMILY, '?albums=00001&order=date')
    files = [i['id'].split(':')[-1] for i in body['items']]
    if files != ['2', '4', '5', '1', '3']:
        fail(f'date order: expected 2,4,5,1,3 (undated last), got {files}')


def check_shuffle_is_reproducible_and_pages_join(fail):
    _, a, _ = playlist(FAMILY, '?order=shuffle&seed=7')
    _, b, _ = playlist(FAMILY, '?order=shuffle&seed=7')
    if [i['id'] for i in a['items']] != [i['id'] for i in b['items']] or a.get('seed') != 7:
        fail('the same seed must give the same order')
    _, plain, _ = playlist(FAMILY)
    if sorted(i['id'] for i in a['items']) != sorted(i['id'] for i in plain['items']):
        fail('a shuffle must hold the same items as the album order')
    full = [i['id'] for i in a['items']]
    pages, cursor = [], '0'
    while cursor is not None:
        _, page, _ = playlist(FAMILY, f'?order=shuffle&seed=7&limit=3&cursor={cursor}')
        pages.extend(i['id'] for i in page['items'])
        cursor = page.get('next_cursor')
        if len(pages) > 100:
            break
    if pages != full:
        fail(f'pages must join without gaps or repeats: {pages} vs {full}')
    _, random1, _ = playlist(FAMILY, '?order=shuffle')
    if not isinstance(random1.get('seed'), int) or random1['seed'] <= 0:
        fail(f'an unseeded shuffle must echo the seed it used: {random1.get("seed")}')


def check_a_republish_between_pages_is_a_409(fail):
    _, first, _ = playlist(FAMILY, '?limit=2')
    rev = first['revision']
    status, _, _ = playlist(FAMILY, f'?limit=2&cursor=2&revision={rev}')
    if status != 200:
        fail(f'the same revision should page normally, got {status}')
    album_json = os.path.join(_GALLERY.root, 'family-dir', 'cache', 'Albums', '00002', 'album.json')
    data = json.load(open(album_json))
    data['description'] = 'republished'
    time.sleep(0.02)
    with open(album_json + '.tmp', 'w') as fh:
        json.dump(data, fh)
    os.replace(album_json + '.tmp', album_json)
    status, body, _ = playlist(FAMILY, f'?limit=2&cursor=2&revision={rev}')
    if status != 409 or body.get('error') != 'playlist_changed' or body.get('revision') == rev:
        fail(f'a changed album must answer 409 playlist_changed with the new revision, '
             f'got {status} {body}')


def check_an_unchanged_response_is_a_304(fail):
    _, _, headers = get_json(f'{FAMILY}{_API}/albums')
    etag = headers.get('ETag')
    if not etag:
        fail('API responses must carry an ETag')
        return
    status, _, _ = request(f'{FAMILY}{_API}/albums', headers={'If-None-Match': etag})
    if status != 304:
        fail(f'a matching If-None-Match should be 304, got {status}')


def check_bad_parameters_are_400(fail):
    for query in ('?order=random', '?media=photos', '?screen=100', '?limit=0', '?limit=501',
                  '?cursor=-1', '?albums=00009', '?sections=abc', '?seed=x'):
        status, body, _ = playlist(FAMILY, query)
        if status != 400 or (body or {}).get('error') != 'bad_request':
            fail(f'{query} should be 400 bad_request, got {status} {body}')


def check_unknown_api_paths_are_flat_404s(fail):
    for path in (f'{WORK}/api', f'{WORK}/api/', f'{WORK}/api/nope', f'{WORK}/api/v2/info',
                 f'{WORK}{_API}', f'{WORK}{_API}/', f'{FAMILY}{_API}/playlist/',
                 f'{FAMILY}{_API}/albums/00001/extra'):
        status, body, headers = request(path)
        if status != 404 or body.lstrip().startswith(b'<'):
            fail(f'{path} must be a JSON 404, not the SPA: {status} {body[:40]!r}')
    for path in (f'{WORK}{_API}/../../.auth.json', f'{WORK}{_API}/.auth.json',
                 f'{FAMILY}{_API}/%2e%2e/%2e%2e/albums.json'):
        status, body, _ = request(path)
        if status != 404 or b'scrypt' in body:
            fail(f'{path} must be a flat 404, got {status} {body[:40]!r}')


def check_wrong_methods_are_405(fail):
    status, _, headers = request(f'{FAMILY}{_API}/playlist', 'POST', {})
    if status != 405:
        fail(f'POST /playlist should be 405, got {status}')
    status, _, _ = request(f'{FAMILY}{_API}/session')
    if status != 405:
        fail(f'GET /session should be 405, got {status}')


def check_a_disabled_deployment_is_404_everywhere(fail):
    for route in ('/info', '/albums', '/playlist', '/session'):
        method = 'POST' if route == '/session' else 'GET'
        status, _, _ = request(f'/d/family/old-trip{_API}{route}', method,
                               {'password': ''} if method == 'POST' else None)
        if status != 404:
            fail(f'{route} on a disabled deployment must be 404, got {status}')


def check_sign_out_clears_the_cookie(fail):
    status, _, headers = request(f'{WORK}{_API}/session', 'DELETE')
    if status != 200 or 'Max-Age=0' not in headers.get('Set-Cookie', ''):
        fail(f'DELETE /session should clear the cookie, got {status} {headers.get("Set-Cookie")}')


def check_the_image_copies_every_module_server_imports(fail):
    """A Dockerfile that forgets a module builds an image that dies on its first request."""
    imports = set(re.findall(r"from '\./([\w-]+\.mjs)'",
                             open(_SERVER).read() + open(os.path.join(_HERE, 'player-api.mjs')).read()))
    dockerfile = open(os.path.join(_HERE, 'Dockerfile')).read()
    copied = set(re.findall(r'[\w-]+\.mjs', ' '.join(
        line for line in dockerfile.splitlines() if line.strip().startswith('COPY'))))
    missing = imports - copied
    if missing:
        fail(f'the Dockerfile does not COPY {sorted(missing)}')


def check_galleries_lists_this_servers_enabled_deployments(fail):
    status, body, headers = get_json('/api/v1/galleries')
    if status != 200:
        return fail(f'/api/v1/galleries from loopback should be 200, got {status}')
    if body.get('api') != 'airlock-player' or body.get('version') != 1:
        fail(f'wrong envelope: {body}')
    server = body.get('server') or {}
    if not re.fullmatch(r'[0-9a-f]{16}', server.get('id') or '') or server.get('name') != 'Test Mac':
        fail(f'server should carry a 16-hex id and the given name, got {server}')
    paths = [g['path'] for g in body.get('galleries', [])]
    expected = {'/d/family/summer-2019/', '/d/family/small/', '/d/work/summer-2019/',
                '/d/home/summer-2019/', '/d/home/epoch-test/', '/d/home/throttle-me/'}
    if set(paths) != expected:
        fail(f'expected every enabled deployment and no disabled one, got {paths}')
    by_path = {g['path']: g for g in body.get('galleries', [])}
    work = by_path.get('/d/work/summer-2019/', {})
    if work.get('locked') is not True or by_path.get('/d/family/summer-2019/', {}).get('locked') is not False:
        fail('locked should follow .auth.json')
    if work.get('name') != 'summer-2019 gallery' or work.get('catalog') != 'work' or work.get('slug') != 'summer-2019':
        fail(f'name, catalog and slug should come from the deployment, got {work}')
    leaked = {k for g in body.get('galleries', []) for k in g} - {'name', 'catalog', 'slug', 'path', 'locked'}
    if leaked:
        fail(f'the list must say no more than Bonjour does, but also has {sorted(leaked)}')
    if headers.get('Cache-Control') != 'no-store':
        fail(f'the list should not be cached, got {headers.get("Cache-Control")}')


def check_galleries_is_refused_through_the_gateway(fail):
    for header in ({'X-Forwarded-For': '203.0.113.9'}, {'X-Real-IP': '192.168.1.4'},
                   {'Forwarded': 'for=203.0.113.9'}):
        status, body, _ = get_json('/api/v1/galleries', header)
        if status != 404 or 'galleries' in (body or {}):
            fail(f'{header} should get a flat 404, got {status}')


def check_galleries_is_get_only(fail):
    status, _, headers = request('/api/v1/galleries', 'POST', {})
    if status != 405 or headers.get('Allow') != 'GET':
        fail(f'POST /api/v1/galleries should be 405 with Allow: GET, got {status}')


def check_the_server_id_is_kept(fail):
    _, first, _ = get_json('/api/v1/galleries')
    with open(os.path.join(_GALLERY.root, 'state', 'server-id')) as fh:
        kept = fh.read().strip()
    if (first.get('server') or {}).get('id') != kept:
        fail(f'the id served ({first.get("server")}) should be the one kept in the state folder ({kept})')


def check_only_local_addresses_count_as_local(fail):
    script = (
        "import('./gallery-core.mjs').then(m => console.log(JSON.stringify(["
        "'10.20.30.40','172.16.0.1','192.168.0.9','169.254.1.1','127.0.0.1','::1','fe80::1','fd00::5',"
        "'::ffff:192.168.1.4','8.8.8.8','172.32.0.1','2001:db8::1','::ffff:8.8.8.8',''"
        "].map(m.isLocalAddress))))")
    out = subprocess.run(['node', '-e', script], cwd=_HERE, capture_output=True, text=True,
                         env=dict(os.environ, ALBUM_SESSION_SECRET='x')).stdout.strip().splitlines()[-1]
    if json.loads(out) != [True] * 9 + [False] * 5:
        fail(f'isLocalAddress answered {out}')


CHECKS = [value for name, value in sorted(globals().items()) if name.startswith('check_')]


def run():
    global _GALLERY
    failures = []
    with Gallery() as gallery:
        _GALLERY = gallery
        for check in CHECKS:
            problems = []
            check(problems.append)
            label = check.__name__[len('check_'):].replace('_', ' ')
            if problems:
                failures.extend(problems)
                print(f'  FAIL  {label}')
                for problem in problems:
                    print(f'          {problem}')
            else:
                print(f'  PASS  {label}')
    return failures


def _pytest_factory(check):
    def test(player_api_server):
        problems = []
        check(problems.append)
        assert not problems, '; '.join(problems)
    test.__name__ = f'test_{check.__name__[len("check_"):]}'
    return test


try:
    import pytest

    @pytest.fixture(scope='module')
    def player_api_server():
        global _GALLERY
        if shutil.which('node') is None:
            pytest.skip('node is not installed')
        with Gallery() as gallery:
            _GALLERY = gallery
            yield gallery

    for _check in CHECKS:
        globals()[f'test_{_check.__name__[len("check_"):]}'] = _pytest_factory(_check)
except ImportError:
    pass


if __name__ == '__main__':
    if shutil.which('node') is None:
        print('node is not installed; skipping.')
        sys.exit(0)
    _failures = run()
    print()
    print(f'{len(_failures)} check(s) failed' if _failures else 'all checks passed')
    sys.exit(1 if _failures else 0)
