#!/usr/bin/env python3
"""
migrate_reclassify_raw.py
=========================
Put RAW photos that were filed as "other files" where photos go.

documentation/specs/fix-raw-import-spec.md section 8.

Before the fix, eight separate extension lists disagreed, so a Pentax .pef or a
Samsung .srw was imported as "not a photo" - filed in Others/, never dated from
its EXIF, never rendered, never paired with its JPG - and a Fujifilm .raf was
rendered and then filed in Others/ and left out of Photos. For each catalog:

  1. find live RAW files (media_types.RAW_EXTENSIONS) filed under Others/, or
     dated only by the file's clock;
  2. re-read the date with ExifTool where the stored one came from the file's
     clock ('filesystem' / 'system' / none); a date a person or a folder gave
     is kept;
  3. move the file into Images/YYYY/MM/DD/ (by its date), same name, ' (2)' on
     a clash, and record a file_operations row ('reclassify') so the move can be
     traced and reversed;
  4. pair RAW+JPG files with migrate_group_raw_jpeg.py, which now knows every
     RAW format;
  5. render the photos still without a viewable copy (migrate_build_missing_
     previews.py) - a RAW nothing can preview is reported, not failed.

DRY RUN BY DEFAULT. --apply changes things. Safe to run twice: a file already
in Images/ with an EXIF date is not selected again.

    python /app/migrate_reclassify_raw.py                  # dry run, every catalog
    python /app/migrate_reclassify_raw.py --catalog-id 3 --apply
"""

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, 'workflows'))

import media_types  # noqa: E402
from migrate_build_missing_previews import original_root, render_missing  # noqa: E402

CLOCK_SOURCES = (None, '', 'filesystem', 'system')


def _resolve(stored, root):
    return stored if not stored or os.path.isabs(stored) else os.path.join(root, stored)


def exif_datetime(path):
    """ISO date from the file's EXIF via ExifTool, with its offset when known; or None."""
    try:
        out = subprocess.run(
            ['exiftool', '-j', '-n', '-DateTimeOriginal', '-CreateDate',
             '-OffsetTimeOriginal', '-OffsetTime', path],
            capture_output=True, text=True, timeout=60).stdout
        data = json.loads(out)[0] if out.strip() else {}
    except Exception:
        return None
    raw = data.get('DateTimeOriginal') or data.get('CreateDate')
    if not raw or not isinstance(raw, str) or raw.startswith('0000'):
        return None
    try:
        date, time = raw.strip()[:19].split(' ')
        iso = f"{date.replace(':', '-')}T{time}"
    except ValueError:
        return None
    offset = data.get('OffsetTimeOriginal') or data.get('OffsetTime')
    if isinstance(offset, str) and len(offset) == 6 and offset[0] in '+-':
        iso += offset
    return iso


def _unique(directory, name):
    candidate = os.path.join(directory, name)
    stem, ext = os.path.splitext(name)
    n = 2
    while os.path.exists(candidate):
        candidate = os.path.join(directory, f'{stem} ({n}){ext}')
        n += 1
    return candidate


def candidates(conn):
    raws = ','.join(f"'{t}'" for t in sorted(media_types.RAW_EXTENSIONS))
    return [dict(r) for r in conn.execute(f'''
        SELECT id, file_path, file_name, master_datetime, master_datetime_source
          FROM file_contents
         WHERE removed_at IS NULL AND LOWER(file_type) IN ({raws})
           AND (file_path LIKE 'Others/%' OR file_path LIKE '%/Others/%'
                OR master_datetime_source IS NULL
                OR master_datetime_source IN ('', 'filesystem', 'system'))
         ORDER BY id''')]


