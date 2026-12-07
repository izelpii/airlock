"""
Uploads from the browser: the files on disk (documentation/specs/upload-spec.md).

  plan()          check a list of files a browser wants to send: extension,
                  path, size, disk space (§4, §5.4, §6.3)
  write_chunk()   append one chunk at its offset, into <staging>/<path>.part (§6.2)
  finish()        the background thread after `complete`: unpack ZIPs (§7),
                  publish by one rename into transfers/ (§8), queue the import

The rule everything here keeps, from the wormhole receive (app.py, receive
route): a folder under transfers/ ALWAYS means a complete upload. Files are
built in cache/Uploads/upload-NNN/ and the folder appears in transfers/ by one
rename, so "Import transfers" - which runs whenever any receive completes, or
by hand - never sees half of one.
"""

import hashlib
import os
import re
import shutil
import stat
import threading
import zipfile

import media_types
import upload_batches as ub

MB = 1024 * 1024
GB = 1024 * MB


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return int(default)


CHUNK_SIZE = _env_int('AIRLOCK_UPLOAD_CHUNK_MB', 8) * MB      # well under the gateway's 100M
PARALLEL = 2                                                   # chunk requests in flight (§6.5)
MAX_FILES = _env_int('AIRLOCK_UPLOAD_MAX_FILES', 20000)
MAX_FILE_BYTES = _env_int('AIRLOCK_UPLOAD_MAX_FILE_GB', 100) * GB
MAX_ZIP_BYTES = _env_int('AIRLOCK_UPLOAD_MAX_ZIP_GB', 200) * GB
MAX_ZIP_MEMBERS = 50000
MAX_ACTIVE = _env_int('AIRLOCK_UPLOAD_MAX_ACTIVE', 3)
MARGIN_BYTES = 1 * GB

ARCHIVE_EXTENSIONS = {'.zip'}
MAX_COMPONENT = 255
MAX_PATH = 1024

# wormhole_runner.safe_name's filter, but keeping spaces and commas: a folder
# named "May 7, 2016" dates the undated photos in it (spec §2.2, §6.3).
_UNSAFE = re.compile(r'[^A-Za-z0-9._()\-, ]')


class Refused(ValueError):
    """A file the upload will not take; the message is for a person."""


# ── what can be uploaded (§4) ────────────────────────────────────────────────

def kind_of(name):
    """'image' | 'raw' | 'video' | 'zip' | 'ignored' | None (refused)."""
    if media_types.is_ignored_file(name):
        return 'ignored'
    ext = os.path.splitext(name)[1].lower()
    if ext in media_types.RAW_EXTENSIONS:
        return 'raw'
    if ext in media_types.IMAGE_EXTENSIONS:
        return 'image'
    if ext in media_types.VIDEO_EXTENSIONS:
        return 'video'
    if ext in ARCHIVE_EXTENSIONS:
        return 'zip'
    return None


def config():
    """What the page needs to filter before sending - served, never copied (§4.1)."""
    return {
        'extensions': {
            'image': sorted(media_types.IMAGE_EXTENSIONS - media_types.RAW_EXTENSIONS),
            'raw': sorted(media_types.RAW_EXTENSIONS),
            'video': sorted(media_types.VIDEO_EXTENSIONS),
            'archive': sorted(ARCHIVE_EXTENSIONS),
        },
        'ignored': {
            'names': sorted(media_types.IGNORED_FILENAMES),
            'prefixes': list(media_types.IGNORED_PREFIXES),
            'extensions': sorted(media_types.IGNORED_EXTENSIONS),
        },
        'limits': {'max_files': MAX_FILES, 'max_file_bytes': MAX_FILE_BYTES,
                   'max_zip_bytes': MAX_ZIP_BYTES, 'max_active': MAX_ACTIVE},
        'chunk_size': CHUNK_SIZE,
        'parallel': PARALLEL,
    }


