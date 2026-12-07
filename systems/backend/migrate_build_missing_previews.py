#!/usr/bin/env python3
"""
migrate_build_missing_previews.py
=================================
Render the viewable copies of photos that have none.

documentation/specs/fix-raw-import-spec.md section 10.

The import renders what IT placed, and picks up what an earlier interrupted run
of it placed but did not render (import_items). A photo placed any other way -
an older import stopped between moving and rendering, before import_items
existed - is never looked at again, and shows in Photos with no thumbnail. On
2026-11-29 that was 27 Canon CR3 files in one catalog, all from one import
stopped on 2026-10-02.

This finds every live photo that should own derivatives - a primary, or a file
in no RAW+JPG / Live Photo group - and has no 1200 rendering, and renders it
with the same render_once the import and photo edits use. A RAW file nothing
can preview (LibRaw cannot develop it and it carries no embedded preview) is
reported, not failed: it is a photo without a preview.

Safe to run repeatedly: a photo that has its 1200 rendering is not selected.

Usage (in the backend container):
    python /app/migrate_build_missing_previews.py --dry-run
    python /app/migrate_build_missing_previews.py --catalog-id 3
    python /app/migrate_build_missing_previews.py --catalog-id 3 --file-ids 86633,86863
"""

import argparse
import os
import sqlite3
import sys
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, 'workflows'))

import media_types  # noqa: E402


def original_root(catalog, target_dir):
    """file_contents.file_path is relative to source_root in reference mode, else target_dir."""
    if getattr(catalog, 'ingest_mode', None) == 'reference' and getattr(catalog, 'source_root', None):
        return catalog.source_root
    return target_dir


def _resolve(stored, root):
    return stored if not stored or os.path.isabs(stored) else os.path.join(root, stored)


def _creation_ts(master_datetime):
    if not master_datetime:
        return None
    try:
        return datetime.fromisoformat(master_datetime.replace('Z', '+00:00')).strftime('%Y%m%d%H%M%S')
    except ValueError:
        return None


def _creation_from_ts(ts):
    try:
        return datetime.strptime(ts, '%Y%m%d%H%M%S') if ts else None
    except ValueError:
        return None


def missing(conn, file_ids=None):
    """Live photos that should own derivatives and have no 1200 rendering."""
    types = ','.join(f"'{t}'" for t in sorted(media_types.IMAGE_EXTENSIONS))
    sql = f'''
        SELECT fc.id, fc.file_path, fc.file_name, fc.master_datetime
          FROM file_contents fc
          LEFT JOIN image_groups g ON g.id = fc.image_group_id
         WHERE fc.removed_at IS NULL
           AND LOWER(fc.file_type) IN ({types})
           AND (fc.image_group_id IS NULL OR g.primary_file_id = fc.id OR g.id IS NULL)
           AND NOT EXISTS (SELECT 1 FROM alternative_versions av
                            WHERE av.original_file_id = fc.id AND av.rung = '1200')'''
    params = []
    if file_ids:
        sql += f" AND fc.id IN ({','.join('?' * len(file_ids))})"
        params = list(file_ids)
    return [dict(r) for r in conn.execute(sql + ' ORDER BY fc.id', params)]


