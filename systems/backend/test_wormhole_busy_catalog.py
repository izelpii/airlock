#!/usr/bin/env python3
"""
A wormhole transfer keeps moving while another workflow holds the catalog's
write lock.

    python -m pytest test_wormhole_busy_catalog.py

Match Faces by Appearance once held Family's lock for many minutes. The
watcher's next progress write raised "database is locked" and ended its thread.
Nothing read the runner after that: its pipe filled, the receive froze at 584
of 999 files, and the row said "transferring" for ever.
"""

import sqlite3
import threading
import time

import pytest

import wormhole_transfer as wt
from test_wormhole_batches import FakeCatalogDB


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(wt, 'WRITE_WAIT', 0.05)
    monkeypatch.setattr(wt, 'RETRY_PAUSE', 0.02)
    monkeypatch.setattr(wt, 'FLUSH_INTERVAL', 0)


class Proc:
    """The runner: lines on stdout, and a note of how far it got."""

    def __init__(self, lines, returncode=0):
        self.lines = lines
        self.read = 0
        self.returncode = returncode
        self.killed = False

    @property
    def stdout(self):
        for line in self.lines:
            self.read += 1
            yield line

    def poll(self):
        return None if not self.killed else self.returncode

    def kill(self):
        self.killed = True

    def wait(self):
        return self.returncode


def _receive_with_files(tmp_path, shas):
    db = FakeCatalogDB(str(tmp_path / 'w.db'))
    tid = wt.create_receive_transfer(db, '1-a-b', None, None)
    conn = db.get_connection()
    conn.executemany('INSERT INTO wormhole_transfer_files (transfer_id, sha256, file_name, '
                     'size_bytes) VALUES (?, ?, ?, 10)', [(tid, s, f'{s}.jpg') for s in shas])
    conn.commit()
    conn.close()
    return db, tid


def _events(shas):
    import json
    out = ['{"event": "connected"}\n']
    for s in shas:
        out.append(json.dumps({'event': 'file_start', 'sha256': s, 'name': s, 'size': 10}) + '\n')
        out.append(json.dumps({'event': 'file_progress', 'sha256': s, 'sent_bytes': 5}) + '\n')
        out.append(json.dumps({'event': 'file_done', 'sha256': s, 'size': 10}) + '\n')
    out.append('{"event": "finished"}\n')
    return out


def test_a_locked_catalog_slows_the_record_not_the_transfer(tmp_path):
    shas = ['a1', 'b2', 'c3']
    db, tid = _receive_with_files(tmp_path, shas)
    proc = Proc(_events(shas))

    # Another workflow takes the write lock and keeps it.
    holder = sqlite3.connect(db.path)
    holder.execute('BEGIN IMMEDIATE')
    called = []
    watcher = threading.Thread(target=wt._watch, args=(
        db, tid, proc, lambda *a: None, None), kwargs={'on_completed': called.append})
    watcher.start()

    # Every event is read while the lock is held - the runner never stalls -
    # and the watcher is alive, waiting only to record the end.
    deadline = time.time() + 5
    while proc.read < len(proc.lines) and time.time() < deadline:
        time.sleep(0.01)
    assert proc.read == len(proc.lines)
    time.sleep(0.1)
    assert watcher.is_alive()
    assert wt.get_transfer(db, tid)['status'] != 'completed'

    holder.rollback()
    holder.close()
    watcher.join(5)
    assert not watcher.is_alive()

    row = wt.get_transfer(db, tid)
    assert row['status'] == 'completed' and row['done_files'] == 3
    conn = db.get_connection()
    statuses = [r[0] for r in conn.execute(
        'SELECT status FROM wormhole_transfer_files WHERE transfer_id=?', (tid,))]
    conn.close()
    assert statuses == ['done'] * 3, 'the file updates queued behind the lock all landed'
    assert called == [tid]


def test_a_watcher_that_fails_ends_the_runner_instead_of_freezing_it(tmp_path, monkeypatch):
    db, tid = _receive_with_files(tmp_path, ['a1'])
    proc = Proc(['{"event": "connected"}\n', '{"event": "manifest"}\n'])
    monkeypatch.setattr(wt, '_receive_manifest',
                        lambda *a: (_ for _ in ()).throw(RuntimeError('broken')))
    wt._watch(db, tid, proc, lambda *a: None, None)
    assert proc.killed
    row = wt.get_transfer(db, tid)
    assert row['status'] == 'failed' and 'broken' in row['error_message']