def sanitise_path(path):
    """
    A browser's relative path, made safe to write under the batch folder.
    Raises Refused. Every component is filtered; '.', '..' and empty ones are
    dropped; a component starting with '.' is refused, because the import would
    never enter that folder or take that file (spec §6.3).
    """
    raw = str(path or '').replace('\\', '/')
    if raw.startswith('/') or re.match(r'^[A-Za-z]:', raw):
        raise Refused('An absolute path cannot be uploaded.')
    parts = []
    for comp in raw.split('/'):
        comp = comp.strip()
        if comp in ('', '.'):
            continue
        if comp == '..':
            raise Refused('A path cannot leave its folder.')
        clean = _UNSAFE.sub('_', comp).strip()
        if not clean or clean in ('.', '..'):
            raise Refused('A name made only of characters that cannot be used.')
        if clean.startswith('.'):
            raise Refused('Hidden files and folders are not imported.')
        if len(clean.encode('utf-8')) > MAX_COMPONENT:
            raise Refused('A file or folder name is too long.')
        parts.append(clean)
    if not parts:
        raise Refused('No file name.')
    rel = '/'.join(parts)
    if len(rel.encode('utf-8')) > MAX_PATH:
        raise Refused('The path is too long.')
    return rel


def _dedupe(rel, taken):
    """`a.jpg`, then `a (2).jpg` - two browser names that sanitise alike."""
    if rel.lower() not in taken:
        return rel
    stem, ext = os.path.splitext(rel)
    n = 2
    while f'{stem} ({n}){ext}'.lower() in taken:
        n += 1
    return f'{stem} ({n}){ext}'


# ── where things live ────────────────────────────────────────────────────────

def staging_root(target_dir):
    return os.path.join(target_dir, 'cache', 'Uploads')


def staging_dir(target_dir, folder):
    return os.path.join(staging_root(target_dir), folder)


def transfers_root(target_dir):
    return os.path.join(target_dir, 'transfers')


def _same_device(a, b):
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return True


# ── plan: check what a browser wants to send (§6.2 step 1) ───────────────────

def plan(target_dir, entries):
    """
    Split `entries` ([{path, size, last_modified, unzip}]) into files to take
    and refusals, and check the disk. Returns (files, refused, disk).
    Raises Refused for the whole request (too many files, no space).
    """
    files, refused, taken = [], [], set()
    for e in entries or []:
        original = str(e.get('path') or e.get('name') or '')
        try:
            size = int(e.get('size'))
        except (TypeError, ValueError):
            refused.append({'path': original, 'reason': 'No size given.'})
            continue
        try:
            rel = sanitise_path(original)
            kind = kind_of(rel)
            if kind == 'ignored':
                raise Refused('A system file, never imported.')
            if kind is None:
                raise Refused('Not a photo, a video or a ZIP file.')
            if size < 0 or size > MAX_FILE_BYTES:
                raise Refused(f'Larger than {MAX_FILE_BYTES // GB} GB.')
        except Refused as r:
            refused.append({'path': original, 'reason': str(r)})
            continue
        rel = _dedupe(rel, taken)
        taken.add(rel.lower())
        lm = e.get('last_modified')
        files.append({'rel_path': rel, 'original_path': original, 'size': size,
                      'last_modified': int(lm) if isinstance(lm, (int, float)) else None,
                      'kind': kind, 'unzip': bool(e.get('unzip', True)) if kind == 'zip' else False})
    if len(files) > MAX_FILES:
        raise Refused(f'At most {MAX_FILES:,} files in one upload.')
    disk = disk_check(target_dir, files)
    return files, refused, disk


def disk_check(target_dir, files):
    """
    Every uploaded file ends up stored twice - copied into the catalog, and
    kept in transfers/consumed/ - and an unpacked ZIP briefly a third time
    (spec §5.4). Raises Refused('no_space') when it cannot fit.
    """
    import storage_alerts
    total = sum(f['size'] for f in files)
    zips = sum(f['size'] for f in files if f['kind'] == 'zip' and f['unzip'])
    need = total * 2 + zips * 2 + MARGIN_BYTES
    root = staging_root(target_dir)
    os.makedirs(root, exist_ok=True)
    os.makedirs(transfers_root(target_dir), exist_ok=True)
    if not _same_device(root, transfers_root(target_dir)):
        need += total                      # publishing becomes a copy (§8.3)
    state = storage_alerts.disk_state(target_dir) or {}
    free = state.get('free')
    out = {'need': need, 'free': free, 'severity': state.get('severity')}
    if free is not None and (need > free or state.get('severity') == 'critical'):
        err = Refused(f'This upload needs about {_gb(need)} and the catalog\'s disk has '
                      f'{_gb(free)} free.')
        err.code = 'no_space'
        err.disk = out
        raise err
    return out


