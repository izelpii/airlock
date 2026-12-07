"""
RAW import: one list of image types, RAW is never Others, the preview fallback,
and the two repair scripts (documentation/specs/fix-raw-import-spec.md).

    python -m pytest test_raw_import.py
"""

import io
import os
import re
import sqlite3
import sys

import pytest
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'workflows'))

import media_types  # noqa: E402

KNOWN_RAW = {'.cr3', '.cr2', '.crw', '.nef', '.nrw', '.arw', '.srf', '.sr2', '.raf', '.orf',
             '.rw2', '.pef', '.dng', '.raw', '.rwl', '.srw', '.x3f', '.3fr', '.fff', '.iiq',
             '.mos', '.mrw', '.erf', '.kdc', '.dcr', '.mef', '.gpr'}


# ── one list (spec §7.1, §9) ─────────────────────────────────────────────────

def test_the_sets():
    assert media_types.RAW_EXTENSIONS == KNOWN_RAW
    assert media_types.IMAGE_EXTENSIONS == media_types.BITMAP_EXTENSIONS | KNOWN_RAW
    assert media_types.EXIFTOOL_EXTENSIONS == KNOWN_RAW | {'.heic', '.heif'}
    assert media_types.NEEDS_RENDERED_COPY == KNOWN_RAW | {'.heic', '.heif'}
    assert not media_types.IMAGE_EXTENSIONS & media_types.VIDEO_EXTENSIONS


def test_every_question_reads_media_types():
    from catalog import Catalog
    from lib.utilities import is_image_file, is_raw_file
    from lib import render_once
    for ext in sorted(media_types.IMAGE_EXTENSIONS | media_types.VIDEO_EXTENSIONS
                      | {'.pdf', '.txt', '.svg', '.ico'}):
        name = 'x' + ext
        expect_folder = ('Images' if ext in media_types.IMAGE_EXTENSIONS else
                         'Videos' if ext in media_types.VIDEO_EXTENSIONS else 'Others')
        assert Catalog._get_file_type(None, name) == expect_folder, ext
        assert is_image_file(name) == (ext in media_types.IMAGE_EXTENSIONS), ext
        assert is_raw_file(name) == (ext in media_types.EXIFTOOL_EXTENSIONS), ext
        assert render_once._is_raw(name) == (ext in media_types.RAW_EXTENSIONS), ext


def _quoted_raw_exts(text):
    return set(re.findall(r"""['"](\.(?:%s))['"]""" % '|'.join(e[1:] for e in KNOWN_RAW), text,
                          flags=re.IGNORECASE))


def test_no_private_lists_of_raw_extensions():
    """The guard: no .py file but media_types.py may list RAW extensions."""
    offenders = []
    for dirpath, dirnames, filenames in os.walk(HERE):
        dirnames[:] = [d for d in dirnames if d not in ('venv', 'legacy', '__pycache__',
                                                         'node_modules', 'database')]
        for f in filenames:
            if not f.endswith('.py') or f.startswith('test_') or f == 'media_types.py':
                continue
            path = os.path.join(dirpath, f)
            found = _quoted_raw_exts(open(path, encoding='utf-8', errors='replace').read())
            if len(found) >= 2:
                offenders.append((os.path.relpath(path, HERE), sorted(found)))
    assert offenders == [], offenders


def test_the_frontend_list_matches():
    js = open(os.path.join(HERE, '..', 'frontend', 'src', 'utils', 'mediaTypes.js'),
              encoding='utf-8').read()
    block = js[js.index('RAW_EXTENSIONS = new Set(['):js.index(']);')]
    assert set(re.findall(r"'(\.[a-z0-9]+)'", block)) == media_types.RAW_EXTENSIONS
    assert "[...RAW_EXTENSIONS, '.heic', '.heif']" in js
    # ...and no other frontend file lists RAW extensions
    src = os.path.join(HERE, '..', 'frontend', 'src')
    offenders = []
    for dirpath, _, filenames in os.walk(src):
        for f in filenames:
            if f.endswith('.js') and not f.endswith('.test.js') and f != 'mediaTypes.js':
                text = open(os.path.join(dirpath, f), encoding='utf-8').read()
                if len(set(re.findall(r"'(cr2|cr3|nef|arw|dng|raf|orf|rw2|pef|srw)'", text))) >= 2:
                    offenders.append(f)
    assert offenders == []