def render_missing(catalog, target_dir, file_ids=None, dry_run=False, log=print):
    """
    Render what `missing()` finds. Returns a summary:
    {found, rendered, not_renderable, failed, original_missing, problems: [(id, name, why)]}.
    """
    from workflows.lib.render_once import render_image_once
    from workflows.lib.orientation import user_orientation

    db_path = os.path.join(target_dir, 'workflow_results.db')
    root = original_root(catalog, target_dir)
    rungs = list(catalog.image_rungs) if getattr(catalog, 'image_rungs', None) else None
    summary = {'found': 0, 'rendered': 0, 'not_renderable': 0, 'failed': 0,
               'original_missing': 0, 'problems': []}
    conn = sqlite3.connect(db_path, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout=60000')
    try:
        rows = missing(conn, file_ids)
        summary['found'] = len(rows)
        if dry_run:
            for r in rows[:50]:
                log(f'  would render {r["id"]} {r["file_name"]}')
            if len(rows) > 50:
                log(f'  ...and {len(rows) - 50} more')
            return summary
        for r in rows:
            path = _resolve(r['file_path'], root)
            if not path or not os.path.exists(path):
                summary['original_missing'] += 1
                summary['problems'].append((r['id'], r['file_name'], 'original missing'))
                continue
            existing = {row['rung']: [row['alternative_file_path'], row['alternative_file_name'],
                                      row['width']]
                        for row in conn.execute(
                            'SELECT rung, alternative_file_path, alternative_file_name, width '
                            'FROM alternative_versions WHERE original_file_id = ? '
                            'AND rung IS NOT NULL', (r['id'],))}
            try:
                edit = user_orientation(conn, r['id'])
            except Exception:
                edit = 1
            stem = None
            try:
                found = conn.execute('SELECT derivative_stem FROM import_items WHERE file_id = ? '
                                     'ORDER BY id DESC LIMIT 1', (r['id'],)).fetchone()
                stem = found[0] if found else None
            except sqlite3.Error:
                pass
            task = {'id': r['id'], 'file_id': r['id'], 'target_path': path,
                    'target_dir': target_dir, 'creation_ts': _creation_ts(r['master_datetime']),
                    'derivative_stem': stem or os.path.splitext(r['file_name'] or '')[0] or None,
                    'existing': existing, 'rungs': rungs, 'user_orientation': edit}
            result = render_image_once(task, _creation_from_ts)
            if result['rows']:
                conn.executemany(
                    'INSERT INTO alternative_versions (original_file_id, alternative_file_path, '
                    'alternative_file_name, alternative_file_size, characteristic, width, height, '
                    'rung) VALUES (?, ?, ?, ?, ?, ?, ?, ?)', result['rows'])
                conn.commit()
            if result['ok']:
                summary['rendered'] += 1
            elif result.get('not_renderable'):
                summary['not_renderable'] += 1
                summary['problems'].append((r['id'], r['file_name'], result['error']))
            else:
                summary['failed'] += 1
                summary['problems'].append((r['id'], r['file_name'], result['error']))
    finally:
        conn.close()
    return summary


def main(argv=None):
    from catalog import Catalog
    from migration_utils import resolve_catalog_dir
    parser = argparse.ArgumentParser(description='Render photos that have no viewable copy.')
    parser.add_argument('--catalog-id', type=int)
    parser.add_argument('--file-ids', help='comma-separated file ids, to limit the run')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--catalogs-root')
    args = parser.parse_args(argv)
    ids = [int(x) for x in args.file_ids.split(',')] if args.file_ids else None
    catalogs = [Catalog.get_by_id(args.catalog_id)] if args.catalog_id else Catalog.get_all()
    if args.catalog_id and not catalogs[0]:
        print(f'Error: catalog {args.catalog_id} not found.', file=sys.stderr)
        return 1
    for cat in catalogs:
        target = resolve_catalog_dir(cat, args.catalogs_root) if cat.target_directory else None
        if not target or not os.path.exists(os.path.join(target, 'workflow_results.db')):
            print(f"\nCatalog '{cat.name}': not reachable from here, skipped.")
            continue
        print(f"\nCatalog '{cat.name}' (id={cat.id})")
        s = render_missing(cat, target, ids, dry_run=args.dry_run)
        verb = 'Would render' if args.dry_run else 'Rendered'
        print(f"  Photos with no viewable copy: {s['found']}")
        if not args.dry_run:
            print(f"  {verb}: {s['rendered']} · no preview possible: {s['not_renderable']} · "
                  f"failed: {s['failed']} · original missing: {s['original_missing']}")
            for fid, name, why in s['problems'][:100]:
                print(f'    {fid} {name}: {why}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