def reclassify_catalog(catalog, target_dir, apply=False, log=print):
    db_path = os.path.join(target_dir, 'workflow_results.db')
    root = original_root(catalog, target_dir)
    summary = {'found': 0, 'moved': 0, 're_dated': 0, 'missing_original': 0, 'ids': []}
    conn = sqlite3.connect(db_path, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout=60000')
    try:
        rows = candidates(conn)
        summary['found'] = len(rows)
        for r in rows:
            src = _resolve(r['file_path'], root)
            if not src or not os.path.exists(src):
                summary['missing_original'] += 1
                log(f'  {r["id"]} {r["file_name"]}: original missing, left alone')
                continue
            summary['ids'].append(r['id'])
            date, source = r['master_datetime'], r['master_datetime_source']
            if source in CLOCK_SOURCES:
                found = exif_datetime(src)
                if found:
                    date, source = found, 'exif'
            in_others = os.path.normpath(src).startswith(os.path.join(os.path.normpath(target_dir),
                                                                      'Others') + os.sep)
            dest = src
            if in_others:
                d = (date or '')[:10]
                y, m, dd = (d.split('-') + ['', '', ''])[:3] if len(d) == 10 else ('', '', '')
                if not (y.isdigit() and m.isdigit() and dd.isdigit()):
                    log(f'  {r["id"]} {r["file_name"]}: no usable date, moved under Images/ undated')
                    folder = os.path.join(target_dir, 'Images', 'undated')
                else:
                    folder = os.path.join(target_dir, 'Images', y, m, dd)
                dest = _unique(folder, os.path.basename(src))
            verb = 'move' if dest != src else 'keep'
            log(f'  {r["id"]} {r["file_name"]}: {verb}'
                + (f' -> {os.path.relpath(dest, target_dir)}' if dest != src else '')
                + (f'; date {date} from EXIF' if source == 'exif' and r['master_datetime_source'] != 'exif'
                   else ''))
            if not apply:
                if dest != src:
                    summary['moved'] += 1
                if source == 'exif' and r['master_datetime_source'] != 'exif':
                    summary['re_dated'] += 1
                continue
            fields = {}
            if dest != src:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.move(src, dest)
                fields['file_path'] = os.path.relpath(dest, target_dir) \
                    if not os.path.isabs(r['file_path']) else dest
                fields['file_name'] = os.path.basename(dest)
                summary['moved'] += 1
            if source == 'exif' and r['master_datetime_source'] != 'exif':
                fields['master_datetime'] = date
                fields['master_datetime_source'] = 'exif'
                summary['re_dated'] += 1
            if fields:
                sets = ', '.join(f'{k} = ?' for k in fields)
                conn.execute(f'UPDATE file_contents SET {sets} WHERE id = ?',
                             (*fields.values(), r['id']))
                conn.execute(
                    "INSERT INTO file_operations (execution_id, file_id, operation_type, "
                    "source_path, target_path, status, details) VALUES (NULL, ?, 'reclassify', "
                    "?, ?, 'success', ?)",
                    (r['id'], src, dest, json.dumps({'reason': 'RAW photo filed as an other file',
                                                     'fields': fields})))
                conn.commit()
    finally:
        conn.close()
    return summary


def main(argv=None):
    from catalog import Catalog
    from migration_utils import resolve_catalog_dir
    import migrate_group_raw_jpeg
    parser = argparse.ArgumentParser(description='File RAW photos as photos, not other files.')
    parser.add_argument('--catalog-id', type=int)
    parser.add_argument('--apply', action='store_true', help='make the changes (default: dry run)')
    parser.add_argument('--catalogs-root')
    args = parser.parse_args(argv)
    if shutil.which('exiftool') is None:
        print('exiftool is not installed here. Run it in the backend container:\n'
              '    podman exec workflow-backend python /app/migrate_reclassify_raw.py',
              file=sys.stderr)
        return 1
    catalogs = [Catalog.get_by_id(args.catalog_id)] if args.catalog_id else Catalog.get_all()
    if args.catalog_id and not catalogs[0]:
        print(f'Error: catalog {args.catalog_id} not found.', file=sys.stderr)
        return 1
    dry = not args.apply
    for cat in catalogs:
        target = resolve_catalog_dir(cat, args.catalogs_root) if cat.target_directory else None
        if not target or not os.path.exists(os.path.join(target, 'workflow_results.db')):
            print(f"\nCatalog '{cat.name}': not reachable from here, skipped.")
            continue
        print(f"\nCatalog '{cat.name}' (id={cat.id}){' - DRY RUN' if dry else ''}")
        s = reclassify_catalog(cat, target, apply=args.apply)
        print(f"  RAW files to fix: {s['found']} · {'would move' if dry else 'moved'} "
              f"{s['moved']} · {'would re-date' if dry else 're-dated'} {s['re_dated']} · "
              f"original missing: {s['missing_original']}")
        if not s['ids']:
            continue
        print('  Pairing RAW+JPG files:')
        migrate_group_raw_jpeg.migrate_catalog(cat, dry_run=dry, catalogs_root=args.catalogs_root)
        p = render_missing(cat, target, s['ids'], dry_run=dry)
        print(f"  Viewable copies {'to build' if dry else 'built'}: "
              f"{p['found'] if dry else p['rendered']}"
              + ('' if dry else f" · no preview possible: {p['not_renderable']} · failed: {p['failed']}"))
        for fid, name, why in p['problems'][:100]:
            print(f'    {fid} {name}: {why}')
        if s['re_dated'] and not dry:
            print('  Some dates changed: run Create Events so these photos join the right events.')
    if dry:
        print('\nDry run: nothing was changed. Run again with --apply to make these changes.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