def test_the_photos_page_lists_every_photo_type(app_types):
    assert set(app_types) == media_types.IMAGE_EXTENSIONS


@pytest.fixture
def app_types():
    """app._PHOTO_TYPES without importing the whole app."""
    text = open(os.path.join(HERE, 'app.py'), encoding='utf-8').read()
    assert '_PHOTO_TYPES = tuple(sorted(media_types.IMAGE_EXTENSIONS))' in text
    assert "'.raw', '.cr2', '.cr3', '.nef', '.arw', '.dng'" not in text
    return sorted(media_types.IMAGE_EXTENSIONS)


# ── RAW is never Others (§7.4) ───────────────────────────────────────────────

def test_raw_is_always_a_photo():
    from catalog import Catalog
    import io_picture_import_workflow as v1
    for ext in KNOWN_RAW:
        for name in ('x' + ext, 'X' + ext.upper()):
            assert Catalog._get_file_type(None, name) == 'Images', name
            assert v1._kind('/src/' + name) == 'raw', name
            assert media_types.is_media_file(name), name


# ── rendering: the preview fallback (§7.3) ───────────────────────────────────

def _jpeg(w=40, h=20, colour=(200, 10, 10)):
    buf = io.BytesIO()
    Image.new('RGB', (w, h), colour).save(buf, 'JPEG')
    return buf.getvalue()


def test_libraw_refusing_falls_back_to_the_embedded_preview(monkeypatch):
    from lib import render_once
    monkeypatch.setattr(render_once, '_load_raw_libraw',
                        lambda *a: (_ for _ in ()).throw(RuntimeError('unsupported file format')))
    small, big = _jpeg(20, 10), _jpeg(400, 200)

    def fake_exiftool(args, timeout=60):
        if args[:2] == ['-b', '-JpgFromRaw']:
            return big
        if args[:2] == ['-b', '-ThumbnailImage']:
            return small
        if '-Orientation' in args:
            return b'6\n'
        return b''
    monkeypatch.setattr(render_once, '_exiftool', fake_exiftool)
    log = []
    img, size, how = render_once._load_raw('/x/a.x3f', 1200, log)
    assert how == 'embedded preview (exiftool)'
    assert img.size == size == (200, 400)          # the bigger one, turned upright


def test_nothing_to_show_is_a_photo_without_a_preview(monkeypatch, tmp_path):
    from lib import render_once
    monkeypatch.setattr(render_once, '_load_raw_libraw',
                        lambda *a: (_ for _ in ()).throw(RuntimeError('unsupported')))
    monkeypatch.setattr(render_once, '_exiftool', lambda args, timeout=60: b'')
    task = {'id': 1, 'file_id': 1, 'target_path': str(tmp_path / 'a.x3f'), 'target_dir': str(tmp_path),
            'creation_ts': '20200101120000', 'derivative_stem': 'a', 'existing': {}, 'rungs': None}
    r = render_once.render_image_once(task, lambda ts: None)
    assert r['ok'] is False and r['not_renderable'] is True
    assert 'cannot be previewed' in r['error']


# ── the repair scripts (§8, §10) ─────────────────────────────────────────────

from test_photo_dates_batch import app_module, catalog  # noqa: E402,F401