def _gb(n):
    return f'{n / GB:.1f} GB' if n >= GB else f'{n / MB:.0f} MB'


# ── chunks (§6.2 step 2) ─────────────────────────────────────────────────────

_locks = {}
_locks_guard = threading.Lock()


def _file_lock(db_path, file_id):
    with _locks_guard:
        return _locks.setdefault((db_path, file_id), threading.Lock())


class OffsetMismatch(Exception):
    def __init__(self, received):
        super().__init__(received)
        self.received = received


def write_chunk(target_dir, db_path, batch, file_row, offset, stream, length):
    """
    Append `length` bytes from `stream` at `offset`. The offset must equal what
    has arrived so far, or OffsetMismatch carries the right one (a retry, or a
    resume). The last chunk renames the .part, hashes it, and sets its mtime to
    the browser's "last modified" (spec §8.4). Returns the file's new row.
    """
    with _file_lock(db_path, file_row['id']):
        row = ub.get_file(db_path, batch['id'], file_row['id'])
        if row['status'] not in ('pending', 'uploading'):
            raise Refused(f'This file is already {row["status"]}.')
        if offset != row['received_bytes']:
            raise OffsetMismatch(row['received_bytes'])
        if length is None or length < 0:
            raise Refused('A chunk needs its length.')
        if row['received_bytes'] + length > row['size_bytes']:
            raise Refused('More bytes than the file\'s size.')
        final = os.path.join(staging_dir(target_dir, batch['folder']), *row['rel_path'].split('/'))
        part = final + '.part'
        os.makedirs(os.path.dirname(part), exist_ok=True)
        written = 0
        with open(part, 'ab') as fh:
            fh.truncate(row['received_bytes'])      # drop a previous, half-written chunk
            fh.seek(row['received_bytes'])
            while written < length:
                buf = stream.read(min(1024 * 1024, length - written))
                if not buf:
                    break
                fh.write(buf)
                written += len(buf)
            if written != length:
                fh.truncate(row['received_bytes'])
                raise Refused('The chunk arrived incomplete.')
        finished = row['received_bytes'] + written == row['size_bytes']
        if finished:
            os.replace(part, final)
            _set_mtime(final, row.get('last_modified'))
            ub.update_file(db_path, row['id'], status='received')
            # Hashed outside the request: reading a 50 GB video again must not
            # hold one of the backend's eight threads past its 300 s timeout.
            threading.Thread(target=_record_sha256, args=(db_path, row['id'], final),
                             daemon=True, name=f'upload-sha-{row["id"]}').start()
        ub.add_received(db_path, batch['id'], row['id'], written, finished)
        return ub.get_file(db_path, batch['id'], row['id'])


def _set_mtime(path, last_modified_ms):
    if not last_modified_ms:
        return
    try:
        t = float(last_modified_ms) / 1000.0
        os.utime(path, (t, t))
    except (OSError, ValueError, OverflowError):
        pass


def _record_sha256(db_path, file_id, path):
    try:
        ub.update_file(db_path, file_id, sha256=_sha256(path))
    except Exception as exc:          # a missing hash is a missing detail, not a failure
        print(f'[uploads] could not hash {path}: {exc}')


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for buf in iter(lambda: fh.read(4 * MB), b''):
            h.update(buf)
    return h.hexdigest()


def drop_part(target_dir, batch, file_row):
    final = os.path.join(staging_dir(target_dir, batch['folder']), *file_row['rel_path'].split('/'))
    for p in (final + '.part',):
        try:
            os.remove(p)
        except OSError:
            pass


def cancel(target_dir, db_path, batch):
    shutil.rmtree(staging_dir(target_dir, batch['folder']), ignore_errors=True)
    conn = ub.connect(db_path)
    try:
        conn.execute("UPDATE upload_files SET status = 'cancelled' WHERE batch_id = ? "
                     "AND status IN ('pending', 'uploading')", (batch['id'],))
        conn.commit()
    finally:
        conn.close()
    ub.update(db_path, batch['id'], status='cancelled', completed_at=ub.now_text())


# ── ZIP files (§7) ───────────────────────────────────────────────────────────

class ZipRefused(Exception):
    pass


def _is_symlink(info):
    return stat.S_ISLNK(info.external_attr >> 16)