def _row(catalog, rel, ftype, source='filesystem', when='2019-05-04T10:00:00', data=None):
    path = os.path.join(catalog.target_directory, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as fh:
        fh.write(data if data is not None else _jpeg())
    conn = sqlite3.connect(os.path.join(catalog.target_directory, 'workflow_results.db'))
    cur = conn.execute('INSERT INTO file_contents (file_name, file_path, file_type, file_size, '
                       'master_datetime, master_datetime_source, added_at) '
                       'VALUES (?, ?, ?, ?, ?, ?, ?)',
                       (os.path.basename(rel), rel, ftype, os.path.getsize(path), when, source, when))
    conn.commit()
    conn.close()
    return cur.lastrowid


def _patch_render(monkeypatch, name, fn):
    """render_once is loaded as lib.render_once AND workflows.lib.render_once;
    the scripts use the second, the import the first. Patch both."""
    import importlib
    for mod in ('lib.render_once', 'workflows.lib.render_once'):
        monkeypatch.setattr(importlib.import_module(mod), name, fn)


def _db(catalog):
    c = sqlite3.connect(os.path.join(catalog.target_directory, 'workflow_results.db'))
    c.row_factory = sqlite3.Row
    return c


def test_build_missing_previews_renders_what_has_none(app_module, catalog, monkeypatch):
    import migrate_build_missing_previews as mbp
    plain = _row(catalog, 'Images/2019/05/04/a.jpg', '.jpg', source='exif')
    raw = _row(catalog, 'Images/2019/05/04/b.x3f', '.x3f', source='exif', data=b'not really raw')
    _patch_render(monkeypatch, '_exiftool', lambda args, timeout=60: b'')
    dry = mbp.render_missing(catalog, catalog.target_directory, dry_run=True, log=lambda *a: None)
    assert dry['found'] == 2
    s = mbp.render_missing(catalog, catalog.target_directory, log=lambda *a: None)
    assert (s['rendered'], s['not_renderable'], s['failed']) == (1, 1, 0)
    conn = _db(catalog)
    rungs = {r['rung'] for r in conn.execute(
        'SELECT rung FROM alternative_versions WHERE original_file_id = ?', (plain,))}
    assert {'1200', 'thumb72', 'thumb320'} <= rungs
    assert mbp.missing(conn) == [dict(id=raw, file_path='Images/2019/05/04/b.x3f',
                                      file_name='b.x3f', master_datetime='2019-05-04T10:00:00')]
    conn.close()
    again = mbp.render_missing(catalog, catalog.target_directory, log=lambda *a: None)
    assert again['rendered'] == 0                  # a rendered photo is not selected again


def test_reclassify_moves_redates_and_renders(app_module, catalog, monkeypatch):
    import migrate_reclassify_raw as mr
    from lib import render_once
    pef = _row(catalog, 'Others/2026/11/29/IMG_1.pef', '.pef', source='filesystem',
               when='2026-11-29T08:00:00')
    kept = _row(catalog, 'Images/2018/01/02/IMG_2.cr2', '.cr2', source='manual',
                when='2018-01-02T09:00:00')
    other = _row(catalog, 'Others/2026/11/29/notes.txt', '.txt', data=b'hi')
    monkeypatch.setattr(mr, 'exif_datetime', lambda p: '2014-07-04T15:30:00-05:00')
    _patch_render(monkeypatch, '_load_raw_libraw',
                  lambda *a: (_ for _ in ()).throw(RuntimeError('unsupported')))
    _patch_render(monkeypatch, '_exiftool',
                  lambda args, timeout=60: _jpeg(1600, 1000) if '-JpgFromRaw' in args else b'')

    dry = mr.reclassify_catalog(catalog, catalog.target_directory, apply=False, log=lambda *a: None)
    assert (dry['found'], dry['moved'], dry['re_dated']) == (1, 1, 1)
    assert os.path.exists(os.path.join(catalog.target_directory, 'Others/2026/11/29/IMG_1.pef'))

    s = mr.reclassify_catalog(catalog, catalog.target_directory, apply=True, log=lambda *a: None)
    assert (s['moved'], s['re_dated'], s['ids']) == (1, 1, [pef])
    conn = _db(catalog)
    row = conn.execute('SELECT * FROM file_contents WHERE id = ?', (pef,)).fetchone()
    assert row['file_path'] == 'Images/2014/07/04/IMG_1.pef'
    assert (row['master_datetime'], row['master_datetime_source']) == ('2014-07-04T15:30:00-05:00', 'exif')
    assert os.path.exists(os.path.join(catalog.target_directory, 'Images/2014/07/04/IMG_1.pef'))
    op = conn.execute("SELECT * FROM file_operations WHERE operation_type = 'reclassify'").fetchone()
    assert op['file_id'] == pef and op['source_path'].endswith('Others/2026/11/29/IMG_1.pef')
    assert conn.execute('SELECT file_path FROM file_contents WHERE id = ?', (kept,)).fetchone()[0] \
        == 'Images/2018/01/02/IMG_2.cr2'
    assert conn.execute('SELECT file_path FROM file_contents WHERE id = ?', (other,)).fetchone()[0] \
        == 'Others/2026/11/29/notes.txt'
    conn.close()

    import migrate_build_missing_previews as mbp
    p = mbp.render_missing(catalog, catalog.target_directory, s['ids'], log=lambda *a: None)
    assert p['rendered'] == 1, p                    # through the ExifTool preview
    again = mr.reclassify_catalog(catalog, catalog.target_directory, apply=True, log=lambda *a: None)
    assert again['found'] == 0                      # nothing left to fix