def unpack_zip(zip_path, dest, on_progress=None, max_bytes=MAX_ZIP_BYTES,
               max_members=MAX_ZIP_MEMBERS, free_bytes=None):
    """
    Unpack `zip_path` into `dest`, keeping only what an upload would take.
    Returns (unpacked, left_out). Raises ZipRefused; `dest` is then removed.

    Trusts nothing in the headers for safety: member paths go through
    sanitise_path (zip-slip), symlinks are skipped, and the bytes actually
    written are counted against both the member's declared size and the limits
    - a ZIP bomb lies in its headers (spec §7.2).
    """
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ZipRefused(f'Not a readable ZIP file ({exc}).')
    unpacked = left_out = 0
    try:
        with zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if len(infos) > max_members:
                raise ZipRefused(f'More than {max_members:,} files in one ZIP.')
            declared = sum(i.file_size for i in infos)
            if declared > max_bytes:
                raise ZipRefused(f'Unpacked, it would be larger than {max_bytes // GB} GB.')
            if free_bytes is not None and declared * 2 > free_bytes:
                raise ZipRefused('Not enough free disk space to unpack it.')
            total_written, taken = 0, set()
            for n, info in enumerate(infos, 1):
                name = info.filename
                top = name.replace('\\', '/').split('/')[0]
                if top == '__MACOSX' or _is_symlink(info):
                    left_out += 1
                    continue
                if info.flag_bits & 0x1:
                    raise ZipRefused('Password-protected ZIP files are not supported.')
                try:
                    rel = sanitise_path(name)
                except Refused:
                    left_out += 1
                    continue
                kind = kind_of(rel)
                if kind in (None, 'ignored'):
                    left_out += 1
                    continue
                # a nested ZIP is kept as a file, never unpacked: one level only
                rel = _dedupe(rel, taken)
                taken.add(rel.lower())
                out_path = os.path.join(dest, *rel.split('/'))
                os.makedirs(os.path.dirname(out_path), exist_ok=True)
                written = 0
                with zf.open(info) as src, open(out_path, 'wb') as dst:
                    while True:
                        buf = src.read(1024 * 1024)
                        if not buf:
                            break
                        written += len(buf)
                        total_written += len(buf)
                        if written > info.file_size or total_written > max_bytes:
                            raise ZipRefused('The ZIP holds more than it says it does.')
                        dst.write(buf)
                try:
                    t = _zip_mtime(info)
                    os.utime(out_path, (t, t))
                except (OSError, ValueError, OverflowError):
                    pass
                unpacked += 1
                if on_progress:
                    on_progress(n, len(infos), total_written, declared)
    except ZipRefused:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    except (zipfile.BadZipFile, RuntimeError, OSError, EOFError) as exc:
        shutil.rmtree(dest, ignore_errors=True)
        raise ZipRefused(f'The ZIP could not be read ({exc}).')
    return unpacked, left_out


def _zip_mtime(info):
    import time
    return time.mktime(info.date_time + (0, 0, -1))


# ── finish: unpack, publish, queue (§7, §8) ──────────────────────────────────

def _has_importable(folder):
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if not media_types.is_ignored_directory(d)]
        for f in filenames:
            if f.endswith('.part'):
                continue
            if kind_of(f) not in (None, 'ignored'):
                return True
    return False


def publish(target_dir, folder):
    """
    One rename from cache/Uploads/ into transfers/. On different filesystems
    (EXDEV) copy into a dot-named folder first - the import's walk and
    _consume_transfer_albums both skip names starting with '.', so the half-copy
    is invisible - then rename that (spec §8.3). Returns the published path.
    """
    src = staging_dir(target_dir, folder)
    root = transfers_root(target_dir)
    os.makedirs(root, exist_ok=True)
    dest = os.path.join(root, folder)
    if os.path.exists(dest):
        raise OSError(f'{dest} already exists')
    try:
        os.rename(src, dest)
    except OSError as exc:
        if getattr(exc, 'errno', None) != 18:          # EXDEV
            raise
        incoming = os.path.join(root, f'.{folder}.incoming')
        shutil.rmtree(incoming, ignore_errors=True)
        shutil.copytree(src, incoming)
        os.rename(incoming, dest)
        shutil.rmtree(src, ignore_errors=True)
    return dest


def finish(target_dir, db_path, batch_id, emit=None, catalog_id=None, on_published=None):
    """
    The work after `complete`, in a thread of its own: unpack each ZIP marked
    to unpack, check something importable is left, publish, and hand it to the
    import through `on_published(batch_id)`. Never raises; a failure is the
    batch's status and error_message.
    """
    def send(event, data):
        if emit:
            try:
                emit(event, dict(data, catalog_id=catalog_id, upload_id=batch_id))
            except Exception:
                pass

    try:
        batch = ub.get(db_path, batch_id)
        stage = staging_dir(target_dir, batch['folder'])
        unpacked_total = left_total = 0
        for f in ub.all_files(db_path, batch_id):
            if f['kind'] != 'zip' or f['status'] not in ('received', 'unpacking'):
                continue
            zip_path = os.path.join(stage, *f['rel_path'].split('/'))
            if not f['unzip']:
                ub.update_file(db_path, f['id'], status='kept')
                send('upload_file', {'file_id': f['id'], 'status': 'kept'})
                continue
            ub.update_file(db_path, f['id'], status='unpacking')
            send('upload_file', {'file_id': f['id'], 'status': 'unpacking'})
            dest = os.path.splitext(zip_path)[0]
            if os.path.exists(dest) and not os.path.isdir(dest):
                dest = dest + ' (unpacked)'
            shutil.rmtree(dest, ignore_errors=True)       # a restart unpacks again

            def progress(done, total, done_bytes, total_bytes, _name=f['original_path']):
                send('upload_progress', {'status': 'unpacking', 'phase': 'unpacking',
                                         'zip': {'name': _name, 'done_members': done,
                                                 'total_members': total,
                                                 'done_bytes': done_bytes,
                                                 'total_bytes': total_bytes}})
            try:
                import storage_alerts
                free = (storage_alerts.disk_state(target_dir) or {}).get('free')
                n, left = unpack_zip(zip_path, dest, on_progress=_throttled(progress),
                                     free_bytes=free)
            except ZipRefused as exc:
                ub.update_file(db_path, f['id'], status='failed', error=str(exc))
                ub.update(db_path, batch_id, failed_files=(batch['failed_files'] or 0) + 1)
                batch = ub.get(db_path, batch_id)
                send('upload_file', {'file_id': f['id'], 'status': 'failed', 'error': str(exc)})
                try:
                    os.remove(zip_path)
                except OSError:
                    pass
                continue
            os.remove(zip_path)
            ub.update_file(db_path, f['id'], status='unpacked', unpacked_files=n,
                           left_out_files=left)
            unpacked_total += n
            left_total += left
            send('upload_file', {'file_id': f['id'], 'status': 'unpacked',
                                 'unpacked_files': n, 'left_out_files': left})
        if unpacked_total or left_total:
            ub.update(db_path, batch_id, unpacked_files=unpacked_total,
                      left_out_files=left_total)

        if not _has_importable(stage):
            shutil.rmtree(stage, ignore_errors=True)
            ub.update(db_path, batch_id, status='failed', completed_at=ub.now_text(),
                      error_message='Nothing in this upload is a photo or a video.')
            send('upload_done', {'status': 'failed'})
            return
        send('upload_progress', {'status': 'unpacking', 'phase': 'publishing'})
        publish(target_dir, batch['folder'])
        ub.update(db_path, batch_id, status='queued', published_at=ub.now_text())
        if on_published:
            on_published(batch_id)
        send('upload_progress', {'status': 'queued', 'phase': 'queued'})
    except Exception as exc:          # the thread must not die silently
        ub.update(db_path, batch_id, status='failed', completed_at=ub.now_text(),
                  error_message=f'Could not finish the upload: {exc}')
        send('upload_done', {'status': 'failed', 'error': str(exc)})


def _throttled(fn, every=0.5):
    import time
    last = [0.0]

    def wrapped(done, total, done_bytes, total_bytes):
        now = time.monotonic()
        if done == total or now - last[0] >= every:
            last[0] = now
            fn(done, total, done_bytes, total_bytes)
    return wrapped


def start_finish(*args, **kwargs):
    t = threading.Thread(target=finish, args=args, kwargs=kwargs, daemon=True,
                         name=f'upload-finish-{args[2] if len(args) > 2 else ""}')
    t.start()
    return t
